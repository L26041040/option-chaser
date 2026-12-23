"""V3.1-T3（#424）：機會「最佳策略」選取的整合驗收——掃描、排行榜、手動搜尋、舊結果讀取
防呆。純規則見 `tests/test_opportunity_selection.py`。"""
import dataclasses

import pytest
from fastapi.testclient import TestClient

from api_app import opportunity_analysis as oa
from api_app.analyst_source import FixtureAnalystSource
from api_app.consensus_cache import RefreshPolicy
from api_app.main import create_app
from api_app.storage import OpportunityAnalysisRecord
from api_app.storage.memory import MemoryStorage
from option_chaser.data.snapshot import load_snapshot
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import LONG_DATED, load_long_dated
from tests._refresh_pass import cron
from tests._role_session import grant_role
from tests._universe import set_custom_universe

ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
BOARD = "/api/opportunity/leaderboard"
FAMILIES = ["single-leg", "vertical-spread"]
FIRST_DAY = "2027-09-01"           # 目標月份（今天 2026-09-28 + 12 個月）第一天

# 目標月份錨點 2027-09-17；三種到期日形狀（對應研究的 CFG／EG 實例）。
CFG_SHAPE = {"2026-09-18": "2027-06-18", "2026-10-16": "2027-08-20",    # 基準：早 28 天
             "2026-12-18": "2027-10-22"}                                  # 另有晚 35 天
EG_SHAPE = {"2026-09-18": "2027-04-16", "2026-10-16": "2027-05-21",     # 全部早於目標月份
            "2026-12-18": "2027-06-18"}


class Chain:
    def __init__(self, mapping=None, **changes):
        self.snap = load_long_dated(CHAIN_FIXTURE, mapping or LONG_DATED)
        if changes:
            self.snap = dataclasses.replace(self.snap, **changes)

    def __call__(self, symbol):
        return self.snap


