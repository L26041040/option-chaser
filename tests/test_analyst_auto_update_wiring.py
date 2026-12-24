"""V3.5-PERF-02（#481）＋DATA-OPTIMIZATION-IMPLEMENTATION-001 §1：分析師資料自動更新的接線。

`scan-watchdog`（既有排程，一天 2 次）到期時用系統身分開一個 `mode=analyst` 的掃描，之後完全走 V3.4 的
Queue 背景續跑。釘住：預設不啟用、頻率（每週／每月／關閉）、到期與重試、不重複啟動、不抓選擇權行情、
手動「刷新行情」優先、只有 Super Admin 能改頻率。記憶體後端、零網路。
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from api_app import analyst_auto_update as au
from api_app import scan_wake
from tests._role_session import grant_role
from tests._scan_env import FIXTURE_SYMBOLS, SCAN, Env, analyst_fixture_with_errors
from tests.test_scan_background import AUTH, WATCHDOG, drain, make
from tests.test_scan_progressive import _policy

CAP = 6
QUOTES = {"scope": "all", "mode": "quotes"}
ANALYST = {"scope": "all", "mode": "analyst"}
CONSENSUS = "/api/opportunity/consensus"
SETTING = "/api/opportunity/analyst-auto-update"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv(au.ENV_NAME, "on")


def tick(env: Env) -> dict:
    r = env.client.get(WATCHDOG, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()["auto_update"]


@pytest.fixture
def one_batch(monkeypatch):
    """一次喚醒只做一批（每批 2 檔）：掃描停在進行中，才能在它跑到一半時做事。"""
    monkeypatch.setattr(scan_wake, "WAKE_BUDGET_SECONDS", 0)


def build(**kw):
    env, wake = make(consensus_refresh_symbol_cap=CAP, **kw)
    return env, wake


def finish(env: Env, wake) -> None:
    drain(env, wake)
    assert env.state()["scan"] is None, env.state()["scan"]


def test_it_is_off_unless_the_environment_enables_it(monkeypatch):
    monkeypatch.delenv(au.ENV_NAME, raising=False)
    env, _ = build()
    assert tick(env) == {"result": "disabled"}
    assert env.storage.open_scan_runs() == []
    assert sum(env.spy.counts.analyst.values()) == 0


def test_a_due_update_starts_an_automatic_analyst_scan_that_runs_to_completion(enabled):
    env, wake = build()
    with env.spy.window() as w:
        out = tick(env)
        assert out["result"] == "started"
        run = env.storage.get_scan_run(out["scan_id"])
        assert run.owner_id == au.SYSTEM_OWNER and run.scope == "all"
        assert run.v32["mode"] == "analyst" and run.v32["trigger"] == "auto"
        finish(env, wake)
    assert set(w.analyst) == set(FIXTURE_SYMBOLS) and all(n == 1 for n in w.analyst.values())
    assert not w.chain and not w.engine                       # D5：不抓任何選擇權行情
    assert env.state()["last_published"] is None              # 不取代行情刷新的結果標示
    state = env.storage.get_system_setting(au.STATE_KEY)["value"]
    assert state["scan_id"] == out["scan_id"] and state["last_success_at"]
    assert tick(env) == {"result": "not_due"}                 # 剛更新過


def test_monthly_is_the_default_and_weekly_can_be_chosen(enabled):
    env, wake = build()
    tick(env)
    finish(env, wake)
    env.now += timedelta(days=29)
    assert tick(env) == {"result": "not_due"}
    env.storage.set_system_setting(au.SETTING_KEY, {"frequency": "weekly"}, now="2026-10-27T15:00:00+00:00")
    assert tick(env)["result"] == "started"                   # 29 天 > 7 天
    finish(env, wake)
    env.storage.set_system_setting(au.SETTING_KEY, {"frequency": "monthly"}, now="2026-10-27T16:00:00+00:00")
    env.now += timedelta(days=31)
    assert tick(env)["result"] == "started"


def test_frequency_off_never_starts_anything(enabled):
    env, _ = build()
    env.storage.set_system_setting(au.SETTING_KEY, {"frequency": "off"}, now="2026-09-28T15:00:00+00:00")
    assert tick(env) == {"result": "off"}
    assert env.storage.open_scan_runs() == []


def test_it_never_starts_a_second_scan_while_one_is_open(enabled):
    env, wake = build()
    assert env.post(QUOTES).json()["scan"]["status"] == "running"
    assert tick(env) == {"result": "scan_open"}
    assert [r.v32.get("trigger") for r in env.storage.open_scan_runs()] == ["manual"]


def test_without_a_queue_it_does_not_create_a_scan_nobody_would_drive(enabled):
    env = Env(consensus_refresh_policy=_policy(2), consensus_refresh_symbol_cap=CAP)
    assert tick(env) == {"result": "background_unavailable"}
    assert env.storage.open_scan_runs() == []


def test_a_failed_update_does_not_reset_the_period_and_waits_a_day_before_retrying(enabled):
    env, wake = build(analyst_path=analyst_fixture_with_errors(FIXTURE_SYMBOLS))
    assert tick(env)["result"] == "started"
    drain(env, wake)
    assert env.storage.get_system_setting(au.STATE_KEY)["value"].get("last_success_at") is None
    assert env.storage.open_scan_runs() == []                 # 全部失敗也會收掉，不留卡住的掃描
    env.now += timedelta(hours=1)
    assert tick(env) == {"result": "recently_attempted"}
    env.now += timedelta(hours=24)
    assert tick(env)["result"] == "started"


def test_a_manual_analyst_update_counts_and_postpones_the_automatic_one(enabled):
    env, wake = build()
    env.drive(ANALYST)
    finish(env, wake)
    assert env.storage.get_system_setting(au.STATE_KEY)["value"]["last_success_at"]
    assert tick(env) == {"result": "not_due"}


def test_a_quotes_refresh_does_not_count_as_an_analyst_update(enabled):
    env, wake = build()
    env.drive(QUOTES)
    finish(env, wake)
    state = env.storage.get_system_setting(au.STATE_KEY)
    assert state is None or not state["value"].get("last_success_at")


def test_a_manual_market_refresh_takes_priority_over_the_automatic_update(enabled, one_batch):
    env, wake = build()
    auto = tick(env)["scan_id"]
    assert env.storage.get_scan_run(auto).status in ("running_v2", "interrupted_v2")
    r = env.post(QUOTES)
    assert r.status_code == 200, r.text
    assert env.storage.get_scan_run(auto).status == "abandoned"
    assert r.json()["scan"]["mode"] == "quotes" and r.json()["scan"]["scan_id"] != auto
    drain(env, wake)                                          # 排定中的舊喚醒是 no-op
    assert env.storage.get_scan_run(auto).status == "abandoned"


def test_an_automatic_update_is_not_preempted_by_another_analyst_request(enabled, one_batch):
    env, _ = build()
    auto = tick(env)["scan_id"]
    assert env.post(ANALYST).status_code == 409
    assert env.storage.get_scan_run(auto).status != "abandoned"


def test_abandoning_while_a_batch_is_in_flight_does_not_bring_the_scan_back(enabled):
    env, wake = build()
    real_put = env.storage.put_scan_items

    def put_then_abandon(scan_id, items):
        real_put(scan_id, items)
        env.storage.update_scan_run(scan_id, {"status": "abandoned"})

    env.storage.put_scan_items = put_then_abandon
    out = tick(env)
    env.storage.put_scan_items = real_put
    assert env.storage.get_scan_run(out["scan_id"]).status == "abandoned"
    drain(env, wake)
    assert env.storage.get_scan_run(out["scan_id"]).status == "abandoned"
    assert env.storage.get_system_setting(au.STATE_KEY)["value"].get("last_success_at") is None


def test_the_automatic_update_shares_the_daily_cpu_budget(enabled):
    env, wake = build(budget=3.0)
    gate = env.client.app.state.job_gate
    spent = gate.start("consensus_refresh", "manual_all")     # 別的手動工作把今天的額度用掉
    env.cpu["t"] += 10.0
    spent.finish()
    assert env.state()["budget"]["over_budget"] > 0
    out = tick(env)
    assert out["result"] == "started"
    run = env.storage.get_scan_run(out["scan_id"])
    assert run.status == "interrupted_v2" and run.interrupt_reason == "daily_cpu"
    assert sum(env.spy.counts.analyst.values()) == 0          # 額度用完：0 上游
    env.now += timedelta(hours=1)
    assert tick(env) == {"result": "scan_open"}              # 同一個掃描等下一個預算日，不另開


def test_the_scan_view_says_who_started_it(enabled, one_batch):
    env, _ = build()
    tick(env)
    assert env.state()["scan"]["trigger"] == "auto"
    assert env.state()["can_start"] is True                   # 手動「刷新行情」仍可按


def test_the_consensus_view_reports_the_schedule_and_only_a_super_admin_can_change_it(enabled):
    env, wake = build(owners=("solo", "boss"))
    grant_role(env.storage, "superadmin", owner_id="boss")
    view = env.client.get(CONSENSUS).json()["auto_update"]
    assert view == {"enabled": True, "frequency": "monthly", "can_edit": False,
                    "options": [{"id": "weekly", "label": "每週一次"}, {"id": "monthly", "label": "每月一次"},
                                {"id": "off", "label": "關閉"}],
                    "last_success_at": None, "next_due_at": None}
    assert env.client.put(SETTING, json={"frequency": "weekly"}).status_code == 401
    env.who.current = "boss"
    r = env.client.put(SETTING, json={"frequency": "weekly"})
    assert r.status_code == 200, r.text
    assert r.json()["frequency"] == "weekly" and r.json()["can_edit"] is True
    assert env.client.put(SETTING, json={"frequency": "daily"}).status_code == 400
    assert env.storage.get_system_setting(au.SETTING_KEY)["value"] == {"frequency": "weekly"}


def test_the_next_due_time_follows_the_last_success(enabled):
    env, wake = build()
    env.drive(ANALYST)
    finish(env, wake)
    view = env.client.get(CONSENSUS).json()["auto_update"]
    assert view["last_success_at"] and view["next_due_at"] > view["last_success_at"]


def _strand(env: Env, scan_id: str, **bg) -> None:
    """把掃描停在「異常中斷、重試用盡、沒有下一次喚醒」——只有人能讓它繼續的狀態。"""
    run = env.storage.get_scan_run(scan_id)
    v32 = {**run.v32, "bg": {**run.v32["bg"], "next_wake_at": None, "retry_at": None, **bg}}
    env.storage.update_scan_run(scan_id, {"status": "interrupted_v2", "interrupt_reason": "error",
                                          "v32": v32})


def test_a_stranded_automatic_update_is_replaced_after_a_day_instead_of_blocking_forever(enabled, one_batch):
    env, _ = build()
    first = tick(env)["scan_id"]
    _strand(env, first)
    env.now += timedelta(hours=1)
    assert tick(env) == {"result": "scan_open"}               # 剛卡住：給人（或重試）一天
    env.now += timedelta(hours=24)
    out = tick(env)
    assert out["result"] == "started" and out["scan_id"] != first
    assert env.storage.get_scan_run(first).status == "abandoned"


def test_a_paused_or_manual_scan_is_never_abandoned_by_the_schedule(enabled, one_batch):
    env, _ = build()
    auto = tick(env)["scan_id"]
    _strand(env, auto, paused=True)                           # 使用者暫停的：尊重
    env.now += timedelta(days=10)
    assert tick(env) == {"result": "scan_open"}
    assert env.storage.get_scan_run(auto).status == "interrupted_v2"
    env.storage.update_scan_run(auto, {"status": "abandoned"})
    env.post(QUOTES)
    manual = env.storage.open_scan_runs()[0].scan_id
    _strand(env, manual)
    env.now += timedelta(days=10)
    assert tick(env) == {"result": "scan_open"}
    assert env.storage.get_scan_run(manual).status == "interrupted_v2"
