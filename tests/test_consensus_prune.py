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


def _count(sql, params=()):
    import psycopg
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        return conn.execute(sql, params).fetchone()[0]


def test_the_compat_mirror_keeps_exactly_the_newest_row_per_symbol_and_source_and_details_are_untouched():
    """DB-03（#471，Owner 採方案 B）：`consensus_snapshots`（V3 程式回滾時唯一會讀的表）只剩每檔每個來源最新的一列；
    `consensus_details`（本來就每檔一列）完全不動；dry-run 只計數、不刪。"""
    st = _postgres()
    _seed(st)
    assert _count("SELECT count(*) FROM consensus_snapshots") == 9             # AAA 8 列＋BBB 1 列
    details = _count("SELECT count(*) FROM consensus_details")
    dry = consensus_prune.run(st, now=NOW, policy=dataclasses.replace(POLICY, mode="dry_run"))
    assert dry["mirror_rows_total"] == 9 and dry["mirror_deletable_rows"] == 7 and dry["mirror_deleted_rows"] == 0
    assert dry["mirror_deletable_bytes"] > 0 and dry["mirror_rows_after"] == 9
    assert _count("SELECT count(*) FROM consensus_snapshots") == 9             # dry-run：一列都沒刪
    done = consensus_prune.run(st, now=NOW, policy=POLICY)
    assert done["mirror_deleted_rows"] == 7 and done["mirror_rows_after"] == 2
    assert _count("SELECT count(*) FROM consensus_snapshots") == 2
    assert _count("SELECT count(*) FROM consensus_snapshots WHERE symbol = 'AAA' AND computed_at = %s", (_at(3),)) == 1
    assert _count("SELECT count(*) FROM consensus_details") == details
    again = consensus_prune.run(st, now=NOW, policy=POLICY)
    assert again["mirror_deleted_rows"] == 0 and again["mirror_deletable_rows"] == 0   # 冪等


def _v3_read(conn):
    """V3 程式（45a4eb1）讀鏡像的方式：每檔、指定來源 as_of 最大的一列。"""
    return conn.execute(
        "SELECT DISTINCT ON (symbol) symbol, as_of, source, snapshot, computed_at FROM consensus_snapshots "
        "WHERE source = %s ORDER BY symbol, as_of DESC", ("yahoo-udh",)).fetchall()


def test_the_v3_read_of_the_mirror_is_identical_before_and_after_trimming():
    import psycopg
    st = _postgres()
    _seed(st)
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        before = _v3_read(conn)
        consensus_prune.run(st, now=NOW, policy=POLICY)
        assert _v3_read(conn) == before and len(before) == 2


def test_mirror_rows_of_different_sources_are_each_kept_as_the_newest_of_their_own_source():
    st = _postgres()
    _version(st, "AAA", "f1", 50, source="fixture")
    _version(st, "AAA", "y1", 40, source="yahoo-udh")
    _version(st, "AAA", "y2", 30, source="yahoo-udh")
    _version(st, "AAA", "f2", 20, source="fixture")
    consensus_prune.run(st, now=NOW, policy=POLICY)
    rows = {(r[0], r[1]) for r in _all_mirror()}
    assert rows == {("AAA", "yahoo-udh"), ("AAA", "fixture")} and len(_all_mirror()) == 2


def _all_mirror():
    import psycopg
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        return conn.execute("SELECT symbol, source, as_of, computed_at FROM consensus_snapshots").fetchall()


def test_the_trim_never_deletes_mirror_rows_the_backfill_still_needs():
    """V3 回滾期間只寫鏡像、版本表還沒有的列（比版本表最新版本更新）一列都不能刪——它們還等著被回填。"""
    import psycopg
    st = _postgres()
    for i, days in enumerate((50, 40, 30), start=1):
        _version(st, "AAA", f"a{i}", days)
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:        # 模擬 V3 程式寫的兩天（只進鏡像）
        for days in (2, 1):
            conn.execute(
                "INSERT INTO consensus_snapshots (symbol, as_of, source, is_fixture, snapshot, computed_at) "
                "VALUES ('AAA', %s, 'yahoo-udh', false, %s, %s)",
                ((NOW - timedelta(days=days)).date().isoformat(), psycopg.types.json.Jsonb({"mean": "1"}), _at(days)))
    report = consensus_prune.run(st, now=NOW, policy=POLICY)
    assert {r[3] for r in _all_mirror()} == {_at(2), _at(1)}                  # V3 寫的兩列都還在；50／40／30 天前的列（版本表都有）刪掉
    assert report["mirror_deleted_rows"] == 3 and report["deleted_versions"] == 0
    _cold_start()
    assert {i for i in _ids(st) if i.startswith("legacy:")} == {
        f"legacy:AAA:{(NOW - timedelta(days=d)).date().isoformat()}:{_at(d)}" for d in (2, 1)}


def _cold_start():
    """模擬 Vercel 冷啟動：新 process 的 `_schema_ready` 是空的，會重跑建表與遷移（含 legacy 回填）。"""
    from api_app.storage import postgres as pg
    pg._schema_ready.clear()
    pg.PostgresStorage(TEST_DB_URL)._ensure_schema()


