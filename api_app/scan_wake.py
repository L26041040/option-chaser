"""V3.4-A（#452）背景掃描：「喚醒」的規則與 Queue 轉接層。

**Neon（`scan_runs.v32.bg`）是掃描進度與任務狀態的唯一真相來源；Queue 只負責在指定時間喚醒、驅動下一步。**
一次喚醒（wake）只代表「嘗試往前推進一段有界的工作」，所以它天生冪等：

- 訊息帶 `{scan_id, seq}`；`seq` 存在掃描上（`bg.seq`），每排定一次新的喚醒就加一。收到的 `seq` 不等於目前的
  `bg.seq` ＝ 過期的喚醒（已有更新的喚醒取代它），直接忽略。重複投遞（至少一次）、重疊、重送都因此無害。
- 發送時帶冪等鍵 `{scan_id}:{seq}`，同一個序號重複發送會被 Queue 去重。
- 工作本身（逐檔狀態、全站單一執行鎖、每檔租約、已完成的 0 重抓）完全沿用既有掃描批次，喚醒重複只會讓後來的那個
  拿不到鎖而 no-op。

這個模組只放**純規則**（延遲計算、狀態相位、不空轉的退避）與三種轉接器：

- `NullWake`：沒有 Queue（本機、測試、未啟用）。`enabled=False`，掃描退回 V3.3 的前端驅動模式。
- `InMemoryWake`：測試與本機驗證用，記錄排定的喚醒、由測試／本機工作者依時間取出執行。
- `VercelQueueWake`：正式站。透過官方 Python SDK（同步版）發送到 `scan-wake` topic；SDK 在函式內才 import，
  沒裝或發送失敗一律回傳 `False`（呼叫端退回前端驅動，不讓掃描壞掉）。

消費端（Vercel 推送）是 `api/queues/scan-wake.ts`：它不做任何掃描邏輯，只呼叫內部端點
`POST /api/internal/scan/wake`（`CRON_SECRET` 保護）。
"""
from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol

from . import scan

_logger = logging.getLogger("option_chaser.scan_wake")

TOPIC = "scan-wake"

# ---- 驅動模式 ----
MODE_BACKGROUND = "background"      # 由 Queue 喚醒驅動，不依賴任何頁面
MODE_CLIENT = "client"              # 沒有可用的 Queue：沿用 V3.3 的前端驅動（離頁就停）

# ---- 一次喚醒與排程的時間參數（秒）----
# 一次喚醒最多連做幾批的牆鐘時間：函式上限 300 秒，單批最多再多跑一個批次預算，保留餘裕。
WAKE_BUDGET_SECONDS = 180.0
NEXT_BATCH_DELAY = 1.0              # 還有工作、這次的時間用完：幾乎立刻接下一次喚醒
LOCK_BUSY_DELAY = 60.0              # 拿不到全站執行鎖（別的批次正在跑）：一分鐘後再試
RESUME_MARGIN = 20.0                # 恢復時間之後多等一會兒，避免剛好早一點被預算守門擋回
EARLY_TOLERANCE = 5.0               # 喚醒比恢復時間早不到這麼多就當作已到
MIN_WAKE_DELAY = 1.0
MAX_WAKE_DELAY = 6 * 24 * 3600.0    # Queue 單次延遲上限 7 天；超過就分段（daisy-chain），這裡保守取 6 天

# ---- 不得無限空轉 ----
ERROR_RETRY_DELAYS = (300.0, 900.0, 2700.0)             # 異常中斷自動重試：5／15／45 分鐘，最多三次
IDLE_DELAYS = (30.0, 60.0, 120.0, 300.0, 600.0, 900.0, 1800.0, 3600.0)   # 連續沒有進展的退避
MAX_IDLE_WAKES = 12                                      # 連續這麼多次沒有進展 → 停下來等人（`stalled`）
MAX_NO_PROGRESS_AGE = timedelta(days=7)                  # 最後一次進展超過這麼久 → 停下來等人
WATCHDOG_GRACE = timedelta(minutes=30)                   # 排定的喚醒晚了這麼久還沒執行 → 視為遺失

# 這些中斷原因會在恢復時間到了之後自動續跑（背景模式）。`error` 另走有上限的重試；`paused`、`stalled` 等人。
AUTO_RESUME_REASONS = frozenset({
    scan.DAILY_CPU, scan.UPSTREAM_CAP, scan.VENDOR_FUSE, scan.RATE_LIMITED, scan.COOLING,
    scan.ANOTHER_RUN_ACTIVE,
})
BUDGET_REASONS = frozenset({scan.DAILY_CPU, scan.UPSTREAM_CAP, scan.VENDOR_FUSE})
RATE_REASONS = frozenset({scan.RATE_LIMITED, scan.COOLING})

