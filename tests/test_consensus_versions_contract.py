"""V3.1-T14（#435）：共識版本識別與原子發布——記憶體假體與真的 Postgres 都要過（契約測試）。

施工前最終裁決 E 要求的 Postgres contract 測試：同日兩次刷新、掃描期間共識再次變動、掃描中斷後
跨日續跑、發布交易中途失敗、發布期間併發讀取、單筆刷新與全量發布競爭、被引用版本的保留與清理。
沒有 `OC_TEST_DATABASE_URL` 時 Postgres 那組會跳過（跳過＝沒被驗證過，不是通過）。
"""
from __future__ import annotations

import dataclasses
import os
import threading
import time
from datetime import timedelta

import pytest

from api_app.storage import ConsensusDetailRecord, ConsensusSnapshotRecord, OpportunityAnalysisRecord
from api_app.storage.memory import MemoryStorage
from option_chaser.models import RateLimitedError
from tests._scan_env import FIXTURE_SYMBOLS, Env

TEST_DB_URL = os.environ.get("OC_TEST_DATABASE_URL")
_TABLES = ("scenarios, results, current_results, snapshots, events, rate_cache, dividend_cache, "
           "treasury_year_cache, chain_backoff, owner_settings, owner_credentials, "
           "owner_verifications, iv_observations, iv_backfill_runs, contract_iv_history, "
           "diagnostics, operational_metrics, owners, browser_identities, superuser_audit_log, "
           "role_sessions, rate_limits, feedback, identity_tombstones, consensus_snapshots, "
           "consensus_refresh_state, consensus_refresh_leases, consensus_details, "
           "consensus_published, consensus_versions, consensus_detail_versions, opportunity_analysis, "
           "system_settings, job_runs, scan_runs, "
           "scan_items")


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


def _snap(symbol="AAA", as_of="2026-09-28", at="2026-09-28T15:00:00+00:00", sid=None, mean="100"):
    return ConsensusSnapshotRecord(symbol=symbol, as_of=as_of, source="fixture", is_fixture=True,
                                   snapshot={"mean": mean}, computed_at=at, snapshot_id=sid)


def _detail(symbol="AAA", as_of="2026-09-28", at="2026-09-28T15:00:00+00:00", sid=None):
    return ConsensusDetailRecord(symbol=symbol, as_of=as_of, source="fixture",
                                 detail={"effective": [], "series": []}, computed_at=at,
                                 snapshot_id=sid)


def _rec(symbol="AAA", sid=None, computed_at="2026-09-28T15:00:00Z", price=100.0):
    return OpportunityAnalysisRecord(symbol=symbol, status="done", attempted_day="2026-09-28",
                                     attempted_at=computed_at, computed_at=computed_at,
                                     target_price=price, result={"families": {}},
                                     consensus_snapshot_id=sid)


# ---------- 儲存層 ----------

def test_same_day_two_refreshes_are_two_immutable_versions(storage):
    storage.save_consensus_snapshot(_snap(sid="v1", at="2026-09-28T14:00:00+00:00", mean="100"))
    storage.save_consensus_snapshot(_snap(sid="v2", at="2026-09-28T16:00:00+00:00", mean="105"))
    storage.save_consensus_detail(_detail(sid="v1", at="2026-09-28T14:00:00+00:00"))
    storage.save_consensus_detail(_detail(sid="v2", at="2026-09-28T16:00:00+00:00"))
    # 同一天兩次刷新是兩個版本，都在；最新的是較晚那次。
    both = storage.consensus_snapshots_by_id(["v1", "v2"])
    assert both["v1"].snapshot["mean"] == "100" and both["v2"].snapshot["mean"] == "105"
    assert storage.latest_consensus_snapshots(["AAA"], source="fixture")["AAA"].snapshot_id == "v2"
    assert storage.get_consensus_detail("AAA").snapshot_id == "v2"
    assert storage.get_consensus_detail_by_id("v1").snapshot_id == "v1"
    # 不可覆寫：同一個 id 再送一次不改內容。
    storage.save_consensus_snapshot(_snap(sid="v1", mean="999"))
    assert storage.consensus_snapshots_by_id(["v1"])["v1"].snapshot["mean"] == "100"


def test_published_pointers_and_seeding_only_missing(storage):
    storage.publish_consensus({"AAA": "v1"}, published_at="t1")
    storage.publish_consensus({"AAA": "v9", "BBB": "b1"}, published_at="t2", only_missing=True)
    assert storage.published_consensus(["AAA", "BBB", "CCC"]) == {"AAA": "v1", "BBB": "b1"}
    storage.publish_consensus({"AAA": "v2"}, published_at="t3")
    assert storage.published_consensus(None) == {"AAA": "v2", "BBB": "b1"}


def test_a_publish_that_fails_midway_rolls_everything_back(storage):
    storage.save_opportunity_analysis(_rec(sid="v1", price=100.0))
    storage.publish_consensus({"AAA": "v1"}, published_at="t1")
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.save_opportunity_analysis(_rec(sid="v2", price=105.0,
                                                   computed_at="2026-09-29T15:00:00Z"))
            storage.publish_consensus({"AAA": "v2"}, published_at="t2")
            raise RuntimeError("發布到一半失敗")
    assert storage.opportunity_analyses()["AAA"].consensus_snapshot_id == "v1"
    assert storage.published_consensus(["AAA"]) == {"AAA": "v1"}


