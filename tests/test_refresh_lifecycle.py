"""V3.1-T0（#430）：全站刷新規則的整合驗收（劇本庫那一半）。

規則：沒有分析資料才自動補齊；已有分析資料只能手動刷新。以 `tests/_spy.py` 計數
上游請求與引擎呼叫——「讀取類動作 0、編輯 0、手動單筆只動那一筆」都用數字證明。
"""
import pytest
from fastapi.testclient import TestClient

from api_app import refresh_rules as rules
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser.data.snapshot import load_snapshot
from tests._role_session import grant_role
from tests._spy import Spy

FIX = "tests/fixtures/xyz_v4_six_expiries.json"
ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
_DEFAULT = {"mode": "default", "provider": None}


def _no_rate(today):
    return None, "test：離線重放，未啟用利率曲線"


def _no_div(symbol, today):
    return None, "test：離線重放，未啟用股利管線"


def make_env(monkeypatch, *, fetch_fn=None, **app_kw):
    storage = MemoryStorage()
    grant_role(storage, "superadmin", owner_id="solo")
    spy = Spy(load_snapshot(FIX), fetch_fn=fetch_fn)
    spy.install_engine(monkeypatch)
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage, fetch=spy.fetch,
        analyst_source=spy.analyst(FixtureAnalystSource(ANALYST_FIXTURE)),
        cron_secret="test-secret", rate_loader=_no_rate, dividend_loader=_no_div,
        **app_kw))
    return client, storage, spy


@pytest.fixture()
def env(monkeypatch):
    return make_env(monkeypatch)


def _create(client, symbol="XYZ", **over):
    body = {"symbol": symbol, "target_price": 130.0, "target_month": "2026-09",
            "strategies": ["vertical-spread"]}
    body.update(over)
    r = client.post("/api/scenarios", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _edit(client, sid, **over):
    body = {"target_price": 130.0, "target_month": "2026-09", "notes": "",
            "strategies": ["vertical-spread"], "best_price": None, "worst_price": None}
    body.update(over)
    return client.patch(f"/api/scenarios/{sid}", json=body)


# ---------- 純規則 ----------

def _state(**over):
    base = dict(target_price=130.0, target_month="2026-09", best_price=None,
                worst_price=None, active_families=["vertical-spread"], has_result=True,
                resolved_params={"target_price": 130.0, "target_month": "2026-09",
                                 "best_price": None, "worst_price": None},
                requested_strategies=("bull-call-spread", "bear-put-spread"),
                enabled_families=["single-leg", "vertical-spread"])
    base.update(over)
    return rules.analysis_state(**base)


def test_state_is_missing_only_when_there_is_no_result():
    assert _state(has_result=False, resolved_params=None) == rules.MISSING
    assert _state() == rules.CURRENT


@pytest.mark.parametrize("change", [
    {"target_price": 131.0}, {"target_month": "2026-10"},
    {"best_price": 140.0}, {"worst_price": 120.0}])
def test_a_changed_input_makes_the_result_stale(change):
    assert _state(**change) == rules.STALE_PARAMS


def test_adding_or_removing_an_enabled_family_makes_the_result_stale():
    assert _state(active_families=["single-leg", "vertical-spread"]) == rules.STALE_PARAMS
    assert _state(active_families=["single-leg"]) == rules.STALE_PARAMS


def test_a_result_that_still_carries_a_disabled_family_is_not_stale():
    # 舊結果帶著已停用的 Butterfly：只比較「目前啟用」的那部分。
    assert _state(requested_strategies=("bull-call-spread", "bear-put-spread",
                                        "call-fly", "put-fly")) == rules.CURRENT


def test_a_result_without_recorded_inputs_counts_as_current():
    assert _state(resolved_params=None, requested_strategies=None) == rules.CURRENT


def test_all_disabled_scenarios_have_nothing_to_reanalyse():
    assert _state(active_families=[]) == rules.CURRENT


# ---------- 讀取類動作：0 上游、0 引擎 ----------

def test_read_only_actions_make_no_upstream_request_and_no_engine_call(env):
    client, storage, spy = env
    sid = _create(client)["id"]
    client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})   # 先有一筆資料
    client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom", "custom_symbols": ["AAA", "EEE"]}})
    with spy.window() as w:
        for _ in range(2):                                      # 重新整理＝再做一次
            assert client.get("/api/auth/status").status_code == 200        # 登入／開站
            assert client.get("/api/scenarios").status_code == 200          # 清單
            assert client.get(f"/api/scenarios/{sid}").status_code == 200   # 展開明細
            assert client.get("/api/settings").status_code == 200
            assert client.put("/api/settings", json={
                "market_data": _DEFAULT, "historical_iv": _DEFAULT,
                "opportunity_search": {"strategies": ["single-leg"],
                                       "sort": "cost"}}).status_code == 200  # 改設定
            assert client.get("/api/strategy-policy").status_code == 200
            assert client.put("/api/superuser/strategy-policy",
                              json={"enabled": ["single-leg", "vertical-spread"]}
                              ).status_code == 200                           # SA 改政策
            assert client.get("/api/opportunity/leaderboard").status_code == 200
            assert client.get("/api/opportunity/consensus").status_code == 200
            assert client.get("/api/usage-summary").status_code in (200, 404)
    assert w.total == 0, (w.chain, w.analyst, w.engine)


