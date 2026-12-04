"""V3.1-T3（#424）：機會「最佳策略」的選取規則——到期日資格、正報酬、各自獨立的狀態、
方向依據。純函式測試（合成 view）；API 與排行榜整合另見
`tests/test_api_opportunity_selection.py`。"""
from datetime import date

import pytest

from api_app import opportunity_search as os_
from option_chaser import store
from option_chaser.models import derive_direction

TARGET = "2027-09"          # 錨點（第三個星期五）＝2027-09-17


def _view(groups, *, direction="bullish"):
    """groups: {expiry: [(strategy, return), ...]} → 最小可用的 view。"""
    pool, expiry_groups, results = {}, [], {}
    for expiry, rows in groups.items():
        out_rows = []
        for i, (strategy, ret) in enumerate(rows):
            key = f"{strategy}|{100 + i}|{expiry}"
            pool[key] = {"candidate_key": key, "baseline_return": ret,
                         "legs": [{"strike": 100.0 + i, "option_type": "call", "side": "buy",
                                   "quantity": 1}]}
            out_rows.append({"candidate_key": key, "strategy": strategy})
            top = results.setdefault(strategy, {"strategy": strategy, "status": "ok",
                                                 "expiry_top10": []})["expiry_top10"]
            top.append({"expiry": expiry, "candidate_keys": [key]})
        expiry_groups.append({"expiry": expiry, "rows": out_rows})
    return {"expiry_groups": expiry_groups, "candidate_pool": pool,
            "results": list(results.values()), "direction": direction,
            "baseline_expiry": next(iter(groups), None), "meta": {"spot": 100.0, "target_move": 0.2}}


def _pick(groups, family="single-leg", **kw):
    return store.opportunity_candidates_by_family(_view(groups, **kw), target_month=TARGET)[family]


def test_an_expiry_before_the_target_month_is_not_eligible_even_if_it_is_the_baseline():
    # 基準（離錨點最近）是 2027-08-20（早 28 天），但另有晚 35 天的 2027-10-22：改用晚的。
    got = _pick({"2027-08-20": [("long-call", 1.0)], "2027-10-22": [("long-call", 0.4)]})
    assert got["status"] == "ok" and got["expiry"] == "2027-10-22"
    assert [c["baseline_return"] for c in got["candidates"]] == [0.4]


def test_all_expiries_earlier_than_the_target_month_is_expiry_insufficient():
    got = _pick({"2027-06-18": [("long-call", 2.2)], "2027-07-16": [("long-call", 1.1)],
                 "2027-08-20": [("long-call", 0.9)]})
    assert got["status"] == store.SELECTION_EXPIRY_INSUFFICIENT
    assert got["expiry"] is None and got["candidates"] == []
    assert got["available_expiries"] == ["2027-06-18", "2027-07-16", "2027-08-20"]


def test_the_first_day_of_the_target_month_is_eligible_the_day_before_is_not():
    assert _pick({"2027-09-01": [("long-call", 0.5)]})["expiry"] == "2027-09-01"
    assert _pick({"2027-08-31": [("long-call", 0.5)]})["status"] == \
        store.SELECTION_EXPIRY_INSUFFICIENT


def test_nearest_eligible_expiry_to_the_anchor_wins_and_a_tie_goes_to_the_later_one():
    # 錨點 2027-09-17：09-03（早 14 天）與 10-01（晚 14 天）等距 → 較晚者。
    got = _pick({"2027-09-03": [("long-call", 0.9)], "2027-10-01": [("long-call", 0.3)]})
    assert got["expiry"] == "2027-10-01"
    # 不等距：離錨點較近的贏，即使報酬較低。
    got = _pick({"2027-09-10": [("long-call", 0.2)], "2027-10-15": [("long-call", 5.0)]})
    assert got["expiry"] == "2027-09-10"


def test_the_best_candidate_must_have_a_positive_return_zero_is_not_enough():
    got = _pick({"2027-09-17": [("long-call", -0.985)]})
    assert got["status"] == store.SELECTION_NO_PROFITABLE
    assert got["expiry"] == "2027-09-17"
    assert [c["baseline_return"] for c in got["candidates"]] == [-0.985]   # 留在詳細資料
    assert _pick({"2027-09-17": [("long-call", 0.0)]})["status"] == store.SELECTION_NO_PROFITABLE


def test_only_positive_return_candidates_are_ranked_highest_first():
    got = _pick({"2027-09-17": [("long-call", -0.4), ("long-call", 0.6), ("long-call", 1.5)]})
    assert got["status"] == "ok"
    assert [c["baseline_return"] for c in got["candidates"]] == [1.5, 0.6]


def test_families_are_decided_independently():
    view = _view({"2027-09-17": [("long-call", 0.8), ("bull-call-spread", -0.9)]})
    sel = store.opportunity_candidates_by_family(view, target_month=TARGET)
    assert sel["single-leg"]["status"] == "ok"
    assert sel["vertical-spread"]["status"] == store.SELECTION_NO_PROFITABLE


