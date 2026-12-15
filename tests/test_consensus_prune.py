"""V3.5 FINAL-B5（#463，Owner 裁決只採 P4）：共識版本修剪——取代 V3.1「版本永久不修剪」。

在記憶體假體與真的 Postgres 上驗證（沒有 `OC_TEST_DATABASE_URL` 時 Postgres 那組會跳過＝沒被驗證過）：
- dry-run 只盤點與記錄，不刪任何東西；
- 只刪「沒有任何引用、而且夠舊」的版本：已發布、最新 N 個、劇本原始推薦、策略結果依據、未完成掃描凍結的版本、保留期內的一律保留；
- 清理前後所有讀取路徑看到一致的結果；冪等；有掃描進行時不刪；交易內重新確認，盤點之後新增的引用不會被誤刪；
- 預設走既有的每日維護排程且預設 dry-run。
"""
from __future__ import annotations

import dataclasses
import os
from datetime import datetime, timedelta, timezone

import pytest

from api_app import consensus_prune, data_lifecycle
from api_app.consensus_prune import PrunePolicy
from api_app.storage import (ConsensusDetailRecord, ConsensusSnapshotRecord, OpportunityAnalysisRecord,
                             ScanItem, ScanRun)
from api_app.storage.memory import MemoryStorage
from tests.test_storage_contract import _scenario

TEST_DB_URL = os.environ.get("OC_TEST_DATABASE_URL")
NOW = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
_TABLES = ("scenarios, results, current_results, snapshots, events, owner_settings, owners, browser_identities, "
           "consensus_snapshots, consensus_details, consensus_published, consensus_versions, "
           "consensus_detail_versions, opportunity_analysis, scan_runs, scan_items, maintenance_runs, "
           "system_settings")


def _postgres():
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）才能驗證 Postgres adapter")
    import psycopg
    from api_app.storage.postgres import PostgresStorage
    st = PostgresStorage(TEST_DB_URL)
    st._ensure_schema()
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {_TABLES} RESTART IDENTITY")
    return st


@pytest.fixture(params=["memory", "postgres"])
def storage(request):
    return MemoryStorage() if request.param == "memory" else _postgres()


