"""狀態目錄：每個結果狀態是不是算「有效完成」（V3.1-T2／#423；#425 的完成率、#428 的狀態文案共用）。

**有效完成**＝用**有效報價**得到的明確結果：已完成、真正無合格策略、到期日不足、無正報酬、
方向不明確。**不算**：待計算、計算中、計算逾時、報價不足、計算失敗、無法計算（以及輸入已變、
等使用者手動重新分析的「待重新分析」——它不是對目前輸入的完成結果）。

完成率（#425）的分母永遠是這一輪應該分析的全部股票，不因為某些狀態「不算」而縮小。

這份目錄是狀態**是否有效完成**的唯一來源；畫面文案（前端 `Leaderboard.tsx`）另有一份，測試守住
兩邊的代碼一致。
"""
from __future__ import annotations

# 代碼 → 是否算有效完成。
CATALOGUE: dict[str, bool] = {
    # 以有效報價得到的明確結果
    "done": True,
    "no_candidates": True,           # 真正無合格策略
    "expiry_insufficient": True,     # 選擇權到期日不足
    "no_profitable_strategy": True,  # 目標價成立仍無獲利策略（無正報酬）
    "direction_unclear": True,       # 方向不明確
    # 還沒有（對目前輸入的）明確結果
    "queued": False,                 # 計算中
    "pending": False,                # 待計算
    "needs_reanalysis": False,       # 待重新分析（輸入與算結果時不同）
    "timed_out": False,              # 計算逾時（不是「無合格策略」）
    "quote_insufficient": False,     # 報價不足（不是「無合格策略」）
    "failed": False,                 # 計算失敗
    "unavailable": False,            # 無法計算（沒有平均目標價）
}

VALID_COMPLETION = tuple(code for code, ok in CATALOGUE.items() if ok)
NOT_VALID_COMPLETION = tuple(code for code, ok in CATALOGUE.items() if not ok)


def valid_completion(code: str) -> bool:
    """未知代碼丟 `KeyError`——新增狀態必須先進目錄，不能默默算成有效或無效。"""
    return CATALOGUE[code]