# ---- 掃描進度區的狀態相位（畫面據此顯示六種狀態）----
PHASE_BACKGROUND = "background_running"     # 背景掃描中
PHASE_WAIT_BUDGET = "waiting_budget"        # 等待每日額度恢復
PHASE_WAIT_RATE = "waiting_rate_limit"      # 等待上游限流解除
PHASE_PAUSED = "paused"                     # 手動暫停
PHASE_RETRYING = "retrying"                 # 異常中斷，排定自動重試（有上限）
PHASE_ERROR = "interrupted_error"           # 異常中斷，等人
PHASE_COMPLETE = "complete"                 # 掃描完成
PHASE_ABANDONED = "abandoned"               # 已放棄
PHASE_CLIENT_RUNNING = "client_running"     # 前端驅動模式的進行中（沒有 Queue 時）
PHASE_INTERRUPTED = "interrupted"           # 前端驅動模式／V3.3 以前的中斷（等人按繼續）


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def resume_delay(resume_at: str | None, now: datetime) -> float | None:
    """距離恢復時間要等多久（含 `RESUME_MARGIN`）；沒有恢復時間回 `None`。已過期＝最短延遲。"""
    t = parse_iso(resume_at)
    if t is None:
        return None
    return clamp_delay((t - now).total_seconds() + RESUME_MARGIN)


def clamp_delay(seconds: float) -> float:
    return min(MAX_WAKE_DELAY, max(MIN_WAKE_DELAY, float(seconds)))


def idle_delay(idle: int) -> float:
    """連續沒有進展 `idle` 次之後下一次喚醒的間隔（遞增退避，不空轉）。"""
    return IDLE_DELAYS[min(max(0, idle), len(IDLE_DELAYS) - 1)]


def error_delay(retries: int) -> float | None:
    """第 `retries`（從 1 起算）次異常重試前等多久；超過上限回 `None`（停下來等人）。"""
    if 1 <= retries <= len(ERROR_RETRY_DELAYS):
        return ERROR_RETRY_DELAYS[retries - 1]
    return None


def retention_for(delay_seconds: float) -> int:
    """訊息保存期限：必須 ≥ 延遲（Queue 規定延遲不得超過保存期限），再多留一小時的餘裕；7 天上限。"""
    return int(min(7 * 24 * 3600, max(24 * 3600, delay_seconds + 3600)))


def progress_signature(view: Mapping[str, Any] | None) -> tuple:
    """掃描有沒有進展：分析師已處理（成功＋失敗）、選擇權已處理、已發布的共識與策略檔數。只比較、不推測。"""
    if not view:
        return ()
    work = view.get("work") or {}
    a, o = work.get("analyst") or {}, work.get("options") or {}
    pub = view.get("published") or {}
    return (a.get("done"), a.get("failed"), o.get("done"), o.get("valid"),
            pub.get("consensus"), pub.get("strategies"), view.get("status"))


def phase(*, status: str, reason: str | None, bg: Mapping[str, Any] | None) -> str:
    """掃描進度區的相位。`status` 是對外狀態（`running`／`interrupted`／`complete`…）。"""
    bg = bg or {}
    if status in (scan.COMPLETE, scan.PARTIAL):
        return PHASE_COMPLETE
    if status == scan.ABANDONED:
        return PHASE_ABANDONED
    background = bg.get("mode") == MODE_BACKGROUND
    if bg.get("paused") or reason == scan.PAUSED:
        return PHASE_PAUSED
    if status == scan.RUNNING:
        return PHASE_BACKGROUND if background else PHASE_CLIENT_RUNNING
    if not background:
        return PHASE_INTERRUPTED
    if reason in BUDGET_REASONS:
        return PHASE_WAIT_BUDGET
    if reason in RATE_REASONS:
        return PHASE_WAIT_RATE
    if reason == scan.ANOTHER_RUN_ACTIVE:
        return PHASE_BACKGROUND                       # 只是這一次沒輪到鎖，背景任務會再試
    if reason == scan.ERROR and bg.get("retry_at"):
        return PHASE_RETRYING
    return PHASE_ERROR if reason in (scan.ERROR, scan.STALLED) else PHASE_INTERRUPTED