def _at(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


def _version(storage, symbol, sid, days_ago, *, source="yahoo-udh", detail=True):
    day = (NOW - timedelta(days=days_ago)).date().isoformat()
    storage.save_consensus_snapshot(ConsensusSnapshotRecord(
        symbol=symbol, as_of=day, source=source, is_fixture=False,
        snapshot={"mean": "100", "pad": "x" * 200}, computed_at=_at(days_ago), snapshot_id=sid))
    if detail:
        storage.save_consensus_detail(ConsensusDetailRecord(
            symbol=symbol, as_of=day, source=source, detail={"series": [], "pad": "y" * 400},
            computed_at=_at(days_ago), snapshot_id=sid))


def _ids(storage):
    return {v.snapshot_id for v in storage.list_consensus_versions()}


def _seed(storage):
    """AAA：8 個版本（舊→新）。已發布 a4、劇本引用 a2、策略結果依據 a3，最新三個是 a8／a7／a6；
    a1、a5 沒有任何引用且夠舊 → 唯一可刪。BBB：只有一個很舊的版本（它自己就是最新）。"""
    for i, days in enumerate((200, 150, 120, 100, 90, 60, 40, 3), start=1):
        _version(storage, "AAA", f"a{i}", days)
    _version(storage, "BBB", "b1", 400)
    storage.publish_consensus({"AAA": "a4", "BBB": "b1"}, published_at=_at(100))
    storage.create_scenario(dataclasses.replace(
        _scenario("s1", symbol="AAA"), origin={"source": "opportunity", "consensus_snapshot_id": "a2"}))
    storage.save_opportunity_analysis(OpportunityAnalysisRecord(
        symbol="AAA", status="done", attempted_day="2026-12-01", attempted_at=_at(15), computed_at=_at(15),
        target_price=120.0, result={"families": {}}, consensus_snapshot_id="a3"))


POLICY = PrunePolicy(mode="delete", retention_days=30, keep_latest=3)


def test_dry_run_reports_what_would_go_and_deletes_nothing(storage):
    _seed(storage)
    before = _ids(storage)
    report = consensus_prune.run(storage, now=NOW, policy=PrunePolicy(mode="dry_run"))
    assert _ids(storage) == before
    assert report["mode"] == "dry_run" and report["deleted_versions"] == 0
    assert report["versions_total"] == 9 and report["deletable_versions"] == 2
    assert report["deletable_bytes"] > 0 and report["bytes_after"] == report["bytes_total"]
    assert report["protected"] == {"published": 2, "latest_n": 3, "scenario_origin": 1, "analysis": 1,
                                   "open_scan": 0, "retention": 0, "unparseable": 0}
    runs = storage.list_maintenance_runs(job=consensus_prune.JOB)
    assert len(runs) == 1 and runs[0]["mode"] == "dry_run" and runs[0]["report"]["deletable_versions"] == 2


def test_delete_removes_only_unreferenced_old_versions_and_their_details(storage):
    _seed(storage)
    report = consensus_prune.run(storage, now=NOW, policy=POLICY)
    assert report["mode"] == "delete" and report["deleted_versions"] == 2
    assert _ids(storage) == {"a2", "a3", "a4", "a6", "a7", "a8", "b1"}      # a1、a5 不見了，其餘（含被引用的）都在
    assert storage.consensus_details_by_ids(["a1", "a5"]) == {}                # 明細跟著版本一起刪
    assert set(storage.consensus_details_by_ids(["a2", "a3", "a4", "a6", "a7", "a8", "b1"])) == {
        "a2", "a3", "a4", "a6", "a7", "a8", "b1"}
    assert report["bytes_after"] < report["bytes_total"] and report["versions_after"] == 7


def test_everything_the_app_reads_is_identical_before_and_after_pruning(storage):
    _seed(storage)
    def reads():
        published = storage.published_consensus(None)
        return {
            "published": published,
            "published_versions": {s: storage.consensus_snapshots_by_id([sid])[sid].snapshot for s, sid in published.items()},
            "published_details": {s: storage.consensus_details_by_ids([sid])[sid].detail for s, sid in published.items()},
            "latest": {s: (r.snapshot_id, r.snapshot) for s, r in
                       storage.latest_consensus_snapshots(["AAA", "BBB"], source="yahoo-udh").items()},
            "scenario_origin": {i: i in storage.consensus_snapshots_by_id([i]) for i in storage.scenario_origin_snapshot_ids()},
            "analysis_basis": {s: r.consensus_snapshot_id in storage.consensus_snapshots_by_id([r.consensus_snapshot_id])
                               for s, r in storage.opportunity_analyses().items()},
        }
    before = reads()
    assert all(before["scenario_origin"].values()) and all(before["analysis_basis"].values())
    consensus_prune.run(storage, now=NOW, policy=POLICY)
    assert reads() == before


def test_a_second_run_is_idempotent(storage):
    _seed(storage)
    first = consensus_prune.run(storage, now=NOW, policy=POLICY)
    after_first = _ids(storage)
    second = consensus_prune.run(storage, now=NOW, policy=POLICY)
    assert first["deleted_versions"] == 2 and second["deleted_versions"] == 0 and second["deletable_versions"] == 0
    assert _ids(storage) == after_first
    assert len(storage.list_maintenance_runs(job=consensus_prune.JOB)) == 2     # 每次執行都留紀錄


def test_versions_frozen_by_an_unfinished_scan_survive_until_it_ends(storage):
    _seed(storage)
    storage.create_scan_run(ScanRun(
        scan_id="scan1", scope="all", owner_id=None, owner_role="superuser", started_at=_at(2), updated_at=_at(2),
        step="options", status="interrupted_v2", analyst_since=_at(2), budget_day="2026-12-14",
        frozen_scope=[{"symbol": "AAA", "snapshot_id": "a5"}], frozen_consensus={"AAA": "a1"}))
    storage.put_scan_items("scan1", [ScanItem(scan_id="scan1", symbol="AAA", status="pending", origin="watched")])
    report = consensus_prune.run(storage, now=NOW, policy=POLICY)
    assert report["deleted_versions"] == 0 and report["protected"]["open_scan"] == 2
    assert {"a1", "a5"} <= _ids(storage)
    storage.update_scan_run("scan1", {"status": "complete", "finished_at": _at(1)})   # 掃描結束 → 不再被保護
    assert consensus_prune.run(storage, now=NOW, policy=POLICY)["deleted_versions"] == 2
    assert not ({"a1", "a5"} & _ids(storage))


def test_a_running_scan_blocks_deletion_but_still_reports(storage):
    _seed(storage)
    storage.create_scan_run(ScanRun(
        scan_id="scan2", scope="all", owner_id=None, owner_role="superuser", started_at=_at(0.01),
        updated_at=_at(0.01), step="options", status="running_v2", analyst_since=_at(0.01), budget_day="2026-12-16"))
    before = _ids(storage)
    report = consensus_prune.run(storage, now=NOW, policy=POLICY)
    assert report["mode"] == "dry_run" and report["skipped_reason"] == "scan_running"
    assert report["deletable_versions"] == 2 and report["deleted_versions"] == 0 and _ids(storage) == before


def test_retention_and_keep_latest_boundaries(storage):
    for sid, days, source in (("x1", 31, "yahoo-udh"), ("x2", 29.9, "yahoo-udh"), ("x3", 400, "other"),
                              ("x4", 401, "other")):
        _version(storage, "XXX", sid, days, source=source)
    # 沒有任何引用：yahoo-udh 只有 2 個（都在最新 3 個內）；other 也只有 2 個。把最新數壓到下限 2 仍然全留。
    report = consensus_prune.run(storage, now=NOW, policy=PrunePolicy(mode="delete", retention_days=30, keep_latest=2))
    assert report["deleted_versions"] == 0 and _ids(storage) == {"x1", "x2", "x3", "x4"}
    for i in range(5, 8):                                                     # 讓 yahoo-udh 有 5 個，x1 掉出最新 2 個之外
        _version(storage, "XXX", f"x{i}", 10 - i)
    report = consensus_prune.run(storage, now=NOW, policy=PrunePolicy(mode="delete", retention_days=30, keep_latest=2))
    assert "x1" not in _ids(storage)                    # 31 天前、不在最新 2 個、無引用 → 刪
    assert "x2" in _ids(storage)                        # 29.9 天前＝保留期內 → 留
    assert {"x3", "x4"} <= _ids(storage)                # 另一個來源各自排名（兩個都在它的最新 2 個內）


def test_a_reference_added_after_planning_is_spared_by_the_in_transaction_recheck(storage, monkeypatch):
    _seed(storage)
    real = consensus_prune.collect_references
    calls = {"n": 0}

    def racing(st):
        refs = real(st)
        calls["n"] += 1
        if calls["n"] == 2:                      # 規劃之後、刪除之前：有人把 a1 存成劇本的依據
            refs = {**refs, "scenario_origin": refs["scenario_origin"] | {"a1"}}
        return refs
    monkeypatch.setattr(consensus_prune, "collect_references", racing)
    report = consensus_prune.run(storage, now=NOW, policy=POLICY)
    assert report["deletable_versions"] == 2 and report["deleted_versions"] == 1
    assert "a1" in _ids(storage) and "a5" not in _ids(storage)


def test_the_policy_defaults_to_dry_run_and_bad_values_never_turn_into_delete():
    assert PrunePolicy.from_env({}).mode == "dry_run"
    assert PrunePolicy.from_env({"CONSENSUS_VERSION_PRUNE": "DELETE"}).mode == "delete"
    assert PrunePolicy.from_env({"CONSENSUS_VERSION_PRUNE": "off"}).mode == "off"
    assert PrunePolicy.from_env({"CONSENSUS_VERSION_PRUNE": "deleet"}).mode == "dry_run"
    p = PrunePolicy.from_env({"CONSENSUS_VERSION_RETENTION_DAYS": "3", "CONSENSUS_VERSION_KEEP_LATEST": "1"})
    assert (p.retention_days, p.keep_latest) == (30, 3)              # 低於下限＝用預設，不會變成「全刪」
    p = PrunePolicy.from_env({"CONSENSUS_VERSION_RETENTION_DAYS": "45", "CONSENSUS_VERSION_KEEP_LATEST": "5"})
    assert (p.retention_days, p.keep_latest) == (45, 5)


def test_mode_off_does_nothing_and_leaves_no_run_record(storage):
    _seed(storage)
    assert consensus_prune.run(storage, now=NOW, policy=PrunePolicy(mode="off")) == {"mode": "off"}
    assert storage.list_maintenance_runs() == [] and len(_ids(storage)) == 9


def test_the_existing_daily_maintenance_step_is_dry_run_by_default_and_deletes_only_when_switched_on(storage, monkeypatch):
    _seed(storage)
    monkeypatch.delenv("CONSENSUS_VERSION_PRUNE", raising=False)
    assert "consensus_versions" not in data_lifecycle.run_retention(storage, now=NOW)   # run_retention 的回應契約不變
    out = data_lifecycle.run_consensus_version_maintenance(storage, now=NOW)
    assert out["mode"] == "dry_run" and out["deletable_versions"] == 2 and len(_ids(storage)) == 9
    assert len(storage.list_maintenance_runs(job=consensus_prune.JOB)) == 1                # 預設每天留一列 dry-run 報告
    monkeypatch.setenv("CONSENSUS_VERSION_PRUNE", "delete")
    out = data_lifecycle.run_consensus_version_maintenance(storage, now=NOW, dry_run=True)
    assert out["mode"] == "dry_run" and len(_ids(storage)) == 9                # 呼叫端要求「什麼都不寫」一律優先：不刪
    assert len(storage.list_maintenance_runs(job=consensus_prune.JOB)) == 1                # …也不留紀錄
    out = data_lifecycle.run_consensus_version_maintenance(storage, now=NOW)
    assert out["mode"] == "delete" and out["deleted_versions"] == 2 and len(_ids(storage)) == 7


def test_the_v3_shaped_compat_mirror_tables_are_never_touched():
    st = _postgres()
    import psycopg
    _seed(st)
    count = lambda: [psycopg.connect(TEST_DB_URL, autocommit=True).execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                     for t in ("consensus_snapshots", "consensus_details")]
    before = count()
    consensus_prune.run(st, now=NOW, policy=POLICY)
    assert count() == before
