"""V3.1-T9（#428）：每日 CPU 預算守門整合——**每一個**會打上游的入口都過同一份帳本，沒有任何入口繞過。

預算用盡之後：劇本庫（單筆、全部）、機會掃描（刷新全部）、分析師資料更新、新增補齊——全部 0 上游、
0 引擎，並顯示可恢復時間；已完成的結果與待辦原樣保留；換日後可以手動繼續。讀取類動作不受預算影響。
（劇本庫逐入口的細節另見 `tests/test_refresh_lifecycle.py`；掃描細節見 `tests/test_api_scan.py`。）
"""
from datetime import date

import api_app.main as main_module
from tests._role_session import grant_role
from tests._scan_env import Env

SCENARIO = {"symbol": "AAPL", "target_price": 120.0, "target_month": "2027-09",
            "strategies": ["vertical-spread"]}


def test_every_upstream_entry_is_refused_with_zero_requests_once_the_daily_budget_is_used(
        monkeypatch):
    env = Env(budget=2.0, cpu_per_fetch=2.0)
    env.spy.install_engine(monkeypatch)
    grant_role(env.storage, "superadmin", owner_id="solo")
    c = env.client
    sid = c.post("/api/scenarios", json=SCENARIO).json()["id"]
    # 第一個動作通過守門並用掉整天的預算（單檔成本容忍：進行中的那一檔不中斷，超出量有紀錄）。
    assert c.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).status_code == 200
    ledger = c.get("/api/superuser/job-runs").json()["cpu_today"]
    assert ledger["cpu_finished"] >= 2.0

    other = c.post("/api/scenarios", json={**SCENARIO, "symbol": "MSFT"}).json()["id"]
    with env.spy.window() as w:
        single = c.post(f"/api/scenarios/{other}/refresh", params={"manual": True})
        run_all = c.post("/api/scenarios/refresh-run", json={"manual": True})
        scan_start = c.post("/api/opportunity/scan", json={"scope": "all"})
        analyst = c.post("/api/opportunity/consensus/update", json={})
        watch_add = c.post("/api/opportunity/watchlist", json={"symbol": "NVDA"})
    assert w.total == 0, (dict(w.chain), dict(w.analyst), dict(w.engine))      # 全部 0 上游、0 引擎

    assert single.status_code == 429
    assert single.json()["detail"]["stage"] == "daily_cpu_budget"
    assert single.json()["detail"]["resume_at"].startswith("2026-09-29T")
    assert run_all.json()["stopped_reason"] == "daily_cpu_budget"
    assert other in run_all.json()["remaining"]                                 # 待辦原樣保留
    scan_body = scan_start.json()
    assert scan_body["stopped_reason"] == "daily_cpu"
    assert scan_body["scan"]["status"] == "interrupted"
    assert scan_body["scan"]["interrupt"]["resume_at"].startswith("2026-09-29T")
    assert analyst.json().get("stopped_reason") == "daily_cpu_budget"
    assert watch_add.status_code == 201                                         # 加入本身成功……
    assert watch_add.json()["auto_fill"]["analyst"]["status"] == "daily_cpu_budget"   # ……補齊沒做
    assert watch_add.json()["auto_fill"]["analyst"]["resume_at"].startswith("2026-09-29T")

    # 讀取類動作不受預算影響，已完成的結果還在。
    assert c.get("/api/opportunity/leaderboard").status_code == 200
    assert c.get("/api/scenarios").status_code == 200
    assert env.storage.latest_result(sid, owner="solo") is not None
    assert env.storage.latest_result(other, owner="solo") is None               # 缺失的仍是缺失

    # 換日後可以手動繼續（同一個掃描 id，沒有重來）。
    monkeypatch.setattr(main_module, "ny_today", lambda: date(2026, 9, 29))
    env.cpu_per_fetch = 0.0
    resumed = c.post("/api/opportunity/scan", json={"scan_id": scan_body["scan"]["scan_id"]})
    assert resumed.status_code == 200 and resumed.json()["scan"]["scan_id"] == scan_body["scan"]["scan_id"]
    assert resumed.json()["stopped_reason"] is None
