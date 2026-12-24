"""手動掃描（V3.1-T8／#425 → V3.2 逐檔增量發布 #443）：純函式——狀態、順序、完成指標、恢復前檢查、
工作排程。

**V3.2（2026-12-08）**：取消「分析師資料全部走完才進選擇權、整輪走完才一次發布」。每一檔：更新分析師資料 →
發布這一檔的共識 → 篩選 → （入選）選擇權分析 → 發布這一檔的策略。兩種工作（`analyst`／`options`）在同一個
掃描裡交替推進、誰都不等誰走完；中斷以工作為單位（見 `next_work`／`block_active`）。V3.2 的未完成掃描用獨立
的狀態值 `running_v2`／`interrupted_v2`，回滾後的 V3.1 程式看不到它（`docs/spec/options-scanner/manual-scan.md`
第 11 節）。以下 V3.1 的敘述中，「統一發布」「凍結名單」已被取代，見該文件第 12 節。

不打上游、不碰資料庫；抓鏈與引擎仍走 `api_app/main.py` 既有路徑（`_fetch_chain` → `_analyze()`），
進度存在 `scan_runs`／`scan_items`（只是進度紀錄，不是工作佇列）。完整規格：
`docs/spec/options-scanner/manual-scan.md`。

**兩個不同的動作**：「刷新全部」開一個新掃描（新 id、完整範圍、重新抓取，不因當天已更新而跳過）；
「繼續上次掃描」接續同一個掃描 id、只處理剩餘待辦（已完成的股票 0 次重抓、0 次重算）。全站同時至多
一個未完成（`running`／`interrupted`）的掃描。

**沒有固定檔數**：沒有「每日／每次最多 N 檔」的分析上限，也沒有任何取代它們的參數——能做多少由每日
CPU 預算（`job_runs`）、上游保護與單批時間決定，做不完的留在待辦。批次大小只由單批時間預算決定。

**完成率分開記錄、防止灌水**（`compute_metrics`）：分析師資料更新完成率、選擇權有效分析完成率、整體
掃描完成狀態各自一個；選擇權有效分析完成率的分母是步驟（2）凍結名單中通過系統預設門檻的**全部**股票，
不因失敗、未完成或任何原因縮小。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Sequence

from . import status_catalogue

# ---- 掃描狀態 ----
RUNNING = "running"
INTERRUPTED = "interrupted"
COMPLETE = "complete"
PARTIAL = "partial"
ABANDONED = "abandoned"
OPEN = (RUNNING, INTERRUPTED)
# V3.2（#443）：新一代狀態值。V3.1 程式的 `open_scan_run()` 只認上面兩個，所以回滾後它看不到 V3.2 的未完成
# 掃描、不會誤續跑一個形狀不同的掃描。掃描結束後的終局狀態（complete／partial／abandoned）兩代共用。
# V3.5（#481）：「刷新行情」掃描的分析師資料起點＝紀元：任何一次成功更新過的標的都算已完成，只補沒有共識的。
QUOTES_SINCE = "1970-01-01T00:00:00+00:00"
RUNNING_V2 = "running_v2"
INTERRUPTED_V2 = "interrupted_v2"
OPEN_V2 = (RUNNING_V2, INTERRUPTED_V2)
OPEN_ALL = (*OPEN, *OPEN_V2)
_PUBLIC = {RUNNING_V2: RUNNING, INTERRUPTED_V2: INTERRUPTED}


def public_status(status: str) -> str:
    """給前端與 API 的狀態：兩代的未完成狀態值對外都叫 `running`／`interrupted`。"""
    return _PUBLIC.get(status, status)


def is_open(status: str) -> bool:
    return status in OPEN_ALL


def is_v2(status: str) -> bool:
    return status in OPEN_V2

# ---- 步驟（對應票面 5 步：1 分析師資料、2 篩選、3–4 選擇權資料與策略、5 發布）----
STEP_ANALYST = "analyst"        # 1/5
STEP_OPTIONS = "options"        # 3–4/5（步驟 2 篩選在進入 options 時凍結範圍）
STEP_DONE = "done"              # 5/5 已發布
STEP_NUMBER = {STEP_ANALYST: 1, STEP_OPTIONS: 3, STEP_DONE: 5}
STEP_LABELS = {STEP_ANALYST: "更新分析師資料", STEP_OPTIONS: "取得選擇權資料並計算策略",
               STEP_DONE: "已發布"}

# ---- 項目狀態 ----
PENDING = "pending"
DONE = "done"
FAILED = "failed"
COOLDOWN = "cooldown"           # 近期報價不足的冷卻中：這次沒有送出任何上游請求
FILTERED = "filtered"           # V3.2：共識已發布、未通過篩選——照實記錄，不抓選擇權資料、不花額度

# ---- V3.2：兩種工作 ----
WORK_ANALYST = "analyst"
WORK_OPTIONS = "options"
WORKS = (WORK_ANALYST, WORK_OPTIONS)

# ---- 中斷原因（單批時間用完只是換下一批，不算中斷）----
DAILY_CPU = "daily_cpu"             # 每日 CPU 預算用盡
UPSTREAM_CAP = "upstream_cap"       # 分析師資料每日上游上限（900）
VENDOR_FUSE = "vendor_fuse"         # 全站 vendor fuse 用盡
RATE_LIMITED = "rate_limited"       # 上游 429 限流暫停
PAGE_CLOSED = "page_closed"         # 關閉或離開頁面（伺服器看到進度停了）
# V3.3-A（#447）：這一批拿不到全站執行鎖（離開頁面前送出的那一批伺服器還在跑，或別人的更新正在跑）。
# 沒有人在驅動，所以掃描要回到「中斷」、寫明原因，而不是停在沒有人驅動的「進行中」。
ANOTHER_RUN_ACTIVE = "another_run_active"
ERROR = "error"
COOLING = "cooldown"                # 剩餘項目都在冷卻中，等冷卻結束
# V3.4-A（#452）：使用者手動暫停（背景任務不再喚醒，等手動繼續）；背景任務連續多次沒有進展時停下來等人
# （不得無限空轉）。兩者都不會自動恢復。
PAUSED = "paused"
STALLED = "stalled"
INTERRUPT_LABELS = {
    PAUSED: "已手動暫停",
    STALLED: "連續多次沒有進展，已停止自動重試",
    DAILY_CPU: "今日程式測得 CPU 預算已用完",
    UPSTREAM_CAP: "分析師資料今日上游上限已用完",
    VENDOR_FUSE: "今日全站報價查詢預算已用完",
    RATE_LIMITED: "報價來源限流暫停中",
    PAGE_CLOSED: "頁面關閉或離開，掃描中斷",
    ANOTHER_RUN_ACTIVE: "另一個更新正在執行，這次沒有開始",
    ERROR: "發生錯誤，掃描中斷",
    COOLING: "剩餘股票都在冷卻中",
}

# 沒有任何進度更新超過這麼久的 `running` 掃描，視為頁面已關閉（前端每批之間只隔一次往返）。
STALE_RUNNING = timedelta(seconds=120)

# 項目（一檔）沒算過時的保守預估成本（程式 CPU 秒）：推薦股實測平均 1.59 秒、最大 4.27；有上次的
# `cpu_seconds` 就用上次的。
DEFAULT_ITEM_COST = 2.0

# ---- 來源（origin）與處理順序 ----
ORIGIN_WATCHED = "watched"
ORIGIN_RECOMMENDED = "recommended"
ORIGIN_PERSONAL = "personal"


@dataclass(frozen=True)
class Candidate:
    """步驟（2）篩選的結果裡的一檔：它來自哪些來源（可以重疊）、有沒有算過、預估成本。"""
    symbol: str
    watched: bool = False
    recommended: bool = False
    personal: bool = False
    has_data: bool = False           # 已有（任何）結果
    est_cost: float = DEFAULT_ITEM_COST

    @property
    def origin(self) -> str:
        """顯示用的主要來源（重疊的合併為一筆）。"""
        if self.watched:
            return ORIGIN_WATCHED
        if self.recommended:
            return ORIGIN_RECOMMENDED
        return ORIGIN_PERSONAL


def tier(c: Candidate) -> int:
    """處理順序（只是順序，不是上限）：我的關注中尚無資料者 → 系統推薦 → 其他關注 →
    個人門檻入選。"""
    if c.watched and not c.has_data:
        return 0
    if c.recommended:
        return 1
    if c.watched:
        return 2
    return 3


def order(candidates: Iterable[Candidate]) -> list[Candidate]:
    """依 `tier` 排；同層內預估成本小的先、大型股排後面，避免一檔大型股吃掉全部預算；
    最後依代號（決定性）。相同股票只留一筆（來源合併）。"""
    merged: dict[str, Candidate] = {}
    for c in candidates:
        prev = merged.get(c.symbol)
        merged[c.symbol] = c if prev is None else Candidate(
            symbol=c.symbol, watched=prev.watched or c.watched,
            recommended=prev.recommended or c.recommended,
            personal=prev.personal or c.personal,
            has_data=prev.has_data or c.has_data, est_cost=max(prev.est_cost, c.est_cost))
    return sorted(merged.values(), key=lambda c: (tier(c), c.est_cost, c.symbol))


def frozen_entry(c: Candidate, *, mean: float | None, month: str | None,
                 enabled: Sequence[str], snapshot_id: str | None = None) -> dict:
    """凍結名單裡的一筆（存在 `scan_runs.frozen_scope`）：來源與分析條件。同一次掃描、相同
    股票＋相同分析條件只分析一次；續跑使用這份凍結的範圍，不重新篩選。

    `snapshot_id`（V3.1-T14／#435）：凍結當下綁定的共識版本——分析與發布都用這一版，跨日續跑也
    不重讀最新資料。"""
    return {"symbol": c.symbol, "origin": c.origin, "watched": c.watched,
            "recommended": c.recommended, "personal": c.personal,
            "mean": mean, "target_month": month, "enabled": list(enabled),
            "est_cost": c.est_cost, "snapshot_id": snapshot_id}


# ---- 完成指標 ----

def is_valid(result_state: str | None) -> bool:
    """這個結果狀態算不算「有效完成」（狀態目錄）。沒有狀態＝不算。"""
    return result_state is not None and status_catalogue.valid_completion(result_state)


TIMED_OUT = "timed_out"


def result_state_of(status: str, result: Mapping | None) -> str:
    """一檔分析完的結果狀態（記進 `scan_items.result_state`，完成率據此判斷有效與否）。

    引擎逾時（V3.1-T9／#428）的股票：記錄狀態仍是已完成或無合格策略，但至少有一個策略類型是
    「計算逾時」——結果不完整，**不算有效完成**（也不是「沒有合格策略」），所以狀態記成
    `timed_out`，完成率分母不縮小、分子不計它。"""
    family_status = (result or {}).get("family_status") or {}
    if any((fs or {}).get("code") == TIMED_OUT for fs in family_status.values()):
        return TIMED_OUT
    return status


def _rate(done: int, total: int) -> float | None:
    return None if total <= 0 else round(done / total, 4)


def compute_metrics(*, analyst_total: int, analyst_done: int, analyst_failed: int,
                    items: Sequence[Mapping], scope: str) -> dict:
    """三個完成指標，**分開**記錄（防止灌水）。`items`：凍結名單的每一檔
    `{"recommended": bool, "status": ..., "result_state": ...}`。

    - 分析師資料更新完成率＝本次掃描已成功更新 ÷ 範圍內總數；
    - 選擇權有效分析完成率＝推薦母體中「有效完成」÷ 推薦母體總數。**分母是凍結名單裡通過系統預設
      門檻的全部股票**，不因失敗、未完成或任何原因縮小；待計算、計算中、報價不足、逾時、失敗、
      無法計算都不算完成。`scope=watch` 沒有推薦母體，分母是這次關注清單的全部；
    - 分析師資料更新不完整（範圍內仍有更新失敗或未更新的股票）時，真正的推薦母體尚未確定——
      `analyst_incomplete` 為真，選擇權有效分析完成率標「暫以現有資料計算」，整體不得是 complete。"""
    population = [i for i in items if (i.get("recommended") if scope == "all" else True)]
    valid = sum(1 for i in population if i.get("status") == DONE and is_valid(i.get("result_state")))
    done_items = sum(1 for i in items if i.get("status") in (DONE, FAILED))
    by_state: dict[str, int] = {}
    for i in items:
        key = i.get("result_state") or i.get("status") or PENDING
        by_state[key] = by_state.get(key, 0) + 1
    incomplete = analyst_done < analyst_total
    return {
        "analyst": {"total": analyst_total, "done": analyst_done, "failed": analyst_failed,
                    "rate": _rate(analyst_done, analyst_total)},
        "options": {"population": len(population), "valid": valid,
                    "rate": _rate(valid, len(population)),
                    "provisional": incomplete,
                    "items_total": len(items), "items_done": done_items,
                    "pending": sum(1 for i in items if i.get("status") in (PENDING, COOLDOWN)),
                    "by_state": by_state},
        "analyst_incomplete": incomplete,
    }


def finished_status(metrics: Mapping, items: Sequence[Mapping]) -> str:
    """走完範圍（沒有待辦）時的整體狀態：`complete`＝分析師資料 100% 更新、而且每一檔都是有效完成
    （兩個完成率都是 100%）；其餘（仍有更新失敗或非有效結果）`partial`。"""
    if metrics["analyst_incomplete"]:
        return PARTIAL
    if all(i.get("status") == DONE and is_valid(i.get("result_state")) for i in items):
        return COMPLETE
    return PARTIAL


def banner(run_status: str, metrics: Mapping, *, updated: int, reused: int) -> dict:
    """排行榜頂端的標示：`complete`（完整結果）、`partial`（部分結果：N 檔已更新、M 檔沿用上次結果）、
    `incomplete`（不完整：分析師資料未全部更新，推薦母體未確定）。不完整優先於部分。"""
    if metrics.get("analyst_incomplete"):
        return {"kind": "incomplete",
                "label": "不完整：分析師資料未全部更新，推薦母體未確定"}
    if run_status == COMPLETE:
        return {"kind": "complete", "label": "完整結果"}
    return {"kind": "partial",
            "label": f"部分結果：{updated} 檔已更新、{reused} 檔沿用上次結果"}


# ---- 中斷與恢復 ----

def stale_running(updated_at: str, now: datetime) -> bool:
    """`running` 但很久沒有進度更新：頁面關閉（或平台中止）——掃描視為中斷。"""
    try:
        at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return now - at > STALE_RUNNING


def earliest(times: Iterable[str | None]) -> str | None:
    values = [t for t in times if t]
    return min(values) if values else None


def cooling_items(items: Sequence[Mapping], now_iso: str) -> list[Mapping]:
    """還在冷卻中的待辦（`next_try_at` 還沒到）：恢復時先跳過，並顯示最早可試的時間。"""
    return [i for i in items if i.get("status") in (PENDING, COOLDOWN)
            and i.get("next_try_at") and i["next_try_at"] > now_iso]


def ready_items(items: Sequence[Mapping], now_iso: str) -> list[Mapping]:
    """現在可以處理的待辦：待辦或冷卻已結束，而且 `next_try_at` 沒有在未來。"""
    return [i for i in items if i.get("status") in (PENDING, COOLDOWN)
            and not (i.get("next_try_at") and i["next_try_at"] > now_iso)]


def estimate_cost(last_cpu_seconds: float | None) -> float:
    """開始處理下一檔前用的預估成本：上次的 `cpu_seconds`；從沒算過用保守預設。"""
    return DEFAULT_ITEM_COST if last_cpu_seconds is None else max(0.0, float(last_cpu_seconds))


# ---- V3.2：逐檔發布的排程與封鎖（純規則；資料庫與上游由 main.py 處理）----

def block_active(block: Mapping | None, now_iso: str) -> bool:
    """這種工作現在還被擋住嗎：有封鎖紀錄、而且恢復時間還沒到。恢復時間到了就視為解除（下一次真的嘗試時
    若仍被擋會再寫一次）；沒有恢復時間的封鎖不存在（那是 `page_closed`／`error`，屬於整個掃描）。"""
    return bool(block) and bool(block.get("resume_at")) and str(block["resume_at"]) > now_iso


def make_block(reason: str, resume_at: str | None, message: str | None = None) -> dict:
    return {"reason": reason, "label": INTERRUPT_LABELS.get(reason), "resume_at": resume_at,
            "message": message}


def next_work(*, analyst_pending: bool, options_ready: bool,
              analyst_block: Mapping | None, options_block: Mapping | None,
              last: str | None, now_iso: str) -> str | None:
    """下一批做哪一種工作。**沒有階段屏障**：兩種都能做時交替（已入選的選擇權待辦最遲在下一批處理，
    分析師資料也不因選擇權待辦未清空而停）；只有一種能做就做那一種；都不能做回 `None`（中斷或完成）。"""
    a = analyst_pending and not block_active(analyst_block, now_iso)
    o = options_ready and not block_active(options_block, now_iso)
    if a and o:
        return WORK_OPTIONS if last == WORK_ANALYST else WORK_ANALYST
    if o:
        return WORK_OPTIONS
    if a:
        return WORK_ANALYST
    return None


def primary_block(blocks: Mapping[str, Mapping | None], now_iso: str) -> Mapping | None:
    """多種工作都被擋時，掃描層級顯示哪一個：**最早能恢復的**（使用者最早能繼續的時間）。"""
    active = [b for b in blocks.values() if block_active(b, now_iso)]
    return min(active, key=lambda b: b["resume_at"]) if active else None


def entry_sort_key(entry: Mapping, position: int = 0) -> tuple:
    """選擇權待辦的處理順序（只是順序，不是上限）：同 `order()`——我的關注中尚無資料者 → 系統推薦 → 其他關注
    → 個人門檻入選；同層預估成本小的先，最後依代號。逐檔入選時沒有「整份名單」可排，所以每次取待辦時用這個
    鍵排。"""
    c = Candidate(symbol=entry.get("symbol") or "", watched=bool(entry.get("watched")),
                  recommended=bool(entry.get("recommended")), personal=bool(entry.get("personal")),
                  has_data=bool(entry.get("has_data")),
                  est_cost=float(entry.get("est_cost") or DEFAULT_ITEM_COST))
    return (tier(c), c.est_cost, c.symbol, position)


def v2_entry(c: Candidate, *, mean: float | None, month: str | None, enabled: Sequence[str],
             snapshot_id: str | None) -> dict:
    """V3.2 每檔的篩選結果與分析條件（`scan_items.entry`）：`frozen_entry` 加上 `has_data`（排序用）。
    同一次掃描、相同股票＋相同分析條件只分析一次。"""
    return {**frozen_entry(c, mean=mean, month=month, enabled=enabled, snapshot_id=snapshot_id),
            "has_data": c.has_data}
