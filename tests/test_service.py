import dataclasses
from datetime import date
from option_chaser.models import AnalysisParams, ParamError
from option_chaser import service
from option_chaser.ranking import baseline_return
import pytest

FIX = "tests/fixtures/xyz_v2_snapshot.json"


def req(strategies, target=120.0, force=False):
    base = AnalysisParams(target_price=target, target_month="2026-08", force=force)
    return service.AnalysisRequest(symbol="XYZ", base_params=base,
                                   strategies=tuple(strategies))


def _empty_snapshot():
    """鏈上零個到期日、但抓取本身成功的合成快照（附錄 A12 第 2 點）。"""
    from option_chaser.models import ChainSnapshot
    return ChainSnapshot(schema_version=2, symbol="XYZ",
                         fetched_at="2026-07-15T21:30:00-04:00", spot=100.0,
                         source="yfinance", contracts=())


def test_multi_strategy_shared_snapshot_and_order():
    r = service.run_offline(req(["long-call", "bull-call-spread"]), FIX)
    assert [s.strategy for s in r.results] == ["long-call", "bull-call-spread"]
    assert r.meta.spot == 100.0 and r.snapshot.symbol == "XYZ"
    assert r.today == date(2026, 7, 15)


def test_single_leg_result_matches_engine_and_report(monkeypatch):

    monkeypatch.setenv("OC_QUOTE_SOUNDNESS", "0")   # V3.1-T10：見下方 apply_filters 註解
    from option_chaser.filters import apply_filters, validate_derived_values
    from option_chaser.scenarios import natural_cost
    from option_chaser.valuation import evaluate_contract
    from option_chaser.ranking import rank
    from option_chaser.report import render
    from option_chaser.filters import monotonicity_violations, quality_flag_counts
    from option_chaser.data.snapshot import load_snapshot, snapshot_today
    r = service.run_offline(req(["long-call"]), FIX)
    res = r.results[0]
    assert res.status == "ok"
    # T12：service 會把解出的利率欄位（rate_note 等）回寫 request——
    # 對照重算須用同一份解出後的參數
    p = dataclasses.replace(r.request.base_params, strategy="long-call")
    snap = load_snapshot(FIX)
    today = snapshot_today(snap.fetched_at)
    snap, _ = service._scoped_to_selected_expiries(snap, p.anchor, today)
    # V3.1-T10（#431）：與 `_single_leg_result` 同樣傳入股價與標的（啟用合約規格關卡）；本測試以
    # `OC_QUOTE_SOUNDNESS=0` 執行（見函式開頭），對照的是估值與報告，不是報價健全性。
    qualified, freport = apply_filters(snap.contracts, p, spot=snap.spot,
                                       underlying=snap.symbol)
    vals = [evaluate_contract(c, snap.spot, today, p) for c in qualified]
    # T05（#226，Initial V2）：B 層——導出層數學安全網，接在既有計算
    # 路徑之後、排名之前，`n_qualified`／`freport` 都要反映這一步之後
    # 的狀態，才跟 `_single_leg_result()` 實際做的事一致。
    vals, b_stage = validate_derived_values(vals, natural_cost, baseline_return)
    freport = dataclasses.replace(freport, stages=freport.stages + (b_stage,),
                                  passed=len(vals))
    assert res.n_qualified == len(vals)
    ranked = rank(vals, p)
    # FB5-03（#64）：`render()` 現在吃 `violations`，這份 fixture 剛好帶著
    # 一組真實的單調性違反（XYZC100D／XYZC102O）——沒補這個參數，重算出
    # 的文字會少一行警示，跟 `res.report_text` 對不上。
    violations = monotonicity_violations(qualified)
    # FB5-04（#65）：`render()` 現在也吃 `quality_flags`，同一個道理——
    # 少補這個參數，[過濾統計] 區會少掉整段「[C類標示]」小節。
    quality_flags = quality_flag_counts(qualified, violations, p)
    assert res.report_text == render(snap, p, freport, ranked,
                                     n_qualified=len(vals), today=today,
                                     violations=violations,
                                     quality_flags=quality_flags)
    # tab candidates = band #1s
    assert [cv.valuation.contract.contract_symbol for cv in res.candidates] == [
        ranked[b][0].contract.contract_symbol for b in ("conservative", "balanced", "aggressive") if ranked[b]]


def test_comparison_uses_global_best_not_band_order():
    r = service.run_offline(req(["long-call"]), FIX)
    res = r.results[0]
    row = r.comparison[0]
    firsts = [lst[0] for lst in res.ranked_bands.values() if lst]
    best = max(firsts, key=baseline_return)
    assert abs(row.baseline_return - baseline_return(best)) < 1e-12
    assert row.label == f"K={best.contract.strike:g}"
    assert row.max_profit is None  # long-call unlimited


