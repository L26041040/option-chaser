"""DATA-OPTIMIZATION-001：分析師頁延遲分解用的本機量測站（由 `scripts/data_opt_latency.mjs` 啟動）。

只做量測，不改產品程式。跟 `opportunity_verify_server.py` 同一套安全做法：
- 只連 127.0.0.1／localhost 的本機測試 Postgres（`--dsn`），行程內網路閘只准 loopback；
- SU／SA 密碼、cron secret 只從環境變數讀（呼叫端每次隨機產生的拋棄式測試值），不印出；
- `/__verify/stats` 回 nonce（金絲雀）。

量測用的附加物（只存在於這支量測站）：
1. `--seed`：先把資料庫灌成 **Production 規模**（沿用 #469 量測的種子：S&P 500 前 500 檔共識、
   約 20 檔有未發布的更新版、策略結果；快照／明細文字撐到 2026-12-21 Production 實測平均 3,553／14,471 B）。
2. 每個 `/api` 請求加 `Server-Timing`：`app`（ASGI 進到回應開始）、`db`（SQL 執行＋取回）、`conn`（開連線）、
   `ser`（`jsonable_encoder`＋`JSONResponse.render`）、`n`（SQL 數）、`dbb`（從資料庫讀回的值位元組估計）。
   同一份資料也累積在 `/__verify/timings`（GET 取出並清空）。
3. `--db-stmt-delay-ms`／`--db-connect-delay-ms`：每個 SQL／每次開連線額外睡幾毫秒，模擬 Vercel iad1↔Neon
   us-east-1 的網路往返（本機 Postgres 是 0 RTT、無 TLS、trust 認證，會低估）。預設 0。
   `--api-delay-ms`：每個 `/api` 請求在進 app 之前先等幾毫秒（非阻塞），模擬「使用者附近的 CDN 節點 ↔ iad1」那一段往返，
   與伺服器處理時間**相加**（瀏覽器端的 CDP latency 只是下限，會跟伺服器時間重疊）。靜態檔以 gzip 送（Production 是 br）。
4. `--cold-report`：啟動時量 import＋`create_app`＋第一次 `_ensure_schema` 的時間（冷啟動的應用程式部分）。
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import sys
import threading
import time
from pathlib import Path

T_PROCESS = time.perf_counter()
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.opportunity_verify_server import (_lock as _vlock, STATS, assert_local_dsn,  # noqa: E402
                                               install_network_guard)

_REQ: contextvars.ContextVar = contextvars.ContextVar("data_opt_req", default=None)
TIMINGS: list[dict] = []
_tlock = threading.Lock()
DELAY = {"stmt": 0.0, "connect": 0.0, "api": 0.0}
SCHEMA_STATS = {"ensure_ms": None, "ensure_statements": 0}


def _size(value) -> int:
    if value is None:
        return 0
    if isinstance(value, (dict, list)):
        return len(json.dumps(value, ensure_ascii=False).encode())
    return len(str(value).encode())


def install_db_probes() -> None:
    import psycopg

    cur = psycopg.Cursor
    orig_execute, orig_one, orig_all, orig_many = cur.execute, cur.fetchone, cur.fetchall, cur.fetchmany
    orig_connect = psycopg.connect

    def bump(key, value):
        rec = _REQ.get()
        if rec is not None:
            rec[key] = rec.get(key, 0) + value

    def execute(self, query, *a, **k):
        t0 = time.perf_counter()
        if DELAY["stmt"]:
            time.sleep(DELAY["stmt"] / 1000)
        try:
            return orig_execute(self, query, *a, **k)
        finally:
            bump("db_ms", (time.perf_counter() - t0) * 1000)
            bump("n", 1)

    def timed_fetch(orig):
        def f(self, *a, **k):
            t0 = time.perf_counter()
            rows = orig(self, *a, **k)
            bump("db_ms", (time.perf_counter() - t0) * 1000)
            if rows is not None:
                items = rows if isinstance(rows, list) else [rows]
                bump("dbb", sum(sum(_size(v) for v in r) for r in items))
            return rows
        return f

    def connect(*a, **k):
        t0 = time.perf_counter()
        if DELAY["connect"]:
            time.sleep(DELAY["connect"] / 1000)
        try:
            return orig_connect(*a, **k)
        finally:
            bump("conn_ms", (time.perf_counter() - t0) * 1000)
            bump("conns", 1)

    cur.execute, cur.fetchone, cur.fetchall, cur.fetchmany = (
        execute, timed_fetch(orig_one), timed_fetch(orig_all), timed_fetch(orig_many))
    psycopg.connect = connect


def install_serialize_probe() -> None:
    import fastapi.routing
    from starlette.responses import JSONResponse

    orig_enc = fastapi.routing.jsonable_encoder
    orig_render = JSONResponse.render

    def enc(*a, **k):
        t0 = time.perf_counter()
        try:
            return orig_enc(*a, **k)
        finally:
            rec = _REQ.get()
            if rec is not None:
                rec["ser_ms"] = rec.get("ser_ms", 0) + (time.perf_counter() - t0) * 1000

    def render(self, content):
        t0 = time.perf_counter()
        try:
            return orig_render(self, content)
        finally:
            rec = _REQ.get()
            if rec is not None:
                rec["ser_ms"] = rec.get("ser_ms", 0) + (time.perf_counter() - t0) * 1000

    fastapi.routing.jsonable_encoder = enc
    JSONResponse.render = render


def freeze_clock() -> float:
    """同 `tests/conftest.py`＋#469 量測：凍結紐約日期與 UTC 現在時刻，讓 fixture 的分析師資料與策略結果不被判為過期。"""
    from datetime import datetime, timezone

    from api_app import clock
    from tests._frozen_clock import FROZEN_NY_TODAY
    epoch = datetime(2026, 9, 28, 15, 0, 0, tzinfo=timezone.utc).timestamp()
    frozen_now = datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")
    orig_ny, orig_now = clock.ny_today, clock.now_utc_iso
    for module in list(sys.modules.values()):
        if getattr(module, "ny_today", None) is orig_ny:
            module.ny_today = lambda: FROZEN_NY_TODAY
        if getattr(module, "now_utc_iso", None) is orig_now:
            module.now_utc_iso = lambda: frozen_now
    return epoch


