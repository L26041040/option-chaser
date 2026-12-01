#!/usr/bin/env python
"""研究用量測（OPTION-CHASER-PERFORMANCE-CORRECTNESS-WAYFINDER-001）。不是產品程式。

走正式程式路徑（`create_app()` ＋ `GET /api/cron/consensus-refresh` → 背景選擇權
分析），在外面包一層計時，量每一檔：

- 抓鏈：HTTP 請求數、網路等待、JSON 解析、Cboe 失敗嘗試花的時間；
- 這條 chain 的形狀：到期日數、合約數、引擎實際用到的到期日（六點規則最多 5 個）、
  每個到期日通過 A 層（報價）與 B 層（IV）過濾的合約數；
- 引擎：經過時間與行程 CPU 時間；
- 正式程式自己記下的 elapsed_seconds／cpu_seconds 與結果狀態。

只寫**本機**資料庫（DSN 主機必須是本機）。分析師資料不重抓：把每日上游上限設成
1（`CONSENSUS_DAILY_UPSTREAM_CAP=1`），排程一進來就判定今天上限已滿、直接進背景
分析；平均目標價用本機快取。上游只有這幾檔的選擇權鏈。

    SSL_CERT_FILE=/root/.ccr/ca-bundle.crt CONSENSUS_DAILY_UPSTREAM_CAP=1 \\
    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-performance-correctness/measure.py \\
        --dsn postgresql://postgres@127.0.0.1:55432/oc415 --symbols CLX,DUK \\
        --out /tmp/measure.json --snapshots /tmp/snaps
"""
from __future__ import annotations

import argparse
import json
import pickle
import secrets
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from api_app import consensus_cache
from api_app.analyst_source import YahooAnalystSource
from api_app.main import create_app
from api_app.opportunity_analysis import AnalysisPolicy
from option_chaser import service
from option_chaser.data import cboe, yahoo_options
from option_chaser.data.yahoo_analyst import UrllibTransport, YahooClient
from option_chaser.filters import iv_ok, quote_ok
from option_chaser.timeframe import (TargetMonth, calendar_anchor, select_expiries,
                                     tradable_expiries)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
OWNER = "research-measure"


