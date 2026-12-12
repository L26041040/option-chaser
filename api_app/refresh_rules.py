"""V3.1-T0（#430）：全站「什麼時候可以抓上游、什麼時候只能讀取」的唯一規則來源。

Owner 裁決（REVISION-002）：**沒有分析資料才自動補齊；已有分析資料，必須由使用者
手動要求刷新。** 這份模組只放規則與純函式（沒有 I/O），端點與前端都依它，測試也
依它斷言：

- 三種合法的抓取觸發（`TRIGGERS`）：
  - `auto_fill`：只在「新增」動作當下、只在**缺資料**時，只補缺的那一部分；
  - `manual_single`：使用者明確要求刷新某一個項目，只處理它；
  - `manual_all`：使用者明確要求刷新某功能的全部，處理該功能的完整範圍。
- 其他一切動作都是**唯讀**（`READ_ONLY_ACTIONS`）：0 次上游請求、0 次引擎呼叫。
- V3.4-C（#454）：編輯劇本的**計算參數**（`calc_params_changed`）是一個新的「使用者明確要求重新分析」的時機——
  成功儲存後自動單筆重新分析一次（走 `manual_single` 同一條路徑、同一份預算守門）；只改備註或儲存未改變的
  參數不是（仍然唯讀）。取代 #430 的「編輯只儲存」。
- 「待重新分析」（`STALE_PARAMS`）：結果存在，但產生它時的輸入和目前設定不同。
  它是顯示狀態，**不是**缺資料——絕不會因此誘發任何抓取或補齊。

這裡不做任何自動排程：市場資料的更新只有上面三種觸發。非市場資料的維護排程
（利率快取預熱、匿名擁有者清理、每日摘要）不在此列，也不受本模組影響。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from option_chaser.models import STRATEGY_FAMILY

AUTO_FILL = "auto_fill"
MANUAL_SINGLE = "manual_single"
MANUAL_ALL = "manual_all"
TRIGGERS = (AUTO_FILL, MANUAL_SINGLE, MANUAL_ALL)

# 唯讀動作：這些動作之後，上游請求與引擎呼叫都必須是 0（#430 驗收 1、#428 回歸）。
READ_ONLY_ACTIONS = (
    "login", "open_site", "reload", "switch_page", "expand_detail", "sort",
    "filter", "edit_opportunity_settings", "edit_strategy_policy",
    "edit_scenario", "edit_watchlist_remove", "edit_custom_list_remove",
)

# 各功能的「完整更新範圍」（手動刷新全部要處理的東西）。文字說明，供文件與測試對照。
FULL_SCOPE = {
    "scenario_library": "全部未過期（且未封存）的劇本",
    "custom_list": "清單內全部代號的分析師資料",
    "watchlist": "該使用者關注的全部股票（分析師資料＋選擇權分析）",
    "opportunity": "由手動「刷新全部」掃描定義（#425）",
    "analyst_data": "S&P 500 ∪ 自訂清單 ∪ 我的關注（上限 600 檔）",
}

# 補齊失敗後，同一項目再「自動補齊」之前的冷卻（沿用 #398 的 15 分鐘）。
AUTOFILL_COOLDOWN_SECONDS = 15 * 60

# 「分析狀態」（劇本與機會項目共用的詞彙）。
CURRENT = "current"
STALE_PARAMS = "stale_params"
MISSING = "missing"
ANALYSIS_STATES = (CURRENT, STALE_PARAMS, MISSING)


def _families_of(subtypes: Iterable[str] | None) -> frozenset[str] | None:
    if subtypes is None:
        return None
    return frozenset(STRATEGY_FAMILY[s] for s in subtypes if s in STRATEGY_FAMILY)


def analysis_state(*, target_price: float, target_month: str,
                   best_price: float | None, worst_price: float | None,
                   active_families: Sequence[str],
                   has_result: bool,
                   resolved_params: Mapping[str, Any] | None,
                   requested_strategies: Iterable[str] | None,
                   enabled_families: Sequence[str]) -> str:
    """一個劇本的分析狀態。

    - `MISSING`：沒有任何結果（含「已完成但沒有合格策略」以外的真正從未分析）。
      **有**結果就不是缺失——明確結果（沒有合格策略、到期日不足……）仍算有。
    - `STALE_PARAMS`：產生結果時的輸入（目標價、目標月份、最佳與最差價，或啟用
      策略集合）和目前設定不同。
    - `CURRENT`：其餘情況。**沒有輸入紀錄的舊結果視為目前有效**——它只影響顯示
      判斷，不會誘發任何刷新。

    策略集合只比較「目前全域啟用」的那部分：舊結果若還帶著已停用的 family
    （例如 Butterfly），不算過期；使用者新增或移除一個啟用的 family 才算。
    劇本的策略全被停用時沒有東西可重算，視為 `CURRENT`。
    """
    if not has_result:
        return MISSING
    if resolved_params is None:
        return CURRENT
    same_thesis = (
        resolved_params.get("target_price") == target_price
        and resolved_params.get("target_month") == target_month
        and resolved_params.get("best_price") == best_price
        and resolved_params.get("worst_price") == worst_price)
    if not same_thesis:
        return STALE_PARAMS
    analysed = _families_of(requested_strategies)
    if analysed is not None and active_families:
        if frozenset(active_families) != analysed & frozenset(enabled_families):
            return STALE_PARAMS
    return CURRENT


def calc_params_changed(before: Any, after: Any, enabled_families: Sequence[str]) -> bool:
    """編輯劇本時，**影響計算的參數**有沒有實際改變（V3.4-C／#454）。計算參數正好是 `analysis_state` 用來判斷
    「結果是不是對著目前設定算的」那五項：目標價、目標月份、最高價位、最低價位、啟用的策略集合
    （只比全域啟用的那部分——切換一個已被全域停用的家族不影響任何計算，不算改變）。**備註不是計算參數。**

    `before`／`after` 是兩個劇本（只讀它們的 `target_price`／`target_month`／`best_price`／`worst_price`／
    `strategies`）；`strategies` 可能是 family 代碼或舊資料的 subtype 字串，一律先正規化成 family。"""
    from . import strategy_policy
    if (before.target_price != after.target_price or before.target_month != after.target_month
            or before.best_price != after.best_price or before.worst_price != after.worst_price):
        return True
    on_before = frozenset(strategy_policy.split_families(before.strategies, enabled_families)[0])
    on_after = frozenset(strategy_policy.split_families(after.strategies, enabled_families)[0])
    return on_before != on_after


def previous_inputs(resolved_params: Mapping[str, Any] | None,
                    requested_strategies: Iterable[str] | None) -> dict | None:
    """舊結果當時的輸入（給「舊參數結果」區塊標示用）。沒有紀錄回 `None`。"""
    if resolved_params is None:
        return None
    fams = _families_of(requested_strategies)
    return {"target_price": resolved_params.get("target_price"),
            "target_month": resolved_params.get("target_month"),
            "best_price": resolved_params.get("best_price"),
            "worst_price": resolved_params.get("worst_price"),
            "families": sorted(fams) if fams is not None else None}
