"""執行紀錄與每日 CPU 帳（V3.1-T5／#422）——所有刷新與補齊入口共用的資源帳本與
預算守門。

**這張表證明的事**：沒有人操作的時候系統不抓任何市場資料——閒置期間 `job_runs`
沒有任何一列。每次手動單筆、手動全部（含掃描的每個批次）、缺失補齊各留一列；
Vercel Hobby 的 runtime log 只保留 1 小時，這是唯一能長期追查的紀錄（保留 180 天）。

**每日 CPU 預算（Owner 裁決：每日 300 秒程式測得 CPU，共同預算，沒有例外入口）**
- 「程式測得 CPU」是 `time.process_time()` 的差值，**不是** Vercel 計費的 Active CPU；
  兩者的換算要靠 Owner 讀 Vercel 後台一週的用量再跟這張表加總對帳（見
  docs/job-runs.md）。畫面與欄位一律標「程式測得 CPU」。
- 所有入口（劇本庫補齊／單筆／全部、機會掃描、單筆刷新、分析師資料更新、補齊）都
  走同一個 `Gate.start()`：今日已用（含進行中動作的預留）達到預算就拒絕，回傳停止
  原因與可恢復時間；不拒絕的動作留一列、先預留預估成本，並行請求因此不會在預算只剩
  一個單位時同時通過。
- 單檔成本容忍：放行後實際 CPU 超出預算的部分記為 `cpu_over_budget`（寫進該列與帳），
  已用達到預算就一律不再放行，所以超出量只可能來自已放行的那幾個單位，不是無限制的
  例外入口。
- 日界線與每日上游上限相同（`consensus_cache.trading_day`：美東日期對應的交易日，週末
  併入前一個週五），預算在下一個交易日的美東零時恢復。

紀錄寫入是 best-effort：寫入失敗只記 log，不讓動作本身失敗。
"""
from __future__ import annotations

import contextvars
import json
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from . import consensus_cache
from .storage import JobRun

_logger = logging.getLogger("option_chaser.job_runs")

JOBS = ("consensus_refresh", "option_analysis", "scenario_refresh")
TRIGGERS = ("auto_fill", "manual_single", "manual_all")

DEFAULT_DAILY_CPU_BUDGET = 300.0
RETENTION_DAYS = 180
# 函式上限 300 秒＋餘裕：超過這麼久還沒結束的動作視為已被平台中止，以預留成本入帳。
STALE_AFTER = timedelta(seconds=330)
DETAIL_MAX_BYTES = 16_000
# 動作開始時預留的預估成本（程式 CPU 秒）。呼叫端有更準的數字（例如該股上次的
# cpu_seconds）就傳進來。
DEFAULT_ESTIMATE = {"scenario_refresh": 3.0, "consensus_refresh": 1.0,
                    "option_analysis": 2.0}

BUDGET_REASON = "daily_cpu_budget"


def budget_day(today: date) -> str:
    """每日預算的日界線：與每日上游上限同一個（美東交易日）。"""
    return consensus_cache.trading_day(today).isoformat()


def resume_at(day: str) -> str:
    """這個 budget_day 的預算恢復的時間點（ISO UTC）：下一個交易日的美東零時。"""
    nxt = consensus_cache.next_trading_day(date.fromisoformat(day))
    return consensus_cache._day_start(nxt).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Refusal:
    """守門拒絕：預算已用完。不插入任何列、不打任何上游。"""
    reason: str
    used: float
    budget: float
    over_budget: float
    budget_day: str
    resume_at: str

    def to_json(self) -> dict:
        return {"reason": self.reason, "used": round(self.used, 3),
                "budget": self.budget, "over_budget": round(self.over_budget, 3),
                "budget_day": self.budget_day, "resume_at": self.resume_at,
                "message": (f"今日程式測得 CPU 已用 {self.used:.1f}／{self.budget:g} 秒，"
                            f"已停止；額度在 {self.resume_at} 恢復，已完成的結果與未完成的"
                            "工作都保留，請屆時手動繼續")}


class BudgetRefused(Exception):
    """`Gate.track()` 在被拒絕時丟出，呼叫端把它轉成各入口自己的回應形狀。"""

    def __init__(self, refusal: Refusal):
        super().__init__(refusal.reason)
        self.refusal = refusal


_current: contextvars.ContextVar["Run | None"] = contextvars.ContextVar(
    "job_run_current", default=None)


def count_upstream(kind: str, n: int = 1) -> None:
    """目前這個執行緒／請求裡進行中的動作多送了 `n` 個上游 HTTP 請求（沒有進行中的
    動作時什麼都不做）。`kind` 是來源分項，例如 `yahoo_options`。"""
    run = _current.get()
    if run is not None:
        run.upstream[kind] = run.upstream.get(kind, 0) + n


@contextmanager
def activate(run: "Run"):
    """進行中的動作綁到目前的執行緒／請求：`count_upstream()` 的計數記到它身上。"""
    token = _current.set(run)
    try:
        yield run
    finally:
        _current.reset(token)


