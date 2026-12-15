"""PRE-RELEASE-DB-AUDIT-001 重現：#463 修剪刪掉的版本，會不會在下一次冷啟動被 `_MIGRATIONS` 的 legacy 回填「復活」？

只連本機測試 Postgres（OC_TEST_DATABASE_URL），會 TRUNCATE 共識相關表——絕對不要指向 Production。
用法：PYTHONPATH=. OC_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/octest .venv/bin/python <this file>
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import psycopg

from api_app import consensus_prune
from api_app.consensus_prune import PrunePolicy
from api_app.storage import ConsensusDetailRecord, ConsensusSnapshotRecord
from api_app.storage import postgres as pg

URL = os.environ["OC_TEST_DATABASE_URL"]
assert "127.0.0.1" in URL or "localhost" in URL, "本腳本只准連本機測試庫"
NOW = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
TABLES = ("consensus_snapshots, consensus_details, consensus_published, consensus_versions, "
          "consensus_detail_versions, opportunity_analysis, scan_runs, scan_items, maintenance_runs, scenarios")


def counts(conn):
    q = lambda sql: conn.execute(sql).fetchone()[0]
    return {"consensus_versions": q("SELECT count(*) FROM consensus_versions"),
            "legacy_ids": q("SELECT count(*) FROM consensus_versions WHERE snapshot_id LIKE 'legacy:%'"),
            "consensus_detail_versions": q("SELECT count(*) FROM consensus_detail_versions"),
            "consensus_snapshots_mirror": q("SELECT count(*) FROM consensus_snapshots")}


def main():
    st = pg.PostgresStorage(URL)
    st._ensure_schema()
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY")
    # 一檔股票、10 個交易日各刷新一次（60～69 天前），外加今天一次並發布——典型「每日掃描」形狀。
    for i, days_ago in enumerate([*range(69, 59, -1), 0]):
        day = (NOW - timedelta(days=days_ago)).date().isoformat()
        at = (NOW - timedelta(days=days_ago)).isoformat()
        sid = f"v{i:02d}"
        st.save_consensus_snapshot(ConsensusSnapshotRecord(symbol="AAA", as_of=day, source="yahoo-udh",
                                   is_fixture=False, snapshot={"mean": "100"}, computed_at=at, snapshot_id=sid))
        st.save_consensus_detail(ConsensusDetailRecord(symbol="AAA", as_of=day, source="yahoo-udh",
                                 detail={"series": []}, computed_at=at, snapshot_id=sid))
    st.publish_consensus({"AAA": "v10"}, published_at=NOW.isoformat())
    out = {}
    with psycopg.connect(URL) as conn:
        out["before_prune"] = counts(conn)
    report = consensus_prune.run(st, now=NOW, policy=PrunePolicy(mode="delete"), record=False)
    out["prune_report_deleted"] = report.get("deleted")
    with psycopg.connect(URL) as conn:
        out["after_prune"] = counts(conn)
    # 模擬 Vercel 冷啟動：新 process 的 `_schema_ready` 是空的，會重跑 _SCHEMA＋_MIGRATIONS。
    pg._schema_ready.clear()
    pg.PostgresStorage(URL)._ensure_schema()
    with psycopg.connect(URL) as conn:
        out["after_cold_start"] = counts(conn)
        out["resurrected_ids"] = [r[0] for r in conn.execute(
            "SELECT snapshot_id FROM consensus_versions WHERE snapshot_id LIKE 'legacy:%' ORDER BY 1").fetchall()]
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