# ---------- 編輯：只儲存設定 ----------

def test_editing_a_scenario_with_a_result_only_saves_it(env):
    client, storage, spy = env
    sid = _create(client)["id"]
    client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    before = storage.latest_result(sid, owner="solo")
    assert before is not None
    history = len(storage.result_history(sid, owner="solo"))

    with spy.window() as w:
        r = _edit(client, sid, target_price=135.0, notes="改了目標價")
    assert r.status_code == 200, r.text
    assert w.total == 0                                         # 0 上游、0 引擎

    row = r.json()
    assert row["analysis_state"] == rules.STALE_PARAMS
    assert row["target_price"] == 135.0
    assert row["best_return"] is None and row["representative_candidate"] is None
    assert row["previous_result"]["inputs"]["target_price"] == 130.0   # 舊結果當時的輸入
    assert row["previous_result"]["best_return"] == before.best_return
    assert row["latest_analyzed_at"] == before.analyzed_at              # 舊結果的時間
    # 舊結果還在資料庫與 API。
    assert storage.latest_result(sid, owner="solo") is not None
    assert len(storage.result_history(sid, owner="solo")) == history
    detail = client.get(f"/api/scenarios/{sid}").json()
    assert detail["analysis_state"] == rules.STALE_PARAMS and detail["latest_result"]
    listed = next(x for x in client.get("/api/scenarios").json() if x["id"] == sid)
    assert listed["analysis_state"] == rules.STALE_PARAMS
    assert listed["best_return"] is None            # 清單不把舊 headline 當目前結果

    # 單筆手動刷新後回到 current，只動這一個代號。
    with spy.window() as w:
        again = client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).json()
    assert again["analysis_state"] == rules.CURRENT and again["previous_result"] is None
    assert again["best_return"] is not None
    assert dict(w.chain) == {"XYZ": 1} and dict(w.engine) == {"XYZ": 1}


def test_saving_an_edit_without_changes_stays_current(env):
    client, _storage, spy = env
    sid = _create(client)["id"]
    client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    with spy.window() as w:
        row = _edit(client, sid).json()
    assert row["analysis_state"] == rules.CURRENT and w.total == 0


def test_editing_a_scenario_without_a_result_does_not_fill_it(env):
    client, storage, spy = env
    sid = _create(client)["id"]
    with spy.window() as w:
        row = _edit(client, sid, target_price=140.0).json()
    assert row["analysis_state"] == rules.MISSING and row["latest_analyzed_at"] is None
    assert w.total == 0                                         # 編輯不是補齊的時機
    assert storage.latest_result(sid, owner="solo") is None


# ---------- 手動單筆：只動指定的項目 ----------

def test_manual_single_refresh_touches_only_that_scenario(env):
    client, _storage, spy = env
    a = _create(client, "XYZ")["id"]
    _create(client, "ABC")
    _create(client, "DEF")
    with spy.window() as w:
        assert client.post(f"/api/scenarios/{a}/refresh",
                           params={"manual": True}).status_code == 200
    assert dict(w.chain) == {"XYZ": 1} and dict(w.engine) == {"XYZ": 1}
    assert not w.analyst


# ---------- 新增當下的補齊（auto_fill）：只在缺資料時、只補缺的那一筆 ----------

def _fill(client, sid):
    return client.post(f"/api/scenarios/{sid}/refresh", params={"auto_fill": True})


def test_auto_fill_fills_only_the_new_missing_scenario(env):
    client, storage, spy = env
    old = _create(client, "ABC")["id"]
    client.post(f"/api/scenarios/{old}/refresh", params={"manual": True})
    new = _create(client, "XYZ")["id"]
    with spy.window() as w:
        r = _fill(client, new)
    assert r.status_code == 200, r.text
    assert dict(w.chain) == {"XYZ": 1} and dict(w.engine) == {"XYZ": 1}   # 其他項目 0
    assert r.json()["analysis_state"] == rules.CURRENT
    row = storage.list_job_runs()[0]
    assert (row.job, row.trigger) == ("scenario_refresh", "auto_fill")


