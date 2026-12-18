"""#436 容量估算：把 S&P 500 倒檔（真實事件形狀）灌進**本機測試 Postgres** 的真實 `analyst_events` DDL，量實際每列大小。

只用本機 `OC_TEST_DATABASE_URL`（不碰 Production）；事件取自 yahoo_universe*.json（gitignored）。
若倒檔沒有目標價（v1），用合成的目標價字串補上形狀（寬度同真實值；大小估算對數值不敏感）。
用法：PYTHONPATH=<repo> OC_TEST_DATABASE_URL=... python capacity_estimate.py <universe.json> [N_SYMBOLS]
"""
from __future__ import annotations
import json, os, random, sys
from datetime import date
from decimal import Decimal

import psycopg
from api_app import analyst_events
from api_app.storage.postgres import PostgresStorage
from option_chaser.consensus import AnalystTargetRecord

random.seed(7)
path = sys.argv[1]
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
url = os.environ["OC_TEST_DATABASE_URL"]
st = PostgresStorage(url)
st._ensure_schema()
with psycopg.connect(url, autocommit=True) as c:
    c.execute("TRUNCATE analyst_events")

d = json.load(open(path))["symbols"]
total_events = 0
per_symbol = []
for i, (sym, v) in enumerate(d.items()):
    if limit and i >= limit:
        break
    info = v.get("info") or {}
    evs = info.get("events") or []
    if not evs:
        continue
    recs = []
    for e in evs:
        pt = e.get("pt")
        if pt is None and e.get("action") not in ("init", "main", "up", "down", "reit"):
            pt = None
        if pt is None:
            pt = round(random.uniform(20, 900), 2)
        prior = e.get("prior")
        recs.append(AnalystTargetRecord(
            symbol=sym, analyst_key=(e.get("firm") or "").lower(), firm=e.get("firm") or "",
            target_price=Decimal(str(pt)), published_on=date.fromisoformat(e["date"]), source="yahoo",
            action=e.get("pta") or e.get("action"),
            prior_target=Decimal(str(prior)) if prior else None))
    res = analyst_events.merge_window([], recs, seen_at="2026-12-14T00:00:00+00:00", aliases={})
    st.upsert_analyst_events(res.rows_to_write)
    total_events += len(res.rows_to_write)
    per_symbol.append(len(res.rows_to_write))

stats = st.analyst_event_stats()
with psycopg.connect(url, autocommit=True) as c:
    c.execute("VACUUM ANALYZE analyst_events")
    heap, idx, total = c.execute(
        "SELECT pg_relation_size('analyst_events'), pg_indexes_size('analyst_events'), "
        "pg_total_relation_size('analyst_events')").fetchone()
    dist = c.execute("SELECT count(*), count(distinct symbol) FROM analyst_events").fetchone()
per_symbol.sort()
out = {"symbols_with_events": len(per_symbol), "rows": stats["rows"], "heap_bytes": heap, "index_bytes": idx,
       "total_bytes": total, "bytes_per_row": round(total / max(stats["rows"], 1), 1),
       "rows_per_symbol": {"mean": round(sum(per_symbol) / len(per_symbol), 1), "median": per_symbol[len(per_symbol) // 2],
                           "max": per_symbol[-1]}}
print(json.dumps(out, indent=2))