def classify_yahoo_url(url: str) -> str:
    if "/v7/finance/options/" in url:
        return "yahoo_options"
    if "quoteSummary" in url:
        return "yahoo_analyst"
    return "yahoo_other"


def bound_detail(detail: dict | None, limit: int = DETAIL_MAX_BYTES) -> dict | None:
    """`detail` 的大小上限：超過就留一個截斷標記與純量欄位，不留逐檔清單。"""
    if detail is None:
        return None
    raw = json.dumps(detail, ensure_ascii=False, default=str)
    if len(raw.encode("utf-8")) <= limit:
        return detail
    return {"truncated": True, "original_bytes": len(raw.encode("utf-8")),
            **{k: v for k, v in detail.items()
               if isinstance(v, (int, float, str, bool)) or v is None}}


@dataclass
class Run:
    """進行中的一個動作。`finish()` 把結果寫回那一列（只能呼叫一次）。"""
    gate: "Gate"
    row: JobRun
    cpu0: float
    t0: float
    upstream: dict = field(default_factory=dict)
    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    remaining: int = 0
    outcome: str | None = None
    stopped_reason: str | None = None
    detail: dict | None = None
    scan_run_id: str | None = None
    _done: bool = False

    @property
    def run_id(self) -> str:
        return self.row.run_id

    def cpu_so_far(self) -> float:
        """這個動作到目前為止用掉的程式測得 CPU（秒）。"""
        return max(0.0, self.gate._process_time() - self.cpu0)

    def finish(self, *, outcome: str | None = None) -> None:
        if self._done:
            return
        self._done = True
        self.gate._finish(self, outcome or self.outcome)


class Gate:
    """預算守門＋執行紀錄。`budget=None`（或 ≤ 0）＝只記錄、不擋。"""

    def __init__(self, storage: Callable[[], object], *,
                 budget: float | None = DEFAULT_DAILY_CPU_BUDGET,
                 today: Callable[[], date],
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 process_time: Callable[[], float] = time.process_time,
                 monotonic: Callable[[], float] = time.monotonic,
                 new_id: Callable[[], str] = lambda: uuid.uuid4().hex):
        self._storage = storage
        self.budget = budget if (budget is not None and budget > 0) else None
        self._today = today
        self._now = now
        self._process_time = process_time
        self._monotonic = monotonic
        self._new_id = new_id

    # -- 帳 --
    def _stale_before(self) -> str:
        return (self._now() - STALE_AFTER).strftime("%Y-%m-%dT%H:%M:%S+00:00")

    def ledger(self) -> dict:
        """今天的帳（給管理頁與守門回應用）。"""
        day = budget_day(self._today())
        led = self._storage().job_runs_ledger(day, stale_before=self._stale_before())
        used = led["cpu_finished"] + led["cpu_reserved"]
        return {"budget_day": day, "budget": self.budget, "used": round(used, 3),
                "cpu_finished": round(led["cpu_finished"], 3),
                "cpu_reserved": round(led["cpu_reserved"], 3),
                "over_budget": round(led["cpu_over_budget"], 3), "runs": led["runs"],
                "resume_at": resume_at(day),
                "label": "程式測得 CPU（process_time），非 Vercel 計費用量"}

    def headroom(self, run: "Run") -> float | None:
        """今天還剩多少預算可以開始下一個單位（秒）：預算 − （已完成的帳 ＋ **別的**進行中動作的預留 ＋
        這個動作自己到目前為止的實際 CPU）。沒有預算（只記錄、不擋）時回 `None`。手動掃描在
        處理下一檔之前用它對照該檔的預估成本：不足就中斷、保留進度。"""
        if self.budget is None:
            return None
        led = self._storage().job_runs_ledger(
            run.row.budget_day, stale_before=self._stale_before())
        others_reserved = max(0.0, led["cpu_reserved"] - run.row.reserved_cpu)
        return self.budget - (led["cpu_finished"] + others_reserved + run.cpu_so_far())

    # -- 開始 --
    def start(self, job: str, trigger: str, *, estimate: float | None = None,
              scope: str | None = None, scan_run_id: str | None = None,
              enforce: bool = True) -> "Run | Refusal":
        """通過守門就留一列並回傳 `Run`；預算用完（且 `enforce`）回傳 `Refusal`，
        不留列。紀錄本身出問題（資料庫）時 fail-open：回傳不落盤的 `Run`，動作照做。"""
        if job not in JOBS or trigger not in TRIGGERS:
            raise ValueError(f"未知的 job／trigger：{job}／{trigger}")
        now = self._now()
        day = budget_day(self._today())
        est = DEFAULT_ESTIMATE[job] if estimate is None else max(0.0, float(estimate))
        row = JobRun(run_id=self._new_id(), job=job, trigger=trigger, budget_day=day,
                     started_at=now.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                     scan_run_id=scan_run_id, scope=scope, reserved_cpu=est)
        try:
            store = self._storage()
            store.purge_job_runs(
                (now - timedelta(days=RETENTION_DAYS)).strftime("%Y-%m-%dT%H:%M:%S+00:00"))
            ok, led = store.try_start_job_run(
                row, budget=self.budget if enforce else None,
                stale_before=self._stale_before())
        except Exception:  # noqa: BLE001 — 紀錄出問題不讓動作失敗
            _logger.error("job_runs start failed", exc_info=True)
            return Run(self, row, self._process_time(), self._monotonic())
        if not ok:
            used = led["cpu_finished"] + led["cpu_reserved"]
            return Refusal(BUDGET_REASON, used, self.budget or 0.0,
                           led["cpu_over_budget"], day, resume_at(day))
        return Run(self, row, self._process_time(), self._monotonic(),
                   scan_run_id=scan_run_id)

    @contextmanager
    def track(self, job: str, trigger: str, **kw):
        """`with gate.track(...) as run:`——被拒絕丟 `BudgetRefused`；區塊結束自動
        `finish()`（例外 → outcome=failed 並照常往外丟）。"""
        started = self.start(job, trigger, **kw)
        if isinstance(started, Refusal):
            raise BudgetRefused(started)
        run = started
        _token = _current.set(run)
        try:
            yield run
        except BaseException:
            run.stopped_reason = run.stopped_reason or "error"
            _current.reset(_token)
            run.finish(outcome="failed")
            raise
        else:
            _current.reset(_token)
            run.finish()

    # -- 結束 --
    def _finish(self, run: Run, outcome: str | None) -> None:
        cpu = max(0.0, self._process_time() - run.cpu0)
        elapsed = max(0.0, self._monotonic() - run.t0)
        over = 0.0
        try:
            if self.budget is not None:
                led = self._storage().job_runs_ledger(
                    run.row.budget_day, stale_before=self._stale_before())
                # 帳上的已用含這個動作自己的預留：換成實際值再比預算。
                used_after = (led["cpu_finished"] + led["cpu_reserved"]
                              - run.row.reserved_cpu + cpu)
                over = min(cpu, max(0.0, used_after - self.budget))
            if outcome is None:
                outcome = ("partial" if (run.failed or run.skipped) and run.succeeded
                           else "failed" if run.failed and not run.succeeded
                           else "complete")
            self._storage().finish_job_run(run.run_id, {
                "finished_at": self._now().strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                "attempted": run.attempted, "succeeded": run.succeeded,
                "failed": run.failed, "skipped": run.skipped,
                "remaining": run.remaining, "outcome": outcome,
                "stopped_reason": run.stopped_reason,
                "upstream_requests": sum(run.upstream.values()),
                "upstream_detail": dict(run.upstream) or None,
                "elapsed_seconds": round(elapsed, 3), "cpu_seconds": round(cpu, 4),
                "cpu_over_budget": round(over, 4),
                "detail": bound_detail(
                    {**(run.detail or {}),
                     **({"cpu_over_budget": round(over, 4)} if over else {})} or None)})
        except Exception:  # noqa: BLE001
            _logger.error("job_runs finish failed", exc_info=True)