def test_auto_fill_on_a_scenario_that_already_has_a_result_is_a_noop(env):
    client, storage, spy = env
    sid = _create(client)["id"]
    client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    runs = len(storage.list_job_runs())
    with spy.window() as w:
        r = _fill(client, sid)                        # 不信任前端：伺服器自己判斷
    assert r.status_code == 200 and r.json()["analysis_state"] == rules.CURRENT
    assert w.total == 0 and len(storage.list_job_runs()) == runs


def test_auto_fill_also_skips_a_stale_scenario_it_is_not_a_fill(env):
    client, _storage, spy = env
    sid = _create(client)["id"]
    client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    _edit(client, sid, target_price=150.0)
    with spy.window() as w:
        r = _fill(client, sid)
    assert r.json()["analysis_state"] == rules.STALE_PARAMS     # 待重新分析 ≠ 缺失
    assert w.total == 0


def test_auto_fill_run_batch_only_touches_scenarios_without_results(env):
    client, _storage, spy = env
    a = _create(client, "ABC")["id"]
    client.post(f"/api/scenarios/{a}/refresh", params={"manual": True})
    b = _create(client, "XYZ")["id"]
    with spy.window() as w:
        r = client.post("/api/scenarios/refresh-run",
                        json={"scenario_ids": [a, b], "auto_fill": True})
    assert r.status_code == 200, r.text
    assert [(x["scenario_id"], x["ok"]) for x in r.json()["results"]] == [(a, True), (b, True)]
    assert dict(w.chain) == {"XYZ": 1}


def test_auto_fill_run_requires_named_scenarios(env):
    client, _storage, _spy = env
    assert client.post("/api/scenarios/refresh-run",
                       json={"auto_fill": True}).status_code == 422


def test_concurrent_auto_fills_of_the_same_missing_scenario_fetch_once(monkeypatch):
    import threading
    import time

    gate = threading.Event()

    def slow(symbol):
        gate.wait(2)
        time.sleep(0.05)
        return load_snapshot(FIX)

    client, _storage, spy = make_env(monkeypatch, fetch_fn=slow)
    sid = _create(client)["id"]
    codes: list[int] = []

    def go():
        codes.append(_fill(client, sid).status_code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    time.sleep(0.2)        # 兩個請求都已進來，第一個還卡在抓取
    gate.set()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 200]
    assert sum(spy.counts.chain.values()) == 1                    # 只抓一次


def test_a_failed_auto_fill_cools_down_and_is_never_retried_in_the_background(monkeypatch):
    from option_chaser.models import FetchError

    now = [1_800_000_000.0]
    ok = {"v": False}

    def flaky(symbol):
        if not ok["v"]:
            raise FetchError("上游不可用")
        return load_snapshot(FIX)

    client, storage, spy = make_env(monkeypatch, fetch_fn=flaky, clock=lambda: now[0])
    sid = _create(client)["id"]

    first = _fill(client, sid)
    assert first.status_code >= 400 and first.json()["detail"]["stage"] == "fetch"
    assert sum(spy.counts.chain.values()) == 1

    # 冷卻內再補齊：0 請求，回 next_retry_at。
    with spy.window() as w:
        again = _fill(client, sid)
    assert again.status_code == 429
    detail = again.json()["detail"]
    assert detail["stage"] == "autofill_cooldown" and detail["next_retry_at"]
    assert w.total == 0

    # 沒有任何背景自動重試：時間走 24 小時，只要沒有人呼叫，就沒有請求。
    now[0] += 24 * 3600
    assert w.total == 0 and sum(spy.counts.chain.values()) == 1

    # 冷卻過後，使用者（或新增動作）才能再補齊一次。
    ok["v"] = True
    done = _fill(client, sid)
    assert done.status_code == 200 and done.json()["analysis_state"] == rules.CURRENT
    assert sum(spy.counts.chain.values()) == 2


def test_manual_single_refresh_is_not_blocked_by_the_auto_fill_cooldown(monkeypatch):
    from option_chaser.models import FetchError

    ok = {"v": False}

    def flaky(symbol):
        if not ok["v"]:
            raise FetchError("上游不可用")
        return load_snapshot(FIX)

    client, _storage, _spy = make_env(monkeypatch, fetch_fn=flaky)
    sid = _create(client)["id"]
    assert _fill(client, sid).status_code >= 400
    ok["v"] = True
    # 「失敗後只能手動重試」：手動單筆刷新不受補齊冷卻擋（使用者明確要求）。
    r = client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    assert r.status_code == 200 and r.json()["analysis_state"] == rules.CURRENT


