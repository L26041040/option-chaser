"""DB-03／DB-04（#471／#472）容量模擬：用 Production 實測的每列大小，在本機 Postgres 上逐日模擬「每日／每週一次全量掃描」，
每天跑一次與 Production 相同的維護（共識版本修剪＋V3 鏡像修剪＋掃描紀錄清理，`delete` 模式），量實際表大小。

**這是本機模擬（實測資料結構與演算法、假設的使用頻率），不是 Production 數字**——Production 的真實驗證要等部署後看每日 dry-run 報告
（`maintenance_runs`）。每列大小取自回報#188 的 Production 唯讀量測：快照文字約 3,551 B、明細約 14,495 B、每次掃描 503 檔。

每個模擬日：
  - 若是掃描日：503 檔各寫一個新版本（版本表快照＋明細＋V3 鏡像快照，與 `save_consensus_snapshot`／`save_consensus_detail` 的
    寫入形狀相同）、一個 `scan_runs`＋503 列 `scan_items`、發布指標前移；
  - 每天一次維護：`consensus_prune.run`（保留 30 天、每檔最新 3 個）＋`scan_prune.run`（保留 180 天）。
每 `--sample-every` 天 `VACUUM FULL` 後量表大小（Neon 的 Storage 計的是邏輯資料量，約等於 VACUUM 後的大小）。

只連本機測試 Postgres（有 localhost 斷言），會 TRUNCATE 相關表。
用法：PYTHONPATH=. OC_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/octest \
      .venv/bin/python <this file> weekly 364 out.json   |   ... daily 150 out.json   [--no-prune]
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone

import psycopg

from api_app import consensus_prune, scan_prune
from api_app.consensus_prune import PrunePolicy
from api_app.scan_prune import ScanPrunePolicy
from api_app.storage.postgres import PostgresStorage

URL = os.environ["OC_TEST_DATABASE_URL"]
assert "127.0.0.1" in URL or "localhost" in URL, "本腳本只准連本機測試庫"
SYMBOLS = 503
SNAP_PAD, DETAIL_PAD, ITEM_PAD = 2330, 4560, 395     # 隨機十六進位字元數（不可壓縮 → 存放大小≈字元數）；以 `calibrate` 對齊 Production 單位大小
START = datetime(2027, 1, 4, 20, 0, tzinfo=timezone.utc)
TABLES = ("consensus_versions", "consensus_detail_versions", "consensus_snapshots", "consensus_details",
          "consensus_published", "scan_runs", "scan_items", "maintenance_runs")


def rnd(n: int) -> str:
    """n 個隨機十六進位字元：不可壓縮，所以存放大小≈n（用重複字元填充會被 TOAST 壓成幾乎零，低估容量）。"""
    return secrets.token_hex((n + 1) // 2)[:n]


def iso(dt: datetime) -> str:
    return dt.isoformat()


def reset(conn) -> None:
    conn.execute("TRUNCATE consensus_versions, consensus_detail_versions, consensus_snapshots, consensus_details, "
                 "consensus_published, scan_runs, scan_items, maintenance_runs, scenarios, opportunity_analysis")


def scan_day(conn, day_no: int, now: datetime) -> None:
    """一個掃描日：503 檔各一個新版本＋V3 鏡像＋掃描紀錄。"""
    as_of, at = now.date().isoformat(), iso(now)
    snap_pad, det_pad = rnd(SNAP_PAD), rnd(DETAIL_PAD)
    conn.execute(
        "INSERT INTO consensus_versions (snapshot_id, symbol, as_of, source, is_fixture, snapshot, computed_at) "
        "SELECT md5(s::text || %s), 'S' || lpad(s::text, 3, '0'), %s, 'yahoo-udh', false, "
        "jsonb_build_object('mean', '100', 'pad', %s::text || s::text), %s FROM generate_series(1, %s) s",
        (at, as_of, snap_pad, at, SYMBOLS))
    conn.execute(
        "INSERT INTO consensus_detail_versions (snapshot_id, symbol, as_of, source, detail, computed_at) "
        "SELECT md5(s::text || %s), 'S' || lpad(s::text, 3, '0'), %s, 'yahoo-udh', "
        "jsonb_build_object('series', '[]'::jsonb, 'pad', %s::text || s::text), %s FROM generate_series(1, %s) s",
        (at, as_of, det_pad, at, SYMBOLS))
    conn.execute(                                                                  # V3 相容鏡像（寫入形狀同 save_consensus_snapshot）
        "INSERT INTO consensus_snapshots (symbol, as_of, source, is_fixture, snapshot, computed_at) "
        "SELECT 'S' || lpad(s::text, 3, '0'), %s, 'yahoo-udh', false, "
        "jsonb_build_object('mean', '100', 'pad', %s::text || s::text), %s FROM generate_series(1, %s) s "
        "ON CONFLICT (symbol, as_of) DO UPDATE SET snapshot = EXCLUDED.snapshot, computed_at = EXCLUDED.computed_at",
        (as_of, snap_pad, at, SYMBOLS))
    conn.execute(
        "INSERT INTO consensus_details (symbol, as_of, source, detail, computed_at) "
        "SELECT 'S' || lpad(s::text, 3, '0'), %s, 'yahoo-udh', "
        "jsonb_build_object('series', '[]'::jsonb, 'pad', %s::text || s::text), %s FROM generate_series(1, %s) s "
        "ON CONFLICT (symbol) DO UPDATE SET as_of = EXCLUDED.as_of, detail = EXCLUDED.detail, computed_at = EXCLUDED.computed_at",
        (as_of, det_pad, at, SYMBOLS))
    conn.execute(                                                                  # 發布指標前移
        "INSERT INTO consensus_published (symbol, snapshot_id, published_at) "
        "SELECT 'S' || lpad(s::text, 3, '0'), md5(s::text || %s), %s FROM generate_series(1, %s) s "
        "ON CONFLICT (symbol) DO UPDATE SET snapshot_id = EXCLUDED.snapshot_id, published_at = EXCLUDED.published_at",
        (at, at, SYMBOLS))
    sid = f"scan{day_no:04d}"
    conn.execute(
        "INSERT INTO scan_runs (scan_id, scope, owner_id, owner_role, started_at, updated_at, step, status, "
        "analyst_since, budget_day, published_at, finished_at, metrics) "
        "VALUES (%s, 'all', NULL, 'superuser', %s, %s, 'done', 'complete', %s, %s, %s, %s, %s)",
        (sid, at, at, at, as_of, at, at, psycopg.types.json.Jsonb({"analyst": {"total": SYMBOLS}})))
    conn.execute(
        "INSERT INTO scan_items (scan_id, symbol, step, position, status, origin, result_state, attempts, record, entry, updated_at) "
        "SELECT %s, 'S' || lpad(s::text, 3, '0'), 'options', s, 'done', 'recommended', 'done', 1, "
        "jsonb_build_object('pad', %s::text || s::text), jsonb_build_object('symbol', 'S' || lpad(s::text, 3, '0'), "
        "'snapshot_id', md5(s::text || %s)), %s FROM generate_series(1, %s) s",
        (sid, rnd(ITEM_PAD), at, at, SYMBOLS))


def sizes(conn) -> dict:
    conn.execute("VACUUM FULL " + ", ".join(TABLES))
    out = {t: conn.execute("SELECT pg_total_relation_size(%s::regclass)", (t,)).fetchone()[0] for t in TABLES}
    out["total"] = sum(out.values())
    out["versions"] = conn.execute("SELECT count(*) FROM consensus_versions").fetchone()[0]
    out["mirror_rows"] = conn.execute("SELECT count(*) FROM consensus_snapshots").fetchone()[0]
    out["scan_runs"] = conn.execute("SELECT count(*) FROM scan_runs").fetchone()[0]
    return out


def main() -> None:
    kind, days = sys.argv[1], int(sys.argv[2])
    out_path = sys.argv[3] if len(sys.argv) > 3 and not sys.argv[3].startswith("--") else None
    prune = "--no-prune" not in sys.argv
    sample_every = 28 if kind == "weekly" else 14
    step = 7 if kind == "weekly" else 1
    st = PostgresStorage(URL)
    st._ensure_schema()
    pol, spol = PrunePolicy(mode="delete", retention_days=30, keep_latest=3), ScanPrunePolicy(mode="delete", retention_days=180)
    samples, t0 = [], time.time()
    with psycopg.connect(URL, autocommit=True) as conn:
        reset(conn)
        for day in range(days + 1):
            now = START + timedelta(days=day)
            if day % step == 0:
                scan_day(conn, day, now)
            if prune:
                consensus_prune.run(st, now=now, policy=pol, record=False)
                scan_prune.run(st, now=now, policy=spol, record=False)
            if day % sample_every == 0 or day == days:
                samples.append({"day": day, **sizes(conn)})
        # 冷啟動回填與「最新版本」查詢的實測（修剪後的資料量）
        from api_app.storage import postgres as pg
        t = time.perf_counter(); pg._schema_ready.clear(); st._ensure_schema(); cold = (time.perf_counter() - t) * 1000
        symbols = [f"S{i:03d}" for i in range(1, SYMBOLS + 1)]
        t = time.perf_counter(); st.latest_consensus_versions(symbols, source="yahoo-udh"); refs = (time.perf_counter() - t) * 1000
        t = time.perf_counter(); st.latest_consensus_snapshots(symbols, source="yahoo-udh"); latest = (time.perf_counter() - t) * 1000
        after_cold = sizes(conn)
    result = {"kind": kind, "days": days, "pruned": prune, "scan_every_days": step, "seconds": round(time.time() - t0),
              "samples": samples, "cold_start_ms": round(cold, 1), "latest_refs_ms": round(refs, 1),
              "latest_full_ms": round(latest, 1), "versions_after_cold_start": after_cold["versions"],
              "final_total_mb": round(samples[-1]["total"] / 1e6, 1)}
    print(json.dumps(result, indent=2))
    if out_path:
        open(out_path, "w").write(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