def test_unreferenced_versions_are_pruned_but_referenced_and_latest_are_kept(storage):
    for sid, day, at in (("a1", "2026-09-27", "2026-09-27T15:00:00+00:00"),   # 前一天（當天最新）
                         ("a2", "2026-09-28", "2026-09-28T13:00:00+00:00"),   # 被引用
                         ("a3", "2026-09-28", "2026-09-28T14:00:00+00:00"),   # 沒人引用 → 清
                         ("a4", "2026-09-28", "2026-09-28T16:00:00+00:00")):  # 最新
        storage.save_consensus_snapshot(_snap(sid=sid, as_of=day, at=at))
        storage.save_consensus_detail(_detail(sid=sid, as_of=day, at=at))
    gone = storage.prune_consensus_versions({"a2"})
    snaps = storage.consensus_snapshots_by_id(["a1", "a2", "a3", "a4"])
    assert set(snaps) == {"a1", "a2", "a4"}                   # 每日稽核快照照留
    assert storage.get_consensus_detail_by_id("a2") is not None   # 被引用的明細照留
    assert storage.get_consensus_detail_by_id("a4") is not None   # 最新明細照留
    assert storage.get_consensus_detail_by_id("a1") is None and storage.get_consensus_detail_by_id("a3") is None
    assert gone == {"details": 2, "snapshots": 1}


def test_a_reader_never_sees_a_publish_committed_midway_postgres():
    """REPEATABLE READ：讀取端先讀了指標（舊），發布在中途提交，接著讀結果仍是舊的那一份。"""
    st = _postgres()
    st.save_opportunity_analysis(_rec(sid="v1", price=100.0))
    st.publish_consensus({"AAA": "v1"}, published_at="t1")
    read_pointer, committed = threading.Event(), threading.Event()

    def publisher():
        read_pointer.wait(5)
        with st.transaction():
            st.save_opportunity_analysis(_rec(sid="v2", price=105.0,
                                              computed_at="2026-09-29T15:00:00Z"))
            st.publish_consensus({"AAA": "v2"}, published_at="t2")
        committed.set()

    t = threading.Thread(target=publisher)
    t.start()
    with st.snapshot_read():
        pointer = st.published_consensus(["AAA"])["AAA"]
        read_pointer.set()
        assert committed.wait(5)
        rec = st.opportunity_analyses()["AAA"]
    t.join(5)
    assert (pointer, rec.consensus_snapshot_id) == ("v1", "v1")       # 全舊，不是半新半舊
    assert st.published_consensus(["AAA"])["AAA"] == "v2"            # 交易外看得到全新


def test_a_single_write_waits_for_a_publish_holding_the_row_postgres():
    """`FOR UPDATE`：發布交易鎖住結果列時，單筆刷新的交易要等它提交，然後在新資料上判斷。"""
    st = _postgres()
    st.save_opportunity_analysis(_rec(sid="v1", computed_at="2026-09-28T15:00:00Z"))
    locked, release, timing = threading.Event(), threading.Event(), {}

    def publisher():
        with st.transaction():
            st.opportunity_analyses_for_update(["AAA"])
            locked.set()
            release.wait(5)
            st.save_opportunity_analysis(_rec(sid="v2", computed_at="2026-09-29T15:00:00Z"))

    t = threading.Thread(target=publisher)
    t.start()
    assert locked.wait(5)
    threading.Timer(0.5, release.set).start()
    t0 = time.monotonic()
    with st.transaction():
        seen = st.opportunity_analyses_for_update(["AAA"])["AAA"]
        timing["waited"] = time.monotonic() - t0
    t.join(5)
    assert timing["waited"] >= 0.4                                   # 等到發布提交
    assert seen.consensus_snapshot_id == "v2"                        # 判斷用的是提交後的資料


# ---------- API：掃描期間的已發布版本 ----------