PROD_SNAPSHOT_TEXT = 3553      # 2026-12-21 Production 實測：已發布快照平均文字長度（1,790,917 B ÷ 504）
PROD_DETAIL_TEXT = 14471       # 同上：明細（7,293,328 B ÷ 504）


def seed(dsn: str, n_analyses: int) -> dict:
    """沿用 #469 量測的 Production 規模種子（tests/test_leaderboard_read_path 的 helper），只灌全站共用資料。"""
    import dataclasses

    import psycopg
    os.environ["OC_TEST_DATABASE_URL"] = dsn
    import tests.test_leaderboard_read_path as lrp
    lrp.TEST_DB_URL = dsn
    from tests._universe import set_custom_universe

    storage = lrp._postgres()
    client = lrp._client(storage)
    set_custom_universe(client, lrp.FIXTURE_SYMBOLS)
    lrp._analyze_fixtures(client, storage)
    set_custom_universe(client, [], universe_id="sp500")
    clones = lrp._sp500_clones(storage, n_published=497, n_newer=20, n_unpublished=3)
    rec = next(r for r in storage.opportunity_analyses().values() if r.result)
    board = client.get(lrp.BOARD).json()
    picks = list(board["picks"]["symbols"])
    for sym in picks[:n_analyses]:
        storage.save_opportunity_analysis(dataclasses.replace(rec, symbol=sym))
    with psycopg.connect(dsn, autocommit=True) as conn:
        for table, col, target in (("consensus_versions", "snapshot", PROD_SNAPSHOT_TEXT),
                                   ("consensus_detail_versions", "detail", PROD_DETAIL_TEXT)):
            conn.execute(f"UPDATE {table} SET {col} = {col} || jsonb_build_object('_pad', repeat('x', "
                         f"GREATEST(0, %s - octet_length({col}::text) - 12)))", (target,))
        conn.execute("TRUNCATE owners, browser_identities, owner_settings, role_sessions")    # 種子用的 solo 擁有者不留
    return {"published": len(clones), "picks": len(picks), "analysis_rows": len(storage.opportunity_analyses()),
            "analysis_result_text_bytes": _size(rec.result)}


