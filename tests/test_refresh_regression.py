"""V3.1-T9（#428）：刷新觸發的整合回歸——一個動作清單走完整本書，全程用 spy 計數。

- 讀取類動作（登入、開站、重新整理、切換頁面、展開明細、排序、篩選、修改機會設定、SA 改策略政策、
  修改個人策略選擇、封存／還原、編輯、讀掃描狀態）：上游請求與引擎呼叫 = 0；
- 刷新類動作：只有「新增補齊」「手動單筆」「手動全部」（以及使用者手動按的「刷新全部」掃描）會產生請求，
  而且範圍等於規則定義；
- 走完整本書之後，資料筆數不變（劇本、結果、事件、設定、自訂清單、我的關注、owners、Butterfly 歷史列）；
- 策略政策來回切換，停用的策略類型不從任何讀取端點復活，資料全程不刪。

spy 工具見 `tests/_spy.py`（#430）。
"""
import pytest

from tests._role_session import grant_role
from tests._scan_env import Env
from tests.test_strategy_policy_api import _legacy_butterfly_scenario

SCENARIO = {"symbol": "AAPL", "target_price": 120.0, "target_month": "2027-09",
            "strategies": ["vertical-spread"]}
_DEFAULT = {"mode": "default", "provider": None}


def _settings(**opportunity):
    return {"market_data": _DEFAULT, "historical_iv": _DEFAULT, "opportunity_search": opportunity}


def _warm_env(monkeypatch):
    """已有資料的環境：掃描走完（分析師資料＋選擇權分析都有）、一筆有結果的劇本、一筆舊 Butterfly 劇本。"""
    env = Env()
    env.spy.install_engine(monkeypatch)
    grant_role(env.storage, "superadmin", owner_id="solo")
    assert env.drive()[-1]["done"]
    created = env.client.post("/api/scenarios", json=SCENARIO)
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    assert env.client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).status_code == 200
    legacy = _legacy_butterfly_scenario(env.storage)
    return env, sid, legacy


def _read_actions(env, sid):
    c = env.client
    first = env.board()["picks"]["symbols"][0]
    return [
        ("登入／開站", lambda: c.get("/api/auth/status")),
        ("劇本庫清單", lambda: c.get("/api/scenarios")),
        ("展開明細", lambda: c.get(f"/api/scenarios/{sid}")),
        ("歷史結果", lambda: c.get(f"/api/scenarios/{sid}/results")),
        ("事件", lambda: c.get(f"/api/scenarios/{sid}/events")),
        ("讀設定", lambda: c.get("/api/settings")),
        ("改機會設定：排序", lambda: c.put("/api/settings", json=_settings(sort="cost"))),
        ("改個人策略選擇", lambda: c.put("/api/settings",
                                      json=_settings(strategies=["single-leg"]))),
        ("讀策略政策", lambda: c.get("/api/strategy-policy")),
        ("SA 停用一個類型", lambda: c.put("/api/superuser/strategy-policy",
                                      json={"enabled": ["single-leg"]})),
        ("SA 重新啟用", lambda: c.put("/api/superuser/strategy-policy",
                                    json={"enabled": ["single-leg", "vertical-spread"]})),
        ("機會排行榜", lambda: c.get("/api/opportunity/leaderboard")),
        ("排行榜：換類型", lambda: c.get("/api/opportunity/leaderboard",
                                      params={"families": "single-leg"})),
        ("排行榜：排序", lambda: c.get("/api/opportunity/leaderboard", params={"sort": "cost"})),
        ("排行榜：分頁", lambda: c.get("/api/opportunity/leaderboard", params={"limit": 20})),
        ("排行榜：展開明細", lambda: c.get(f"/api/opportunity/leaderboard/{first}",
                                        params={"family": "single-leg"})),
        ("掃描狀態", lambda: c.get("/api/opportunity/scan")),
        ("我的關注清單", lambda: c.get("/api/opportunity/watchlist")),
        ("共識清單", lambda: c.get("/api/opportunity/consensus")),
        ("共識更新狀態", lambda: c.get("/api/opportunity/consensus/status")),
        ("共識明細", lambda: c.get(f"/api/opportunity/consensus-detail/{first}")),
        ("使用量", lambda: c.get("/api/me/usage-summary")),
        ("封存", lambda: c.post(f"/api/scenarios/{sid}/archive")),
        ("還原", lambda: c.post(f"/api/scenarios/{sid}/restore")),
    ]


def test_the_full_read_only_action_list_makes_zero_upstream_requests_and_engine_calls(monkeypatch):
    env, sid, _ = _warm_env(monkeypatch)
    actions = _read_actions(env, sid)
    for _ in range(2):                                   # 重新整理＝再做一次同一份清單
        for name, act in actions:
            with env.spy.window() as w:
                r = act()
            assert r.status_code in (200, 201, 204), (name, r.status_code, r.text)
            assert w.total == 0, (name, dict(w.chain), dict(w.analyst), dict(w.engine))


