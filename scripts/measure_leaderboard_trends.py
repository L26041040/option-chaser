"""V3.3-C（#449）：排行榜回應加上每列 Trend Chart 後的回應大小與讀取時間（本機 Postgres，合成 40 檔）。

用法：先 `sh scripts/dev_env.sh`（本機 Postgres 在 127.0.0.1:55432），再
  PYTHONPATH=. .venv/bin/python scripts/measure_leaderboard_trends.py
做法：以固定測試資料的 6 檔為樣板，複製成 40 檔（10 檔系統推薦頁＋30 檔我的關注上限）的已發布共識版本與每月序列，
同一個 app、同一個資料庫，分別在「有 trends」與「trends 關掉（對照＝V3.2）」下各讀 N 次，報告回應 bytes（原始與 gzip）
與每次讀取的中位數時間。只連本機、0 次上游。
"""
from __future__ import annotations

import dataclasses
import gzip
import json
import statistics
import subprocess
import time

from fastapi.testclient import TestClient

from api_app import consensus_cache
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.postgres import PostgresStorage
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._role_session import grant_role
from tests._scan_env import ANALYST_FIXTURE
from tests._universe import set_custom_universe, set_watchlist
from tests._chain import load_long_dated

DB = "ocmeasure"
DSN = f"postgresql://postgres@127.0.0.1:55432/{DB}"
N_SYMBOLS = 40
RUNS = 15


def main() -> None:
    for cmd in (["dropdb", "-h", "127.0.0.1", "-p", "55432", "-U", "postgres", "--if-exists", DB],
                ["createdb", "-h", "127.0.0.1", "-p", "55432", "-U", "postgres", DB]):
        subprocess.run(cmd, check=True)
    storage = PostgresStorage(DSN)
    grant_role(storage, "superuser", owner_id="solo")
    chain = load_long_dated("tests/fixtures/xyz_v7_butterfly_moderate.json")
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        analyst_source=FixtureAnalystSource(ANALYST_FIXTURE), cron_secret="x",
        fetch=lambda s: chain, rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader))
    # 樣板：fixture 的 6 檔各刷新一次（寫入快照與明細），再複製成 N_SYMBOLS 檔
    base = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META"]
    syms = [f"T{i:03d}" for i in range(N_SYMBOLS)]
    set_custom_universe(client, syms)
    from tests._scan_env import RENAME
    fixture_syms = list(RENAME.values())
    set_custom_universe(client, fixture_syms)
    set_watchlist(client, fixture_syms)
    client.post("/api/opportunity/consensus/update", json={"symbols": fixture_syms})
    snaps = storage.latest_consensus_snapshots(fixture_syms, source="fixture")
    assert snaps, "沒有樣板快照"
    templates = list(snaps.values())
    published = {}
    for i, sym in enumerate(syms):
        t = templates[i % len(templates)]
        sid = f"m{i:030d}"
        rec = dataclasses.replace(t, symbol=sym, snapshot_id=sid,
                                  snapshot={**t.snapshot, "symbol": sym})
        storage.save_consensus_snapshot(rec)
        d = storage.get_consensus_detail_by_id(t.snapshot_id)
        if d is not None:
            storage.save_consensus_detail(dataclasses.replace(d, symbol=sym, snapshot_id=sid))
        published[sym] = sid
    storage.publish_consensus_forward(published, published_at="2026-09-28T00:00:00Z")
    set_custom_universe(client, syms)
    set_watchlist(client, syms[:24])      # 加上樣板的 6 檔＝關注清單上限 30
    url = "/api/opportunity/leaderboard?families=vertical-spread&limit=10"

    def run(label: str, off: bool) -> dict:
        real = consensus_cache.trend_views
        if off:
            consensus_cache.trend_views = lambda *a, **k: {}
        try:
            times, body = [], b""
            for _ in range(RUNS):
                t0 = time.perf_counter()
                r = client.get(url)
                times.append(time.perf_counter() - t0)
                body = r.content
                assert r.status_code == 200, r.text
        finally:
            consensus_cache.trend_views = real
        data = json.loads(body)
        entries = sum(len(b["entries"]) for sec in ("watch", "picks") for b in data[sec]["boards"].values())
        return {"label": label, "entries": entries, "trends": len(data.get("trends") or {}),
                "bytes": len(body), "gzip_bytes": len(gzip.compress(body)),
                "median_ms": round(statistics.median(times) * 1000, 1),
                "p90_ms": round(sorted(times)[int(RUNS * 0.9) - 1] * 1000, 1)}

    run("warm-up", True)
    off = run("without trends (V3.2 shape)", True)
    on = run("with trends (V3.3)", False)
    print(json.dumps({"off": off, "on": on,
                      "delta_bytes": on["bytes"] - off["bytes"],
                      "delta_gzip_bytes": on["gzip_bytes"] - off["gzip_bytes"],
                      "delta_median_ms": round(on["median_ms"] - off["median_ms"], 1)},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
