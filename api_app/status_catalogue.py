"""統一狀態目錄（V3.1-T2／#423 的「有效完成」旗標；V3.1-T9／#428 擴成全站唯一的狀態代碼表）。

後端這一份是**代碼、分組、是否算有效完成、標準文案**的唯一來源；前端 `src/statusCatalogue.ts` 有
一份對應文案表，兩邊靠 `contracts/status_catalogue.json`（`scripts/gen_status_catalogue.py` 產生）
逐欄對齊——測試守住兩邊代碼與文案完全一致、每個代碼文案互不重複、每個代碼都有可達性測試
（`tests/test_status_reachable.py`）。

分組：
- `data`  資料面：尚無資料、補齊中、補齊失敗（含冷卻中）、待重新分析；
- `compute` 計算面：已完成、計算中、待計算、計算失敗、計算逾時、報價不足、無法計算；
- `result` 明確結果：真正沒有合格策略、到期日不足、無正報酬、方向不明確、策略已停用；
- `scan` 掃描面：掃描中、掃描中斷（可繼續）、已放棄；
- `publish` 發布面：完整結果、部分結果、不完整；
- `time` 時間面：選擇權報價時間未知。

**有效完成**（`valid`，只有結果面與計算面有值）＝用**有效報價**得到的明確結果：已完成、真正無合格策略、
到期日不足、無正報酬、方向不明確。**不算**：待計算、計算中、計算逾時、報價不足、計算失敗、無法計算、
待重新分析（輸入已變，它不是對目前輸入的完成結果）。#425 完成率的分母永遠是這一輪應該分析的
全部股票，不因為某些狀態「不算」而縮小。
"""
from __future__ import annotations

from dataclasses import dataclass

GROUPS = ("data", "compute", "result", "scan", "publish", "time")


@dataclass(frozen=True)
class Status:
    code: str
    group: str
    label: str
    valid: bool | None = None       # 只有計算面／結果面（以及待重新分析）有「是否有效完成」


STATUSES: tuple[Status, ...] = (
    # 資料面
    Status("no_data", "data", "尚無資料"),
    Status("filling", "data", "補齊中"),
    Status("fill_failed", "data", "補齊失敗"),
    Status("needs_reanalysis", "data", "待重新分析", valid=False),
    # 計算面
    Status("done", "compute", "已完成", valid=True),
    Status("queued", "compute", "計算中", valid=False),
    Status("pending", "compute", "待計算", valid=False),
    Status("failed", "compute", "計算失敗", valid=False),
    Status("timed_out", "compute", "計算逾時", valid=False),
    Status("quote_insufficient", "compute", "報價不足", valid=False),
    Status("unavailable", "compute", "無法計算", valid=False),
    # V3.1-T13（#434）：沒有上一份完整結果時，這次只算完一部分（其他策略類型逾時）——可看、不排名。
    Status("partial", "compute", "部分完成", valid=False),
    # 明確結果（以有效報價得到）
    Status("no_candidates", "result", "沒有合格策略", valid=True),
    Status("expiry_insufficient", "result", "選擇權到期日不足", valid=True),
    Status("no_profitable_strategy", "result", "目標價成立仍無獲利策略", valid=True),
    Status("direction_unclear", "result", "方向不明確", valid=True),
    Status("strategy_disabled", "result", "策略已停用，僅保留歷史結果"),
    # 掃描面
    Status("scan_running", "scan", "掃描中"),
    Status("scan_interrupted", "scan", "掃描中斷（可繼續）"),
    Status("scan_abandoned", "scan", "已放棄"),
    # 發布面
    Status("publish_complete", "publish", "完整結果"),
    Status("publish_partial", "publish", "部分結果"),
    Status("publish_incomplete", "publish", "不完整"),
    # 時間面
    Status("option_quote_time_unknown", "time", "選擇權報價時間未知"),
)

BY_CODE: dict[str, Status] = {s.code: s for s in STATUSES}
assert len(BY_CODE) == len(STATUSES), "狀態代碼不得重複"
assert len({s.label for s in STATUSES}) == len(STATUSES), "每個狀態的文案不得重複"

# 代碼 → 是否算有效完成（只含計算面／結果面／待重新分析；`valid_completion()` 的資料）。
CATALOGUE: dict[str, bool] = {s.code: s.valid for s in STATUSES if s.valid is not None}

VALID_COMPLETION = tuple(code for code, ok in CATALOGUE.items() if ok)
NOT_VALID_COMPLETION = tuple(code for code, ok in CATALOGUE.items() if not ok)


def valid_completion(code: str) -> bool:
    """未知代碼丟 `KeyError`——新增狀態必須先進目錄，不能默默算成有效或無效。"""
    return CATALOGUE[code]


def label(code: str) -> str:
    return BY_CODE[code].label


def as_json() -> dict:
    """前後端共用的契約內容（`contracts/status_catalogue.json`）。"""
    return {"groups": list(GROUPS),
            "statuses": [{"code": s.code, "group": s.group, "label": s.label, "valid": s.valid}
                         for s in STATUSES]}