def digest_summary(runs: list[JobRun]) -> dict:
    """每日摘要一節：今天（budget_day）各 trigger 的次數、沒結束的筆數、程式測得 CPU
    與上游請求合計。沒有任何一列＝今天沒有市場資料更新。"""
    by_trigger: dict[str, int] = {}
    for r in runs:
        by_trigger[r.trigger] = by_trigger.get(r.trigger, 0) + 1
    return {"count": len(runs), "by_trigger": by_trigger,
            "unfinished": sum(1 for r in runs if r.finished_at is None),
            "cpu_seconds": round(sum(r.cpu_seconds or 0.0 for r in runs), 1),
            "upstream_requests": sum(r.upstream_requests or 0 for r in runs)}


def run_json(r: JobRun) -> dict:
    """SU／SA 查詢用的序列化（欄位名與票面一致；沒有任何使用者資料）。"""
    return {"run_id": r.run_id, "job": r.job, "trigger": r.trigger,
            "scan_run_id": r.scan_run_id, "scope": r.scope,
            "budget_day": r.budget_day, "started_at": r.started_at,
            "finished_at": r.finished_at, "complete": r.finished_at is not None,
            "attempted": r.attempted, "succeeded": r.succeeded, "failed": r.failed,
            "skipped": r.skipped, "remaining": r.remaining, "outcome": r.outcome,
            "stopped_reason": r.stopped_reason,
            "upstream_requests": r.upstream_requests,
            "upstream_detail": r.upstream_detail,
            "elapsed_seconds": r.elapsed_seconds,
            "cpu_seconds": r.cpu_seconds, "cpu_over_budget": r.cpu_over_budget,
            "cpu_note": "程式測得 CPU（process_time），非 Vercel 計費用量",
            "detail": r.detail}
