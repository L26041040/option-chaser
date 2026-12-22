"""機會頁排行榜（V3-04／#413）。

釘住（#413 票面＋規格修訂）：
- 只讀背景分析存好的結果：上游 0 次。
- 我的關注與系統推薦兩區；每個勾選的策略類型一張獨立排行榜，不混排。
- 同一張排行榜同一檔只出現一次（最佳策略）；名次與既有搜尋對該類型的排序相同。
- 次要排序（成本最低、最大損失最小）保留。
- 展開回傳引擎保留的其他合格候選（`kept`／`shown`），不稱為「全部策略」。
- 狀態區分；兩位使用者的關注互不可見；存成劇本的參數只含該列的類型。
"""
from __future__ import annotations

import dataclasses
import sys

import pytest
from fastapi.testclient import TestClient

from api_app import opportunity_analysis as oa
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser import service
from option_chaser.data.snapshot import load_snapshot
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import load_long_dated
from tests._role_session import grant_role
from tests.conftest import _ORIGINAL_NY_TODAY, _frozen_ny_today
from tests._refresh_pass import cron
from tests._universe import set_custom_universe

ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
FIXTURE_SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
# V3.1（#421）：Butterfly 全站停用——排行榜只剩全域政策啟用的兩個家族。
ALL = ["single-leg", "vertical-spread"]
CRON = {"Authorization": "Bearer test-secret"}
BOARD = "/api/opportunity/leaderboard"
_DEFAULT = {"mode": "default", "provider": None}


class Who:
    def __init__(self):
        self.current = "solo"

    def __call__(self):
        return self.current


class CountingFetch:
    def __init__(self):
        self.snap = load_long_dated(CHAIN_FIXTURE)
        self.calls: list[str] = []

    def __call__(self, symbol):
        self.calls.append(symbol)
        return self.snap


def _app(owners=("solo", "bob"), policy=None):
    storage = MemoryStorage()
    for o in owners:
        grant_role(storage, "superuser", owner_id=o)
    who = Who()
    fetch = CountingFetch()
    client = TestClient(create_app(
        identity_resolver=who, storage=storage,
        analyst_source=FixtureAnalystSource(ANALYST_FIXTURE), cron_secret="test-secret",
        fetch=fetch, rate_loader=_sample_rate_loader,
        dividend_loader=_sample_dividend_loader,
        **({"opportunity_analysis_policy": policy} if policy else {})))
    return client, storage, fetch, who


def _ready(client, watch=("DDD",)):
    set_custom_universe(client, FIXTURE_SYMBOLS)
    for s in watch:
        assert client.post("/api/opportunity/watchlist", json={"symbol": s}).status_code == 201
    for _ in range(10):
        body = cron(client).json()
        if "option_analysis" in body and body["option_analysis"]["processed"] == []:
            break


def _board(client, **params):
    r = client.get(BOARD, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_reading_the_leaderboard_never_hits_upstream():
    client, _, fetch, _ = _app()
    _ready(client)
    before = len(fetch.calls)
    _board(client)
    client.get(f"{BOARD}/AAA", params={"family": "vertical-spread"})
    assert len(fetch.calls) == before


def test_sorting_the_leaderboard_never_recalculates_strategies(monkeypatch):
    """#495：切換排序類型／指標／方向只讀已保存的結果——引擎 0 次、上游 0 次。"""
    engine_calls: list[str] = []
    real = service.run_with_snapshot

    def counted(*args, **kwargs):
        engine_calls.append("run")
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "run_with_snapshot", counted)
    client, _, fetch, _ = _app()
    _ready(client)
    assert engine_calls                       # 對照組：背景分析確實經過這個入口
    computed, fetched = len(engine_calls), len(fetch.calls)

    for family in ("single-leg", "vertical-spread"):
        for sort in ("return", "cost", "max_loss"):
            for direction in ("asc", "desc"):
                _board(client, families=family, sort=sort, direction=direction)
        assert client.get(f"{BOARD}/AAA", params={"family": family}).status_code == 200

    assert (len(engine_calls), len(fetch.calls)) == (computed, fetched)


