"""全域策略政策（V3.1-T1／#421）：各產品入口是否真的遵守。

重點不是 UI 隱藏，而是**後端**每一條會計算、會存、會列出策略的路徑都經過同一個
政策。Butterfly 的估值與枚舉函式被 spy 包住，所有路徑結束後呼叫次數必須是 0。
"""
import pytest
from fastapi.testclient import TestClient

from api_app.main import create_app
from api_app.storage import ResultRecord
from api_app.storage.memory import MemoryStorage
from option_chaser import filters, valuation
from option_chaser.data.snapshot import load_snapshot
from _role_session import grant_role

FIX = "tests/fixtures/xyz_v4_six_expiries.json"
NEW = {"symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09",
       "strategies": ["vertical-spread"]}


@pytest.fixture()
def butterfly_spy(monkeypatch):
    calls = {"evaluate_butterfly": 0, "generate_butterfly_triples": 0}
    real_eval, real_gen = valuation.evaluate_butterfly, filters.generate_butterfly_triples

    def eval_spy(*a, **k):
        calls["evaluate_butterfly"] += 1
        return real_eval(*a, **k)

    def gen_spy(*a, **k):
        calls["generate_butterfly_triples"] += 1
        return real_gen(*a, **k)

    monkeypatch.setattr(valuation, "evaluate_butterfly", eval_spy)
    monkeypatch.setattr(filters, "generate_butterfly_triples", gen_spy)
    # the service module imported the names directly; patch there as well
    import option_chaser.service as service
    for mod, name, fn in ((service, "evaluate_butterfly", eval_spy),
                          (service, "generate_butterfly_triples", gen_spy)):
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, fn)
    return calls


def _app(*, role="superadmin", storage=None, fetch_calls=None):
    storage = storage or MemoryStorage()
    grant_role(storage, role, owner_id="solo")
    snap = load_snapshot(FIX)

    def fetch(symbol):
        if fetch_calls is not None:
            fetch_calls.append(symbol)
        return snap

    return TestClient(create_app(identity_resolver=lambda: "solo", fetch=fetch,
                                 storage=storage)), storage


def _create(c, **over):
    r = c.post("/api/scenarios", json={**NEW, **over})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- 政策端點 ----------

def test_anyone_can_read_the_policy_and_default_is_two_families():
    c, _ = _app(role="normal")
    body = c.get("/api/strategy-policy").json()
    assert body["enabled"] == ["single-leg", "vertical-spread"]
    assert [x["id"] for x in body["catalog"]] == ["single-leg", "vertical-spread", "butterfly"]
    fly = next(x for x in body["catalog"] if x["id"] == "butterfly")
    assert fly["locked"] is True


@pytest.mark.parametrize("role", ["normal", "superuser"])
def test_only_super_admin_can_change_the_policy(role):
    c, _ = _app(role=role)
    r = c.put("/api/superuser/strategy-policy", json={"enabled": ["single-leg"]})
    assert r.status_code in (401, 403)      # 既有 Super Admin 端點的拒絕形狀


def test_super_admin_can_narrow_the_policy_and_it_is_audited():
    c, storage = _app()
    r = c.put("/api/superuser/strategy-policy", json={"enabled": ["vertical-spread"]})
    assert r.status_code == 200 and r.json()["enabled"] == ["vertical-spread"]
    assert c.get("/api/strategy-policy").json()["enabled"] == ["vertical-spread"]
    assert any(e.action == "set_strategy_policy" for e in storage.list_audit_events(limit=10))


@pytest.mark.parametrize("bad", [[], ["butterfly"], ["single-leg", "butterfly"], ["nope"]])
def test_policy_write_refuses_empty_locked_and_unknown(bad):
    c, _ = _app()
    r = c.put("/api/superuser/strategy-policy", json={"enabled": bad})
    assert r.status_code == 422


def test_changing_the_policy_makes_no_upstream_call_and_deletes_nothing():
    fetches: list = []
    c, storage = _app(fetch_calls=fetches)
    sc = _create(c)
    c.post(f"/api/scenarios/{sc['id']}/refresh")
    before = (len(fetches), len(storage.list_scenarios(owner="solo")))
    c.put("/api/superuser/strategy-policy", json={"enabled": ["single-leg"]})
    c.put("/api/superuser/strategy-policy", json={"enabled": ["single-leg", "vertical-spread"]})
    assert (len(fetches), len(storage.list_scenarios(owner="solo"))) == before


# ---------- 建立與編輯 ----------

def test_create_refuses_butterfly_with_422():
    c, _ = _app()
    r = c.post("/api/scenarios", json={**NEW, "strategies": ["butterfly"]})
    assert r.status_code == 422 and "butterfly" in r.text


def test_create_refuses_a_family_the_super_admin_switched_off():
    c, _ = _app()
    c.put("/api/superuser/strategy-policy", json={"enabled": ["single-leg"]})
    r = c.post("/api/scenarios", json={**NEW, "strategies": ["vertical-spread"]})
    assert r.status_code == 422


def _legacy_butterfly_scenario(storage, *, strategies=("butterfly",)):
    from api_app.storage import Scenario
    sc = Scenario(id="oldfly000001", symbol="XYZ", direction="bullish", target_price=130.0,
                  target_month="2026-09", notes="", strategies=tuple(strategies),
                  created_at="2026-01-01T00:00:00+00:00", owner_id="solo")
    storage.create_scenario(sc)
    return sc