def test_long_put_max_profit_bounded():
    r = service.run_offline(req(["long-put"], target=80.0), FIX)
    row = r.comparison[0]
    assert row.max_profit is not None and row.max_profit > 0


def test_direction_skip_without_force_runs_others():
    r = service.run_offline(req(["long-call", "long-put"], target=80.0), FIX)
    by = {s.strategy: s for s in r.results}
    assert by["long-call"].status == "skipped_direction"
    assert by["long-call"].report_text is None
    assert by["long-put"].status == "ok"
    assert r.best_strategy == "long-put"


def test_force_runs_mismatched_direction():
    r = service.run_offline(req(["long-call"], target=80.0, force=True), FIX)
    assert r.results[0].status == "ok"


def _all_quotes_broken_snapshot():
    """鏈上有合約、但全部沒有可用報價（附錄 A12 第 2 點以外的另一種
    「零候選」：抓取成功、但通不了 A 類資料健全性）。

    FB5-01／FB5-02（#62／#63）之後，`filters.py` 只剩報價（A 類）與 IV
    （B 類）兩道硬門檻，`AnalysisParams` 也沒有任何旋鈕能調鬆調緊這兩關
    ——要讓全部候選落空，唯一誠實的辦法是資料本身就過不了關，不是調
    參數去湊。"""
    from option_chaser.models import ChainSnapshot, OptionContract
    contracts = tuple(
        OptionContract(contract_size="REGULAR", contract_symbol=f"c{i}", option_type="call",
                       strike=100.0 + i, expiry="2026-10-16", bid=0.0,
                       ask=1.0, last=None, volume=10, open_interest=100,
                       implied_volatility=0.30)
        for i in range(3)
    )
    return ChainSnapshot(schema_version=2, symbol="XYZ",
                         fetched_at="2026-07-15T21:30:00-04:00", spot=100.0,
                         source="yfinance", contracts=contracts)


def test_empty_carries_filter_only_report():
    base = AnalysisParams(target_price=120.0, target_month="2026-08")
    r = service.run_with_snapshot(service.AnalysisRequest(
        symbol="XYZ", base_params=base, strategies=("long-call",)),
        _all_quotes_broken_snapshot())
    res = r.results[0]
    assert res.status == "empty" and "無合格" in res.report_text
    assert r.comparison == () and r.best_strategy is None


def test_target_month_already_over_raises():
    base = AnalysisParams(target_price=120.0, target_month="2026-06")
    with pytest.raises(ParamError):
        service.run_offline(service.AnalysisRequest(
            symbol="XYZ", base_params=base, strategies=("long-call",)), FIX)


def test_current_month_accepted():
    """資料日 2026-07-15 落在目標月 2026-07 內 → 尚未過完，允許分析。"""
    base = AnalysisParams(target_price=120.0, target_month="2026-07")
    r = service.run_offline(service.AnalysisRequest(
        symbol="XYZ", base_params=base, strategies=("long-call",)), FIX)
    assert r.results[0].status == "ok"


def test_zero_tradable_expiries_is_empty_result_not_error():
    """附錄 A12 第 2 點：抓取本身未拋例外、鏈上零個到期日 → 視為零候選的
    成功結果（比照 A10.2 綠燈＋「—」），不是刷新失敗，因此不得拋錯。"""
    r = service._analyze(req(["bull-call-spread"]), _empty_snapshot(), "n/a", None)
    assert [s.status for s in r.results] == ["empty"]
    assert r.results[0].n_qualified == 0
    assert r.best_strategy is None
    assert r.expiry_groups == ()


def test_scoped_to_selected_expiries_returns_empty_snapshot_when_none_tradable():
    """`_scoped_to_selected_expiries` 本身（非透過 `_analyze`）也不拋錯：
    回傳零合約快照＋無 baseline，讓下游各策略走既有的空結果分支。"""
    snap, baseline = service._scoped_to_selected_expiries(_empty_snapshot(),
                                                          date(2026, 8, 21),
                                                          date(2026, 7, 15))
    assert snap.contracts == ()
    assert baseline is None


def test_enumeration_limited_to_selected_expiries():
    """選取發生在窮舉之前：結果只會出現六點規則選中的到期日。"""
    from option_chaser.data.snapshot import load_snapshot as _load
    from option_chaser.timeframe import select_expiries
    r = service.run_offline(req(["long-call"]), FIX)
    snap = _load(FIX)
    tradable = {c.expiry for c in snap.contracts
                if date.fromisoformat(c.expiry) > r.today}
    selected = set(select_expiries(
        tradable, r.request.base_params.anchor).expiries)
    assert len(selected) <= 5
    assert {g.expiry for g in r.expiry_groups} <= selected
    assert {e for e, _ in r.results[0].expiry_counts} <= selected