def test_two_sections_and_one_board_per_selected_family():
    client, _, _, _ = _app()
    _ready(client)
    body = _board(client, families="single-leg,vertical-spread")
    assert body["families"] == ["single-leg", "vertical-spread"]
    assert set(body["watch"]["boards"]) == {"single-leg", "vertical-spread"}
    assert set(body["picks"]["boards"]) == {"single-leg", "vertical-spread"}
    assert body["watch"]["symbols"] == ["DDD"]                 # 不受門檻限制
    assert "DDD" not in body["picks"]["symbols"]               # 推薦只看門檻
    for section in ("watch", "picks"):
        for family, board in body[section]["boards"].items():
            for e in board["entries"]:
                assert e["best"] is None or e["best"]["family"] == family   # 不混排
            symbols = [e["symbol"] for e in board["entries"]]
            assert len(symbols) == len(set(symbols))                         # 一檔一列


def _search_all(client, sort):
    """手動搜尋一次一檔、依 `remaining` 續跑到完，再用同一個排序鍵排。"""
    from api_app.opportunity_search import sort_rows
    rows, body = [], client.post("/api/opportunity/search", json={"sort": sort}).json()
    rows.extend(body["rows"])
    while body["remaining"]:
        body = client.post("/api/opportunity/search",
                           json={"sort": sort, "symbols": body["remaining"]}).json()
        rows.extend(body["rows"])
    return sort_rows(rows, sort)


def test_board_order_equals_the_existing_search_order_per_family():
    client, _, _, _ = _app()
    _ready(client, watch=())
    for sort in ("return", "cost", "max_loss"):
        body = _board(client, families=",".join(ALL), sort=sort)
        searched = _search_all(client, sort)
        assert len({r["symbol"] for r in searched}) == 2
        for family in ALL:
            board = [e["best"]["symbol"] for e in body["picks"]["boards"][family]["entries"]
                     if e["best"] is not None]
            expected = [r["symbol"] for r in searched if r["family"] == family]
            assert board == expected, (sort, family)


def test_watch_and_picks_cross_mark_each_other_and_owners_are_isolated():
    client, _, _, who = _app()
    _ready(client, watch=("AAA",))
    body = _board(client)
    watch_entry = body["watch"]["boards"]["vertical-spread"]["entries"][0]
    assert watch_entry["symbol"] == "AAA"
    assert watch_entry["other_section"]["picks_rank"]["vertical-spread"] >= 1
    pick = next(e for e in body["picks"]["boards"]["vertical-spread"]["entries"]
                if e["symbol"] == "AAA")
    assert pick["other_section"] == {"watched": True}
    who.current = "bob"
    assert _board(client)["watch"]["symbols"] == []


