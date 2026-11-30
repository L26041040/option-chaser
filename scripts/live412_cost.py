#!/usr/bin/env python
"""本機實測：選擇權背景分析的成本（V3-03／#412）。

走正式程式路徑：`create_app()` ＋ `GET /api/cron/consensus-refresh`（分析師資料
這一輪結束後，同一個排程接著跑背景分析）。抽樣用「我的關注」放進指定股票，
`AnalysisPolicy(daily_cap=N, personal_daily_cap=0)` 讓這次最多算 N 檔——控制上游
呼叫量。分析師資料這邊用 `CONSENSUS_DAILY_UPSTREAM_CAP` 讓它馬上停（今天已經抓過
的就不再抓），排程直接進到背景分析。

印出每檔的經過時間、行程 CPU 時間、合約數與策略類型數，以及合計。兩個時間是
不同的數字：經過時間含等網路，CPU 時間才接近 Vercel 的 Active CPU。

**只寫本機資料庫**（DSN 主機必須是本機），不需要任何金鑰或密碼；排程授權用
這個行程隨機產生的本機值。

    SSL_CERT_FILE=/root/.ccr/ca-bundle.crt CONSENSUS_DAILY_UPSTREAM_CAP=1 \\
    PYTHONPATH=. .venv/bin/python scripts/live412_cost.py \\
        --dsn postgresql://postgres@127.0.0.1:55432/oc410 --symbols AMD,META,GS,...
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from api_app import consensus_cache
from api_app.analyst_source import YahooAnalystSource
from api_app.main import create_app
from api_app.opportunity_analysis import AnalysisPolicy
from option_chaser.data.yahoo_analyst import UrllibTransport

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--symbols", required=True, help="逗號分隔")
    args = parser.parse_args()
    host = urlsplit(args.dsn).hostname or ""
    if host not in LOCAL_HOSTS:
        sys.exit(f"拒絕：DSN 主機 {host!r} 不是本機")
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    from api_app.storage.postgres import PostgresStorage
    from tests._role_session import grant_role

    storage = PostgresStorage(args.dsn)
    grant_role(storage, "superuser", owner_id="live-412")
    secret = secrets.token_urlsafe(32)
    policy = AnalysisPolicy(daily_cap=len(symbols), personal_daily_cap=0)
    client = TestClient(create_app(
        identity_resolver=lambda: "live-412", storage=storage,
        analyst_source=YahooAnalystSource(UrllibTransport()),
        consensus_refresh_policy=consensus_cache.RefreshPolicy.from_env(),
        cron_secret=secret, opportunity_analysis_policy=policy))
    for symbol in symbols:
        r = client.post("/api/opportunity/watchlist", json={"symbol": symbol})
        assert r.status_code in (200, 201), r.text

    started, cpu0 = time.monotonic(), time.process_time()
    processed: list[dict] = []
    for call in range(1, 6):
        r = client.get("/api/cron/consensus-refresh",
                       headers={"Authorization": f"Bearer {secret}"})
        r.raise_for_status()
        body = r.json()
        analysis = body.get("option_analysis") or {}
        processed.extend(analysis.get("processed") or [])
        print(f"排程第 {call} 次：分析師 {body.get('processed')} 檔、停止={body.get('stopped_reason')}；"
              f"背景分析 {len(analysis.get('processed') or [])} 檔、停止={analysis.get('stopped_reason')}")
        if len({p['symbol'] for p in processed}) >= len(symbols) or not analysis.get("processed"):
            if analysis.get("stopped_reason") != "budget":
                break
    wall, cpu = time.monotonic() - started, time.process_time() - cpu0

    records = storage.opportunity_analyses()
    print("\n代號  狀態          經過秒  CPU秒  策略類型（引擎保留數）")
    total_e = total_c = 0.0
    for p in processed:
        rec = records.get(p["symbol"])
        e, c = p.get("elapsed_seconds") or 0, p.get("cpu_seconds") or 0
        total_e += e
        total_c += c
        print(f"{p['symbol']:<5} {p['status']:<13} {e:6.1f} {c:6.1f}  "
              f"{json.dumps(p.get('families') or {}, ensure_ascii=False)}"
              f"{'  ' + rec.chain_source if rec and rec.chain_source else ''}"
              f"{'  錯誤：' + (p.get('error') or '') if p.get('error') else ''}")
    n = max(1, sum(1 for p in processed if p.get("elapsed_seconds")))
    print(f"\n合計 {len(processed)} 檔；每檔平均經過 {total_e / n:.1f} 秒、CPU {total_c / n:.1f} 秒")
    print(f"整個行程：經過 {wall:.1f} 秒、CPU {cpu:.1f} 秒")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