def _board_versions(env) -> dict:
    board = env.board()
    out = {}
    for section in ("picks", "watch"):
        for b in board[section]["boards"].values():
            for e in b["entries"]:
                if e["consensus"]:
                    out[e["symbol"]] = e["consensus"].get("snapshot_id")
    return out


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_consensus_changes_during_an_interrupted_scan_and_a_cross_day_resume(backend):
    st = MemoryStorage() if backend == "memory" else _postgres()
    env = Env(storage=st, watch=FIXTURE_SYMBOLS)
    assert env.drive()[-1]["done"]                                   # 第一次發布
    first = _board_versions(env)
    assert first and all(first.values())
    pointers_before = st.published_consensus(list(first))
    assert pointers_before == first

    # 第二次掃描：分析師資料全部更新（新版本），選擇權分析到一半被限流中斷。
    env.now += timedelta(minutes=5)
    env.fail["MSFT"] = RateLimitedError("Yahoo 429（測試）", retry_after_seconds=60)
    last = env.drive()[-1]
    assert not last["done"] and last["stopped_reason"]
    run = st.open_scan_run()
    frozen = {e["symbol"]: e["snapshot_id"] for e in run.frozen_scope}
    assert all(frozen.values()) and set(frozen.values()).isdisjoint(set(first.values()))
    # 掃描期間：排行榜仍是上一版（推薦名單、共識版本都沒變）。
    assert _board_versions(env) == first

    # 隔天：MSFT 的分析師資料又變了一次（第三版），然後手動繼續。
    env.fail.clear()
    env.now += timedelta(days=1)
    env.client.app.state.job_gate._today = lambda: env.now.date()
    latest = st.latest_consensus_snapshots(["MSFT"], source="fixture")["MSFT"]
    st.save_consensus_snapshot(dataclasses.replace(            # 另一次刷新產生的新版本
        latest, snapshot_id="msft-third", computed_at=(env.now).isoformat()))
    third = st.latest_consensus_snapshots(["MSFT"], source="fixture")["MSFT"].snapshot_id
    assert third != frozen["MSFT"]
    assert _board_versions(env) == first                             # 還沒發布，照舊
    done = env.drive({"scan_id": run.scan_id})[-1]
    assert done["done"]
    # 發布後：每一檔都是凍結時綁定的版本（跨日續跑沒有重讀最新的第三版混入）。
    records = st.opportunity_analyses()
    for symbol, sid in frozen.items():
        if records.get(symbol) and records[symbol].result is not None:
            assert records[symbol].consensus_snapshot_id == sid, symbol
    assert st.published_consensus(list(frozen)) == {
        s: sid for s, sid in frozen.items() if records.get(s)}
    assert _board_versions(env)["MSFT"] == frozen["MSFT"]


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_a_scan_publish_that_fails_midway_keeps_the_previous_version(backend, monkeypatch):
    st = MemoryStorage() if backend == "memory" else _postgres()
    env = Env(storage=st, watch=FIXTURE_SYMBOLS)
    assert env.drive()[-1]["done"]
    before_records = {s: r.consensus_snapshot_id for s, r in st.opportunity_analyses().items()}
    before_pointers = st.published_consensus(None)
    env.now += timedelta(minutes=5)

    real = st.publish_consensus

    def boom(pointers, *, published_at, only_missing=False):
        if only_missing:                                          # 掃描開始時的凍結照常
            return real(pointers, published_at=published_at, only_missing=True)
        raise RuntimeError("發布交易中途失敗（測試）")
    monkeypatch.setattr(st, "publish_consensus", boom)
    with pytest.raises(RuntimeError):
        env.drive()
    assert {s: r.consensus_snapshot_id for s, r in st.opportunity_analyses().items()} == before_records
    monkeypatch.undo()
    # 已發布的版本沒有被這次失敗的發布改動（掃描開始時只補「還沒有指標」的股票）。
    assert st.published_consensus(list(before_pointers)) == before_pointers
    assert st.open_scan_run() is not None                          # 沒有標成已發布


def test_the_v3_shaped_tables_are_a_write_through_latest_value_mirror_postgres():
    """V3.1 收尾：版本存在 `consensus_versions`／`consensus_detail_versions`；V3 形狀的
    `consensus_snapshots`（主鍵 (symbol, as_of)）與 `consensus_details`（主鍵 symbol）維持原樣，
    同一個交易裡只寫「最新值」——回滾到 V3 程式時舊程式讀到最新資料、`ON CONFLICT` 寫入不會失敗。"""
    import psycopg
    st = _postgres()
    for sid, at in (("m1", "2026-09-28T13:00:00+00:00"), ("m2", "2026-09-28T16:00:00+00:00"),
                    ("m0", "2026-09-28T09:00:00+00:00")):          # m0：較舊的版本晚到，不能蓋掉鏡像
        st.save_consensus_snapshot(_snap(sid=sid, at=at, mean=sid))
        st.save_consensus_detail(_detail(sid=sid, at=at))
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        versions = conn.execute("SELECT count(*) FROM consensus_versions").fetchone()[0]
        detail_versions = conn.execute("SELECT count(*) FROM consensus_detail_versions").fetchone()[0]
        mirror = conn.execute("SELECT computed_at, snapshot->>'mean' FROM consensus_snapshots").fetchall()
        mirror_d = conn.execute("SELECT computed_at FROM consensus_details").fetchall()
        pks = sorted(r[0] for r in conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE contype = 'p' AND conrelid "
            "IN ('consensus_snapshots'::regclass, 'consensus_details'::regclass)"))
    assert versions == 3 and detail_versions == 3                    # 三個版本都在
    assert mirror == [("2026-09-28T16:00:00+00:00", "m2")]           # 鏡像只有最新值
    assert mirror_d == [("2026-09-28T16:00:00+00:00",)]
    assert pks == ["PRIMARY KEY (symbol)", "PRIMARY KEY (symbol, as_of)"]   # V3 的主鍵原封不動
    assert set(st.consensus_snapshots_by_id(["m0", "m1", "m2"])) == {"m0", "m1", "m2"}
