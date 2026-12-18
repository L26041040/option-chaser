"""DB-04（#472，PRE-RELEASE-DB-FIX）：掃描紀錄（`scan_runs`／`scan_items`）的生命週期。

在記憶體假體與真的 Postgres 上驗證（沒有 `OC_TEST_DATABASE_URL` 時 Postgres 那組會跳過＝沒被驗證過）：
- 已結束且滿 180 天的掃描連同它的項目被清；統計與 dry-run 的數字一致；冪等；
- **永遠保留**：未完成的掃描（兩代狀態值；含等待額度／手動暫停／異常中斷／背景任務停滯）、最近一次已發布的掃描；
- 預設 dry-run、只寫一列 `maintenance_runs`；`delete` 才刪；`off` 什麼都不做；錯誤設定不會變成刪除；
- 與背景任務的競態：清理與續跑／喚醒交錯、已被清掉的掃描收到喚醒訊息 → 無害；
- 排行榜頂端的掃描標示（讀最近一次發布的掃描）不受影響；掃描進度查詢、續跑、重試不受影響；
- 接在既有每日 cleanup cron 上（回應多一個 `scan_records`，`run_retention` 的契約不變）。
"""
from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api_app import data_lifecycle, scan_prune
from api_app.main import create_app
from api_app.scan_prune import ScanPrunePolicy
from api_app.storage import ScanItem, ScanRun
from api_app.storage.memory import MemoryStorage

TEST_DB_URL = os.environ.get("OC_TEST_DATABASE_URL")
NOW = datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc)
_TABLES = "scan_runs, scan_items, maintenance_runs, owners, browser_identities, owner_settings, scenarios, " \
          "results, current_results, snapshots, events, system_settings, main_account, rate_limits, " \
          "operational_metrics, diagnostics, job_runs, consensus_versions, consensus_detail_versions, " \
          "consensus_snapshots, consensus_details, consensus_published, opportunity_analysis"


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


def _ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def _scan(storage, sid, days_ago, *, status="complete", published=False, n_items=3, finished=True, **kw):
    started = _ago(days_ago)
    ok = storage.create_scan_run(ScanRun(
        scan_id=sid, scope="all", owner_id=None, owner_role="superuser", started_at=started, updated_at=started,
        step="done" if finished else "options", status=status, analyst_since=started, budget_day="2026-06-01",
        published_at=_ago(days_ago - 0.01) if published else None,
        finished_at=_ago(days_ago - 0.01) if finished else None, **kw))
    assert ok, sid
    if n_items:
        storage.put_scan_items(sid, [ScanItem(scan_id=sid, symbol=f"S{i}", status="done", origin="watched",
                                              record={"pad": "x" * 100}) for i in range(n_items)])


def _ids(storage):
    return {sid for sid in ("old1", "old2", "old3", "edge", "recent", "open_v1", "open_v2", "live")
            if storage.get_scan_run(sid) is not None}


POLICY = ScanPrunePolicy(mode="delete", retention_days=180)


def _seed(storage):
    """四個已結束、超過 180 天的掃描（400／300／200／181 天前，各 3 個項目）＋一個 10 天前的、也是最近一次發布的。"""
    _scan(storage, "old1", 400, status="complete", published=True)
    _scan(storage, "old2", 300, status="abandoned")
    _scan(storage, "old3", 200, status="partial", published=True)
    _scan(storage, "edge", 181, status="complete", published=True)                        # 剛過期限一天
    _scan(storage, "recent", 10, status="complete", published=True)                       # 最近一次發布 → 一定留


def test_dry_run_reports_what_would_go_and_deletes_nothing(storage):
    _seed(storage)
    before = _ids(storage)
    report = scan_prune.run(storage, now=NOW, policy=ScanPrunePolicy(mode="dry_run"))
    assert report["mode"] == "dry_run" and report["deleted_scans"] == 0 and report["deleted_items"] == 0
    assert report["deletable_scans"] == 4 and report["deletable_items"] == 12 and report["deletable_bytes"] > 0
    assert _ids(storage) == before
    runs = storage.list_maintenance_runs(job=scan_prune.JOB)
    assert len(runs) == 1 and runs[0]["mode"] == "dry_run" and runs[0]["report"]["deletable_scans"] == 4


