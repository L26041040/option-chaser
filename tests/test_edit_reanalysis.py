"""V3.4-C（#454）：修改劇本的**計算參數**並成功儲存後，自動單筆重新分析一次（取代 #430「編輯不分析」）。

後端的分工：`PATCH /api/scenarios/{id}` 仍然只儲存（0 上游、0 引擎），但回應多一個 `reanalysis`——判斷「要不要
重新分析」的**唯一來源**（`refresh_rules.calc_params_changed`）；實際分析由前端立刻呼叫既有的單筆刷新端點（與新增
劇本同一條路徑、同一份預算守門）。連續修改：分析進行中參數又被改，那份依舊參數算的結果**不寫入**（409 `superseded`），
不會成為最新結果、不會蓋過依新參數算的結果。
"""
from __future__ import annotations

import dataclasses

import pytest

from api_app import refresh_rules as rules
from tests._role_session import grant_role
from tests._scan_env import Env

SCENARIO = {"symbol": "AAPL", "target_price": 120.0, "target_month": "2027-09",
            "strategies": ["vertical-spread"]}


def patch(c, sid, **over):
    body = {"target_price": 120.0, "target_month": "2027-09", "notes": "",
            "strategies": ["vertical-spread"], "best_price": None, "worst_price": None, **over}
    return c.patch(f"/api/scenarios/{sid}", json=body)


@pytest.fixture()
def env(monkeypatch):
    e = Env()
    e.spy.install_engine(monkeypatch)
    grant_role(e.storage, "superadmin", owner_id="solo")
    return e


def created(env, **over):
    r = env.client.post("/api/scenarios", json={**SCENARIO, **over})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def analysed(env, **over):
    sid = created(env, **over)
    assert env.client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).status_code == 200
    return sid


# ---------- 什麼算「影響計算的參數」 ----------

@pytest.mark.parametrize("over", [
    {"target_price": 125.0},
    {"target_month": "2027-10"},
    {"best_price": 140.0},
    {"worst_price": 110.0},
    {"strategies": ["vertical-spread", "single-leg"]},
    {"strategies": ["single-leg"]},
])
def test_changing_any_calculation_parameter_asks_for_one_reanalysis(env, over):
    sid = analysed(env)
    r = patch(env.client, sid, **over)
    assert r.status_code == 200, r.text
    assert r.json()["reanalysis"] == {"needed": True, "reason": "params_changed"}
    assert r.json()["analysis_state"] == rules.STALE_PARAMS      # 在新結果出來之前不冒充目前結果


def test_only_changing_notes_does_not_ask_for_reanalysis(env):
    sid = analysed(env)
    r = patch(env.client, sid, notes="只是備註")
    assert r.json()["reanalysis"] == {"needed": False, "reason": "notes_only"}
    assert r.json()["analysis_state"] == rules.CURRENT


def test_saving_the_same_parameters_does_not_ask_for_reanalysis(env):
    sid = analysed(env)
    r = patch(env.client, sid)
    assert r.json()["reanalysis"] == {"needed": False, "reason": "no_change"}
    assert r.json()["analysis_state"] == rules.CURRENT


def test_toggling_a_globally_disabled_family_changes_nothing_that_is_calculated(env):
    # SA 把 Spread 以外的家族停用後，單腿對這個劇本沒有任何計算意義：勾選與否都不算改變
    sid = created(env, strategies=["vertical-spread", "single-leg"])
    env.client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    assert env.client.put("/api/superuser/strategy-policy",
                          json={"enabled": ["vertical-spread"]}).status_code == 200
    r = patch(env.client, sid, strategies=["vertical-spread"])
    assert r.status_code == 200
    assert r.json()["reanalysis"]["needed"] is False


def test_a_scenario_whose_strategies_are_all_disabled_has_nothing_to_calculate(env):
    sid = created(env, strategies=["vertical-spread"])
    env.client.put("/api/superuser/strategy-policy", json={"enabled": ["single-leg"]})
    r = patch(env.client, sid, target_price=125.0)
    assert r.json()["reanalysis"] == {"needed": False, "reason": "strategies_disabled"}


def test_a_scenario_with_no_result_yet_is_analysed_after_a_parameter_edit(env):
    sid = created(env)                                    # 還沒有任何分析結果
    r = patch(env.client, sid, target_price=125.0)
    assert r.json()["reanalysis"]["needed"] is True       # C-2：與新增同一規則
    row = env.client.post(f"/api/scenarios/{sid}/refresh").json()
    assert row["analysis_state"] == rules.CURRENT and row["best_return"] is not None


# ---------- 儲存本身仍然唯讀；觸發後的分析走既有路徑 ----------

