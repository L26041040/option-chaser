"""執行紀錄的接線（V3.1-T5／#422）：每次手動動作各留一列；SU／SA 可讀；Normal 不行。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api_app import job_runs
from api_app.consensus_cache import RefreshPolicy
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser.data.snapshot import load_snapshot
from tests._role_session import grant_role
from tests.test_api_consensus_update import ScriptedSource, SAMPLE, UPDATE, Clock

FIX = "tests/fixtures/xyz_v4_six_expiries.json"
NEW = {"symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09",
       "strategies": ["vertical-spread"]}


def _app(*, role="superuser", **kw):
    storage = MemoryStorage()
    if role != "normal":
        grant_role(storage, role, owner_id="solo")
    snap = load_snapshot(FIX)
    app = create_app(identity_resolver=lambda: "solo", storage=storage,
                     fetch=lambda s: snap, cron_secret="s", clock=Clock(),
                     analyst_source=ScriptedSource(),
                     consensus_refresh_symbol_cap=len(SAMPLE),
                     consensus_refresh_policy=RefreshPolicy(call_spacing_seconds=0), **kw)
    return TestClient(app), storage


def _create(c, **over):
    r = c.post("/api/scenarios", json={**NEW, **over})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_single_refresh_leaves_one_manual_single_row_with_the_upstream_count():
    c, storage = _app()
    sid = _create(c)
    assert storage.list_job_runs() == []                 # creating alone fetches nothing
    c.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    [row] = storage.list_job_runs()
    assert (row.job, row.trigger, row.scope) == ("scenario_refresh", "manual_single", "scenario")
    assert row.attempted == 1 and row.succeeded == 1 and row.outcome == "complete"
    assert row.finished_at and row.cpu_seconds is not None
    assert row.upstream_requests == 1 and row.upstream_detail == {"injected": 1}


def test_a_failing_refresh_is_recorded_as_failed_with_its_stage():
    from option_chaser.models import FetchError

    storage = MemoryStorage()
    grant_role(storage, "superuser", owner_id="solo")

    def boom(symbol):
        raise FetchError("上游不可用")

    c = TestClient(create_app(identity_resolver=lambda: "solo", storage=storage, fetch=boom))
    sid = _create(c)
    r = c.post(f"/api/scenarios/{sid}/refresh")
    assert r.status_code >= 400
    [row] = storage.list_job_runs()
    assert row.outcome == "failed" and row.failed == 1 and row.stopped_reason


def test_refresh_run_without_ids_is_manual_all_and_with_ids_is_manual_single():
    c, storage = _app()
    a, b = _create(c), _create(c, symbol="ABC")
    c.post("/api/scenarios/refresh-run", json={})
    c.post("/api/scenarios/refresh-run", json={"scenario_ids": [a]})
    rows = storage.list_job_runs()
    # 逐組漸進回應：一次回應只完成一個 symbol 分組，剩下的放 remaining 續跑
    assert [(r.trigger, r.attempted, r.succeeded, r.remaining) for r in reversed(rows)] == [
        ("manual_all", 1, 1, 1), ("manual_single", 1, 1, 0)]
    assert rows[-1].stopped_reason == "group_limit"


def test_manual_analyst_update_leaves_a_consensus_refresh_row():
    c, storage = _app()
    c.post(UPDATE, json={})
    c.post(UPDATE, json={"symbols": [SAMPLE[0]]})
    triggers = {(r.job, r.trigger) for r in storage.list_job_runs()}
    assert ("consensus_refresh", "manual_all") in triggers
    assert all(r.job == "consensus_refresh" for r in storage.list_job_runs())


def test_idle_app_has_no_rows_however_much_time_passes():
    clock = Clock()
    storage = MemoryStorage()
    grant_role(storage, "superuser", owner_id="solo")
    c = TestClient(create_app(identity_resolver=lambda: "solo", storage=storage,
                              clock=clock, analyst_source=ScriptedSource()))
    c.get("/api/health")
    clock.t += 24 * 3600
    c.get("/api/scenarios")
    c.get("/api/strategy-policy")
    assert storage.list_job_runs() == []


@pytest.mark.parametrize("role,expected", [("normal", 401), ("superuser", 200), ("superadmin", 200)])
def test_only_su_and_sa_can_read_the_runs(role, expected):
    c, _ = _app(role=role)
    assert c.get("/api/superuser/job-runs").status_code == expected


def test_runs_endpoint_returns_rows_filters_and_the_labelled_cpu_ledger():
    c, _ = _app()
    sid = _create(c)
    c.post(f"/api/scenarios/{sid}/refresh")
    c.post(UPDATE, json={})
    body = c.get("/api/superuser/job-runs").json()
    assert {r["job"] for r in body["runs"]} == {"scenario_refresh", "consensus_refresh"}
    assert all("非 Vercel 計費用量" in r["cpu_note"] for r in body["runs"])
    assert "非 Vercel 計費用量" in body["cpu_today"]["label"]
    assert body["cpu_today"]["budget"] == job_runs.DEFAULT_DAILY_CPU_BUDGET
    only = c.get("/api/superuser/job-runs", params={"job": "scenario_refresh"}).json()
    assert {r["job"] for r in only["runs"]} == {"scenario_refresh"}
    assert c.get("/api/superuser/job-runs", params={"job": "cron"}).status_code == 400
    assert c.get("/api/superuser/job-runs", params={"limit": 1}).json()["runs"].__len__() == 1


def test_no_user_data_in_the_rows():
    c, storage = _app()
    sid = _create(c)
    c.post(f"/api/scenarios/{sid}/refresh")
    text = repr(c.get("/api/superuser/job-runs").json())
    assert "solo" not in text and "XYZ" not in text     # no owner id, no symbol


def test_digest_says_so_when_nothing_ran_and_summarises_when_something_did():
    from api_app.digest import DigestSnapshot, build_digest_text
    base = dict(date="2026-12-03", owners_active=0, owners_abandoned=0,
                owners_eligible_for_hard_delete=0, owners_protected=0, owners_total=0,
                scenarios_total=0, scenarios_average_per_owner=0.0,
                cleanup_owners_deleted_today=0, cleanup_rows_deleted_today=0, alerts=())
    idle = build_digest_text(DigestSnapshot(**base, job_runs=job_runs.digest_summary([])))
    assert "無市場資料更新" in idle
    c, storage = _app()
    sid = _create(c)
    c.post(f"/api/scenarios/{sid}/refresh", params={"manual": True})
    busy = build_digest_text(DigestSnapshot(
        **base, job_runs=job_runs.digest_summary(storage.list_job_runs())))
    assert "手動單筆 1" in busy and "非 Vercel 計費用量" in busy and "無市場資料更新" not in busy