def test_editing_a_scenario_that_has_a_result_does_not_refetch_or_reanalyse(monkeypatch):
    env, sid, _ = _warm_env(monkeypatch)
    body = {"target_price": 125.0, "target_month": "2027-09", "notes": "x", "best_price": None,
            "worst_price": None, "strategies": ["vertical-spread"]}
    with env.spy.window() as w:
        assert env.client.patch(f"/api/scenarios/{sid}", json=body).status_code == 200
    assert w.total == 0, (dict(w.chain), dict(w.engine))


def test_only_the_three_refresh_sources_reach_upstream_and_only_for_their_scope(monkeypatch):
    env = Env()
    env.spy.install_engine(monkeypatch)
    grant_role(env.storage, "superadmin", owner_id="solo")
    # (1) 新增補齊：只有這一檔（分析師資料與選擇權各一次）
    with env.spy.window() as w:
        assert env.client.post("/api/opportunity/watchlist", json={"symbol": "NVDA"}).status_code == 201
    assert w.symbols() == {"NVDA"}
    assert w.chain["NVDA"] == 1 and w.analyst["NVDA"] == 1 and w.engine["NVDA"] == 1
    # (2) 手動單筆：只有這個劇本的標的
    sid = env.client.post("/api/scenarios", json=SCENARIO).json()["id"]
    with env.spy.window() as w:
        assert env.client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).status_code == 200
    assert w.symbols() == {"AAPL"} and w.chain["AAPL"] == 1
    # (3) 手動全部（劇本庫）：只有劇本庫裡的標的，新增的關注 NVDA 不在內
    with env.spy.window() as w:
        assert env.client.post("/api/scenarios/refresh-run",
                               json={"scenario_ids": [sid]}).status_code == 200
    assert w.symbols() == {"AAPL"}
    # (4) 機會頁「刷新全部」：使用者手動按，才會掃（範圍＝凍結名單，每檔至多一次鏈抓取）
    with env.spy.window() as w:
        assert env.drive()[-1]["done"]
    assert w.chain and set(w.chain) <= set(env.targets()) | {"NVDA"}
    assert max(w.chain.values()) == 1


def test_the_regression_walk_leaves_every_data_count_unchanged(monkeypatch):
    env, sid, legacy = _warm_env(monkeypatch)
    storage = env.storage

    def counts():
        scenarios = storage.list_scenarios(owner="solo", include_archived=True) \
            if "include_archived" in storage.list_scenarios.__code__.co_varnames \
            else storage.list_scenarios(owner="solo")
        return {
            "scenarios": len(scenarios),
            "results": sum(1 for s in scenarios if storage.latest_result(s.id, owner="solo")),
            "events": len(storage.list_events(scenario_id=sid, owner="solo")),
            "analyses": len(storage.opportunity_analyses()),
            "owners": len(storage.list_owners()),
            "settings": storage.get_settings(owner="solo") is not None,
            "butterfly_rows": sum(1 for s in scenarios if "butterfly" in s.strategies),
        }

    before = counts()
    for name, act in _read_actions(env, sid):
        assert act().status_code in (200, 201, 204), name
    after = counts()
    assert after.pop("events") >= before.pop("events")      # 封存／還原會「新增」事件；事件只增不減
    assert after == before
    assert before["butterfly_rows"] == 1 and storage.get_scenario(legacy.id, owner="solo")


def test_switching_the_policy_back_and_forth_never_resurrects_a_disabled_family(monkeypatch):
    env, sid, _ = _warm_env(monkeypatch)
    c = env.client
    analyses_before = len(env.storage.opportunity_analyses())
    assert c.put("/api/superuser/strategy-policy", json={"enabled": ["single-leg"]}).status_code == 200
    refused = c.get("/api/opportunity/leaderboard",
                    params={"families": "single-leg,vertical-spread"})
    assert refused.status_code == 422 and "vertical-spread" in refused.text   # 不能被請求復活
    board = c.get("/api/opportunity/leaderboard").json()
    assert board["families"] == ["single-leg"]
    assert set(board["picks"]["boards"]) == {"single-leg"}
    assert set(board["watch"]["boards"]) <= {"single-leg"}
    first = board["picks"]["symbols"][0]
    detail = c.get(f"/api/opportunity/leaderboard/{first}", params={"family": "vertical-spread"})
    assert detail.status_code in (400, 404, 422)                        # 停用類型的明細也讀不到
    # 資料沒有被刪：重新啟用後，已保存的結果原樣回來（沒有任何重算）
    with env.spy.window() as w:
        assert c.put("/api/superuser/strategy-policy",
                     json={"enabled": ["single-leg", "vertical-spread"]}).status_code == 200
        back = c.get("/api/opportunity/leaderboard").json()
    assert w.total == 0
    assert set(back["picks"]["boards"]) == {"single-leg", "vertical-spread"}
    assert len(env.storage.opportunity_analyses()) == analyses_before
