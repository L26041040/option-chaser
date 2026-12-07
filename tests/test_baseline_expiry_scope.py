"""V3.1-T11（#432）：12 個月公平比較——共用計算機「只分析基準到期日」與機會精簡。

核心不變式：相同股票、相同報價快照、相同目標價、相同到期日、相同策略與條件 → 計算機（劇本庫的
六點視窗）與機會（只分析基準期）的候選資格、權利金、成本、損益兩平、達標價值、淨獲利與收益率
完全一致。以 #169 保存的 12 條真實鏈逐檔驗證。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from option_chaser import service, store
from option_chaser.data.snapshot import snapshot_from_dict
from option_chaser.data.yahoo_options import YahooOptionsClient, needed_epochs
from option_chaser.models import AnalysisParams, ChainSnapshot, OptionContract, derive_direction
from option_chaser.timeframe import TargetMonth, calendar_anchor
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._yahoo_pages import SyntheticYahoo, _epoch, amd_shape_expiries

INPUTS = Path(__file__).resolve().parent.parent / (
    "docs/research/evidence/opportunity-data-correctness/inputs")
REAL = sorted(p.stem for p in INPUTS.glob("*.json"))


def _view(snap, target, month, strategies, scope):
    req = service.AnalysisRequest(
        symbol=snap.symbol, strategies=strategies, expiry_scope=scope,
        base_params=AnalysisParams(strategy=strategies[0], target_price=target,
                                   target_month=month))
    result = service.run_with_snapshot(req, snap, rate_curve_loader=_sample_rate_loader,
                                       dividend_loader=_sample_dividend_loader)
    return store.serialize_result(result, "S", capital=None)


def _real(symbol):
    d = json.loads((INPUTS / f"{symbol}.json").read_text())
    snap = snapshot_from_dict(d["snapshot"])
    bullish = derive_direction(d["target_price"], snap.spot) == "bullish"
    strategies = ("long-call", "bull-call-spread") if bullish else ("long-put", "bear-put-spread")
    return snap, d, strategies


# 與「這一期的計算」無關、只與分析範圍有關的欄位：熱力圖共用座標軸的索引（軸的排列依範圍內的
# 到期日數量而定）與優缺點裡的**相對**評語（例「本金需求最大」是跟範圍內其他候選比）。這些照實
# 不比；候選資格（各期前十名）、權利金、成本、損益兩平、達標價值、淨獲利、收益率與熱力圖的數值
# 全部逐欄位比。
def _numbers(candidate: dict) -> dict:
    out = {k: v for k, v in candidate.items() if k not in ("pros", "cons", "matrix", "comparator")}
    out["matrix_cells"] = (candidate.get("matrix") or {}).get("cells")
    comp = candidate.get("comparator")
    out["comparator"] = (None if comp is None else
                         {**{k: v for k, v in comp.items() if k != "matrix"},
                          "cells": (comp.get("matrix") or {}).get("cells")})
    return out


def _top10(view, expiry):
    return {r["strategy"]: [x["candidate_keys"] for x in r.get("expiry_top10") or ()
                            if x["expiry"] == expiry] for r in view["results"]}


@pytest.mark.parametrize("symbol", REAL)
def test_baseline_only_equals_the_full_window_at_the_baseline_expiry(symbol):
    snap, d, strategies = _real(symbol)
    window = _view(snap, d["target_price"], d["target_month"], strategies, "window")
    baseline = _view(snap, d["target_price"], d["target_month"], strategies, "baseline")
    base = baseline["baseline_expiry"]
    assert base == window["baseline_expiry"]
    assert baseline["expiry_scope"] == "baseline" and window["expiry_scope"] == "window"
    # 只分析基準期：結果裡沒有其他到期日。
    assert {g["expiry"] for g in baseline["expiry_groups"]} <= {base}
    # 候選資格：基準期每個策略的前十名完全相同。
    assert _top10(baseline, base) == _top10(window, base)
    # 兩邊都有的候選，數字逐欄位相同（計算機＝機會）。
    shared = set(baseline["candidate_pool"]) & set(window["candidate_pool"])
    keys = {k for lists in _top10(baseline, base).values() for ks in lists for k in ks}
    assert keys <= shared
    for key in shared:
        assert _numbers(baseline["candidate_pool"][key]) == _numbers(window["candidate_pool"][key]), key
    # 機會的選取（每個策略類型的最佳正報酬）兩邊相同——機會只是計算機的自動化使用者。
    pick = lambda v: {f: [c["candidate_key"] for c in s["candidates"]]
                      for f, s in store.opportunity_candidates_by_family(
                          v, target_month=d["target_month"]).items()}
    assert pick(baseline) == pick(window)


def test_cfg_baseline_is_28_days_early_and_both_families_share_it():
    snap, d, strategies = _real("CFG")
    view = _view(snap, d["target_price"], d["target_month"], strategies, "baseline")
    assert view["baseline_expiry"] == "2027-11-19"
    sel = store.opportunity_candidates_by_family(view, target_month=d["target_month"])
    assert {s["expiry"] for s in sel.values()} == {"2027-11-19"}
    anchor = calendar_anchor(TargetMonth.from_key(d["target_month"]))
    assert (date.fromisoformat("2027-11-19") - anchor).days == -28


def test_eg_uses_the_nearest_expiry_154_days_early_without_any_cap():
    snap, d, strategies = _real("EG")
    view = _view(snap, d["target_price"], d["target_month"], strategies, "baseline")
    assert view["baseline_expiry"] == "2027-07-16"


def _contract(expiry, strike, bid, ask, kind="call"):
    return OptionContract(contract_symbol=f"XYZ{expiry.replace('-', '')[2:]}{kind[0].upper()}"
                                          f"{int(strike * 1000):08d}",
                          option_type=kind, strike=strike, expiry=expiry, bid=bid, ask=ask,
                          last=None, volume=10, open_interest=10, implied_volatility=0.3,
                          contract_size="REGULAR")


def test_equidistant_expiries_resolve_to_the_later_one():
    # 錨點 2027-09-17：09-03 與 10-01 都相差 14 天 → 取較晚的 10-01。
    contracts = [_contract(e, k, 5.0 - k / 100, 5.2 - k / 100)
                 for e in ("2027-09-03", "2027-10-01") for k in (100.0, 110.0)]
    snap = ChainSnapshot(schema_version=2, symbol="XYZ", fetched_at="2026-09-28T15:00:00+00:00",
                         spot=100.0, source="test", contracts=tuple(contracts))
    view = _view(snap, 120.0, "2027-09", ("long-call",), "baseline")
    assert view["baseline_expiry"] == "2027-10-01"


def test_unknown_expiry_scope_is_rejected_before_anything_runs():
    with pytest.raises(Exception):
        service.run_with_snapshot(service.AnalysisRequest(
            symbol="XYZ", strategies=("long-call",), expiry_scope="nearest-profit",
            base_params=AnalysisParams(target_price=120.0, target_month="2027-09")),
            ChainSnapshot(schema_version=2, symbol="XYZ", fetched_at="2026-09-28T15:00:00+00:00",
                          spot=100.0, source="test", contracts=()))


# ---------- 抓取：每檔最多 2 次主要請求 ----------

NOW = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)


def test_needed_epochs_baseline_only_is_exactly_the_engine_baseline():
    expiries = amd_shape_expiries()
    anchor = calendar_anchor(TargetMonth.from_key("2027-09"))
    one = needed_epochs([_epoch(e) for e in expiries], [anchor], date(2026, 9, 28),
                        baseline_only=True)
    window = needed_epochs([_epoch(e) for e in expiries], [anchor], date(2026, 9, 28))
    assert len(one) == 1 and one[0] in window


@pytest.mark.parametrize("month", ["2027-03", "2027-09", "2027-12", "2028-01"])
def test_opportunity_fetch_sends_at_most_two_option_page_requests(month):
    transport = SyntheticYahoo()
    YahooOptionsClient(transport, min_interval=0).fetch_chain(
        "AMD", now=lambda: NOW, anchors=[calendar_anchor(TargetMonth.from_key(month))],
        baseline_only=True)
    assert len(transport.option_calls) <= 2           # 第一頁＋基準期（cookie／crumb 另計）