def test_delete_removes_only_finished_scans_past_the_retention_and_their_items(storage):
    _seed(storage)
    report = scan_prune.run(storage, now=NOW, policy=POLICY)
    assert report["mode"] == "delete" and report["deleted_scans"] == 4 and report["deleted_items"] == 12
    assert _ids(storage) == {"recent"}
    assert storage.list_scan_items("old1") == [] and len(storage.list_scan_items("recent")) == 3
    assert storage.latest_published_scan().scan_id == "recent"


def test_a_second_run_is_idempotent_and_leaves_one_record_per_run(storage):
    _seed(storage)
    scan_prune.run(storage, now=NOW, policy=POLICY)
    again = scan_prune.run(storage, now=NOW, policy=POLICY)
    assert again["deleted_scans"] == 0 and again["deletable_scans"] == 0
    assert _ids(storage) == {"recent"}
    assert len(storage.list_maintenance_runs(job=scan_prune.JOB)) == 2


def test_unfinished_scans_are_never_purged_however_old(storage):
    """含等待額度、手動暫停、異常中斷、背景任務停滯——它們隨時可以續跑，期限對它們無效。"""
    _scan(storage, "old1", 300, status="complete", published=True)                        # 已結束的先建（記憶體版同一代只准一個未完成，建檔順序要先關後開）
    _scan(storage, "open_v1", 500, status="interrupted", finished=False, n_items=2)
    _scan(storage, "open_v2", 400, status="interrupted_v2", finished=False, n_items=2,
          v32={"bg": {"mode": "background", "paused": False, "next_wake_at": _ago(399)}})
    report = scan_prune.run(storage, now=NOW, policy=POLICY)
    assert report["protected_open"] == 2 and report["deleted_scans"] == 0                 # old1 是最近一次發布的 → 也留
    assert report["protected_latest_published"] == 1
    assert _ids(storage) == {"old1", "open_v1", "open_v2"}
    assert len(storage.list_scan_items("open_v2")) == 2
    storage.update_scan_run("open_v2", {"status": "running_v2"})
    assert scan_prune.run(storage, now=NOW, policy=POLICY)["deleted_scans"] == 0
    storage.update_scan_run("open_v2", {"status": "abandoned", "finished_at": _ago(1)})   # 結束了，而且剛結束 → 還是在期限內
    assert scan_prune.run(storage, now=NOW, policy=POLICY)["deleted_scans"] == 0


def test_the_latest_published_scan_is_kept_even_when_it_is_older_than_the_retention(storage):
    _scan(storage, "old1", 500, status="complete", published=True)
    _scan(storage, "old2", 400, status="partial", published=True)                         # 最近一次發布（雖然很舊）
    _scan(storage, "old3", 450, status="abandoned")
    report = scan_prune.run(storage, now=NOW, policy=POLICY)
    assert report["deleted_scans"] == 2 and report["protected_latest_published"] == 1
    assert _ids(storage) == {"old2"}
    assert storage.latest_published_scan().scan_id == "old2"                              # 排行榜頂端的標示讀得到


def test_the_age_is_counted_from_the_end_of_the_scan(storage):
    _scan(storage, "old1", 400, status="complete", published=True)
    storage.update_scan_run("old1", {"finished_at": _ago(5)})                             # 很早開始、5 天前才結束
    _scan(storage, "old2", 190, status="abandoned")
    report = scan_prune.run(storage, now=NOW, policy=POLICY)
    assert report["deleted_scans"] == 1 and _ids(storage) == {"old1"}