def chain_shape(snap, target_month: str, today: date) -> dict:
    """這條 chain 的形狀與引擎會用到的部分（純計數，不改任何判準）。"""
    anchor = calendar_anchor(TargetMonth.from_key(target_month))
    expiries = sorted({c.expiry for c in snap.contracts})
    tradable = tradable_expiries(expiries, today)
    selection = select_expiries(tradable, anchor) if tradable else None
    selected = list(selection.expiries) if selection else []
    per_expiry = {}
    for c in snap.contracts:
        e = per_expiry.setdefault(c.expiry, {
            "contracts": 0, "call_ok": 0, "put_ok": 0, "bid_zero_or_missing": 0,
            "iv_bad": 0})
        e["contracts"] += 1
        ok = quote_ok(c) and iv_ok(c)
        if ok:
            e[f"{c.option_type}_ok"] += 1
        if not quote_ok(c):
            e["bid_zero_or_missing"] += 1
        elif not iv_ok(c):
            e["iv_bad"] += 1
    return {
        "spot": snap.spot, "source": snap.source, "fetched_at": snap.fetched_at,
        "anchor": anchor.isoformat(),
        "expiries_total": len(expiries), "contracts_total": len(snap.contracts),
        "selected_expiries": selected,
        "baseline_expiry": selection.baseline if selection else None,
        "baseline_buffer_days": ((date.fromisoformat(selection.baseline) - anchor).days
                                 if selection else None),
        "contracts_in_selected": sum(per_expiry[e]["contracts"] for e in selected),
        "per_selected_expiry": {e: {**per_expiry[e],
                                    "buffer_days": (date.fromisoformat(e) - anchor).days}
                                for e in selected},
        "last_listed_expiry": expiries[-1] if expiries else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--symbols", required=True, help="逗號分隔")
    parser.add_argument("--out", required=True)
    parser.add_argument("--snapshots", required=True, help="存抓到的 chain 與引擎輸入（離線剖析用）")
    args = parser.parse_args()
    if (urlsplit(args.dsn).hostname or "") not in LOCAL_HOSTS:
        sys.exit("拒絕：DSN 主機不是本機")
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    snap_dir = Path(args.snapshots)
    snap_dir.mkdir(parents=True, exist_ok=True)

    from api_app.storage.postgres import PostgresStorage
    from tests._role_session import grant_role

    storage = PostgresStorage(args.dsn)
    grant_role(storage, "superuser", owner_id=OWNER)

    stats: dict[str, dict] = {}
    current = {"symbol": None}

    # ---- 計時包裝（只量，不改行為） ----
    real_get = YahooClient.get_with_crumb
    real_parse = yahoo_options.parse_options_page
    real_cboe = cboe.fetch_chain
    real_yahoo_fetch = yahoo_options.fetch_chain
    real_run = service.run_with_snapshot

    def timed_get(self, url, *a, **kw):
        t = time.monotonic()
        try:
            return real_get(self, url, *a, **kw)
        finally:
            s = stats.get(current["symbol"])
            if s is not None and "/v7/finance/options/" in url:
                s["yahoo_requests"] += 1
                s["yahoo_network_seconds"] += time.monotonic() - t

    def timed_parse(body):
        t, c = time.monotonic(), time.process_time()
        try:
            return real_parse(body)
        finally:
            s = stats.get(current["symbol"])
            if s is not None:
                s["yahoo_parse_seconds"] += time.monotonic() - t
                s["yahoo_parse_cpu_seconds"] += time.process_time() - c
                s["yahoo_bytes"] += len(body)

    def timed_cboe(symbol):
        t = time.monotonic()
        s = stats.setdefault(symbol, _blank())
        current["symbol"] = symbol
        try:
            return real_cboe(symbol)
        except Exception as e:
            s["cboe_error"] = type(e).__name__
            raise
        finally:
            s["cboe_attempt_seconds"] += time.monotonic() - t

    def timed_yahoo_fetch(symbol):
        s = stats.setdefault(symbol, _blank())
        current["symbol"] = symbol
        t, c = time.monotonic(), time.process_time()
        snap = real_yahoo_fetch(symbol)
        s["fetch_seconds"] = time.monotonic() - t
        s["fetch_cpu_seconds"] = time.process_time() - c
        return snap

    def timed_run(req, snap, **kw):
        s = stats.setdefault(snap.symbol, _blank())
        today = service.snapshot_today(snap.fetched_at)
        s["chain"] = chain_shape(snap, req.base_params.target_month, today)
        s["target_price"] = req.base_params.target_price
        s["target_month"] = req.base_params.target_month
        # 離線剖析用：把引擎輸入（含利率曲線與配息）存下來。
        rate = kw["rate_curve_loader"](today) if kw.get("rate_curve_loader") else None
        div = (kw["dividend_loader"](snap.symbol, today)
               if kw.get("dividend_loader") else None)
        with open(snap_dir / f"{snap.symbol}.pkl", "wb") as f:
            pickle.dump({"request": req, "snapshot": snap, "rate": rate, "dividend": div}, f)
        t, c = time.monotonic(), time.process_time()
        try:
            result = real_run(req, snap, **kw)
        finally:
            s["engine_seconds"] = time.monotonic() - t
            s["engine_cpu_seconds"] = time.process_time() - c
        s["engine_results"] = [
            {"strategy": r.strategy, "status": r.status, "n_qualified": r.n_qualified,
             "per_expiry": dict(r.expiry_counts)} for r in result.results]
        return result

    def _blank():
        return {"yahoo_requests": 0, "yahoo_network_seconds": 0.0,
                "yahoo_parse_seconds": 0.0, "yahoo_parse_cpu_seconds": 0.0,
                "yahoo_bytes": 0, "cboe_attempt_seconds": 0.0}

    YahooClient.get_with_crumb = timed_get
    yahoo_options.parse_options_page = timed_parse
    cboe.fetch_chain = timed_cboe
    yahoo_options.fetch_chain = timed_yahoo_fetch
    service.run_with_snapshot = timed_run

    secret = secrets.token_urlsafe(32)
    client = TestClient(create_app(
        identity_resolver=lambda: OWNER, storage=storage,
        analyst_source=YahooAnalystSource(UrllibTransport()),
        consensus_refresh_policy=consensus_cache.RefreshPolicy.from_env(),
        cron_secret=secret,
        opportunity_analysis_policy=AnalysisPolicy(daily_cap=len(symbols),
                                                   personal_daily_cap=0)))
    for symbol in symbols:
        r = client.post("/api/opportunity/watchlist", json={"symbol": symbol})
        assert r.status_code in (200, 201), r.text

    started = datetime.now(timezone.utc)
    t0, c0 = time.monotonic(), time.process_time()
    processed: list[dict] = []
    runs = []
    for call in range(1, 8):
        t = time.monotonic()
        body = client.get("/api/cron/consensus-refresh",
                          headers={"Authorization": f"Bearer {secret}"}).json()
        analysis = body.get("option_analysis") or {}
        got = analysis.get("processed") or []
        processed.extend(got)
        runs.append({"call": call, "elapsed_seconds": round(time.monotonic() - t, 1),
                     "consensus_processed": body.get("processed"),
                     "consensus_stopped_reason": body.get("stopped_reason"),
                     "analysis_processed": len(got),
                     "analysis_stopped_reason": analysis.get("stopped_reason")})
        print(runs[-1], flush=True)
        if not got:
            break
    wall, cpu = time.monotonic() - t0, time.process_time() - c0

    by_symbol = {p["symbol"]: p for p in processed}
    rows = []
    for symbol in symbols:
        s = stats.get(symbol, {})
        p = by_symbol.get(symbol, {})
        rows.append({"symbol": symbol,
                     "app": {k: p.get(k) for k in ("origin", "status", "elapsed_seconds",
                                                   "cpu_seconds", "families", "error")},
                     **{k: (round(v, 3) if isinstance(v, float) else v)
                        for k, v in s.items()}})
    out = {
        "started_utc": started.isoformat(timespec="seconds"),
        "started_new_york": started.astimezone(ZoneInfo("America/New_York")).isoformat(
            timespec="seconds"),
        "symbols": symbols, "runs": runs,
        "process_wall_seconds": round(wall, 1), "process_cpu_seconds": round(cpu, 1),
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {args.out}: wall {wall:.1f}s cpu {cpu:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