def test_the_legacy_scenario_rules_are_untouched():
    """使用者劇本（卡片、詳細頁、headline）仍是 baseline 規則：不套用到期日下限、也不要求
    正報酬（QA1-03）。"""
    view = _view({"2027-06-18": [("long-call", -0.5)]})
    assert store.representative_candidate(view)["baseline_return"] == -0.5
    assert store.opportunity_candidates_by_family(view, target_month=TARGET)[
        "single-leg"]["status"] == store.SELECTION_EXPIRY_INSUFFICIENT


# ---------- 沒有最佳策略的原因：各自獨立 ----------

def _scenario():
    return {"symbol": "XYZ", "target_price": 120.0, "target_month": TARGET}


def test_four_reasons_are_four_different_statuses_with_their_own_labels():
    families = ["single-leg", "vertical-spread"]
    insufficient = os_.family_statuses(_view({"2027-06-18": [("long-call", 1.0)]}),
                                       scenario=_scenario(), families=["single-leg"])
    unprofitable = os_.family_statuses(_view({"2027-09-17": [("long-call", -0.2)]}),
                                       scenario=_scenario(), families=["single-leg"])
    flat = os_.family_statuses(_view({}, direction="flat"),
                               scenario=_scenario(), families=families)
    nothing = os_.family_statuses(_view({"2027-09-17": [("long-call", 1.0)]}),
                                  scenario=_scenario(), families=["vertical-spread"])
    assert insufficient["single-leg"]["code"] == "expiry_insufficient"
    assert unprofitable["single-leg"]["code"] == "no_profitable_strategy"
    assert {s["code"] for s in flat.values()} == {"direction_unclear"}
    assert nothing["vertical-spread"]["code"] == "no_candidates"
    labels = {s["label"] for s in (insufficient["single-leg"], unprofitable["single-leg"],
                                   flat["single-leg"], nothing["vertical-spread"])}
    assert labels == {"選擇權到期日不足", "目標價成立仍無獲利策略", "方向不明確", "沒有合格策略"}
    assert os_.FAMILY_STATUS_LABELS.keys() == set(os_.FAMILY_STATUSES)


def test_a_family_with_a_best_strategy_has_no_status():
    view = _view({"2027-09-17": [("long-call", 0.7)]})
    assert os_.family_statuses(view, scenario=_scenario(), families=["single-leg"]) == {}


# ---------- 方向可解釋，不設任何漲跌幅門檻 ----------

def test_direction_is_derived_without_any_tolerance_band():
    assert derive_direction(100.03, 100.0) == "bullish"      # 0.03% 照常有方向
    assert derive_direction(99.97, 100.0) == "bearish"
    assert derive_direction(100.0, 100.0) == "flat"


def test_direction_info_records_the_inputs_the_direction_came_from():
    view = _view({"2027-09-17": [("long-call", 0.7)]})
    info = os_.direction_info(view, item={"mean": 120.0})
    assert info == {"direction": "bullish", "spot": 100.0, "target_price": 120.0,
                    "target_move": 0.2, "flipped": False}


@pytest.mark.parametrize("prev, cur, same_mean, expected", [
    ("bullish", "bearish", True, True),      # DUK：129.96 ↔ 130.04
    ("bearish", "bullish", True, True),
    ("bullish", "bullish", True, False),
    ("bullish", "bearish", False, False),    # 平均目標價變了：不算「近期切換」
    (None, "bullish", True, False),          # 沒有上一次完成的分析
])
def test_a_direction_flip_is_flagged_only_for_the_same_mean(prev, cur, same_mean, expected):
    got = os_.flipped({"direction": prev} if prev else None, {"direction": cur},
                      same_mean=same_mean)
    assert got is expected


# ---------- 讀取舊結果時再防一次 ----------

def test_row_problem_uses_the_same_two_rules_without_rewriting_data():
    ok = {"target_month": TARGET, "expiry": "2027-09-17", "target_return": 0.3}
    assert os_.row_problem(ok) is None
    assert os_.row_problem({**ok, "expiry": "2027-08-20"}) == "expiry_insufficient"
    assert os_.row_problem({**ok, "expiry": "2027-09-01"}) is None
    assert os_.row_problem({**ok, "target_return": -0.082}) == "no_profitable_strategy"
    assert os_.row_problem({**ok, "target_return": 0.0}) == "no_profitable_strategy"
    # 到期日不足優先於報酬（兩個問題同時有，先說到期日）。
    assert os_.row_problem({**ok, "expiry": "2027-06-18", "target_return": -0.5}) \
        == "expiry_insufficient"
    assert date.fromisoformat(ok["expiry"]) > date(2027, 9, 1)