def test_policy_defaults_to_dry_run_and_bad_values_never_turn_into_delete():
    assert ScanPrunePolicy.from_env({}) == ScanPrunePolicy(mode="dry_run", retention_days=180)
    for bad in ("", "yes", "true", "1", "dryrun", "删除", "del"):
        assert ScanPrunePolicy.from_env({"SCAN_RECORD_PRUNE": bad}).mode == "dry_run", bad    # 打錯字＝預設 dry-run，不是刪除也不是關閉
    assert ScanPrunePolicy.from_env({"SCAN_RECORD_PRUNE": " DELETE "}).mode == "delete"
    assert ScanPrunePolicy.from_env({"SCAN_RECORD_PRUNE": "OFF"}).mode == "off"
    assert ScanPrunePolicy.from_env({"SCAN_RECORD_RETENTION_DAYS": "7"}).retention_days == 180     # 下限 30，太小不採用
    assert ScanPrunePolicy.from_env({"SCAN_RECORD_RETENTION_DAYS": "abc"}).retention_days == 180
    assert ScanPrunePolicy.from_env({"SCAN_RECORD_RETENTION_DAYS": "365"}).retention_days == 365


def test_mode_off_does_nothing_and_leaves_no_run_record(storage):
    _seed(storage)
    before = _ids(storage)
    assert scan_prune.run(storage, now=NOW, policy=ScanPrunePolicy(mode="off")) == {"mode": "off"}
    assert _ids(storage) == before and storage.list_maintenance_runs(job=scan_prune.JOB) == []


def test_the_maintenance_wrapper_is_dry_run_by_default_and_never_raises(storage, monkeypatch):
    _seed(storage)
    monkeypatch.delenv("SCAN_RECORD_PRUNE", raising=False)
    out = data_lifecycle.run_scan_record_maintenance(storage, now=NOW)
    assert out["mode"] == "dry_run" and out["deletable_scans"] == 4 and len(_ids(storage)) == 5
    assert data_lifecycle.run_scan_record_maintenance(storage, now=NOW, dry_run=True)["deleted_scans"] == 0
    assert len(storage.list_maintenance_runs(job=scan_prune.JOB)) == 1                    # dry_run=True（呼叫端要求不寫）沒有留紀錄
    monkeypatch.setenv("SCAN_RECORD_PRUNE", "delete")
    assert data_lifecycle.run_scan_record_maintenance(storage, now=NOW)["deleted_scans"] == 4

    class Broken(MemoryStorage):
        def purge_scan_runs(self, *a, **k):
            raise RuntimeError("boom")
    assert "error" in data_lifecycle.run_scan_record_maintenance(Broken(), now=NOW)


# ---------- 與背景任務的競態 ----------

