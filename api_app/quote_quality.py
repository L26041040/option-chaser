"""選擇權報價有效性（V3.1-T2／#423）：抓到的鏈，報價夠不夠拿來分析。

**為什麼要檢查**：Yahoo 盤前（以及休市、上游異常的時段）把選擇權買價歸零，引擎的第一道過濾要求
`bid > 0`，整個到期日被濾光，結果被寫成「目前沒有符合流動性與報價條件的合約」——把**沒有報價**
誤寫成**沒有策略**（研究 F1：正式站 2026-12-01 盤前那一輪 25 檔有 18 檔、本機 11 檔樣本 9 檔）。

**檢查什麼**：六點規則選中的到期日（與引擎同一個函式、同一個資料日）裡，有有效買價
（`bid` 不是空值且 > 0）的合約占多少。低於 `MIN_VALID_BID_RATIO`＝報價不足（`quote_insufficient`）：
這次分析**不寫成結果**——保留上一份結果完全不變、另記這次嘗試（時間、原因、比例）、設重試冷卻。

**門檻 0.5 的由來（技術參數，不是產品門檻，可設定）**：研究盤中樣本（2026-12-01，12 檔）選中到期日
有買價的比例是 65%–94%（最低 EG 65%、BALL 79%、CPT 74%；沒有買價的占 6%–35%）；盤前幾乎全部歸零
（DUK 盤前 5 個到期日合計只有 9 張合格 Put）。0.5 離盤中最低的 65% 有餘裕、離盤前的近乎 0 也很遠。
盤前精確比例研究沒有量到，所以用盤前與盤中兩份 fixture 校準（`tests/test_quote_quality.py`），
數值由 `create_app(quote_min_valid_ratio=…)`／環境變數 `QUOTE_MIN_VALID_RATIO` 調整。

**重試冷卻**：報價不足的請求已經打了上游（計入 `upstream_requests`），所以預設 15 分鐘內不再打同一
檔（`DEFAULT_RETRY_COOLDOWN`），冷卻內的刷新 0 次上游、回 `next_retry_at` 與原因。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from option_chaser.data.snapshot import snapshot_today
from option_chaser.models import ChainSnapshot, FetchError
from option_chaser.timeframe import (TargetMonth, calendar_anchor, select_expiries,
                                     tradable_expiries)

MIN_VALID_BID_RATIO = 0.5
DEFAULT_RETRY_COOLDOWN = timedelta(minutes=15)


@dataclass(frozen=True)
class QuoteAssessment:
    valid: int                      # 有有效買價（bid > 0）的合約數
    total: int                      # 選中到期日的合約總數
    ratio: float | None             # valid / total；沒有可判斷的合約時 None
    sufficient: bool
    expiries: tuple[str, ...]       # 選中的到期日

    def to_json(self) -> dict:
        return {"valid": self.valid, "total": self.total,
                "ratio": None if self.ratio is None else round(self.ratio, 4),
                "expiries": list(self.expiries)}


class QuoteCooldown(FetchError):
    """這一檔近期才因為報價不足被擋下，冷卻中——這次沒有送出任何上游請求。"""

    def __init__(self, symbol: str, next_retry_at: str, reason: str):
        super().__init__(reason)
        self.symbol, self.next_retry_at, self.reason = symbol, next_retry_at, reason


def assess(snap: ChainSnapshot, target_month: str, *,
           min_ratio: float = MIN_VALID_BID_RATIO,
           baseline_only: bool = False) -> QuoteAssessment:
    """見模組 docstring。沒有可交易的到期日（或選中到期日沒有任何合約）時沒有東西可判斷：
    視為足夠（`sufficient=True`），交給引擎既有的空結果分支，不誤報成報價不足。"""
    today = snapshot_today(snap.fetched_at)
    tradable = tradable_expiries((c.expiry for c in snap.contracts), today)
    if not tradable:
        return QuoteAssessment(0, 0, None, True, ())
    anchor = calendar_anchor(TargetMonth.from_key(target_month))
    sel = select_expiries(tradable, anchor)
    # V3.1-T11（#432）：只分析基準期的請求，只看基準期的報價（與引擎範圍一致）。
    selected = (sel.baseline,) if baseline_only else sel.expiries
    chosen = set(selected)
    contracts = [c for c in snap.contracts if c.expiry in chosen]
    if not contracts:
        return QuoteAssessment(0, 0, None, True, tuple(selected))
    valid = sum(1 for c in contracts if c.bid is not None and c.bid > 0)
    ratio = valid / len(contracts)
    return QuoteAssessment(valid, len(contracts), ratio, ratio >= min_ratio, tuple(selected))


def insufficient_message(symbol: str, a: QuoteAssessment) -> str:
    pct = "—" if a.ratio is None else f"{a.ratio * 100:.0f}%"
    return (f"{symbol} 的選擇權報價不足（選定到期日只有 {pct} 的合約有買價），"
            "可能是休市或上游暫時沒有報價；沿用上一份結果，稍後再試")
