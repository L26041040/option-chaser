"""PRE-RELEASE-DB-AUDIT-001 量測：冷啟動每次都跑的 legacy 回填（`_MIGRATIONS` 的兩句 INSERT…SELECT…WHERE NOT EXISTS），
在相容鏡像 `consensus_snapshots` 隨時間累積後要花多久（即使什麼都不插入）。只連本機測試 Postgres。"""
from __future__ import annotations

import json
import os
import statistics
import time

import psycopg

from api_app.storage import postgres as pg

URL = os.environ["OC_TEST_DATABASE_URL"]
assert "127.0.0.1" in URL or "localhost" in URL, "本腳本只准連本機測試庫"
BACKFILL = pg._MIGRATIONS[pg._MIGRATIONS.index("INSERT INTO consensus_versions"):
                          pg._MIGRATIONS.index("CREATE TABLE IF NOT EXISTS consensus_published (\n    symbol")]


def main():
    res = []
    with psycopg.connect(URL, autocommit=True) as conn:
        for k in (7, 52, 252):
            conn.execute("TRUNCATE consensus_snapshots, consensus_versions, consensus_details, consensus_detail_versions")
            conn.execute(
                "INSERT INTO consensus_snapshots (symbol, as_of, source, is_fixture, snapshot, computed_at) "
                "SELECT 'S' || lpad(s::text, 3, '0'), (date '2026-01-01' + d)::text, 'yahoo-udh', false, "
                "jsonb_build_object('mean', '100', 'pad', md5(s::text || d::text)), "
                "(timestamp '2026-01-01' + d * interval '1 day')::text "
                "FROM generate_series(1, 503) s, generate_series(0, %s - 1) d", (k,))
            conn.execute(BACKFILL)                                   # 第一次：真的補進版本表
            conn.execute("ANALYZE consensus_snapshots"); conn.execute("ANALYZE consensus_versions")
            times = []
            for _ in range(5):                                       # 之後每次冷啟動：什麼都不插入，但仍掃兩張表
                t = time.perf_counter(); conn.execute(BACKFILL); times.append((time.perf_counter() - t) * 1000)
            res.append({"mirror_rows_per_symbol": k, "mirror_rows": 503 * k,
                        "noop_backfill_ms_median": round(statistics.median(times), 1)})
        conn.execute("TRUNCATE consensus_snapshots, consensus_versions, consensus_details, consensus_detail_versions")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
