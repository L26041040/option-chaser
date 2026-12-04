"""選擇權背景分析（V3-03／#412）：誰該算、先算誰、結果現在是什麼狀態。

只有純函式——抓鏈與引擎都在 `api_app/main.py` 的既有路徑（`_effective_fetch`
→ `_analyze()`），這裡不打上游、不改任何計算口徑。

**要算的股票（每個交易日）**
- 系統推薦：S&P 500 裡通過**系統預設門檻**（PR ≥ 80、分析師分歧率 ≤ 10%）
  的股票。
- 我的關注：目前權限為 SU／SA 的使用者關注的全部股票，不受門檻限制（有平均
  目標價就算）。
- 個人門檻：使用者自己的門檻比預設寬，因此多出來的股票——進**有額度限制**
  的待計算流程（每個交易日最多 `personal_daily_cap` 檔，全站共用），不是
  直接當成沒有機會，也不會因為多人改設定而讓上游呼叫無限增加。

**不再有「過期」**（V3.1-T2／#423）：沒有任何自動動作會因為「過期」而重算（排程已取消，#430），
所以畫面不再用「同一個美東交易日」判定新舊——每天美東 00:00 全部結果同時變「過期」是不誠實的。
改成兩種誠實標示：**待重新分析**（算這份結果時的輸入——平均目標價、目標月份、啟用的策略
類型——和現在不同；只有使用者手動刷新才會重算）與**資料時間較舊**（純標籤，依選擇權報價時間與
最近一個常規時段比較，見 `market_session.recency`；報價時間未知時只顯示抓取時間，不做新舊判斷）。
下面的 `is_fresh()`／`plan()` 只剩手動掃描（#425）接手前的測試接縫在用，**不影響畫面狀態**。

**先算誰**：新加入關注、從沒算過的 → 其他從沒算過的 → 結果最舊的；個人門檻多出來的
排在推薦與關注之後。

**上限**：每個交易日的分析嘗試數有上限（`daily_cap`，一次嘗試＝一次抓鏈）；
失敗冷卻後重試，同一交易日最多重試 `max_retries` 次，用完等下一個交易日。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping

from .storage import OpportunityAnalysisRecord

DONE = "done"
NO_CANDIDATES = "no_candidates"
FAILED = "failed"
UNAVAILABLE = "unavailable"
# V3.1-T2（#423）：抓到的鏈報價不足（買價大多為 0，例如休市或上游暫時沒有報價）——不是「沒有
# 策略」，也不是一般失敗：保留上一份結果、記下這次嘗試、設重試冷卻（`quote_quality`）。
QUOTE_INSUFFICIENT = "quote_insufficient"

# 畫面上的狀態（`display_status()`）。是否算「有效完成」見 `status_catalogue`。
STATUS_DONE = "done"            # 已完成
STATUS_QUEUED = "queued"        # 計算中（排隊或正在算）
STATUS_FAILED = "failed"        # 失敗（附原因；手動再試）
STATUS_NEEDS_REANALYSIS = "needs_reanalysis"   # 待重新分析（輸入與算結果時不同，舊結果仍在）
STATUS_NO_CANDIDATES = "no_candidates"   # 無合格策略
STATUS_UNAVAILABLE = "unavailable"       # 無法計算（沒有平均目標價）
STATUS_PENDING = "pending"      # 待計算（只符合個人門檻、走有額度的待計算流程）
STATUS_QUOTE_INSUFFICIENT = "quote_insufficient"   # 報價不足（沒有結果可顯示時；有舊結果時
#                                                    舊結果照常顯示、另帶 last_attempt）

ORIGIN_RECOMMENDED = "recommended"
ORIGIN_WATCHED = "watched"
ORIGIN_PERSONAL = "personal"


@dataclass(frozen=True)
class AnalysisPolicy:
    """背景分析的額度與節奏。數字待實測調整（#412 成本評估）。"""
    # 每個交易日的分析嘗試上限（全站）。2026-11-30 本機實測每檔平均行程 CPU
    # 11.1 秒（大型 chain 41–54 秒）：每天 25 檔 ≈ 280 秒 CPU，每月約 21 個交易日
    # ≈ 1.6 小時，留在 Vercel Hobby 每月 4 小時 Active CPU 的一半以內（#412 規格
    # 修訂：超過一半就停止擴張、回報 Owner）。推薦股約 43 檔，所以大約每 2 個
    # 交易日輪一次，沒輪到的照實標「過期」。見 docs/spec/options-scanner/background-analysis.md。
    daily_cap: int = 25
    personal_daily_cap: int = 5     # 個人門檻多出來的股票，每個交易日最多算幾檔（在總上限內）
    max_retries: int = 2            # 同一交易日失敗後最多再試幾次
    retry_cooldown_seconds: int = 900
    # 剩餘預算不到這個數就不開始下一檔：實測最慢一檔（META）66 秒，240 秒預算
    # ＋最後一檔仍在函式上限 300 秒之內。
    min_seconds_left: float = 75.0
    rows_per_family: int = 10       # 每個策略類型最多存幾個候選（引擎保留數另存 `kept`）