def test_the_save_itself_makes_no_upstream_request_and_the_follow_up_uses_the_shared_path(env):
    sid = analysed(env)
    history = len(env.storage.result_history(sid, owner="solo"))
    with env.spy.window() as w:
        r = patch(env.client, sid, target_price=125.0)
    assert r.json()["reanalysis"]["needed"] is True
    assert w.total == 0                                    # 儲存：0 上游、0 引擎
    with env.spy.window() as w:
        row = env.client.post(f"/api/scenarios/{sid}/refresh").json()      # 觸發的那一次分析
    assert dict(w.chain) == {"AAPL": 1} and dict(w.engine) == {"AAPL": 1}  # 恰好一次，只動這一檔
    assert row["analysis_state"] == rules.CURRENT and row["previous_result"] is None
    assert row["target_price"] == 125.0
    latest = env.storage.latest_result(sid, owner="solo")
    assert latest.view["params"]["target_price"] == 125.0  # 結果確實是依新參數算的
    assert len(env.storage.result_history(sid, owner="solo")) >= history       # 歷史保留（時鐘凍結時同時刻會覆蓋，不會變少）


def test_other_scenarios_and_their_history_are_untouched(env):
    a = analysed(env)
    b = analysed(env, symbol="MSFT")
    before_b = env.storage.latest_result(b, owner="solo")
    history_b = len(env.storage.result_history(b, owner="solo"))
    patch(env.client, a, target_price=125.0)
    env.client.post(f"/api/scenarios/{a}/refresh")
    assert env.storage.latest_result(b, owner="solo") == before_b
    assert len(env.storage.result_history(b, owner="solo")) == history_b
    assert len([s for s in env.client.get("/api/scenarios").json()]) == 2     # 沒有建立重複劇本


# ---------- 連續修改：新舊參數結果不錯配 ----------

def test_a_result_computed_for_superseded_parameters_is_discarded_and_never_shown_as_current(env):
    sid = analysed(env)
    history = len(env.storage.result_history(sid, owner="solo"))
    patch(env.client, sid, target_price=125.0)                                  # 第一次修改
    original = env.spy._fetch_fn

    def fetch_then_edit_again(symbol):
        """分析（對著 125 算）進行中，使用者又改成 130。"""
        out = original(symbol)
        sc = env.storage.get_scenario(sid, owner="solo")
        env.storage.update_scenario(dataclasses.replace(sc, target_price=130.0), owner="solo")
        env.spy._fetch_fn = original
        return out
    env.spy._fetch_fn = fetch_then_edit_again

    stale = env.client.post(f"/api/scenarios/{sid}/refresh")                    # 對著 125 的那一次
    assert stale.status_code == 409 and stale.json()["detail"]["stage"] == "superseded"
    # 那份依 125 算的結果沒有被寫入：最新結果仍是原本（120）的那一份，且顯示成「待重新分析」
    assert len(env.storage.result_history(sid, owner="solo")) == history
    assert env.storage.latest_result(sid, owner="solo").view["params"]["target_price"] == 120.0
    card = next(x for x in env.client.get("/api/scenarios").json() if x["id"] == sid)
    assert card["analysis_state"] == rules.STALE_PARAMS and card["best_return"] is None

    fresh = env.client.post(f"/api/scenarios/{sid}/refresh").json()             # 最新參數（130）的那一次
    assert fresh["analysis_state"] == rules.CURRENT and fresh["target_price"] == 130.0
    assert env.storage.latest_result(sid, owner="solo").view["params"]["target_price"] == 130.0
    assert len(env.storage.result_history(sid, owner="solo")) >= history        # 歷史保留，沒有因為丟棄而變少


def test_a_normal_refresh_is_not_mistaken_for_superseded(env):
    sid = analysed(env)
    again = env.client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    assert again.status_code == 200 and again.json()["analysis_state"] == rules.CURRENT


# ---------- 無法立即分析：說明原因，舊結果不冒充已更新 ----------

def test_when_the_daily_budget_is_used_up_the_reason_is_explicit_and_the_old_result_is_not_current(
        monkeypatch):
    env = Env(budget=2.0, cpu_per_fetch=2.0)
    env.spy.install_engine(monkeypatch)
    grant_role(env.storage, "superadmin", owner_id="solo")
    sid = analysed(env)                                    # 用掉整天的預算
    r = patch(env.client, sid, target_price=125.0)
    assert r.json()["reanalysis"]["needed"] is True
    with env.spy.window() as w:
        refused = env.client.post(f"/api/scenarios/{sid}/refresh")
    assert w.total == 0                                    # 0 上游
    assert refused.status_code == 429
    assert refused.json()["detail"]["stage"] == "daily_cpu_budget"
    assert refused.json()["detail"]["resume_at"]           # 寫明何時恢復
    card = next(x for x in env.client.get("/api/scenarios").json() if x["id"] == sid)
    assert card["analysis_state"] == rules.STALE_PARAMS    # 舊結果不冒充已依新參數更新
    assert card["previous_result"]["inputs"]["target_price"] == 120.0