# ---------------------------------------------------------------------------
# 轉接器
# ---------------------------------------------------------------------------

class WakeScheduler(Protocol):
    """在 `delay_seconds` 之後喚醒 `(scan_id, seq)`。成功接受回傳 `True`；任何失敗回傳 `False`（不丟例外）。"""
    enabled: bool

    def schedule(self, scan_id: str, seq: int, *, delay_seconds: float) -> bool: ...


class NullWake:
    """沒有 Queue：掃描維持 V3.3 的前端驅動。"""
    enabled = False

    def schedule(self, scan_id: str, seq: int, *, delay_seconds: float) -> bool:   # noqa: ARG002
        return False


@dataclass
class _Pending:
    due: float
    scan_id: str
    seq: int


@dataclass
class InMemoryWake:
    """測試與本機驗證用的 Queue 替身：記錄排定的喚醒（含冪等去重），由呼叫端依時間取出。

    `now` 是可注入的時鐘（秒）；`accept=False` 模擬 Queue 拒收（發送失敗）。"""
    now: Callable[[], float]
    enabled: bool = True
    accept: bool = True
    sent: list = field(default_factory=list)            # 全部成功送出的 (scan_id, seq, delay_seconds)
    _pending: list = field(default_factory=list)
    _keys: set = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def schedule(self, scan_id: str, seq: int, *, delay_seconds: float) -> bool:
        if not self.accept:
            return False
        key = f"{scan_id}:{seq}"
        with self._lock:
            if key in self._keys:                       # 冪等鍵：同一序號重送會被去重（但算接受）
                return True
            self._keys.add(key)
            self.sent.append((scan_id, seq, float(delay_seconds)))
            self._pending.append(_Pending(self.now() + float(delay_seconds), scan_id, seq))
        return True

    def pop_due(self, upto: float | None = None) -> list[tuple[str, int]]:
        """取出（並移除）已到期的喚醒，依到期時間排序。"""
        limit = self.now() if upto is None else upto
        with self._lock:
            due = sorted((p for p in self._pending if p.due <= limit), key=lambda p: p.due)
            self._pending = [p for p in self._pending if p.due > limit]
        return [(p.scan_id, p.seq) for p in due]

    def pending(self) -> list[tuple[str, int, float]]:
        with self._lock:
            return sorted(((p.scan_id, p.seq, p.due) for p in self._pending), key=lambda t: t[2])

    def next_due(self) -> float | None:
        with self._lock:
            return min((p.due for p in self._pending), default=None)


class VercelQueueWake:
    """正式站：以官方 Python SDK（同步版）把喚醒送到 `scan-wake` topic。

    訊息固定帶冪等鍵（同一個 `scan_id:seq` 重送被去重）與足夠長的保存期限（延遲不得超過保存期限）。SDK 在函式內才
    import；沒安裝、沒有可用的 OIDC token、Queue 拒收，一律回傳 `False`——呼叫端據此退回前端驅動，**不讓掃描壞掉**。"""
    enabled = True

    def __init__(self, *, client: Any = None) -> None:
        self._client = client

    def _queue(self) -> Any:
        if self._client is None:
            from vercel.queue.sync import QueueClient        # noqa: PLC0415 — 刻意延遲 import
            self._client = QueueClient()
        return self._client

    def schedule(self, scan_id: str, seq: int, *, delay_seconds: float) -> bool:
        delay = int(math.ceil(clamp_delay(delay_seconds)))
        try:
            self._queue().send(
                TOPIC, {"scan_id": scan_id, "seq": int(seq)},
                delay=delay, retention=retention_for(delay),
                idempotency_key=f"{scan_id}:{seq}")
            return True
        except Exception as exc:                              # noqa: BLE001
            if type(exc).__name__ == "DuplicateIdempotencyKeyError":
                return True                                   # 同一序號已經送過
            _logger.error("scan wake send failed (%s): %s", type(exc).__name__, exc)
            return False


def default_scheduler(env: Mapping[str, str]) -> WakeScheduler:
    """依環境選轉接器：只有在 Vercel 上、且沒有被明確關閉時才用 Queue。

    `OC_SCAN_BACKGROUND=off` 是緊急關閉開關（退回前端驅動）；本機與測試預設沒有 Queue。"""
    if str(env.get("OC_SCAN_BACKGROUND", "")).lower() in ("off", "0", "false", "no"):
        return NullWake()
    if env.get("VERCEL"):
        return VercelQueueWake()
    return NullWake()
