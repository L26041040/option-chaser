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

def test_details_by_ids_reads_many_versions_in_one_call_and_skips_unknown_ids(storage):
    """V3.3-C（#449）：排行榜一次批次讀目前分頁每一列的明細（不是每檔一個查詢）——記憶體與 Postgres 同一個行為。"""
    for sid, sym in (("d1", "AAA"), ("d2", "BBB"), ("d3", "CCC")):
        storage.save_consensus_snapshot(_snap(symbol=sym, sid=sid))
        storage.save_consensus_detail(_detail(symbol=sym, sid=sid))
    got = storage.consensus_details_by_ids(["d1", "d3", "nope", "d1"])
    assert set(got) == {"d1", "d3"}                                  # 不存在的 id 不出現、重複的 id 只回一次
    assert got["d1"].symbol == "AAA" and got["d3"].symbol == "CCC"
    assert got["d1"] == storage.get_consensus_detail_by_id("d1")     # 與逐筆讀同一份內容
    assert storage.consensus_details_by_ids([]) == {}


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

    # 第二次掃描：分析師資料全部更新（新版本，逐檔發布），選擇權分析到一半被限流中斷。
    env.now += timedelta(minutes=5)
    env.fail["MSFT"] = RateLimitedError("Yahoo 429（測試）", retry_after_seconds=60)
    last = env.drive()[-1]
    assert not last["done"] and last["stopped_reason"]
    run = st.open_scan_run()
    bound = {i.symbol: i.entry["snapshot_id"] for i in st.list_scan_items(run.scan_id)
             if i.symbol in FIXTURE_SYMBOLS}
    assert set(bound) == set(FIXTURE_SYMBOLS)
    assert all(bound.values()) and set(bound.values()).isdisjoint(set(first.values()))
    # V3.2：共識逐檔發布——中斷時排行榜的共識已經是這次掃描綁定的新版本（不是上一版），
    # 還沒重新分析的股票策略仍是上一版、標示「待重新分析」且不排名，不會和新共識錯配。
    assert _board_versions(env) == bound
    board = env.board()
    stale = [e for sec in ("picks", "watch") for b in board[sec]["boards"].values()
             for e in b["entries"] if e["state"] == "stale_strategy"]
    assert stale and all(e["rank_eligible"] is False for e in stale)

    # 隔天：MSFT 的分析師資料又變了一次（第三版，另一次刷新寫的、沒發布），然後手動繼續。
    env.fail.clear()
    env.now += timedelta(days=1)
    env.client.app.state.job_gate._today = lambda: env.now.date()
    latest = st.latest_consensus_snapshots(["MSFT"], source="fixture")["MSFT"]
    st.save_consensus_snapshot(dataclasses.replace(
        latest, snapshot_id="msft-third", computed_at=(env.now).isoformat()))
    third = st.latest_consensus_snapshots(["MSFT"], source="fixture")["MSFT"].snapshot_id
    assert third != bound["MSFT"]
    assert _board_versions(env) == bound                             # 還沒發布，照舊
    done = env.drive({"scan_id": run.scan_id})[-1]
    assert done["done"]
    # 續跑完成：每一檔分析用的都是綁定的版本（跨日續跑沒有重讀最新的第三版混入），指標也沒被拉走。
    records = st.opportunity_analyses()
    for symbol, sid in bound.items():
        if records.get(symbol) and records[symbol].result is not None:
            assert records[symbol].consensus_snapshot_id == sid, symbol
    assert st.published_consensus(list(bound)) == bound
    assert _board_versions(env)["MSFT"] == bound["MSFT"]


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_a_stock_publish_that_fails_midway_leaves_no_half_result_and_resumes(backend, monkeypatch):
    """V3.2 沒有「結束時一次發布」：每檔各一個交易。一檔發布到一半失敗，那一檔的寫入整個回滾（已發布的
    策略結果不變、掃描項目沒有被標成完成），掃描停在可繼續的狀態；修好後續跑，結果與沒壞過一樣。"""
    st = MemoryStorage() if backend == "memory" else _postgres()
    env = Env(storage=st, watch=FIXTURE_SYMBOLS)
    assert env.drive()[-1]["done"]
    before_records = {s: r.consensus_snapshot_id for s, r in st.opportunity_analyses().items()}
    env.now += timedelta(minutes=5)

    def boom(record):
        raise RuntimeError("發布交易中途失敗（測試）")
    monkeypatch.setattr(st, "save_opportunity_analysis", boom)
    with pytest.raises(RuntimeError):
        env.drive()
    # 已發布的策略結果一筆都沒變（沒有半個結果）；失敗那一檔也沒有被標成完成。
    assert {s: r.consensus_snapshot_id for s, r in st.opportunity_analyses().items()} == before_records
    run = st.open_scan_run()
    assert run is not None and run.status == "interrupted_v2" and run.interrupt_reason == "error"
    assert all(i.status != "done" for i in st.list_scan_items(run.scan_id))
    monkeypatch.undo()
    # 修好之後手動繼續：同一個掃描走完，結果都換成這次綁定的新版本。
    done = env.drive({"scan_id": run.scan_id})[-1]
    assert done["done"] and done["scan"]["status"] in ("complete", "partial")   # 走完（有沒有合格策略的股票是資料本身）
    assert done["scan"]["scan_id"] == run.scan_id                                # 同一個掃描
    bound = {i.symbol: i.entry["snapshot_id"] for i in st.list_scan_items(run.scan_id)}
    for symbol, r in st.opportunity_analyses().items():
        if r.result is not None and symbol in bound:
            assert r.consensus_snapshot_id == bound[symbol], symbol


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
