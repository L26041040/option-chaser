"""機會頁「我的關注」（V3-02／#411）。

釘住（#411 票面＋規格修訂）：
- 與 `opportunity_search` 的自訂清單是兩個不同功能：各自新增、移除，互不影響。
- 每人各自一份；每人上限 30 檔；全站每日更新範圍上限不被突破。
- 代號格式檢查、股份類別統一；冪等。
- 加入後進每日更新範圍；從沒抓過的在公平輪替中排最前面。
- 多人關注同一檔只抓一次；從所有人清單移除後退出更新範圍，資料不刪。
- 不受共識門檻限制；上游沒資料的照實顯示、不擋其他股票。
- 只限 SU／SA。
"""
from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from api_app import consensus_cache, watchlist
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from tests._role_session import grant_role
from tests._refresh_pass import cron

FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CRON = {"Authorization": "Bearer test-secret"}
WATCH = "/api/opportunity/watchlist"
_DEFAULT = {"mode": "default", "provider": None}


class Owners:
    """切換「目前是誰」：同一個 app、同一份儲存，模擬兩位使用者。"""

    def __init__(self):
        self.current = "alice"

    def __call__(self):
        return self.current


class CountingSource:
    def __init__(self, inner):
        self.inner, self.name, self.is_fixture = inner, inner.name, inner.is_fixture
        self.calls: list[str] = []

    def fetch(self, symbol, today):
        self.calls.append(symbol)
        return self.inner.fetch(symbol, today)


def _app(storage=None, *, source=None, owners=None, roles=("alice", "bob"),
         role="superuser", **kw):
    storage = storage or MemoryStorage()
    owners = owners or Owners()
    for owner in roles:
        grant_role(storage, role, owner_id=owner)
    client = TestClient(create_app(identity_resolver=owners, storage=storage,
                                   analyst_source=source, cron_secret="test-secret", **kw))
    return client, storage, owners


def _add(client, symbol, status=201):
    r = client.post(WATCH, json={"symbol": symbol})
    assert r.status_code == status, r.text
    return r.json()


def _symbols(body):
    return [i["symbol"] for i in body["items"]]


def test_add_list_remove_round_trip_and_is_idempotent():
    client, _, _ = _app()
    assert client.get(WATCH).json()["items"] == []
    _add(client, "NVDA")
    _add(client, "MSFT")
    body = _add(client, "NVDA", status=200)            # 已在清單：冪等
    assert _symbols(body) == ["NVDA", "MSFT"]          # 依加入順序
    nvda = body["items"][0]
    assert nvda["name"] == "Nvidia" and nvda["in_sp500"] is True
    assert nvda["added_at"]
    assert body["limit"] == watchlist.PER_OWNER_CAP == 30
    r = client.delete(f"{WATCH}/NVDA")
    assert r.status_code == 200 and _symbols(r.json()) == ["MSFT"]
    assert client.delete(f"{WATCH}/NVDA").status_code == 200   # 冪等


def test_each_owner_has_a_separate_list():
    client, _, owners = _app()
    _add(client, "NVDA")
    owners.current = "bob"
    assert client.get(WATCH).json()["items"] == []
    _add(client, "AAPL")
    assert client.delete(f"{WATCH}/NVDA").status_code == 200   # 改不到 alice 的
    owners.current = "alice"
    assert _symbols(client.get(WATCH).json()) == ["NVDA"]


def test_list_survives_a_fresh_app_on_the_same_storage():
    storage = MemoryStorage()
    client, _, _ = _app(storage)
    _add(client, "NVDA")
    again, _, _ = _app(storage)                       # 等同後端重啟
    assert _symbols(again.get(WATCH).json()) == ["NVDA"]


def test_invalid_symbols_are_rejected_and_share_classes_are_normalized():
    client, _, _ = _app()
    for bad in ("", "nv da", "TOOLONGTICKER1", "12$"):
        r = client.post(WATCH, json={"symbol": bad})
        assert r.status_code in (400, 422), (bad, r.text)
    r = client.post(WATCH, json={"symbol": "nv da"})
    assert r.json()["detail"]["code"] == "invalid_symbol"
    assert "不是有效的美股代碼" in r.json()["detail"]["message"]
    for raw in ("brk/b", "BRK-B", " brk.b "):
        body = client.post(WATCH, json={"symbol": raw}).json()
        assert _symbols(body) == ["BRK.B"]


def test_symbols_outside_the_sp500_can_be_added():
    client, _, _ = _app()
    item = _add(client, "NVO")["items"][0]
    assert item["in_sp500"] is False and item["name"] is None


