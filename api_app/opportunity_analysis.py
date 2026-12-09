"""選擇權分析的結果狀態與單檔記錄（V3-03／#412；V3.1-T8／#425 起不再有每日輪替與檔數上限）。

只有純函式——抓鏈與引擎都在 `api_app/main.py` 的既有路徑（`_fetch_chain`／`_effective_fetch`
→ `_analyze()`），這裡不打上游、不改任何計算口徑。

**誰要算、先算誰、做多少**由手動掃描決定（`api_app/scan.py`）：系統推薦（預設門檻 PR ≥ 80、
分析師分歧率 ≤ 10%）∪ 使用者的我的關注 ∪ 個人門檻入選，**全部都分析**——沒有「每日／每次最多
N 檔」的上限，能做多少由每日 CPU 預算與上游保護決定，做不完的留在待辦。這個模組只回答：一份結果現在
是什麼狀態（`display_status`）、算結果時的輸入和現在不同嗎（`inputs_changed`）、需不需要（再）分析
（`needs_analysis`，單筆與補齊用）。

**不再有「過期」**（V3.1-T2／#423）：沒有任何自動動作會因為「過期」而重算（排程已取消，#430），所以畫面
不再用「同一個美東交易日」判定新舊。改成兩種誠實標示：**待重新分析**（算這份結果時的輸入——平均目標價、
目標月份、啟用的策略類型——和現在不同；只有使用者手動刷新才會重算）與**資料時間較舊**（純標籤，依選擇權
報價時間與最近一個常規時段比較，見 `market_session.recency`；報價時間未知時只顯示抓取時間，不做新舊判斷）。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping

from .storage import OpportunityAnalysisRecord

#: V3.1-T11（#432）：機會選取規則版本——「12 個月公平比較」（唯一基準到期日）。結果存下這個值；
#: 沒存或不同的舊結果是舊規則（到期日不得早於目標月份）算的 → 待重新分析。
SELECTION_RULE = "baseline-expiry-12m"

DONE = "done"
NO_CANDIDATES = "no_candidates"
FAILED = "failed"
UNAVAILABLE = "unavailable"
# V3.1-T2（#423）：抓到的鏈報價不足（買價大多為 0，例如休市或上游暫時沒有報價）——不是「沒有
# 策略」，也不是一般失敗：保留上一份結果、記下這次嘗試、設重試冷卻（`quote_quality`）。
QUOTE_INSUFFICIENT = "quote_insufficient"
# V3.1-T13（#434）：一次嘗試沒有把全部策略類型算完。
# - `TIMED_OUT`：有上一份完整結果——沿用它（含原始時間），這個狀態只記這次嘗試；
# - `PARTIAL`：沒有上一份完整結果——已完成的部分可以看，但**不進正式排行榜**、不算有效完成。
TIMED_OUT = "timed_out"
PARTIAL = "partial"

# 畫面上的狀態（`display_status()`）。是否算「有效完成」見 `status_catalogue`。
STATUS_DONE = "done"            # 已完成
STATUS_QUEUED = "queued"        # 計算中（排隊或正在算）
STATUS_FAILED = "failed"        # 失敗（附原因；手動再試）
STATUS_NEEDS_REANALYSIS = "needs_reanalysis"   # 待重新分析（輸入與算結果時不同，舊結果仍在）
STATUS_NO_CANDIDATES = "no_candidates"   # 無合格策略
STATUS_UNAVAILABLE = "unavailable"       # 無法計算（沒有平均目標價）
STATUS_PENDING = "pending"      # 待計算（只符合個人門檻、走有額度的待計算流程）
STATUS_PARTIAL = "partial"      # 部分完成（#434：沒有完整舊結果時的部分結果，不排名）
STATUS_QUOTE_INSUFFICIENT = "quote_insufficient"   # 報價不足（沒有結果可顯示時；有舊結果時
#                                                    舊結果照常顯示、另帶 last_attempt）

ORIGIN_RECOMMENDED = "recommended"
ORIGIN_WATCHED = "watched"
ORIGIN_PERSONAL = "personal"


@dataclass(frozen=True)
class AnalysisPolicy:
    """單檔分析的節奏。**沒有任何「每日／每次最多 N 檔」的分析上限**（#425：不得用固定檔數，
    也不得用別的固定檔數取代）；能做多少由每日 CPU 預算（`job_runs`）與上游保護決定。"""
    retry_cooldown_seconds: int = 900   # 失敗後多久可再手動試（顯示用的 `next_retry_at`）
    # 剩餘預算不到這個數就不開始下一檔：實測最慢一檔（META）66 秒，240 秒預算
    # ＋最後一檔仍在函式上限 300 秒之內。
    min_seconds_left: float = 75.0
    rows_per_family: int = 10       # 每個策略類型最多存幾個候選（引擎保留數另存 `kept`）


DEFAULT_POLICY = AnalysisPolicy()


def _same_price(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= 1e-9 * max(1.0, abs(b))


def needs_analysis(rec: OpportunityAnalysisRecord | None, mean: float | None,
                   month: str | None, enabled: Iterable[str] | None,
                   now_iso: str) -> bool:
    """單筆與補齊（沒有人按「刷新全部」時的內部接縫）：這一檔需不需要（再）分析——沒有（對目前
    輸入的）結果，或算結果時的輸入變了。沒有平均目標價的不算；失敗與報價不足還在冷卻中的不算
    （冷卻內不再打上游）。沒有任何檔數上限、不依日期輪替。"""
    if mean is None:
        return False
    if rec is not None and rec.status in (FAILED, QUOTE_INSUFFICIENT) and rec.next_retry_at \
            and now_iso < rec.next_retry_at:
        return False
    if rec is None or rec.computed_at is None:
        return True
    return inputs_changed(rec, mean, month, enabled)


def failure_record(prev: OpportunityAnalysisRecord | None, *, symbol: str,
                   trading_day: str, now: datetime, error: str,
                   policy: AnalysisPolicy = DEFAULT_POLICY,
                   status: str = FAILED,
                   next_retry_at: str | None = None) -> OpportunityAnalysisRecord:
    """失敗的嘗試：**沿用上一份完成的結果與它的原始時間**（`computed_at`、`chain_as_of`、
    `result` 裡的五種時間都不動，不被這次嘗試的時間覆蓋），另記這次嘗試（`attempted_at`、
    `status`、`error`）。冷卻後可再試，用完等下一個交易日。

    `status`／`next_retry_at`：報價不足（`QUOTE_INSUFFICIENT`）傳入冷卻結束時間；預設是一般失敗，
    可再試的時間由 `policy.retry_cooldown_seconds` 決定（顯示用，沒有任何自動重試）。"""
    attempts = (prev.attempts + 1 if prev is not None and prev.attempted_day == trading_day
                else 1)
    if next_retry_at is None and status == FAILED:
        next_retry_at = _iso(now + timedelta(seconds=policy.retry_cooldown_seconds))
    keep = {} if prev is None else {
        k: getattr(prev, k) for k in (
            "computed_at", "trading_day", "target_price", "target_month",
            "consensus_as_of", "chain_source", "chain_as_of", "elapsed_seconds",
            "cpu_seconds", "result")}
    return OpportunityAnalysisRecord(
        symbol=symbol, status=status, attempted_day=trading_day,
        attempted_at=_iso(now), attempts=attempts,
        next_retry_at=next_retry_at, error=error, **keep)


def incomplete_families(result: Mapping | None) -> list[str]:
    """結果裡「計算逾時」（沒算完）的策略類型；空清單＝每個策略類型都完整算完。"""
    status = (result or {}).get("family_status") or {}
    return sorted(f for f, st in status.items() if (st or {}).get("code") == TIMED_OUT)


def completed_families(result: Mapping | None) -> list[str]:
    """結果裡真的算完、有候選列的策略類型。"""
    fams = (result or {}).get("families") or {}
    return sorted(f for f, v in fams.items() if v and v.get("rows"))


def is_partial(rec: OpportunityAnalysisRecord | None) -> bool:
    """部分完成：有策略類型沒算完、但至少有一個算完（含失敗嘗試沿用下來的部分結果，以及 #434
    之前直接寫入的逾時結果）。全部都沒算完的不是「部分」，照舊顯示「計算逾時」。"""
    if rec is None or rec.computed_at is None:
        return False
    return rec.status == PARTIAL or bool(incomplete_families(rec.result)
                                         and completed_families(rec.result))


def has_complete_result(rec: OpportunityAnalysisRecord | None) -> bool:
    """這份紀錄帶著一份**完整**的有效結果嗎（可以是失敗嘗試沿用下來的那一份）。部分完成不算。"""
    return (rec is not None and rec.computed_at is not None and rec.result is not None
            and rec.status != PARTIAL and not incomplete_families(rec.result))


_FAMILY_TEXT = {"single-leg": "Single-leg", "vertical-spread": "Vertical Spread",
                "butterfly": "Butterfly"}


def settle_attempt(prev: OpportunityAnalysisRecord | None, new: OpportunityAnalysisRecord, *,
                   trading_day: str, now: datetime,
                   policy: AnalysisPolicy = DEFAULT_POLICY) -> OpportunityAnalysisRecord:
    """V3.1-T13（#434）：所有寫入點（單筆刷新、補齊、掃描發布）共用的唯一規則——一次嘗試只要
    不是**全部策略類型都完整算完**，就不是成功的嘗試：

    - 有上一份完整結果 → 沿用它與它的原始時間（`failure_record`），另記這次嘗試：狀態「計算逾時」、
      原因與時間、哪些策略類型沒算完。不會把新算完的單腿配上舊的價差（不混用兩次分析）。
    - 沒有上一份完整結果 → 保存這次已完成的部分，狀態「部分完成」：可以看、不進正式排行榜、
      不算有效完成；完整分析成功後才進入排名。一個都沒算完時原樣保存（各策略類型標「計算逾時」，
      沒有任何列可排名、也不算有效完成）——沒有東西可以叫「部分」。

    全部算完的嘗試原樣回傳。上游失敗與報價不足走既有的 `failure_record`（同樣沿用舊結果）。"""
    missing = incomplete_families(new.result)
    if not missing:
        return new
    names = "、".join(_FAMILY_TEXT.get(f, f) for f in missing)
    if has_complete_result(prev):
        return failure_record(prev, symbol=new.symbol, trading_day=trading_day, now=now,
                              error=f"計算逾時（未完成：{names}），沿用上一份完整結果",
                              policy=policy, status=TIMED_OUT)
    if not completed_families(new.result):
        return new
    return replace(new, status=PARTIAL,
                   error=f"部分完成：{names} 計算逾時，完整分析成功後才進入排名")


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def inputs_changed(rec: OpportunityAnalysisRecord, mean: float | None,
                   month: str | None = None,
                   enabled: Iterable[str] | None = None) -> bool:
    """算這份結果時的輸入和現在不同嗎（＝**待重新分析**）：平均目標價、目標月份、啟用的策略類型、
    選取規則。舊結果沒存的輸入（`enabled_families`）不判斷，不誤標。

    V3.1-T11（#432）：選取規則不同（含沒存規則版本的舊結果——那是「到期日不得早於目標月份」的
    舊規則算的）一律待重新分析；舊結果照原樣顯示、不改寫、不刪除。"""
    if rec.result is not None and rec.result.get("families") is not None and (
            rec.result.get("selection_rule") != SELECTION_RULE):
        return True
    if mean is not None and not _same_price(rec.target_price, mean):
        return True
    if month is not None and rec.target_month is not None and rec.target_month != month:
        return True
    stored = (rec.result or {}).get("enabled_families")
    if enabled is not None and stored is not None and not set(enabled) <= set(stored):
        return True
    return False


def version_mismatch(rec: OpportunityAnalysisRecord, published_snapshot_id: str | None) -> bool:
    """V3.2（#443）：這份策略結果依據的共識版本，和排行榜上顯示的**已發布共識版本**不同嗎（＝策略為上一版）？
    結果沒記版本（#435 之前的舊結果）視為不同；還沒有已發布版本（`None`）就沒有可比對的，不判斷。"""
    return (published_snapshot_id is not None
            and rec.consensus_snapshot_id != published_snapshot_id)


