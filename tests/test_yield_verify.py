"""V3.1-T17（#438）：收益率可人工驗算明細——全部是共用計算機的值，機會只投影、不另算。

驗收：三種策略（Long Call、Bull Call Spread、Bear Put Spread）的明細滿足「淨獲利＝達標價值 − 成本」
「收益率＝淨獲利 ÷ 成本」「每口＝每股 × 乘數」「成本＝各腿採用權利金（買 Ask、賣 Bid）相加減」，且與
計算機原始輸出逐欄位相同；CFG 真實鏈的推薦也能用表上數字手算（研究數字只是參考，不釘死 109.4%）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from api_app import opportunity_search
from option_chaser import service, store
from option_chaser.data.snapshot import snapshot_from_dict
from option_chaser.filters import STANDARD_MULTIPLIER
from option_chaser.models import AnalysisParams, derive_direction
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests.test_selection_regression import SCENARIOS, _view

CFG_INPUT = Path("docs/research/evidence/opportunity-data-correctness/inputs/CFG.json")


def _check(candidate: dict, verify: dict, *, target: float) -> None:
    # 與計算機原始輸出逐欄位相同（只是投影）
    assert verify["cost_per_share"] == candidate["natural_cost"]
    assert verify["cost_per_contract"] == candidate["capital_per_contract"]
    assert verify["value_per_share"] == candidate["baseline_value"]
    assert verify["value_per_contract"] == candidate["value_per_contract"]
    assert verify["pnl_per_share"] == candidate["baseline_pnl"]
    assert verify["pnl_per_contract"] == candidate["pnl_per_contract"]
    assert verify["return"] == candidate["baseline_return"]
    assert verify["breakeven"] == candidate["breakeven"]
    assert verify["target_price"] == target and verify["multiplier"] == STANDARD_MULTIPLIER
    # 使用者拿表上的數字就能手算出來
    legs = verify["legs"]
    for leg in legs:
        assert leg["premium"] == (leg["ask"] if leg["side"] == "buy" else leg["bid"])
    signed = sum((1 if leg["side"] == "buy" else -1) * leg["premium"] * leg["quantity"]
                 for leg in legs)
    assert verify["cost_per_share"] == pytest.approx(signed, abs=1e-9)
    assert verify["pnl_per_share"] == pytest.approx(
        verify["value_per_share"] - verify["cost_per_share"], abs=1e-9)
    assert verify["return"] == pytest.approx(
        verify["pnl_per_share"] / verify["cost_per_share"], rel=1e-12)
    m = verify["multiplier"]
    assert verify["cost_per_contract"] == pytest.approx(verify["cost_per_share"] * m)
    assert verify["value_per_contract"] == pytest.approx(verify["value_per_share"] * m)
    assert verify["pnl_per_contract"] == pytest.approx(
        verify["value_per_contract"] - verify["cost_per_contract"])
    # 到期達標價值＝到期內含價值（價差封頂在寬度）——不經引擎的獨立算術
    sign = 1 if legs[0]["option_type"] == "call" else -1
    intrinsic = sum((1 if leg["side"] == "buy" else -1) * leg["quantity"]
                    * max(sign * (target - leg["strike"]), 0.0) for leg in legs)
    assert verify["value_per_share"] == pytest.approx(intrinsic, abs=1e-9)


@pytest.mark.parametrize("strategy", ["long-call", "bull-call-spread", "bear-put-spread"])
def test_verify_detail_is_the_calculator_output_and_hand_checkable(strategy):
    _, view = _view(strategy)
    target = SCENARIOS[strategy].target_price
    pool = view["candidate_pool"]
    assert pool
    for candidate in pool.values():
        _check(candidate, opportunity_search.verify_detail(candidate, target_price=target),
               target=target)


def test_last_trade_time_is_only_in_the_last_trade_column():
    _, view = _view("bull-call-spread")
    candidate = next(iter(view["candidate_pool"].values()))
    verify = opportunity_search.verify_detail(candidate, target_price=120.0)
    assert {"last_trade_time"} <= set(verify["legs"][0])
    assert not any("quote_time" in k for k in verify)              # 不冒充報價時間
    assert not any("quote_time" in k for k in verify["legs"][0])


def test_cfg_real_chain_recommendation_is_hand_checkable():
    """CFG 真實鏈（回報#169 證據）：基準到期日的最佳價差，表上數字可手算出條件收益率。報價健全性
    開啟後推薦可能不同於研究時的 65／80（研究數字只是參考，裁決 A），所以不釘死百分比。"""
    d = json.loads(CFG_INPUT.read_text())
    snap = snapshot_from_dict(d["snapshot"])
    target, month = d["target_price"], d["target_month"]
    bullish = derive_direction(target, snap.spot) == "bullish"
    strategy = "bull-call-spread" if bullish else "bear-put-spread"
    req = service.AnalysisRequest(
        symbol=snap.symbol, strategies=(strategy,), expiry_scope=service.EXPIRY_SCOPE_BASELINE,
        base_params=AnalysisParams(strategy=strategy, target_price=target, target_month=month))
    result = service.run_with_snapshot(req, snap, rate_curve_loader=_sample_rate_loader,
                                       dividend_loader=_sample_dividend_loader)
    view = store.serialize_result(result, scenario_id="CFG", capital=None)
    pool = view["candidate_pool"]
    assert pool, "CFG 基準到期日應該仍有合格價差"
    for candidate in pool.values():
        _check(candidate, opportunity_search.verify_detail(candidate, target_price=target),
               target=target)