# ---------- 每日 CPU 預算：劇本庫所有入口都受同一份守門（沒有例外） ----------

def test_every_scenario_library_entry_is_refused_without_upstream_once_the_budget_is_used(
        monkeypatch):
    from datetime import date

    import api_app.main as main_module

    client, storage, spy = make_env(monkeypatch, daily_cpu_budget_seconds=0.0001)
    done = _create(client, "ABC")["id"]
    fresh = _create(client, "XYZ")["id"]
    other = _create(client, "DEF")["id"]
    # 第一個動作通過守門並用掉預算。
    assert client.post(f"/api/scenarios/{done}/refresh",
                       params={"manual": True}).status_code == 200
    ledger = client.get("/api/superuser/job-runs").json()["cpu_today"]
    assert ledger["cpu_finished"] > 0.0001

    with spy.window() as w:
        single = client.post(f"/api/scenarios/{fresh}/refresh", params={"manual": True})
        fill = _fill(client, fresh)
        run_all = client.post("/api/scenarios/refresh-run", json={"manual": True})
        run_some = client.post("/api/scenarios/refresh-run",
                               json={"scenario_ids": [fresh, other]})
        fill_run = client.post("/api/scenarios/refresh-run",
                               json={"scenario_ids": [fresh, other], "auto_fill": True})
    assert w.total == 0                                          # 全部 0 上游、0 引擎

    for r in (single, fill):
        assert r.status_code == 429
        d = r.json()["detail"]
        assert d["stage"] == "daily_cpu_budget" and d["resume_at"].startswith("2026-09-29T")
        assert d["used"] > 0 and d["budget"] == 0.0001
    for r, ids in ((run_all, {done, fresh, other}), (run_some, {fresh, other})):
        body = r.json()
        assert r.status_code == 200 and body["results"] == []
        assert body["stopped_reason"] == "daily_cpu_budget"
        assert set(body["remaining"]) == ids                     # 待辦原樣保留
        assert body["budget"]["resume_at"].startswith("2026-09-29T")
    body = fill_run.json()
    assert body["stopped_reason"] == "daily_cpu_budget" and body["remaining"] == [other]

    # 已完成的結果還在；缺失的仍是缺失（沒有被當成失敗或過期）。
    assert storage.latest_result(done, owner="solo") is not None
    assert storage.latest_result(fresh, owner="solo") is None
    # 拒絕不留執行紀錄、不吃預算；換日後可以手動繼續。
    monkeypatch.setattr(main_module, "ny_today", lambda: date(2026, 9, 29))
    ok = client.post(f"/api/scenarios/{fresh}/refresh", params={"manual": True})
    assert ok.status_code == 200 and ok.json()["analysis_state"] == rules.CURRENT


# ---------- 我的關注／自訂清單：新增當下只補缺的 ----------

WATCH = "/api/opportunity/watchlist"


def _put_custom(client, symbols, **extra):
    return client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom", "custom_symbols": symbols, **extra}})


def test_adding_a_watch_with_nothing_cached_fills_both_parts_for_that_symbol_only(env):
    client, storage, spy = env
    with spy.window() as w:
        r = client.post(WATCH, json={"symbol": "AAA"})
    assert r.status_code == 201, r.text
    fill = r.json()["auto_fill"]
    assert fill["analyst"]["status"] == "done" and fill["option"]["status"] == "done"
    assert dict(w.analyst) == {"AAA": 1}                       # 分析師資料：只這一檔
    assert dict(w.chain) == {"AAA": 1} and dict(w.engine) == {"AAA": 1}   # 選擇權分析：只這一檔
    kinds = {(r.job, r.trigger) for r in storage.list_job_runs()}
    assert kinds == {("consensus_refresh", "auto_fill"), ("option_analysis", "auto_fill")}


def test_adding_a_watch_that_already_has_everything_makes_no_request(env):
    client, _storage, spy = env
    client.post(WATCH, json={"symbol": "AAA"})
    client.delete(f"{WATCH}/AAA")
    with spy.window() as w:
        r = client.post(WATCH, json={"symbol": "AAA"})
    assert r.status_code == 201
    assert r.json()["auto_fill"] == {"analyst": {"status": "had", "symbols": []},
                                     "option": {"status": "had"}}
    assert w.total == 0