def _app(chain: Chain, **app_kw):
    storage = MemoryStorage()
    grant_role(storage, "superuser", owner_id="solo")
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage, fetch=chain,
        analyst_source=FixtureAnalystSource(ANALYST_FIXTURE), cron_secret="test-secret",
        rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader,
        refresh_run_group_limit=10, **app_kw))
    set_custom_universe(client, ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"])
    return client, storage


def _build_consensus(client):
    """手動「更新分析師資料」（全部）跑到完——搜尋要先有入選股票。"""
    since = None
    for _ in range(80):              # 更新範圍（S&P 500＋自訂清單）一批 25 檔
        body = client.post("/api/opportunity/consensus/update",
                           json={"since": since} if since else {}).json()
        since = body.get("run_since", since)
        if not body["remaining"]:
            return
    raise AssertionError("分析師資料沒有建完")


def _search(client, **body):
    _build_consensus(client)
    r = client.post("/api/opportunity/search", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _rescan(client):
    """手動「刷新全部」跑到發布（V3.1-T8／#425）：有結果之後，重新分析只有這條路（沒有任何
    自動或日期輪替的重算）。"""
    body = client.post("/api/opportunity/scan", json={"scope": "all"}).json()
    for _ in range(80):
        if body["done"] or body["stopped_reason"]:
            break
        body = client.post("/api/opportunity/scan",
                           json={"scan_id": body["scan"]["scan_id"]}).json()
    assert body["done"], body


def _analyse(client):
    for _ in range(10):
        body = cron(client).json()
        if "option_analysis" in body and body["option_analysis"]["processed"] == []:
            return
    raise AssertionError("沒有算完")


def _board(client, **params):
    r = client.get(BOARD, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _all_rows(board):
    for section in ("watch", "picks"):
        for family, b in board[section]["boards"].items():
            for e in b["entries"]:
                if e["best"] is not None:
                    yield family, e["best"]


# ---------- 到期日形狀（V3.1-T11／#432：12 個月公平比較，取代 #424 的到期日下限） ----------

def test_cfg_shape_uses_the_baseline_expiry_and_matches_the_scenario_calculator():
    client, _ = _app(Chain(CFG_SHAPE))
    body = _search(client, symbols=["AAA"])
    assert body["rows"], body
    # 基準期＝離錨點 2027-09-17 最近的 2027-08-20（早 28 天）；單腿與 Spread 同一期。
    assert {r["expiry"] for r in body["rows"]} == {"2027-08-20"}
    assert {r["gap_days"] for r in body["rows"]} == {-28}
    assert {r["anchor"] for r in body["rows"]} == {"2027-09-17"}
    # 核心不變式：同參數劇本（計算機）的 headline 也是基準期的同一個候選。
    row = body["rows"][0]
    created = client.post("/api/scenarios", json={**row["scenario"],
                                                  "strategies": [row["family"]]}).json()
    card = client.post(f"/api/scenarios/{created['id']}/refresh").json()
    assert card["representative_candidate"]["expiry"] == "2027-08-20"


def test_eg_shape_uses_the_nearest_expiry_however_far_from_the_anchor():
    client, _ = _app(Chain(EG_SHAPE))
    body = _search(client, symbols=["AAA"])
    assert all(r["expiry"] == "2027-06-18" and r["gap_days"] == -91 for r in body["rows"])
    for failure in body["failures"]:
        assert failure["reason"] != "expiry_insufficient"
    _analyse(client)
    board = _board(client)
    for _family, row in _all_rows(board):
        assert row["expiry"] == "2027-06-18"
    entries = [e for b in board["picks"]["boards"].values() for e in b["entries"]
               if e["symbol"] == "AAA"]
    assert all((e["family_status"] or {}).get("code") != "expiry_insufficient" for e in entries)


# ---------- 排行榜不變式 ----------

def test_every_row_uses_its_stock_baseline_expiry_and_a_positive_return():
    client, storage = _app(Chain())
    _analyse(client)
    rows = list(_all_rows(_board(client)))
    assert rows
    by_symbol: dict[str, set] = {}
    for _family, row in rows:
        assert row["target_return"] > 0
        by_symbol.setdefault(row["symbol"], set()).add(row["expiry"])
    assert all(len(expiries) == 1 for expiries in by_symbol.values())   # 單腿與 Spread 同一期
    for symbol, expiries in by_symbol.items():
        sel = storage.opportunity_analyses()[symbol].result["expiry_selection"]
        assert expiries == {sel["expiry"]}
    d = client.get(f"{BOARD}/AAA", params={"family": "single-leg"}).json()
    assert d["rows"] and all(r["target_return"] > 0 for r in d["rows"])
    assert "基準到期日" in d["scope_note"] and "大於 0" in d["scope_note"]


def test_legacy_rows_are_shown_as_stored_but_need_reanalysis_and_losing_rows_stay_hidden():
    client, storage = _app(Chain())
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    fam = rec.result["families"]["single-leg"]
    template = fam["rows"][0]
    early = {**template, "expiry": "2027-08-20"}                      # 舊規則會擋的早期列
    losing = {**template, "target_return": -0.082}                   # 達標仍虧損
    legacy_families = {**rec.result["families"],
                       "single-leg": {"kept": 2, "rows": [early, losing]},
                       "vertical-spread": {"kept": 1, "rows": [losing]}}
    storage.save_opportunity_analysis(dataclasses.replace(
        rec, result={"families": legacy_families}))   # 舊結果：沒有 family_status、沒有規則版本

    board = _board(client)
    by_family = {fam: next(e for e in b["entries"] if e["symbol"] == "AAA")
                 for fam, b in board["picks"]["boards"].items()}
    assert by_family["single-leg"]["best"]["expiry"] == "2027-08-20"     # 不再被藏起來
    assert by_family["single-leg"]["status"] == oa.STATUS_NEEDS_REANALYSIS
    assert by_family["vertical-spread"]["best"] is None
    assert by_family["vertical-spread"]["family_status"]["code"] == "no_profitable_strategy"
    stored = storage.opportunity_analyses()["AAA"].result["families"]
    assert stored["single-leg"]["rows"] == [early, losing]               # 資料沒有被改寫


# ---------- 方向可解釋、不設門檻 ----------

def test_every_result_records_the_price_target_direction_and_move_it_was_computed_from():
    client, storage = _app(Chain())
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    d = rec.result["direction"]
    assert d["direction"] == "bullish" and d["target_price"] == 120.0
    assert d["spot"] == 100.0 and d["flipped"] is False
    assert d["target_move"] == pytest.approx(0.2)
    entry = next(e for e in _board(client)["picks"]["boards"]["single-leg"]["entries"]
                 if e["symbol"] == "AAA")
    assert entry["direction"]["direction"] == "bullish"


def test_a_target_only_0_03_percent_away_is_still_analysed_with_a_direction_not_screened_out():
    """沒有偷加漲跌幅門檻：目標價離現價 0.03% 照常分析、方向照常是 Call，狀態是「目標價成立
    仍無獲利策略」這種可解釋的原因（報酬 ≤ 0），不是被門檻排除，也不是「方向不明確」。"""
    client, storage = _app(Chain(spot=119.964))                     # 120 / 119.964 − 1 ≈ 0.03%
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    assert rec.status in (oa.DONE, oa.NO_CANDIDATES)                 # 有被分析、有結果紀錄
    d = rec.result["direction"]
    assert d["direction"] == "bullish" and d["target_move"] == pytest.approx(0.0003, abs=1e-5)
    codes = {s["code"] for s in rec.result["family_status"].values()}
    assert "direction_unclear" not in codes
    assert codes <= {"no_profitable_strategy", "expiry_insufficient", "no_candidates"}
    # V3.5（#495）：`families` 只放有最佳策略的類型——沒有合格策略的類型一樣是算過的。
    entry = next(e for e in _board(client)["picks"]["boards"]["single-leg"]["entries"]
                 if e["symbol"] == "AAA")
    for family, view in entry["by_family"].items():
        assert "not_computed" not in view, family


def test_a_flat_target_is_direction_unclear_not_no_candidates():
    client, storage = _app(Chain(spot=120.0))
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    assert {s["code"] for s in rec.result["family_status"].values()} == {"direction_unclear"}
    entry = next(e for e in _board(client)["picks"]["boards"]["single-leg"]["entries"]
                 if e["symbol"] == "AAA")
    assert entry["family_status"]["label"] == "方向不明確"
    # V3.5（#495）：分析過、只是沒有任何列可存——不能被當成「這一類沒算過」（畫面會寫「尚未計算」）。
    for view in entry["by_family"].values():
        assert "not_computed" not in view
        assert view["family_status"]["code"] == "direction_unclear"
    assert "not_computed" not in entry


def test_a_direction_flip_under_the_same_mean_is_flagged_and_the_stock_stays_listed():
    chain = Chain(spot=119.96)                                       # 目標價 120 > 現價：Call
    client, storage = _app(chain, consensus_refresh_policy=RefreshPolicy(
        call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000))
    _analyse(client)
    first = storage.opportunity_analyses()["AAA"]
    assert first.result["direction"]["direction"] == "bullish"

    chain.snap = dataclasses.replace(chain.snap, spot=120.04)        # 現價越過目標價：Put
    _rescan(client)                                                  # 手動刷新全部＝重新分析
    second = storage.opportunity_analyses()["AAA"]
    assert second.result["direction"]["direction"] == "bearish"
    assert second.result["direction"]["flipped"] is True             # 方向近期切換
    entry = next(e for e in _board(client)["picks"]["boards"]["single-leg"]["entries"]
                 if e["symbol"] == "AAA")
    assert entry["direction"]["flipped"] is True and entry["status"] in ("done", "no_candidates")


def test_search_and_the_background_scan_pick_the_same_best_strategy_per_family():
    """N3 等價性：手動搜尋與背景分析共用同一套選取（同一個選定到期日、同一個最佳候選）。"""
    client, storage = _app(Chain())
    searched = {r["family"]: r for r in _search(client, symbols=["AAA"])["rows"]}
    _analyse(client)
    stored = storage.opportunity_analyses()["AAA"].result["families"]
    assert set(searched) == set(stored) == set(FAMILIES)
    for family, row in searched.items():
        first = stored[family]["rows"][0]
        for key in ("subtype", "candidate_key", "legs", "expiry", "entry_cost",
                    "max_loss_per_contract", "target_return", "breakeven"):
            assert first[key] == row[key], (family, key)