DEFAULT_POLICY = AnalysisPolicy()


def _same_price(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= 1e-9 * max(1.0, abs(b))


def is_fresh(rec: OpportunityAnalysisRecord | None, mean: float | None,
             trading_day: str) -> bool:
    return (rec is not None and rec.computed_at is not None
            and rec.trading_day == trading_day and _same_price(rec.target_price, mean))


def _retry_blocked(rec: OpportunityAnalysisRecord, trading_day: str, now_iso: str,
                   policy: AnalysisPolicy) -> bool:
    """今天失敗過、而且還不能再試（冷卻中或重試用完）。"""
    if rec.status != FAILED or rec.attempted_day != trading_day:
        return False
    if rec.attempts >= 1 + policy.max_retries:
        return True
    return rec.next_retry_at is not None and now_iso < rec.next_retry_at


def is_due(rec: OpportunityAnalysisRecord | None, mean: float | None,
           trading_day: str, now_iso: str, policy: AnalysisPolicy = DEFAULT_POLICY) -> bool:
    """這一檔現在該不該排進計算。沒有平均目標價的不算（狀態是無法計算）。"""
    if mean is None or is_fresh(rec, mean, trading_day):
        return False
    return rec is None or not _retry_blocked(rec, trading_day, now_iso, policy)


def priority_key(symbol: str, rec: OpportunityAnalysisRecord | None,
                 watched: Mapping[str, str]) -> tuple:
    never = rec is None or rec.computed_at is None
    return (0 if (never and symbol in watched) else 1,
            watched.get(symbol, "") if never and symbol in watched else "",
            0 if never else 1,
            "" if never else rec.computed_at,
            symbol)


def plan(*, recommended: Iterable[str], watched: Mapping[str, str],
         personal: Iterable[str], means: Mapping[str, float | None],
         records: Mapping[str, OpportunityAnalysisRecord], trading_day: str,
         now_iso: str, policy: AnalysisPolicy = DEFAULT_POLICY) -> list[tuple[str, str]]:
    """這次要算的股票與來源，依優先順序；已扣掉今天的總額度與個人門檻額度。"""
    origin: dict[str, str] = {}
    for symbol in watched:
        origin.setdefault(symbol, ORIGIN_WATCHED)
    for symbol in recommended:
        origin.setdefault(symbol, ORIGIN_RECOMMENDED)
    personal_set = [s for s in dict.fromkeys(personal) if s not in origin]
    for symbol in personal_set:
        origin[symbol] = ORIGIN_PERSONAL

    attempts_today = sum(r.attempts for r in records.values()
                         if r.attempted_day == trading_day)
    remaining = max(0, policy.daily_cap - attempts_today)
    personal_used = sum(1 for s in personal_set
                        if (r := records.get(s)) is not None and r.attempted_day == trading_day)
    personal_left = max(0, policy.personal_daily_cap - personal_used)

    due = [s for s in origin
           if is_due(records.get(s), means.get(s), trading_day, now_iso, policy)]
    # 新加入關注的永遠最前面；其餘之中，個人門檻多出來的排在推薦與關注之後。
    due.sort(key=lambda s: (priority_key(s, records.get(s), watched)[0],
                            origin[s] == ORIGIN_PERSONAL,
                            priority_key(s, records.get(s), watched)[1:]))
    out: list[tuple[str, str]] = []
    for symbol in due:
        if len(out) >= remaining:
            break
        if origin[symbol] == ORIGIN_PERSONAL:
            if personal_left <= 0:
                continue
            personal_left -= 1
        out.append((symbol, origin[symbol]))
    return out


def failure_record(prev: OpportunityAnalysisRecord | None, *, symbol: str,
                   trading_day: str, now: datetime, error: str,
                   policy: AnalysisPolicy = DEFAULT_POLICY,
                   status: str = FAILED,
                   next_retry_at: str | None = None) -> OpportunityAnalysisRecord:
    """失敗的嘗試：**沿用上一份完成的結果與它的原始時間**（`computed_at`、`chain_as_of`、
    `result` 裡的五種時間都不動，不被這次嘗試的時間覆蓋），另記這次嘗試（`attempted_at`、
    `status`、`error`）。冷卻後可再試，用完等下一個交易日。

    `status`／`next_retry_at`：報價不足（`QUOTE_INSUFFICIENT`）傳入冷卻結束時間；預設是一般失敗，
    冷卻由 `policy` 決定。"""
    attempts = (prev.attempts + 1 if prev is not None and prev.attempted_day == trading_day
                else 1)
    if next_retry_at is None and status == FAILED:
        retry_at = _iso(now + timedelta(seconds=policy.retry_cooldown_seconds))
        next_retry_at = None if attempts >= 1 + policy.max_retries else retry_at
    keep = {} if prev is None else {
        k: getattr(prev, k) for k in (
            "computed_at", "trading_day", "target_price", "target_month",
            "consensus_as_of", "chain_source", "chain_as_of", "elapsed_seconds",
            "cpu_seconds", "result")}
    return OpportunityAnalysisRecord(
        symbol=symbol, status=status, attempted_day=trading_day,
        attempted_at=_iso(now), attempts=attempts,
        next_retry_at=next_retry_at, error=error, **keep)


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def inputs_changed(rec: OpportunityAnalysisRecord, mean: float | None,
                   month: str | None = None,
                   enabled: Iterable[str] | None = None) -> bool:
    """算這份結果時的輸入和現在不同嗎（＝**待重新分析**）：平均目標價、目標月份、啟用的策略類型。
    舊結果沒存的輸入（`enabled_families`）不判斷，不誤標。"""
    if mean is not None and not _same_price(rec.target_price, mean):
        return True
    if month is not None and rec.target_month is not None and rec.target_month != month:
        return True
    stored = (rec.result or {}).get("enabled_families")
    if enabled is not None and stored is not None and not set(enabled) <= set(stored):
        return True
    return False


def display_status(rec: OpportunityAnalysisRecord | None, mean: float | None,
                   trading_day: str, now_iso: str,
                   policy: AnalysisPolicy = DEFAULT_POLICY, *,
                   scheduled: bool = True, month: str | None = None,
                   enabled: Iterable[str] | None = None) -> str:
    """畫面上的狀態（V3.1-T2／#423：不再有依日期判定的「過期」）。

    - 沒有平均目標價 → 無法計算；
    - 有結果（含「這次更新失敗、舊結果保留」）：輸入變了 → 待重新分析，否則已完成／無合格策略。
      這次嘗試失敗或報價不足**不改變**這份結果的狀態——另由 `last_attempt` 照實標示；
    - 沒有結果：報價不足、失敗各自照實顯示；從沒算過的，系統推薦與我的關注是「計算中」，只因個人
      門檻入選的是「待計算」——都不是「沒有機會」。`trading_day`／`now_iso`／`policy` 只為相容
      舊的呼叫形狀，不再參與判斷。"""
    if mean is None:
        return STATUS_UNAVAILABLE
    if rec is not None and rec.computed_at is not None:
        if inputs_changed(rec, mean, month, enabled):
            return STATUS_NEEDS_REANALYSIS
        if rec.status == NO_CANDIDATES:
            return STATUS_NO_CANDIDATES
        if rec.status == DONE:
            return STATUS_DONE
        # 失敗／報價不足但保留了上一份結果：狀態跟著那份結果
        return STATUS_DONE if (rec.result or {}).get("families") else STATUS_NO_CANDIDATES
    if rec is not None and rec.status == QUOTE_INSUFFICIENT:
        return STATUS_QUOTE_INSUFFICIENT
    if rec is not None and rec.status == FAILED:
        return STATUS_FAILED
    return STATUS_QUEUED if scheduled else STATUS_PENDING


def digest_counts(records: Mapping[str, OpportunityAnalysisRecord],
                  trading_day: str) -> dict:
    """每日摘要「選擇權背景分析」一節：今天（美東交易日）嘗試過的檔數依結果
    分類，以及完成那些的經過時間與行程 CPU 時間合計（兩個不同的數字）。"""
    today = [r for r in records.values() if r.attempted_day == trading_day]
    finished = [r for r in today if r.status in (DONE, NO_CANDIDATES)
                and r.trading_day == trading_day]
    return {
        "done": sum(1 for r in today if r.status == DONE),
        "no_candidates": sum(1 for r in today if r.status == NO_CANDIDATES),
        "failed": sum(1 for r in today if r.status == FAILED),
        "quote_insufficient": sum(1 for r in today if r.status == QUOTE_INSUFFICIENT),
        "unavailable": sum(1 for r in today if r.status == UNAVAILABLE),
        "elapsed_seconds": round(sum(r.elapsed_seconds or 0 for r in finished), 1),
        "cpu_seconds": round(sum(r.cpu_seconds or 0 for r in finished), 1),
    }