def test_expiry_before_target_month_survives_to_results():
    """baseline 前方、早於目標月的到期日不被品質過濾誤殺，會如實出現。"""
    r = service.run_offline(req(["long-call"]), FIX)
    # 目標月 2026-08、錨點 2026-08-21；2026-08-01 早於錨點且早於月中
    assert "2026-08-01" in {e for e, _ in r.results[0].expiry_counts}


def test_matrix_view_matches_grid():
    from option_chaser.matrix import matrix_grid, price_axis, date_axis
    from option_chaser.valuation import scenario_leg_value
    r = service.run_offline(req(["long-call"]), FIX)
    cv = r.results[0].candidates[0]
    v = cv.valuation
    p = dataclasses.replace(req(["long-call"]).base_params, strategy="long-call")
    prices = price_axis(100.0, 120.0, bullish=True)
    dates = date_axis(r.today, date.fromisoformat(v.contract.expiry))
    grid = matrix_grid(lambda S, d, c=v.contract: scenario_leg_value(c, S, d, p),
                       v.contract.ask, prices, dates)   # T12：Heatmap 成本＝最差口徑
    assert cv.matrix.cells == grid
    assert cv.matrix.dates[-1][0] == v.contract.expiry


def test_matrix_price_axis_follows_scenario_range():
    """QA 修正：劇本區間（最高／最低價位）真的傳到 Heatmap 的價格軸。

    上下限＝區間兩端 ±10%，而且兩個價位在圖上各自有錨點標記——這條
    走的是完整的 `run_offline` 路徑，不是直接呼叫 `price_axis`，才擋得住
    「純函式改了但服務層沒接上」這種漏接。
    """
    base = AnalysisParams(target_price=120.0, target_month="2026-08",
                          best_price=140.0, worst_price=95.0)
    r = service.run_offline(
        service.AnalysisRequest(symbol="XYZ", base_params=base,
                                strategies=("long-call",)), FIX)
    prices = r.results[0].candidates[0].matrix.prices
    vals = [v for v, _, _ in prices]
    labels = {v: lbl for v, lbl, _ in prices}
    assert max(vals) == pytest.approx(140.0 * 1.10)
    assert min(vals) == pytest.approx(95.0 * 0.90)
    assert labels[140.0] == "<最高>" and labels[95.0] == "<最低>"


def test_matrix_price_axis_without_scenario_range_keeps_default_bounds():
    """沒填區間就沿用既有上下限，而且無論如何都不再出現超標／深跌。"""
    r = service.run_offline(req(["long-call"]), FIX)
    prices = r.results[0].candidates[0].matrix.prices
    vals = [v for v, _, _ in prices]
    assert min(vals) == pytest.approx(100.0 * 0.90)
    assert max(vals) == pytest.approx(120.0 * 1.15)
    joined = "".join(lbl for _, lbl, _ in prices)
    assert "<超標>" not in joined and "<深跌>" not in joined


def test_invalid_request_rejected():
    base = AnalysisParams(target_price=120.0, target_month="2026-08")
    with pytest.raises(ParamError):
        service.run_offline(service.AnalysisRequest(
            symbol="XYZ", base_params=base, strategies=()), FIX)
    with pytest.raises(ParamError):
        service.run_offline(service.AnalysisRequest(
            symbol="XYZ", base_params=base, strategies=("straddle",)), FIX)


def test_validation_precedes_fetch_and_load(monkeypatch):
    base = AnalysisParams(target_price=120.0, target_month="2026-08")
    bad = service.AnalysisRequest(symbol="XYZ", base_params=base, strategies=())
    # run(): fetch must never be touched
    import option_chaser.data.yf as yf_mod
    monkeypatch.setattr(yf_mod, "fetch_chain",
                        lambda symbol: (_ for _ in ()).throw(AssertionError("fetch called")))
    with pytest.raises(ParamError):
        service.run(bad)
    # run_offline(): validation raises ParamError even for nonexistent path (load not reached)
    with pytest.raises(ParamError):
        service.run_offline(bad, "does-not-exist.json")


def test_result_carries_request():
    r = service.run_offline(req(["long-call"]), FIX)
    assert r.request.base_params.target_price == 120.0


def test_progress_callback_called():
    calls = []
    service.run_offline(req(["long-call"]), FIX, progress=calls.append)
    assert any("過濾" in c or "比較" in c for c in calls)


def test_candidate_view_returns_precomputed():
    from option_chaser.ranking import baseline_return as br
    r = service.run_offline(req(["long-call"]), FIX)
    cv = r.results[0].candidates[0]
    v = cv.valuation
    assert cv.baseline_return == br(v)
    # T12（附錄 A14.2）：主數字成本口徑＝Ask；natural_return 與其重合已合併
    assert abs(cv.baseline_pnl - (v.baseline_value - v.contract.ask)) < 1e-12
    assert not hasattr(cv, "natural_return")
