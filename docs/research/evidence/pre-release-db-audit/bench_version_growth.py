"""PRE-RELEASE-DB-AUDIT-001 量測：共識版本數成長時，排行榜每次載入都會跑的兩條查詢變慢多少？
（`latest_consensus_snapshots` 的 DISTINCT ON＋排序、`consensus_snapshots_by_id`）。

只連本機測試 Postgres，會 TRUNCATE 共識版本表——絕對不要指向 Production。合成資料：503 檔 × K 個版本，
快照 JSON 約 3.5 KB（不易壓縮，接近 Production 量到的 2.3 KB 壓縮後大小）。
"""
from __future__ import annotations

import json
import os
import statistics
import time

import psycopg

URL = os.environ["OC_TEST_DATABASE_URL"]
assert "127.0.0.1" in URL or "localhost" in URL, "本腳本只准連本機測試庫"
SYMBOLS = 503
LATEST = ("SELECT DISTINCT ON (symbol) symbol, as_of, source, is_fixture, snapshot, computed_at, snapshot_id "
          "FROM consensus_versions WHERE symbol = ANY(%s) AND source = %s "
          "ORDER BY symbol, as_of DESC, computed_at DESC, snapshot_id DESC")
BY_ID = ("SELECT symbol, as_of, source, is_fixture, snapshot, computed_at, snapshot_id "
         "FROM consensus_versions WHERE snapshot_id = ANY(%s)")


def seed(conn, k: int) -> None:
    conn.execute("TRUNCATE consensus_versions")
    conn.execute(
        "INSERT INTO consensus_versions (snapshot_id, symbol, as_of, source, is_fixture, snapshot, computed_at) "
        "SELECT md5(s::text || ':' || d::text), 'S' || lpad(s::text, 3, '0'), "
        "(date '2026-01-01' + d)::text, 'yahoo-udh', false, "
        "jsonb_build_object('mean', '100', 'pad', (SELECT string_agg(md5(random()::text), '') "
        "  FROM generate_series(1, 55) WHERE s > 0 AND d >= 0)), "
        "(timestamp '2026-01-01' + d * interval '1 day')::text "
        "FROM generate_series(1, %s) s, generate_series(0, %s - 1) d", (SYMBOLS, k))
    conn.execute("ANALYZE consensus_versions")


def timed(conn, sql, params, n=7):
    out = []
    for _ in range(n):
        t = time.perf_counter()
        rows = conn.execute(sql, params).fetchall()
        out.append((time.perf_counter() - t) * 1000)
    wire = sum(len(r[4] if isinstance(r[4], str) else json.dumps(r[4])) for r in rows)
    return round(statistics.median(out), 1), len(rows), wire


def main():
    symbols = [f"S{i:03d}" for i in range(1, SYMBOLS + 1)]
    results = []
    with psycopg.connect(URL, autocommit=True) as conn:
        for k in (3, 7, 26, 52):
            seed(conn, k)
            size = conn.execute("SELECT pg_total_relation_size('consensus_versions')").fetchone()[0]
            latest_ms, n, wire = timed(conn, LATEST, (symbols, "yahoo-udh"))
            ids = [r[0] for r in conn.execute(
                "SELECT DISTINCT ON (symbol) snapshot_id FROM consensus_versions "
                "ORDER BY symbol, as_of DESC").fetchall()]
            byid_ms, _, _ = timed(conn, BY_ID, (ids,))
            plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + LATEST,
                                (symbols, "yahoo-udh")).fetchone()[0][0]
            results.append({"versions_per_symbol": k, "versions": k * SYMBOLS,
                            "table_bytes": size, "latest_query_ms_median": latest_ms,
                            "by_id_query_ms_median": byid_ms, "rows_returned": n,
                            "snapshot_json_bytes_returned": wire,
                            "plan_top": plan["Plan"]["Node Type"],
                            "shared_buffers_hit_read": [plan["Plan"].get("Shared Hit Blocks"),
                                                        plan["Plan"].get("Shared Read Blocks")]})
        conn.execute("TRUNCATE consensus_versions")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