def display_status(rec: OpportunityAnalysisRecord | None, mean: float | None,
                   trading_day: str, now_iso: str,
                   policy: AnalysisPolicy = DEFAULT_POLICY, *,
                   scheduled: bool = True, month: str | None = None,
                   enabled: Iterable[str] | None = None,
                   published_snapshot_id: str | None = None) -> str:
    """畫面上的狀態（V3.1-T2／#423：不再有依日期判定的「過期」）。

    - 沒有平均目標價 → 無法計算；
    - 有結果（含「這次更新失敗、舊結果保留」）：輸入變了、或依據的共識版本不是目前已發布的版本（V3.2，
      `published_snapshot_id`）→ 待重新分析，否則已完成／無合格策略。
      這次嘗試失敗或報價不足**不改變**這份結果的狀態——另由 `last_attempt` 照實標示；
    - 沒有結果：報價不足、失敗各自照實顯示；從沒算過的，系統推薦與我的關注是「計算中」，只因個人
      門檻入選的是「待計算」——都不是「沒有機會」。`trading_day`／`now_iso`／`policy` 只為相容
      舊的呼叫形狀，不再參與判斷。"""
    if mean is None:
        return STATUS_UNAVAILABLE
    if rec is not None and rec.computed_at is not None:
        if inputs_changed(rec, mean, month, enabled) or version_mismatch(rec, published_snapshot_id):
            return STATUS_NEEDS_REANALYSIS
        # #434：部分完成（含失敗嘗試沿用下來的部分結果、以及 #434 之前直接寫入的逾時結果）。
        if is_partial(rec):
            return STATUS_PARTIAL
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
