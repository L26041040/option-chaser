"""執行紀錄與每日 CPU 帳／預算守門（V3.1-T5／#422）。

用記憶體儲存、假時鐘與假的 process_time 驗證——不碰任何上游。
"""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from api_app import job_runs
from api_app.storage.memory import MemoryStorage
from option_chaser.data import yahoo_analyst
from option_chaser.data.yahoo_analyst import HttpResponse, YahooClient


class Clock:
    def __init__(self, start="2026-12-03T15:00:00+00:00", day=date(2026, 12, 3)):
        self.now_dt = datetime.fromisoformat(start)
        self.day = day
        self.cpu = 0.0
        self.mono = 0.0

    def tick(self, *, cpu=0.0, secs=0.0):
        self.cpu += cpu
        self.mono += secs
        self.now_dt += timedelta(seconds=secs)


def _gate(storage=None, *, budget=100.0, clock=None):
    clock = clock or Clock()
    storage = storage or MemoryStorage()
    ids = iter(f"run{i}" for i in range(1000))
    gate = job_runs.Gate(lambda: storage, budget=budget, today=lambda: clock.day,
                         now=lambda: clock.now_dt, process_time=lambda: clock.cpu,
                         monotonic=lambda: clock.mono, new_id=lambda: next(ids))
    return gate, storage, clock


def test_every_job_and_trigger_leaves_exactly_one_complete_row():
    gate, storage, clock = _gate(budget=None)
    for job in job_runs.JOBS:
        for trig in job_runs.TRIGGERS:
            with gate.track(job, trig) as run:
                run.attempted, run.succeeded = 2, 2
                clock.tick(cpu=0.5, secs=1.0)
    rows = storage.list_job_runs(limit=50)
    assert len(rows) == 9
    assert {(r.job, r.trigger) for r in rows} == {
        (j, t) for j in job_runs.JOBS for t in job_runs.TRIGGERS}
    assert all(r.finished_at and r.outcome == "complete" and r.cpu_seconds == 0.5
               and r.elapsed_seconds == 1.0 and r.attempted == 2 for r in rows)


def test_unknown_job_or_trigger_is_a_programming_error():
    gate, _, _ = _gate()
    with pytest.raises(ValueError):
        gate.start("cron_consensus", "manual_all")
    with pytest.raises(ValueError):
        gate.start("scenario_refresh", "cron")


def test_an_exception_inside_the_action_is_recorded_and_still_raised():
    gate, storage, clock = _gate()
    with pytest.raises(RuntimeError):
        with gate.track("scenario_refresh", "manual_single"):
            clock.tick(cpu=0.2)
            raise RuntimeError("boom")
    [row] = storage.list_job_runs()
    assert row.outcome == "failed" and row.stopped_reason == "error"
    assert row.finished_at is not None and row.cpu_seconds == pytest.approx(0.2)


def test_a_storage_failure_never_fails_the_action():
    class Broken(MemoryStorage):
        def try_start_job_run(self, *a, **k):
            raise RuntimeError("db down")

        def finish_job_run(self, *a, **k):
            raise RuntimeError("db down")

    gate, _, _ = _gate(Broken())
    with gate.track("scenario_refresh", "manual_single") as run:   # fail-open
        run.attempted = 1
    assert True   # reached: no exception escaped


def test_upstream_requests_are_counted_per_source_from_the_real_http_funnel():
    """`YahooClient._get` is the one place a Yahoo HTTP request leaves the process."""
    class Fake:
        def get(self, url):
            return HttpResponse(200, "{}", {})

    gate, storage, _ = _gate()
    yahoo_analyst.REQUEST_OBSERVER = lambda url: job_runs.count_upstream(
        job_runs.classify_yahoo_url(url))
    try:
        client = YahooClient(Fake())
        with gate.track("option_analysis", "manual_single"):
            client._get("https://query2.finance.yahoo.com/v7/finance/options/AAPL?date=1")
            client._get("https://query2.finance.yahoo.com/v7/finance/options/AAPL?date=2")
            client._get("https://query2.finance.yahoo.com/v10/finance/quoteSummary/AAPL")
        # outside any tracked action nothing is counted and nothing breaks
        client._get("https://query2.finance.yahoo.com/v7/finance/options/MSFT")
    finally:
        yahoo_analyst.REQUEST_OBSERVER = None
    [row] = storage.list_job_runs()
    assert row.upstream_requests == 3
    assert row.upstream_detail == {"yahoo_options": 2, "yahoo_analyst": 1}


def test_detail_is_bounded_with_a_truncation_marker():
    big = {"n": 100, "symbols": [{"symbol": f"S{i}", "x": "y" * 50} for i in range(1000)]}
    out = job_runs.bound_detail(big)
    assert out["truncated"] is True and out["n"] == 100 and "symbols" not in out
    assert len(json.dumps(out)) < job_runs.DETAIL_MAX_BYTES
    # a 100-symbol batch of normal per-symbol records stays within the limit untouched
    normal = {"symbols": [{"s": f"S{i}", "st": "done", "cpu": 1.5} for i in range(100)]}
    assert job_runs.bound_detail(normal) == normal


def test_retention_deletes_rows_older_than_180_days_on_the_next_write():
    gate, storage, clock = _gate(budget=None)
    storage.try_start_job_run(
        job_runs.JobRun(run_id="old", job="scenario_refresh", trigger="manual_single",
                        budget_day="2026-01-01",
                        started_at=(clock.now_dt - timedelta(days=181)).isoformat()),
        budget=None, stale_before="x")
    storage.try_start_job_run(
        job_runs.JobRun(run_id="keep", job="scenario_refresh", trigger="manual_single",
                        budget_day="2026-06-01",
                        started_at=(clock.now_dt - timedelta(days=179)).isoformat()),
        budget=None, stale_before="x")
    with gate.track("scenario_refresh", "manual_single"):
        pass
    ids = {r.run_id for r in storage.list_job_runs(limit=50)}
    assert "old" not in ids and "keep" in ids