def test_pruned_versions_do_not_come_back_after_cold_starts_11_to_3_to_3():
    """P1-1 的重現（回報#188）：11 個版本 → 修剪剩 3 → 冷啟動後**不再**變回 11；多次冷啟動、修剪交錯都冪等。"""
    st = _postgres()
    for i, days in enumerate(range(69, 59, -1)):
        _version(st, "AAA", f"v{i:02d}", days)
    _version(st, "AAA", "v10", 0)
    st.publish_consensus({"AAA": "v10"}, published_at=_at(0))
    assert len(_ids(st)) == 11
    first = consensus_prune.run(st, now=NOW, policy=POLICY)
    assert first["deleted_versions"] == 8 and _ids(st) == {"v08", "v09", "v10"}
    survivors = _ids(st)
    for _ in range(3):
        _cold_start()
        assert _ids(st) == survivors                                          # 11 → 3 → 3（改善前是 11）
        again = consensus_prune.run(st, now=NOW, policy=POLICY)
        assert again["deleted_versions"] == 0 and again["mirror_deleted_rows"] == 0
        assert _ids(st) == survivors
    assert not any(i.startswith("legacy:") for i in _ids(st))


def test_deleting_versions_while_the_mirror_still_has_their_rows_never_resurrects_them():
    """回填條件本身要正確（不靠鏡像也被修剪）：版本被刪、鏡像列還在（例如 dry-run 時期、或修剪之前的舊資料），
    冷啟動不得把它們補回來。"""
    st = _postgres()
    for i, days in enumerate((60, 50, 40, 30, 20)):
        _version(st, "AAA", f"v{i}", days)
    st.delete_consensus_versions(["v0", "v1", "v2"])                          # 只動版本表，鏡像 5 列原封不動
    assert _count("SELECT count(*) FROM consensus_snapshots") == 5
    _cold_start()
    _cold_start()
    assert _ids(st) == {"v3", "v4"}
    assert _count("SELECT count(*) FROM consensus_snapshots") == 5


def test_the_first_migration_from_v3_backfills_every_mirror_row_exactly_once():
    """版本表沒有的股票（第一次從 V3 遷移）：鏡像每一列都補成 `legacy:` 版本；再冷啟動一次不重複、不遺漏。"""
    import psycopg
    st = _postgres()
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        for sym in ("AAA", "BBB"):
            for days in (30, 20, 10):
                day = (NOW - timedelta(days=days)).date().isoformat()
                conn.execute(
                    "INSERT INTO consensus_snapshots (symbol, as_of, source, is_fixture, snapshot, computed_at) "
                    "VALUES (%s, %s, 'yahoo-udh', false, %s, %s)",
                    (sym, day, psycopg.types.json.Jsonb({"mean": "1"}), _at(days)))
            conn.execute(
                "INSERT INTO consensus_details (symbol, as_of, source, detail, computed_at) "
                "VALUES (%s, %s, 'yahoo-udh', %s, %s)",
                (sym, (NOW - timedelta(days=10)).date().isoformat(), psycopg.types.json.Jsonb({"series": []}), _at(10)))
    assert _ids(st) == set()
    _cold_start()
    first = _ids(st)
    assert len(first) == 6 and all(i.startswith("legacy:") for i in first)
    assert _count("SELECT count(*) FROM consensus_detail_versions") == 2        # 明細鏡像每檔一列 → 每檔一個明細版本
    _cold_start()
    assert _ids(st) == first


def test_a_same_day_overwrite_by_v3_during_a_rollback_is_picked_up():
    """回滾到 V3 期間，V3 對「今天」那一列做 `ON CONFLICT (symbol, as_of) DO UPDATE`（computed_at 變新）→ 回來時補成新的版本。"""
    import psycopg
    st = _postgres()
    _version(st, "AAA", "a1", 0)
    day = NOW.date().isoformat()
    later = (NOW + timedelta(hours=3)).isoformat()
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO consensus_snapshots (symbol, as_of, source, is_fixture, snapshot, computed_at) "
            "VALUES ('AAA', %s, 'yahoo-udh', false, %s, %s) ON CONFLICT (symbol, as_of) DO UPDATE "
            "SET snapshot = EXCLUDED.snapshot, computed_at = EXCLUDED.computed_at "
            "WHERE consensus_snapshots.computed_at <= EXCLUDED.computed_at",
            (day, psycopg.types.json.Jsonb({"mean": "2"}), later))
    _cold_start()
    assert _ids(st) == {"a1", f"legacy:AAA:{day}:{later}"}
    _cold_start()
    assert len(_ids(st)) == 2


def test_the_mirror_trim_waits_while_a_scan_is_running_like_the_version_deletion():
    st = _postgres()
    _seed(st)
    st.create_scan_run(ScanRun(scan_id="r1", scope="all", owner_id=None, owner_role="superuser", started_at=_at(1),
                               updated_at=_at(1), step="analyst", status="running", analyst_since=_at(1),
                               budget_day="2026-12-15"))
    report = consensus_prune.run(st, now=NOW, policy=POLICY)
    assert report["skipped_reason"] == "scan_running" and report["mirror_deleted_rows"] == 0
    assert report["mirror_deletable_rows"] == 7 and _count("SELECT count(*) FROM consensus_snapshots") == 9