def test_a_scan_whose_status_changes_between_planning_and_deleting_is_not_purged(monkeypatch):
    """競態探針：清理已經挑好候選、還沒執行 DELETE 的那一刻，另一條連線把候選之一改回未完成（程式裡沒有這種轉換，這是最壞情況）。
    刪除敘述自己再確認一次狀態——那個掃描和它的項目都不會被刪。"""
    import psycopg
    st = _postgres()
    _scan(st, "old1", 300, status="complete", published=True)                              # 最近一次發布 → 留
    _scan(st, "old2", 280, status="interrupted", finished=False)                           # 未完成（第一代；第二代的唯一性留給探針改動的那一筆）→ 留
    _scan(st, "old3", 250, status="abandoned", n_items=4)                                  # 候選；刪除前被改成未完成
    _scan(st, "old4", 240, status="abandoned", n_items=2)                                  # 一般候選 → 刪
    fired: list[int] = []
    original = psycopg.Connection.execute

    def spy(self, query, *args, **kwargs):
        if not fired and isinstance(query, str) and query.lstrip().startswith("DELETE FROM scan_runs"):
            fired.append(1)
            with psycopg.connect(TEST_DB_URL, autocommit=True) as other:
                other.execute("UPDATE scan_runs SET status = 'running_v2' WHERE scan_id = 'old3'")
        return original(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", spy)
    got = st.purge_scan_runs(_ago(180))
    monkeypatch.undo()
    assert fired == [1]
    assert st.get_scan_run("old3").status == "running_v2" and len(st.list_scan_items("old3")) == 4   # 完整留下
    assert st.get_scan_run("old4") is None and st.list_scan_items("old4") == []                        # 一般候選照刪
    assert st.get_scan_run("old1") is not None and st.get_scan_run("old2") is not None
    assert got["scans"] == 1                                                                           # 實際刪的是 old4


def test_purging_while_a_background_wake_advances_the_scan_never_corrupts_either_side():
    """兩條連線同時：一條反覆清理、另一條把一個未完成的掃描在 `interrupted_v2` ↔ `running_v2` 之間來回、並一直寫項目——
    掃描與它的項目完整保留，清理沒有出錯。"""
    st = _postgres()
    _scan(st, "old1", 300, status="complete", published=True)
    _scan(st, "live", 400, status="interrupted_v2", finished=False, n_items=5)
    errors: list[Exception] = []
    stop = threading.Event()

    def purger():
        try:
            while not stop.is_set():
                scan_prune.run(st, now=NOW, policy=POLICY)
        except Exception as e:                                                             # noqa: BLE001
            errors.append(e)

    def waker():
        try:
            for i in range(60):
                st.update_scan_run("live", {"status": "running_v2" if i % 2 == 0 else "interrupted_v2",
                                            "updated_at": _ago(0)})
                st.update_scan_item("live", "S0", {"attempts": i})
        except Exception as e:                                                             # noqa: BLE001
            errors.append(e)
        finally:
            stop.set()

    threads = [threading.Thread(target=purger), threading.Thread(target=waker)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert not errors, errors
    assert st.get_scan_run("live") is not None and len(st.list_scan_items("live")) == 5
    assert st.get_scan_run("old1") is not None                                              # 最近一次發布的，留


# ---------- 應用層：喚醒、進度查詢、cron ----------

def _app(storage):
    from tests._role_session import grant_role
    grant_role(storage, "superuser", owner_id="solo")
    return TestClient(create_app(identity_resolver=lambda: "solo", storage=storage, cron_secret="test-secret"))


def test_a_wake_for_a_purged_scan_is_a_harmless_noop(storage):
    _scan(storage, "gone", 300, status="abandoned")
    scan_prune.run(storage, now=NOW, policy=POLICY)
    assert storage.get_scan_run("gone") is None
    client = _app(storage)
    r = client.get("/api/cron/scan-wake", params={"scan_id": "gone", "seq": 1}, headers={"Authorization": "Bearer test-secret"})
    assert r.status_code == 200 and r.json()["result"] == "closed"


def test_scan_progress_and_the_leaderboard_banner_are_unaffected(storage):
    _scan(storage, "recent", 3, status="complete", published=True)
    _scan(storage, "old1", 300, status="abandoned")
    _scan(storage, "open", 250, status="interrupted_v2", finished=False)
    scan_prune.run(storage, now=NOW, policy=POLICY)
    client = _app(storage)
    state = client.get("/api/opportunity/scan")
    assert state.status_code == 200
    body = state.json()
    assert body["scan"]["scan_id"] == "open" and body["last_published"]["scan_id"] == "recent"


def test_the_daily_cleanup_cron_reports_scan_records_and_leaves_run_retention_alone(storage, monkeypatch):
    monkeypatch.delenv("SCAN_RECORD_PRUNE", raising=False)
    _seed(storage)
    client = _app(storage)
    r = client.get("/api/cron/cleanup-abandoned-owners", headers={"Authorization": "Bearer test-secret"})
    assert r.status_code == 200
    body = r.json()
    assert body["scan_records"]["mode"] == "dry_run" and "deletable_scans" in body["scan_records"]
    assert "scan_records" not in body["retention_rows_purged"]                              # run_retention 的契約不變
    assert len(_ids(storage)) == 5                                                          # 預設 dry-run：一個都沒刪