# ---------- 預算守門 ----------

def test_gate_refuses_when_the_day_is_used_up_and_leaves_no_row():
    gate, storage, clock = _gate(budget=10.0)
    with gate.track("scenario_refresh", "manual_all", estimate=1.0):
        clock.tick(cpu=12.0)                        # one unit overshoots the whole budget
    refusal = gate.start("scenario_refresh", "manual_single")
    assert isinstance(refusal, job_runs.Refusal)
    assert refusal.reason == "daily_cpu_budget" and refusal.used >= 10.0
    assert refusal.budget == 10.0
    assert len(storage.list_job_runs()) == 1        # the refused attempt left nothing
    payload = refusal.to_json()
    assert "程式測得 CPU" in payload["message"] and payload["resume_at"].endswith("Z")


def test_overshoot_of_an_admitted_unit_is_recorded_and_bounded():
    gate, storage, clock = _gate(budget=10.0)
    with gate.track("option_analysis", "manual_single", estimate=1.0):
        clock.tick(cpu=14.0)                         # admitted at 0 used, ends at 14
    [row] = storage.list_job_runs()
    assert row.cpu_over_budget == pytest.approx(4.0)
    assert gate.ledger()["over_budget"] == pytest.approx(4.0)
    assert isinstance(gate.start("option_analysis", "manual_single"), job_runs.Refusal)


def test_a_unit_that_would_cross_the_budget_is_admitted_only_while_room_remains():
    gate, _, clock = _gate(budget=10.0)
    with gate.track("scenario_refresh", "manual_single", estimate=1.0):
        clock.tick(cpu=9.5)
    # 9.5 < 10: still one more unit allowed (the "single-unit tolerance")
    assert isinstance(gate.start("scenario_refresh", "manual_single", estimate=5.0),
                      job_runs.Run)


def test_running_actions_reserve_their_estimate_so_parallel_requests_cannot_both_pass():
    gate, _, _ = _gate(budget=10.0)
    first = gate.start("scenario_refresh", "manual_single", estimate=9.0)
    second = gate.start("scenario_refresh", "manual_single", estimate=9.0)
    third = gate.start("scenario_refresh", "manual_single", estimate=1.0)
    assert isinstance(first, job_runs.Run) and isinstance(second, job_runs.Run)
    assert isinstance(third, job_runs.Refusal)       # 9 + 9 reserved >= 10


def test_enforce_false_only_records():
    gate, storage, clock = _gate(budget=1.0)
    with gate.track("scenario_refresh", "manual_all", estimate=5.0):
        clock.tick(cpu=5.0)
    run = gate.start("scenario_refresh", "manual_single", enforce=False)
    assert isinstance(run, job_runs.Run)
    assert len(storage.list_job_runs()) == 2


def test_budget_none_or_zero_never_blocks():
    for budget in (None, 0):
        gate, _, clock = _gate(budget=budget)
        with gate.track("scenario_refresh", "manual_all", estimate=1.0):
            clock.tick(cpu=10_000.0)
        assert isinstance(gate.start("scenario_refresh", "manual_all"), job_runs.Run)


def test_all_jobs_share_one_ledger_per_budget_day():
    gate, _, clock = _gate(budget=100.0)
    for job, cpu in (("scenario_refresh", 30.0), ("consensus_refresh", 20.0),
                     ("option_analysis", 40.0)):
        with gate.track(job, "manual_single", estimate=1.0):
            clock.tick(cpu=cpu)
    assert gate.ledger()["used"] == pytest.approx(90.0)
    assert isinstance(gate.start("scenario_refresh", "manual_single"), job_runs.Run)  # 90 < 100


def test_friday_and_saturday_share_a_budget_day_and_monday_starts_a_new_one():
    fri, sat, mon = date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 7)
    assert job_runs.budget_day(fri) == job_runs.budget_day(sat) == "2026-12-04"
    assert job_runs.budget_day(mon) == "2026-12-07"
    # budget comes back at the next trading day's New York midnight (05:00 UTC in winter)
    assert job_runs.resume_at("2026-12-04") == "2026-12-07T05:00:00Z"


def test_the_budget_recovers_on_the_next_budget_day():
    gate, _, clock = _gate(budget=10.0, clock=Clock(day=date(2026, 12, 3)))
    with gate.track("scenario_refresh", "manual_all", estimate=1.0):
        clock.tick(cpu=11.0)
    assert isinstance(gate.start("scenario_refresh", "manual_single"), job_runs.Refusal)
    clock.day = date(2026, 12, 4)
    assert isinstance(gate.start("scenario_refresh", "manual_single"), job_runs.Run)


def test_a_run_the_platform_killed_does_not_hold_budget_forever():
    gate, _, clock = _gate(budget=10.0)
    gate.start("scenario_refresh", "manual_all", estimate=10.0)   # never finished
    assert isinstance(gate.start("scenario_refresh", "manual_single"), job_runs.Refusal)
    clock.tick(secs=job_runs.STALE_AFTER.total_seconds() + 1)
    # stale: counted as finished at its reserved cost (10) → still exhausted, not "in flight"
    led = gate.ledger()
    assert led["cpu_reserved"] == 0.0 and led["cpu_finished"] == pytest.approx(10.0)


def test_ledger_labels_the_number_as_program_measured_cpu():
    gate, _, _ = _gate()
    assert "非 Vercel 計費用量" in gate.ledger()["label"]