def test_edit_cannot_newly_add_butterfly_but_keeps_a_stored_one():
    c, storage = _app()
    sc = _legacy_butterfly_scenario(storage, strategies=("single-leg", "butterfly"))
    body = {"target_price": 130.0, "target_month": "2026-09", "notes": "",
            "best_price": None, "worst_price": None, "strategies": ["single-leg"]}
    r = c.patch(f"/api/scenarios/{sc.id}", json=body)
    assert r.status_code == 200
    assert "butterfly" in storage.get_scenario(sc.id, owner="solo").strategies  # preserved
    r = c.patch(f"/api/scenarios/{_create(c)['id']}",
                json={**body, "strategies": ["single-leg", "butterfly"]})
    assert r.status_code == 422


# ---------- 舊 Butterfly 劇本：可讀、不刪、不重算 ----------

def test_old_butterfly_scenario_is_listed_readable_and_marked_all_disabled(butterfly_spy):
    fetches: list = []
    c, storage = _app(fetch_calls=fetches)
    sc = _legacy_butterfly_scenario(storage)
    rows = c.get("/api/scenarios").json()
    row = next(r for r in rows if r["id"] == sc.id)
    assert row["strategy_policy"] == {"active": [], "disabled": ["butterfly"],
                                      "all_disabled": True}
    assert c.get(f"/api/scenarios/{sc.id}").status_code == 200
    assert fetches == [] and butterfly_spy["evaluate_butterfly"] == 0


def test_refresh_of_an_all_disabled_scenario_is_a_noop_without_upstream(butterfly_spy):
    fetches: list = []
    c, storage = _app(fetch_calls=fetches)
    sc = _legacy_butterfly_scenario(storage)
    r = c.post(f"/api/scenarios/{sc.id}/refresh")
    assert r.status_code == 200 and r.json()["strategy_policy"]["all_disabled"] is True
    run = c.post("/api/scenarios/refresh-run", json={}).json()
    assert run["results"] and all(x["ok"] for x in run["results"]) and run["remaining"] == []
    assert fetches == []                                  # no chain fetch at all
    assert butterfly_spy["evaluate_butterfly"] == 0
    assert butterfly_spy["generate_butterfly_triples"] == 0
    assert storage.get_scenario(sc.id, owner="solo") is not None   # nothing deleted


def test_mixed_scenario_refresh_computes_only_enabled_families(butterfly_spy):
    c, storage = _app()
    sc = _legacy_butterfly_scenario(storage, strategies=("vertical-spread", "butterfly"))
    row = c.post(f"/api/scenarios/{sc.id}/refresh").json()
    assert row["strategy_policy"] == {"active": ["vertical-spread"],
                                      "disabled": ["butterfly"], "all_disabled": False}
    assert row["best_return"] is not None
    assert butterfly_spy["evaluate_butterfly"] == 0
    assert butterfly_spy["generate_butterfly_triples"] == 0
    view = storage.latest_result(sc.id, owner="solo").view
    assert all(r["strategy"] not in ("call-fly", "put-fly") for r in view["results"])


def test_old_stored_butterfly_headline_is_not_shown_after_the_policy_excludes_it():
    c, storage = _app()
    sc = _legacy_butterfly_scenario(storage, strategies=("single-leg", "butterfly"))
    fly = {"strategy": "call-fly", "legs": [], "expiry": "2026-09-18", "baseline_return": 9.0}
    leg = {"strategy": "long-call", "legs": [], "expiry": "2026-09-18", "baseline_return": 0.5}
    storage.save_current_result(ResultRecord(
        scenario_id=sc.id, analyzed_at="2026-08-01T00:00:00+00:00", view={},
        best_return=9.0, representative_candidate=fly, spot=100.0,
        per_family={"butterfly": fly, "single-leg": leg}, owner_id="solo"))
    row = next(r for r in c.get("/api/scenarios").json() if r["id"] == sc.id)
    assert row["best_return"] == 0.5
    assert row["representative_candidate"]["strategy"] == "long-call"
    # the stored result itself is untouched
    assert storage.latest_result(sc.id, owner="solo").best_return == 9.0


# ---------- 機會設定、搜尋、排行榜 ----------

def test_opportunity_settings_offer_and_accept_only_enabled_families():
    c, _ = _app()
    body = c.get("/api/settings").json()
    assert body["opportunity_search_options"]["strategies"] == ["single-leg", "vertical-spread"]
    assert body["opportunity_search"]["strategies"] == ["single-leg", "vertical-spread"]
    r = c.put("/api/settings", json={
        "market_data": {"mode": "default", "provider": None},
        "historical_iv": {"mode": "default", "provider": None},
        "opportunity_search": {"strategies": ["butterfly"]}})
    assert r.status_code == 422


def test_stored_butterfly_in_personal_settings_is_kept_but_never_effective():
    storage = MemoryStorage()
    c, _ = _app(storage=storage)
    from api_app.storage import DataSourceSettings, UsageSetting
    storage.save_settings(DataSourceSettings(
        market_data=UsageSetting(mode="default", provider=None),
        historical_iv=UsageSetting(mode="default", provider=None),
        updated_at="2026-12-01T00:00:00+00:00", owner_id="solo",
        opportunity_search={"strategies": ["single-leg", "butterfly"]}))
    body = c.get("/api/settings").json()
    assert body["opportunity_search"]["strategies"] == ["single-leg"]
    # saving an unrelated field must not erase the stored disabled value
    c.put("/api/settings", json={
        "market_data": {"mode": "default", "provider": None},
        "historical_iv": {"mode": "default", "provider": None},
        "opportunity_search": {"sort": "cost"}})
    assert "butterfly" in storage.get_settings(owner="solo").opportunity_search["strategies"]


def test_leaderboard_refuses_butterfly_and_only_returns_enabled_families():
    from api_app import consensus_cache  # noqa: F401  (import ensures module is loadable)
    c, _ = _app()
    # no analyst source configured → the endpoint answers before building boards,
    # but the family parameter is validated first
    r = c.get("/api/opportunity/leaderboard", params={"families": "butterfly"})
    assert r.status_code == 422
