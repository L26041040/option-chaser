"""#463 容量模擬：本機 Postgres（真實 DDL）上，每週一次 503 檔全掃、持續一年，量「永久不修剪」vs「P4 修剪」的版本表大小。
每個版本用真實形狀的 JSON（約 2.3 KB 快照＋4.8 KB 明細，來自回報#186 的基準量測）；每週跑一次修剪（delete 模式、30 天、保留最新 3 個）。
用法：PYTHONPATH=<repo> OC_TEST_DATABASE_URL=... python prune_simulation.py [weeks=52]
"""
from __future__ import annotations
import json, os, random, sys
from datetime import datetime, timedelta, timezone
import psycopg
from api_app import consensus_prune
from api_app.consensus_prune import PrunePolicy
from api_app.storage import ConsensusDetailRecord, ConsensusSnapshotRecord
from api_app.storage.postgres import PostgresStorage
from api_app.sp500_constituents import CONSTITUENTS

url = os.environ["OC_TEST_DATABASE_URL"]; weeks = int(sys.argv[1]) if len(sys.argv) > 1 else 52
st = PostgresStorage(url); st._ensure_schema()
with psycopg.connect(url, autocommit=True) as c:
    c.execute("TRUNCATE consensus_snapshots, consensus_details, consensus_published, consensus_versions, consensus_detail_versions, maintenance_runs, scenarios, opportunity_analysis, scan_runs, scan_items RESTART IDENTITY")
random.seed(3)
syms = [r[0] for r in CONSTITUENTS]
snap_pad = lambda: {"mean": "100.5", "stdev": "9.1", "series": [{"on": f"2022-{i%12+1:02d}-28", "dispersion": round(random.random() * .3, 4)} for i in range(60)],
                    "pad": "".join(random.choice("abcdefghij") for _ in range(900))}
det_pad = lambda: {"effective": [{"firm": f"F{i}", "target": round(random.random() * 400, 2)} for i in range(30)], "series": [{"on": f"2022-{i%12+1:02d}-28", "d": round(random.random() * .3, 4)} for i in range(60)],
                   "pad": "".join(random.choice("abcdefghij") for _ in range(1800))}
start = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
sizes = lambda: psycopg.connect(url, autocommit=True).execute(
    "SELECT pg_total_relation_size('consensus_versions') + pg_total_relation_size('consensus_detail_versions'), (SELECT count(*) FROM consensus_versions)").fetchone()
per_pass = None; rows = []
for w in range(weeks):
    now = start + timedelta(days=7 * w)
    pointers = {}
    for s in syms:
        sid = f"{s}-{w}"
        at = now.isoformat(); day = now.date().isoformat()
        st.save_consensus_snapshot(ConsensusSnapshotRecord(symbol=s, as_of=day, source="yahoo-udh", is_fixture=False, snapshot=snap_pad(), computed_at=at, snapshot_id=sid))
        st.save_consensus_detail(ConsensusDetailRecord(symbol=s, as_of=day, source="yahoo-udh", detail=det_pad(), computed_at=at, snapshot_id=sid))
        pointers[s] = sid
    st.publish_consensus(pointers, published_at=now.isoformat())
    rep = consensus_prune.run(st, now=now, policy=PrunePolicy(mode="delete"), trigger="simulation")
    if w + 1 in (1, 4, 13, 26, 39, 52) or w + 1 == weeks:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("VACUUM FULL consensus_versions"); c.execute("VACUUM FULL consensus_detail_versions")
        size, n = sizes()
        rows.append({"week": w + 1, "versions_kept": n, "versions_without_pruning": (w + 1) * len(syms),
                     "mb_with_pruning": round(size / 1e6, 1), "last_deleted": rep["deleted_versions"]})
        print(json.dumps(rows[-1]), flush=True)
per_version = rows[0]["mb_with_pruning"] / rows[0]["versions_kept"]
print(json.dumps({"mb_per_version_incl_index": round(per_version * 1e6), "no_prune_mb_52w": round(per_version * 52 * len(syms), 1)}))