def test_adding_a_watch_that_has_analyst_data_fills_only_the_option_analysis(env):
    client, _storage, spy = env
    _put_custom(client, ["AAA"])      # 自訂清單新增 AAA：補齊它的分析師資料（見下一個測試）
    with spy.window() as w:
        r = client.post(WATCH, json={"symbol": "AAA"})
    assert r.json()["auto_fill"]["analyst"]["status"] == "had"
    assert r.json()["auto_fill"]["option"]["status"] == "done"
    assert not w.analyst and dict(w.chain) == {"AAA": 1}


def test_adding_a_watch_that_is_already_in_the_list_is_not_a_fill(env):
    client, _storage, spy = env
    client.post(WATCH, json={"symbol": "AAA"})
    with spy.window() as w:
        r = client.post(WATCH, json={"symbol": "AAA"})          # 冪等：已在清單裡
    assert r.status_code == 200 and "auto_fill" not in r.json()
    assert w.total == 0


def test_custom_list_additions_fill_only_the_new_symbols_missing_analyst_data(env):
    client, _storage, spy = env
    with spy.window() as w:
        r = _put_custom(client, ["AAA", "BBB"])
    assert r.status_code == 200, r.text
    assert dict(w.analyst) == {"AAA": 1, "BBB": 1} and not w.chain and not w.engine
    assert r.json()["auto_fill"]["custom_list"]["status"] == "done"

    # 之後只要是這些動作：改門檻、排序、策略、移除代號、再存一次——0 請求。
    with spy.window() as w:
        for extra in ({"percentile_max": 15}, {"sort": "cost"},
                      {"strategies": ["single-leg"]}):
            assert _put_custom(client, ["AAA", "BBB"], **extra).status_code == 200
        assert _put_custom(client, ["AAA"]).status_code == 200      # 移除 BBB
    assert w.total == 0
    # 新增第三檔：只補它。
    with spy.window() as w:
        assert _put_custom(client, ["AAA", "CCC"]).status_code == 200
    assert dict(w.analyst) == {"CCC": 1}


def test_a_failed_fill_never_fails_the_add_and_does_not_retry_in_the_background(monkeypatch):
    from api_app.analyst_source import ProviderResult

    class Failing:
        name, is_fixture = "failing", False

        def __init__(self):
            self.calls = []

        def fetch(self, symbol, today):
            self.calls.append(symbol)
            return ProviderResult(coverage="partial", error="上游回應狀態碼 500")

    now = [1_800_000_000.0]
    source = Failing()
    storage = MemoryStorage()
    grant_role(storage, "superadmin", owner_id="solo")
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage, analyst_source=source,
        fetch=lambda s: load_snapshot(FIX), cron_secret="test-secret",
        rate_loader=_no_rate, dividend_loader=_no_div, clock=lambda: now[0]))
    r = client.post(WATCH, json={"symbol": "AAA"})
    assert r.status_code == 201                                  # 加入本身成功
    assert r.json()["auto_fill"]["analyst"]["status"] == "failed"
    assert r.json()["auto_fill"]["option"]["status"] == "skipped"
    assert source.calls == ["AAA"]                               # 最多一次嘗試
    client.delete(f"{WATCH}/AAA")
    now[0] += 5                                                  # 冷卻內重新加入：0 請求
    again = client.post(WATCH, json={"symbol": "AAA"})
    assert again.json()["auto_fill"]["analyst"]["status"] == "cooldown"
    assert again.json()["auto_fill"]["analyst"]["next_retry_at"]
    assert source.calls == ["AAA"]
    now[0] += 24 * 3600                                          # 沒有人呼叫＝沒有任何請求
    assert source.calls == ["AAA"]


def test_fills_obey_the_same_daily_cpu_budget_without_touching_upstream(monkeypatch):
    client, _storage, spy = make_env(monkeypatch, daily_cpu_budget_seconds=0.0001)
    # 先用掉預算（一次手動單筆刷新）。
    sid = _create(client)["id"]
    assert client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).status_code == 200
    with spy.window() as w:
        watch = client.post(WATCH, json={"symbol": "AAA"})
        custom = _put_custom(client, ["BBB"])
    assert w.total == 0
    assert watch.status_code == 201 and custom.status_code == 200      # 加入／儲存本身成功
    assert watch.json()["auto_fill"]["analyst"]["status"] == "daily_cpu_budget"
    assert watch.json()["auto_fill"]["analyst"]["resume_at"].startswith("2026-09-29T")
    assert custom.json()["auto_fill"]["custom_list"]["status"] == "daily_cpu_budget"
    # 缺失仍是缺失：沒有被當成已完成。
    assert client.get(WATCH).json()["items"][0]["consensus"]["status"] == "no_data"