def test_owner_cap_is_enforced_with_a_clear_message():
    client, _, _ = _app()
    for i in range(watchlist.PER_OWNER_CAP):
        _add(client, f"Z{chr(65 + i // 26)}{chr(65 + i % 26)}")
    r = client.post(WATCH, json={"symbol": "NVDA"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "owner_cap"
    assert "最多 30 檔" in r.json()["detail"]["message"]


def test_global_cap_keeps_the_refresh_scope_within_its_limit():
    """全站更新範圍（S&P 500＋自訂清單＋關注）已滿時，不在範圍裡的新股票加不
    進來；已在範圍裡的（例如成分股）照樣可以加。"""
    client, storage, _ = _app(consensus_refresh_symbol_cap=505)
    _add(client, "ZZA")
    _add(client, "ZZB")                                  # 503＋2＝505，剛好滿
    r = client.post(WATCH, json={"symbol": "ZZC"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "global_cap"
    _add(client, "AAPL")                                 # 成分股：不增加總數
    assert len(consensus_cache.full_refresh_universe(storage)) == 505


def test_watchlist_and_custom_list_are_independent():
    client, storage, _ = _app()
    r = client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom", "custom_symbols": ["AMD"]}})
    assert r.status_code == 200, r.text
    _add(client, "NVDA")
    _add(client, "AMD")                                 # 兩份清單可以有同一檔
    client.delete(f"{WATCH}/AMD")
    settings = client.get("/api/settings").json()["opportunity_search"]
    assert settings["custom_symbols"] == ["AMD"]        # 自訂清單不受影響
    # 改設定（含自訂清單）不會動到關注。
    client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"custom_symbols": ["AMD", "INTC"]}})
    assert _symbols(client.get(WATCH).json()) == ["NVDA"]


def test_watched_symbols_join_the_refresh_scope_and_are_filled_when_added():
    """其他每一檔昨天都嘗試過時，新加入的關注股票（從沒抓過）在加入當下就只補它自己
    一檔（V3.1-T0／#430）；之後的整輪核心不會再重抓它（今天已成功）。"""
    from datetime import timedelta

    from api_app.storage import ConsensusRefreshState
    source = CountingSource(FixtureAnalystSource(FIXTURE))
    client, storage, _ = _app(source=source, cron_run_budget=timedelta(0))
    for symbol in consensus_cache.refresh_universe(storage):
        storage.save_consensus_refresh_state(ConsensusRefreshState(
            symbol=symbol, source=source.name, attempted_day="2026-09-27",
            attempted_at="2026-09-27T15:00:00Z", error=None))
    added = client.post(WATCH, json={"symbol": "ZZQ"})
    assert added.status_code == 201
    assert "ZZQ" in consensus_cache.refresh_universe(storage)
    assert source.calls == ["ZZQ"]                     # 只補它自己，其他 0 次
    assert added.json()["auto_fill"]["analyst"]["status"] in ("done", "failed")
    r = cron(client)                                   # 整輪核心：下一檔是別人，不是 ZZQ
    assert r.status_code == 200, r.text
    assert source.calls.count("ZZQ") == 1


def test_a_symbol_watched_by_two_owners_is_fetched_once():
    source = CountingSource(FixtureAnalystSource(FIXTURE))
    client, storage, owners = _app(source=source)
    _add(client, "AAA")                                 # 第一位加入：補齊（抓一次）
    owners.current = "bob"
    again = client.post(WATCH, json={"symbol": "AAA"})  # 第二位加入同一檔：已有資料，0 請求
    assert again.status_code == 201
    assert again.json()["auto_fill"]["analyst"]["status"] == "had"
    assert consensus_cache.refresh_universe(storage).count("AAA") == 1
    r = client.post("/api/opportunity/consensus/update", json={"symbols": ["AAA"]})
    assert r.status_code == 409                         # 今天已成功：不重抓
    assert source.calls.count("AAA") == 1


def test_removing_from_every_list_leaves_the_scope_but_keeps_the_data():
    source = CountingSource(FixtureAnalystSource(FIXTURE))
    client, storage, _ = _app(source=source)
    _add(client, "AAA")
    client.post("/api/opportunity/consensus/update", json={"symbols": ["AAA"]})
    client.delete(f"{WATCH}/AAA")
    assert "AAA" not in consensus_cache.refresh_universe(storage)
    assert "AAA" in storage.latest_consensus_snapshots(["AAA"], source=source.name)


def test_watch_items_show_consensus_regardless_of_the_gate_and_failures_are_explicit():
    source = CountingSource(FixtureAnalystSource(FIXTURE))
    client, _, _ = _app(source=source)
    for symbol in ("AAA", "GGG", "NVDA"):
        _add(client, symbol)
    client.post("/api/opportunity/consensus/update", json={"symbols": ["AAA", "GGG"]})
    items = {i["symbol"]: i for i in client.get(WATCH).json()["items"]}
    assert set(items) == {"AAA", "GGG", "NVDA"}         # 門檻不影響是否列出
    assert items["AAA"]["consensus"]["status"] == "ok"
    assert items["GGG"]["consensus"]["status"] == "source_error"   # 上游失敗照實說
    assert items["NVDA"]["consensus"]["status"] == "no_data"       # 還沒抓
    assert all(i["in_refresh_scope"] for i in items.values())


def test_watchlist_without_a_source_still_lists_and_says_unconfigured():
    client, _, _ = _app(source=None)
    body = _add(client, "NVDA")
    assert body["source"]["configured"] is False
    assert body["items"][0]["consensus"] is None


def test_only_privileged_owners_count_and_normal_users_are_refused():
    client, storage, owners = _app(roles=())
    assert client.get(WATCH).status_code == 403
    assert client.post(WATCH, json={"symbol": "NVDA"}).status_code == 403
    assert client.delete(f"{WATCH}/NVDA").status_code == 403
    assert storage.opportunity_watch_symbols() == {}


def test_a_demoted_owner_s_watchlist_leaves_the_scope():
    client, storage, _ = _app(roles=("alice",))
    _add(client, "ZZA")
    assert "ZZA" in storage.opportunity_watch_symbols()
    grant_role(storage, "normal", owner_id="alice")
    assert "ZZA" not in storage.opportunity_watch_symbols()


def test_suggest_matches_symbol_or_company_name():
    client, _, _ = _app()
    by_symbol = client.get(f"{WATCH}/suggest", params={"q": "nvd"}).json()["items"]
    assert by_symbol[0] == {"symbol": "NVDA", "name": "Nvidia", "in_sp500": True}
    by_name = client.get(f"{WATCH}/suggest", params={"q": "apple"}).json()["items"]
    assert by_name[0]["symbol"] == "AAPL"
    assert client.get(f"{WATCH}/suggest", params={"q": ""}).json()["items"] == []