def test_detail_lists_the_engine_kept_candidates_and_says_so():
    client, _, _, _ = _app()
    _ready(client)
    r = client.get(f"{BOARD}/AAA", params={"family": "vertical-spread"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kept"] >= d["shown"] == len(d["rows"]) >= 1
    assert "已分析" in d["scope_note"] and "基準到期日" in d["scope_note"]
    assert "全部" not in d["scope_note"]
    returns = [row["target_return"] for row in d["rows"]]
    assert returns == sorted(returns, reverse=True)
    assert d["consensus"]["n_analysts"] >= 1
    assert client.get(f"{BOARD}/AAA", params={"family": "nope"}).status_code == 400


def test_save_params_carry_only_that_row_s_family():
    client, _, _, _ = _app()
    _ready(client)
    for family, board in _board(client)["picks"]["boards"].items():
        for e in board["entries"]:
            if e["best"]:
                assert e["best"]["scenario"]["strategies"] == [family]


# ---------- V3.5 #495：同一列帶兩類、依排序鍵那一類排序 ----------


@pytest.fixture(scope="module")
def analysed():
    """分析一次（每檔約十秒），下面的唯讀測試共用。模組層級的 fixture 早於 conftest 的函式層級時鐘
    凍結，所以自己凍結同一個 `ny_today()`（比照 `test_save_as_scenario_origin.py`）。"""
    with pytest.MonkeyPatch.context() as mp:
        for module in list(sys.modules.values()):
            if getattr(module, "ny_today", None) is _ORIGINAL_NY_TODAY:
                mp.setattr(module, "ny_today", _frozen_ny_today)
        client, _, fetch, _ = _app()
        _ready(client, watch=("DDD", "EEE"))
        yield client, fetch


def test_every_row_carries_both_families_from_the_same_record(analysed):
    client, _ = analysed
    both = {f: _board(client, families=f) for f in ALL}
    for sort_family, body in both.items():
        for section in ("watch", "picks"):
            for e in body[section]["boards"][sort_family]["entries"]:
                assert set(e["by_family"]) == set(ALL)
                assert e["by_family"][sort_family]["best"] == e["best"]
                for other in ALL:
                    theirs = next(x for x in both[other][section]["boards"][other]["entries"]
                                  if x["symbol"] == e["symbol"])
                    for key in ("best", "result_state", "family_status", "kept",
                                "valid_completion"):
                        assert e["by_family"][other][key] == theirs[key], (e["symbol"], other, key)


def _picks(client, family, **params):
    return _board(client, families=family, **params)["picks"]["boards"][family]["entries"]


@pytest.mark.parametrize("sort,natural,value", [
    ("return", "desc", "target_return"),
    ("cost", "asc", "entry_cost"),
    ("max_loss", "asc", "max_loss_per_contract"),
])
def test_direction_reorders_the_whole_population_and_missing_stays_last(
        analysed, sort, natural, value):
    client, _ = analysed
    for family in ALL:
        body = _board(client, families=family, sort=sort)
        assert body["direction"] == natural
        for direction, reverse in (("desc", True), ("asc", False)):
            entries = _picks(client, family, sort=sort, direction=direction)
            ranked = [e["best"][value] for e in entries if e["rank_eligible"]]
            assert len(ranked) >= 2 and len(set(ranked)) >= 2
            assert ranked == sorted(ranked, reverse=reverse)
            flags = [e["rank_eligible"] for e in entries]
            assert flags == sorted(flags, reverse=True)          # 缺失值在兩個方向都排最後
            # 分頁是完整排序後的切片，不是只排那一頁。
            for offset in range(len(entries)):
                page = _picks(client, family, sort=sort, direction=direction,
                              offset=offset, limit=1)
                assert [e["symbol"] for e in page] == [entries[offset]["symbol"]]
    assert client.get(BOARD, params={"direction": "up"}).status_code == 400


def test_detail_carries_the_other_candidates_of_both_families(analysed):
    client, fetch = analysed
    before = len(fetch.calls)
    per = {f: client.get(f"{BOARD}/AAA", params={"family": f}).json() for f in ALL}
    for f in ALL:
        assert set(per[f]["by_family"]) == set(ALL)
        for other in ALL:
            block = per[f]["by_family"][other]
            assert block["rows"] == per[other]["rows"]
            assert block["kept"] == per[other]["kept"]
            assert block["family_status"] == per[other]["family_status"]
    assert len(fetch.calls) == before


def test_statuses_are_reported_and_changed_inputs_are_flagged():
    client, storage, _, _ = _app()
    _ready(client)
    rec = storage.opportunity_analyses()["AAA"]

    def aaa():
        body = _board(client)
        return next(e for e in body["picks"]["boards"]["vertical-spread"]["entries"]
                    if e["symbol"] == "AAA"), body

    # 美東日期換了：不再因此變「過期」（V3.1-T2／#423）——沒有任何自動動作會因為過期而重算。
    storage.save_opportunity_analysis(dataclasses.replace(rec, trading_day="2026-01-02"))
    entry, body = aaa()
    assert entry["status"] == oa.STATUS_DONE and entry["best"] and entry["valid_completion"]
    assert "stale" not in entry
    # 算這份結果時的平均目標價和現在不同 → 待重新分析（舊結果仍在）。
    storage.save_opportunity_analysis(dataclasses.replace(rec, target_price=rec.target_price + 5))
    entry, body = aaa()
    assert entry["status"] == oa.STATUS_NEEDS_REANALYSIS and entry["best"] is not None
    assert entry["valid_completion"] is False
    # 推薦裡還沒算過的股票排在有結果的後面，狀態是計算中。
    statuses = {e["status"] for b in body["picks"]["boards"].values() for e in b["entries"]}
    assert statuses <= {oa.STATUS_DONE, oa.STATUS_NEEDS_REANALYSIS, oa.STATUS_QUEUED,
                        oa.STATUS_NO_CANDIDATES, oa.STATUS_FAILED, oa.STATUS_UNAVAILABLE,
                        oa.STATUS_QUOTE_INSUFFICIENT}


def test_a_family_that_was_never_computed_says_so():
    """舊結果缺少某一類（也沒記當時啟用哪些類型）：照實標「沒算過」，不冒充「沒有合格策略」。"""
    client, storage, _, _ = _app()
    _ready(client)
    rec = storage.opportunity_analyses()["AAA"]
    old = {k: v for k, v in rec.result.items() if k not in ("enabled_families", "family_status")}
    old["families"] = {"vertical-spread": rec.result["families"]["vertical-spread"]}
    storage.save_opportunity_analysis(dataclasses.replace(rec, result=old))
    entry = next(e for e in _picks(client, "vertical-spread") if e["symbol"] == "AAA")
    assert entry["by_family"]["single-leg"]["best"] is None
    assert entry["by_family"]["single-leg"]["not_computed"] is True
    assert "not_computed" not in entry["by_family"]["vertical-spread"]
    assert "not_computed" not in entry
    other = next(e for e in _picks(client, "single-leg") if e["symbol"] == "AAA")
    assert other["not_computed"] is True and other["best"] is None


def test_pagination_applies_to_picks_only_and_bad_inputs_are_400():
    client, _, _, _ = _app()
    _ready(client)
    body = _board(client, limit=1)
    for board in body["picks"]["boards"].values():
        assert len(board["entries"]) <= 1 and board["limit"] == 1
    assert client.get(BOARD, params={"families": "single_leg"}).status_code == 400
    assert client.get(BOARD, params={"sort": "probability"}).status_code == 400


def test_normal_users_are_refused():
    client, _, _, _ = _app(owners=())
    assert client.get(BOARD).status_code == 403
    assert client.get(f"{BOARD}/AAA", params={"family": "vertical-spread"}).status_code == 403


def test_leaderboard_samples_match_the_live_responses():
    """`contracts/opportunity_leaderboard*_sample.json` 是前端 mock 的唯一來源；
    後端改了回應沒重產樣本，這條先紅。"""
    import json
    from pathlib import Path

    from scripts.gen_opportunity_leaderboard_sample import build_samples
    board, detail = build_samples()
    assert board == json.loads(Path("contracts/opportunity_leaderboard_sample.json")
                               .read_text(encoding="utf-8")), \
        "請跑 scripts/gen_opportunity_leaderboard_sample.py 重產樣本"
    assert detail == json.loads(Path("contracts/opportunity_leaderboard_detail_sample.json")
                                .read_text(encoding="utf-8"))


def test_personal_scope_stocks_are_analysed_too_and_detail_names_the_analyst_source():
    """V3.1-T8（#425）：沒有「個人門檻額外股票每次最多 5 檔」的額度了——只因個人掃描範圍／門檻入選的
    股票（測試資料不在 S&P 500，所以 AAA、EEE 都屬於個人範圍）和系統推薦、我的關注一樣**全部都分析**，
    沒有任何一檔被留成「待計算」等額度。"""
    client, _, _, _ = _app()
    _ready(client, watch=("BBB",))
    body = _board(client)
    assert body["picks"]["symbols"] == ["AAA", "EEE"]
    for family, board in body["picks"]["boards"].items():
        statuses = {e["status"] for e in board["entries"]}
        assert statuses <= {oa.STATUS_DONE, oa.STATUS_NO_CANDIDATES}, (family, statuses)
    for board in body["watch"]["boards"].values():
        assert all(e["status"] != oa.STATUS_PENDING for e in board["entries"])

    d = client.get(f"{BOARD}/AAA", params={"family": "vertical-spread"}).json()
    assert d["analyst_source"] == {"configured": True, "name": "fixture", "is_fixture": True}


def test_expanding_shows_the_first_level_consensus_detail_from_the_published_version():
    """V3.1-T16（#437）：展開第一層直接帶個別券商、每月序列、範圍、近 90 天、Yahoo 對照與 PR 門檻線，
    與排行榜同一個已發布版本；展開 0 次上游請求。"""
    client, storage, fetch, _ = _app()
    _ready(client)
    board = _board(client)
    entry = next(e for e in board["picks"]["boards"]["vertical-spread"]["entries"]
                 if e["symbol"] == "AAA")
    before = len(fetch.calls)
    d = client.get(f"{BOARD}/AAA", params={"family": "vertical-spread"}).json()
    assert len(fetch.calls) == before
    cd = d["consensus_detail"]
    assert cd["item"]["snapshot_id"] == entry["consensus"]["snapshot_id"]
    assert cd["detail_available"] is True and cd["effective"] and cd["series"]
    assert set(cd) >= {"range", "fresh", "cross_check", "pr_threshold", "thresholds"}


# ---------- V3.3-C（#449）：每一列的精簡 Trend Chart 隨排行榜同一次回應批次帶回 ----------

def _detail_of(client, symbol, family="vertical-spread"):
    return client.get(f"{BOARD}/{symbol}", params={"family": family}).json()


def test_the_leaderboard_batches_the_row_trend_charts_for_the_current_page_only():
    client, _, _, _ = _app()
    _ready(client, watch=("DDD",))
    full = _board(client, limit=100)
    page = _board(client, limit=1)
    pick_syms = {e["symbol"] for b in page["picks"]["boards"].values() for e in b["entries"]}
    watch_syms = {e["symbol"] for b in page["watch"]["boards"].values() for e in b["entries"]}
    assert set(page["trends"]) <= pick_syms | watch_syms          # 只有目前分頁顯示的列（不預載全部）
    assert set(page["trends"]) == {s for s in pick_syms | watch_syms
                                   if any(e["symbol"] == s and e["consensus"]["snapshot_id"]
                                          for b in [*page["picks"]["boards"].values(),
                                                    *page["watch"]["boards"].values()]
                                          for e in b["entries"])}
    assert len(page["trends"]) < len(full["trends"]) or len(full["trends"]) <= 2


def test_each_row_trend_is_bound_to_the_rows_published_consensus_version():
    client, _, _, _ = _app()
    _ready(client)
    body = _board(client, limit=100)
    entries = [e for b in body["picks"]["boards"].values() for e in b["entries"]]
    assert body["trends"] and entries
    for e in entries:
        t = body["trends"].get(e["symbol"])
        if e["published_snapshot_id"] is None:
            assert t is None
            continue
        assert t is not None and t["snapshot_id"] == e["published_snapshot_id"]
        assert t["current"]["dispersion"] == e["consensus"]["dispersion"]


def test_the_row_trend_numbers_equal_the_expanded_detail_point_for_point():
    """精簡版不改任何數值：序列、目前分歧率、PR 門檻線都與展開明細（同一個已發布版本）逐點相同。"""
    client, _, _, _ = _app()
    _ready(client)
    body = _board(client, limit=100)
    checked = 0
    for symbol, t in body["trends"].items():
        cd = _detail_of(client, symbol)["consensus_detail"]
        if not cd["detail_available"]:
            continue
        assert [(p["on"], p["dispersion"], p["qualified"]) for p in cd["series"]] == \
               [(p["on"], p["dispersion"], p["qualified"]) for p in t["series"]]
        assert t["pr_threshold"] == cd["pr_threshold"]
        assert t["valid_months"] == cd["qualified_points"]
        checked += 1
    assert checked >= 1


def test_the_leaderboard_with_trends_reads_the_database_only_and_in_one_batch(monkeypatch):
    client, storage, fetch, _ = _app()
    _ready(client)
    singles, batches = [], []
    real_one, real_many = storage.get_consensus_detail_by_id, storage.consensus_details_by_ids
    monkeypatch.setattr(storage, "get_consensus_detail_by_id",
                        lambda *a, **k: singles.append(a) or real_one(*a, **k))
    monkeypatch.setattr(storage, "consensus_details_by_ids",
                        lambda *a, **k: batches.append(a) or real_many(*a, **k))
    fetch.calls.clear()
    body = _board(client, limit=100)
    assert body["trends"]
    assert singles == []                       # 不是每檔一個查詢
    assert len(batches) == 1                   # 一次批次讀
    assert fetch.calls == []                   # 0 次上游（選擇權鏈）