def build(storage, *, nonce: str, label: str, epoch: float):
    from starlette.exceptions import HTTPException
    from starlette.responses import JSONResponse
    from starlette.staticfiles import StaticFiles

    from api_app.analyst_source import FixtureAnalystSource
    from api_app.main import create_app
    from option_chaser.models import FetchError
    from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
    from tests._chain import load_long_dated

    snap = load_long_dated("tests/fixtures/xyz_v7_butterfly_moderate.json")

    def offline(*_a, **_k):
        raise FetchError("data-opt server: external source disabled")

    api = create_app(
        fetch=lambda symbol: snap, storage=storage,
        rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader,
        verify_provider=offline, custom_fetch=offline, historical_surface=offline,
        contract_history=offline, rate_curve_rows=offline, cboe_fetch=offline,
        analyst_source=FixtureAnalystSource(ROOT / "tests/fixtures/analyst_targets_fixture.json"),
        superuser_password=os.environ["OC_VERIFY_SU_PASSWORD"],
        superadmin_password=os.environ["OC_VERIFY_SA_PASSWORD"],
        cron_secret=os.environ["OC_VERIFY_CRON_SECRET"], clock=lambda: epoch)

    class SPA(StaticFiles):
        async def get_response(self, path, scope):
            try:
                return await super().get_response(path, scope)
            except HTTPException as e:
                if e.status_code != 404:
                    raise
                return await super().get_response("index.html", scope)

    from starlette.middleware.gzip import GZipMiddleware
    static = GZipMiddleware(SPA(directory=str(ROOT / "dist"), html=True))    # Production 的靜態檔是壓縮後送（br）

    async def app(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/__verify/stats":
            with _vlock:
                body = {**STATS, "blocked_targets": list(STATS["blocked_targets"]), "nonce": nonce,
                        "label": label, "schema": SCHEMA_STATS}
            return await JSONResponse(body)(scope, receive, send)
        if scope["type"] == "http" and scope["path"] == "/__verify/timings":
            with _tlock:
                body, TIMINGS[:] = list(TIMINGS), []
            return await JSONResponse(body)(scope, receive, send)
        if scope["type"] != "http" or not scope["path"].startswith("/api"):
            return await static(scope, receive, send)
        rec = {"path": scope["path"], "query": scope.get("query_string", b"").decode()[:120]}
        if DELAY["api"]:
            # 使用者所在的 CDN 節點 ↔ iad1 函式的往返（加在每個 /api 請求上、與伺服器處理時間相加；
            # Chromium 的 CDP latency 是「最少延遲」的下限、會與伺服器時間重疊，不能拿來模擬這一段）。
            await asyncio.sleep(DELAY["api"] / 1000)
        token = _REQ.set(rec)
        t0 = time.perf_counter()
        size = {"bytes": 0}

        async def send_wrapped(message):
            if message["type"] == "http.response.start":
                rec["app_ms"] = (time.perf_counter() - t0) * 1000
                py = rec["app_ms"] - rec.get("db_ms", 0) - rec.get("conn_ms", 0) - rec.get("ser_ms", 0)
                rec["py_ms"] = py
                st = (f"app;dur={rec['app_ms']:.1f}, db;dur={rec.get('db_ms', 0):.1f}, "
                      f"conn;dur={rec.get('conn_ms', 0):.1f}, ser;dur={rec.get('ser_ms', 0):.1f}, "
                      f"py;dur={py:.1f}, n;desc={rec.get('n', 0)}, dbb;desc={rec.get('dbb', 0)}, "
                      f"conns;desc={rec.get('conns', 0)}")
                message = {**message, "headers": [*message.get("headers", []),
                                                  (b"server-timing", st.encode())]}
            elif message["type"] == "http.response.body":
                size["bytes"] += len(message.get("body", b""))
            await send(message)

        try:
            await api(scope, receive, send_wrapped)
        finally:
            _REQ.reset(token)
            rec["resp_bytes"] = size["bytes"]
            with _tlock:
                TIMINGS.append(rec)
    return app


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dsn", required=True)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--cert", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--seed", action="store_true")
    p.add_argument("--analyses", type=int, default=90)
    p.add_argument("--db-stmt-delay-ms", type=float, default=0.0)
    p.add_argument("--db-connect-delay-ms", type=float, default=0.0)
    p.add_argument("--api-delay-ms", type=float, default=0.0)
    p.add_argument("--layer1", action="store_true",
                   help="實驗：排行榜只讀摘要層欄位（同 data_opt_layer_experiment.install_projection）")
    args = p.parse_args()
    db = assert_local_dsn(args.dsn)
    from api_app.storage.factory import _ENV_CANDIDATES
    for name in _ENV_CANDIDATES:
        os.environ.pop(name, None)
    install_network_guard()
    t_import0 = time.perf_counter()
    import api_app.main  # noqa: F401  — 量「冷啟動的應用程式部分」：import
    import_ms = (time.perf_counter() - t_import0) * 1000
    epoch = freeze_clock()
    info = seed(args.dsn, args.analyses) if args.seed else None
    epoch = freeze_clock()
    install_db_probes()
    install_serialize_probe()
    DELAY["stmt"], DELAY["connect"], DELAY["api"] = (args.db_stmt_delay_ms, args.db_connect_delay_ms,
                                                     args.api_delay_ms)
    from api_app.storage import postgres as pgmod
    if args.layer1:
        from scripts.data_opt_layer_experiment import install_projection
        install_projection(pgmod.PostgresStorage, [])
    pgmod._schema_ready.discard(args.dsn)          # 讓第一個請求真的付一次 `_ensure_schema`（＝冷啟動）
    storage = pgmod.PostgresStorage(args.dsn)
    t_app0 = time.perf_counter()
    app = build(storage, nonce=os.environ["OC_VERIFY_NONCE"], label=f"postgres:{db}", epoch=epoch)
    create_ms = (time.perf_counter() - t_app0) * 1000
    rec = {}
    token = _REQ.set(rec)
    t0 = time.perf_counter()
    storage._ensure_schema()
    SCHEMA_STATS.update(ensure_ms=(time.perf_counter() - t0) * 1000, ensure_statements=rec.get("n", 0),
                        ensure_db_ms=rec.get("db_ms", 0), ensure_conns=rec.get("conns", 0))
    _REQ.reset(token)
    print(json.dumps({"seed": info, "import_api_app_ms": round(import_ms, 1), "create_app_ms": round(create_ms, 1),
                      "schema": SCHEMA_STATS, "process_to_ready_ms": round((time.perf_counter() - T_PROCESS) * 1000, 1),
                      "delay": DELAY}), flush=True)
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=args.port, ssl_certfile=args.cert, ssl_keyfile=args.key,
                log_level="warning")


if __name__ == "__main__":
    main()
