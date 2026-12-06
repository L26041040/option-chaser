"""V3.1-T10（#431）：共用計算機的報價健全性。

規則只在 `option_chaser.filters`（市場資料層與計算機），劇本庫與機會走同一份；這裡測：
合約規格、單張可確認的不合理報價、同期可執行矛盾（只排除以矛盾價格成交的候選）、
不因成交量／最後成交時間排除、原始報價不改寫，以及 #169 的真實鏈。

研究案例的收益率只是參考試算（Owner 裁決 A）：真實鏈測試斷言的是「規則正確、不可信候選
被排除、剩下的最佳候選可以用獨立算術驗算」，不是某個固定百分比。
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from option_chaser import filters, service
from option_chaser.data import yahoo_options
from option_chaser.data.snapshot import snapshot_from_dict
from option_chaser.models import AnalysisParams, ChainSnapshot, OptionContract
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader

INPUTS = Path(__file__).resolve().parent.parent / (
    "docs/research/evidence/opportunity-data-correctness/inputs")


def _c(strike, bid, ask, *, kind="call", expiry="2027-12-17", symbol=None, size="REGULAR",
       volume=10, oi=10, iv=0.3, last_trade=None):
    cp = "C" if kind == "call" else "P"
    return OptionContract(
        contract_symbol=symbol or f"XYZ271217{cp}{int(round(strike * 1000)):08d}",
        option_type=kind, strike=float(strike), expiry=expiry, bid=bid, ask=ask, last=None,
        volume=volume, open_interest=oi, implied_volatility=iv,
        last_trade_time=last_trade, contract_size=size)


# ---------------------------------------------------------------- 合約規格

@pytest.mark.parametrize("symbol,size,underlying,expected", [
    ("AAPL250117C00150000", "REGULAR", "AAPL", filters.SPEC_STANDARD),
    ("AAPL250117C00150000", None, "AAPL", filters.SPEC_STANDARD),        # Cboe：代號根確認
    ("BRKB250117C00500000", None, "BRK-B", filters.SPEC_STANDARD),       # 符號正規化
    ("AAPL1250117C00150000", None, "AAPL", filters.SPEC_NONSTANDARD),    # 調整後合約
    ("AAPL1250117C00150000", "REGULAR", "AAPL", filters.SPEC_NONSTANDARD),
    ("AAPL250117C00150000", "MINI", "AAPL", filters.SPEC_NONSTANDARD),   # 來源申報非標準
    ("MSFT250117C00150000", None, "AAPL", filters.SPEC_UNKNOWN),         # 代號根對不上
    ("C150", None, "XYZ", filters.SPEC_UNKNOWN),                          # 不是 OCC、沒申報
    ("C150", "REGULAR", "XYZ", filters.SPEC_STANDARD),                    # 來源明確申報標準
])
def test_contract_spec(symbol, size, underlying, expected):
    c = dataclasses.replace(_c(150, 1.0, 1.2), contract_symbol=symbol, contract_size=size)
    assert filters.contract_spec(c, underlying) == expected


def test_unknown_and_nonstandard_contracts_excluded_with_separate_stages():
    p = AnalysisParams(strategy="long-call", target_price=130, target_month="2027-12")
    contracts = [_c(100, 5.0, 5.2),
                 _c(105, 4.0, 4.2, symbol="XYZ1271217C00105000", size=None),   # 調整後
                 _c(110, 3.0, 3.2, symbol="weird-110", size=None)]            # 無法確認
    kept, report = filters.apply_filters(contracts, p, spot=100.0, underlying="XYZ")
    assert [c.strike for c in kept] == [100.0]
    removed = {s.label: s.removed for s in report.stages}
    assert removed["合約規格非標準（調整後或非 100 股）"] == 1
    assert removed["合約規格未確認"] == 1


# ---------------------------------------------------------------- 單張界線

def test_ask_below_intrinsic_is_certain_violation():
    # Put 175、股價 150：內含價值 25；Ask 20 低於 25 − max(0.05, 0.25) → 不可能成交的價格。
    assert filters.price_bound_violation(_c(175, 19.0, 20.0, kind="put"), 150.0) == (
        "ask_below_intrinsic")
    # 在容忍值內（25 − 0.25 = 24.75）不算違反：股價與報價不同步的偏移被吸收。
    assert filters.price_bound_violation(_c(175, 24.0, 24.8, kind="put"), 150.0) is None


def test_bid_above_upper_bound_is_certain_violation():
    assert filters.price_bound_violation(_c(50, 102.0, 103.0), 100.0) == "bid_above_upper"
    assert filters.price_bound_violation(_c(100, 101.5, 103.0, kind="put"), 90.0) == (
        "bid_above_upper")
    assert filters.price_bound_violation(_c(50, 50.5, 51.0), 100.0) is None


# ---------------------------------------------------------------- 可執行矛盾

def test_executable_conflict_rule_i_rich_ask_below_cheap_bid():
    # Call：低履約價應較貴。40C Ask 3.0 < 45C Bid 3.5 − 0.05 → 兩個價格面都被牽涉。
    lo, hi = _c(40, 2.8, 3.0), _c(45, 3.5, 3.7)
    assert filters.executable_conflicts([lo, hi]) == frozenset(
        {(lo.contract_symbol, "ask"), (hi.contract_symbol, "bid")})


def test_executable_conflict_rule_ii_credit_exceeds_width():
    # Put：高履約價應較貴。賣 60P 收 Bid 15、買 50P 付 Ask 4 → 收 11 > 寬度 10 + 0.05。
    hi, lo = _c(60, 15.0, 15.5, kind="put"), _c(50, 3.8, 4.0, kind="put")
    assert filters.executable_conflicts([hi, lo]) == frozenset(
        {(hi.contract_symbol, "bid"), (lo.contract_symbol, "ask")})


def test_ask_vs_ask_inversion_alone_is_only_a_quality_flag():
    # Ask 對 Ask 倒掛（40C Ask 3.0 < 45C Ask 3.2），但沒有任何可成交的矛盾：
    # 品質標示照舊，可執行矛盾為空。
    lo, hi = _c(40, 2.5, 3.0), _c(45, 2.6, 3.2)
    assert filters.monotonicity_violations([lo, hi]) == {lo.contract_symbol, hi.contract_symbol}
    assert filters.executable_conflicts([lo, hi]) == frozenset()


def test_conflicts_checked_across_all_pairs_not_only_adjacent():
    a, b, c = _c(40, 9.0, 9.4), _c(45, 6.0, 6.3), _c(50, 9.6, 9.9)   # 50C 的 Bid 凍結偏高
    conflicts = filters.executable_conflicts([a, b, c])
    assert (c.contract_symbol, "bid") in conflicts      # 與 40C（不相鄰）、45C 都矛盾
    assert (a.contract_symbol, "ask") in conflicts


# ---------------------------------------------------------------- 共用計算機路徑

def _snap(contracts, spot=100.0, symbol="XYZ"):
    return ChainSnapshot(schema_version=2, symbol=symbol, fetched_at="2026-12-01T18:00:00+00:00",
                         spot=spot, source="test", contracts=tuple(contracts))


def _run(snap, strategy, target, month="2027-12"):
    req = service.AnalysisRequest(
        symbol=snap.symbol, strategies=(strategy,),
        base_params=AnalysisParams(strategy=strategy, target_price=target, target_month=month))
    return service.run_with_snapshot(req, snap, rate_curve_loader=_sample_rate_loader,
                                     dividend_loader=_sample_dividend_loader).results[0]


def _chain_with_frozen_bid():
    # 47.5C 的 Bid 23.7 凍結（內含價值只有 14.05 等級）——CFG 2028-01-21 的形狀。
    return [_c(37.5, 24.0, 24.6), _c(40, 21.0, 21.8), _c(42.5, 19.0, 19.8),
            _c(45, 17.0, 17.8), _c(47.5, 23.7, 24.9), _c(50, 13.0, 13.8),
            _c(55, 10.0, 10.8), _c(60, 7.5, 8.2)]


def test_spread_never_sells_at_a_conflicted_bid_and_single_never_buys_at_a_conflicted_ask():
    snap = _snap(_chain_with_frozen_bid(), spot=61.5)
    conflicts = filters.executable_conflicts(snap.contracts)
    res = _run(snap, "bull-call-spread", 77.25)
    assert res.pair_report.removed_quote_conflict > 0
    for v in res.ranked_spreads:
        assert (v.long_leg.contract_symbol, "ask") not in conflicts
        assert (v.short_leg.contract_symbol, "bid") not in conflicts
    single = _run(snap, "long-call", 77.25)
    for band in single.ranked_bands.values():
        for v in band:
            assert (v.contract.contract_symbol, "ask") not in conflicts


def test_contract_with_conflicted_ask_can_still_be_sold_at_its_bid():
    # 47.5C 的 Ask 沒被牽涉、只有 Bid 被牽涉 → 仍可當單腿買進；反過來的情形在價差裡也一樣
    # 以價格面判斷，不是整張刪掉（side-aware）。
    snap = _snap(_chain_with_frozen_bid(), spot=61.5)
    conflicts = filters.executable_conflicts(snap.contracts)
    frozen = next(c for c in snap.contracts if c.strike == 47.5)
    assert (frozen.contract_symbol, "bid") in conflicts
    assert (frozen.contract_symbol, "ask") not in conflicts
    single = _run(snap, "long-call", 77.25)
    bought = {v.contract.contract_symbol for b in single.ranked_bands.values() for v in b}
    stage = next(s for s in single.filter_report.stages if s.label.startswith("以矛盾報價買進"))
    assert frozen.contract_symbol not in stage.removed_examples
    assert bought   # 仍有可排名的單腿


def test_wide_spread_zero_volume_and_stale_last_trade_still_participate():
    old = "2026-07-01T15:00:00+00:00"
    contracts = [_c(90, 5.0, 9.0, volume=0, oi=0, last_trade=old),   # 寬價差、零量、舊成交
                 _c(100, 2.0, 2.5)]
    kept, _ = filters.apply_filters(
        contracts, AnalysisParams(strategy="long-call", target_price=130, target_month="2027-12"),
        spot=95.0, underlying="XYZ")
    assert {c.strike for c in kept} == {90.0, 100.0}


def test_raw_quotes_are_not_rewritten():
    contracts = _chain_with_frozen_bid()
    snap = _snap(contracts, spot=61.5)
    before = [dataclasses.asdict(c) for c in snap.contracts]
    _run(snap, "bull-call-spread", 77.25)
    assert [dataclasses.asdict(c) for c in snap.contracts] == before


def test_soundness_switch_restores_flag_only_behaviour(monkeypatch):
    snap = _snap(_chain_with_frozen_bid(), spot=61.5)
    monkeypatch.setenv("OC_QUOTE_SOUNDNESS", "0")
    res = _run(snap, "bull-call-spread", 77.25)
    assert res.pair_report.removed_quote_conflict == 0


# ---------------------------------------------------------------- 最後成交時間

def test_last_trade_time_is_parsed_but_never_used_as_quote_time():
    body = json.dumps({"optionChain": {"result": [{
        "underlyingSymbol": "XYZ", "expirationDates": [1797465600],
        "quote": {"regularMarketPrice": 100.0},
        "options": [{"expirationDate": 1797465600, "calls": [{
            "contractSymbol": "XYZ261218C00100000", "strike": 100.0, "bid": 5.0, "ask": 5.4,
            "lastPrice": 5.2, "volume": 3, "openInterest": 10, "impliedVolatility": 0.3,
            "lastTradeDate": 1764000000, "contractSize": "REGULAR"}], "puts": []}]}]}})
    page = yahoo_options.parse_options_page(body)
    rows = [r for rs in page.rows.values() for r in rs]
    assert rows[0]["lastTradeDate"] == 1764000000 and rows[0]["contractSize"] == "REGULAR"
    from option_chaser.data.yf import map_rows
    snap = map_rows("XYZ", 100.0, "2026-12-01T18:00:00+00:00", rows, source="yahoo")
    c = snap.contracts[0]
    assert c.last_trade_time == "2025-11-24T16:00:00+00:00"
    assert c.contract_size == "REGULAR"
    assert snap.option_quote_time is None      # 最後成交時間不冒充報價時間


def test_old_snapshot_without_new_fields_still_loads():
    snap = snapshot_from_dict({"schema_version": 2, "symbol": "XYZ", "fetched_at": "2026-12-01T00:00:00+00:00",
                               "spot": 100.0, "source": "yahoo", "contracts": [{
                                   "contract_symbol": "XYZ271217C00100000", "option_type": "call",
                                   "strike": 100.0, "expiry": "2027-12-17", "bid": 1.0, "ask": 1.2,
                                   "last": None, "volume": 0, "open_interest": 0,
                                   "implied_volatility": 0.3}]})
    assert snap.contracts[0].last_trade_time is None and snap.contracts[0].contract_size is None
    assert filters.contract_spec(snap.contracts[0], "XYZ") == filters.SPEC_STANDARD


# ---------------------------------------------------------------- #169 真實鏈

def _real(symbol):
    d = json.loads((INPUTS / f"{symbol}.json").read_text())
    return snapshot_from_dict(d["snapshot"]), d


def _best_at(res, expiry):
    return next((cv for cv in res.expiry_best if service._expiry_of(cv) == expiry), None)


def test_cfg_frozen_quote_spread_is_no_longer_ranked_and_survivor_is_arithmetically_sound():
    snap, d = _real("CFG")
    res = _run(snap, "bull-call-spread", d["target_price"], d["target_month"])
    best = _best_at(res, "2028-01-21")
    assert best is not None
    v = best.valuation
    # 研究重現的 212.5%（37.5／47.5，賣在凍結的 47.5C Bid）不再是最佳。
    assert (v.long_leg.strike, v.short_leg.strike) != (37.5, 47.5)
    conflicts = filters.executable_conflicts(
        [c for c in snap.contracts if c.expiry == "2028-01-21" and c.option_type == "call"
         and filters.quote_ok(c) and filters.iv_ok(c)])
    assert (v.short_leg.contract_symbol, "bid") not in conflicts
    # 獨立算術：成本＝買腿 Ask − 賣腿 Bid；達標價值＝min(max(目標 − 買腿履約價, 0), 寬度)。
    cost = v.long_leg.ask - v.short_leg.bid
    width = v.short_leg.strike - v.long_leg.strike
    value = min(max(d["target_price"] - v.long_leg.strike, 0.0), width)
    assert best.baseline_return == pytest.approx((value - cost) / cost, rel=1e-9)


NORMAL = ("AMD", "APO", "BAC", "BALL", "BLK", "CAH", "COF", "DUK")


@pytest.mark.parametrize("symbol", NORMAL)
def test_normal_far_month_chains_best_candidates_unchanged(symbol, monkeypatch):
    """正常遠月（研究基準期 2027-12-17）：開啟健全性檢查前後，最佳單腿與最佳價差相同。"""
    snap, d = _real(symbol)
    out = {}
    for flag in ("0", "1"):
        monkeypatch.setenv("OC_QUOTE_SOUNDNESS", flag)
        picks = []
        for strategy in ("long-call", "bull-call-spread"):
            best = _best_at(_run(snap, strategy, d["target_price"], d["target_month"]),
                            "2027-12-17")
            picks.append(None if best is None else (service.valuation_key(best.valuation),
                                                    round(best.baseline_return, 9)))
        out[flag] = picks
    assert out["1"] == out["0"]
