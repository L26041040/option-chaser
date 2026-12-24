"""DATA-OPTIMIZATION-001：「排行榜摘要層（Layer 1）」有界限實驗——不改產品程式，只在這支腳本裡替換讀取方法。

問題：排行榜每次從資料庫讀回數 MB（503 檔完整共識快照＋每檔完整策略結果），回應卻只有約 0.1 MB。
如果只讀「收合狀態真的用得到」的欄位，回應會不會**逐位元組相同**？能省多少資料庫位元組與伺服器時間？

做法（本機 Postgres `ocdataopt`，先跑過 `data_opt_latency.mjs` 的 Production 規模種子）：
- 基準：原樣的 `GET /api/opportunity/leaderboard`（每個策略類型、兩種排序）。
- L1 投影：用 monkeypatch 換掉兩個讀取方法（只在這個行程內）——
  1. `consensus_snapshots_by_id`：快照 JSON 去掉 `history`（60 個月分歧率序列，佔快照約 77%），只有
     「這一頁要畫走勢圖的列」另外補讀完整快照（走勢圖的 PR 門檻線需要歷史序列）；
  2. `opportunity_analyses_for`：策略結果裡每個策略類型的 `rows` 只留第一筆（最佳策略；其餘候選是展開時才看的）。
- 比對：兩種讀法的回應 JSON 正規化後逐位元組比對；記錄 SQL 數、讀回位元組、伺服器時間（各 7 次取中位數）。
- 同時量一個「版本指紋」查詢（已發布指標＋策略結果的 computed_at）的成本：它是 ETag／前端快取驗證的候選。

`--db-stmt-delay-ms`／`--db-connect-delay-ms` 同量測站（模擬 iad1↔Neon 往返）。只連本機。
用法：PYTHONPATH=. .venv/bin/python scripts/data_opt_layer_experiment.py [out.json]
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DSN = "postgresql://postgres@127.0.0.1:55432/ocdataopt"
os.environ["OC_TEST_DATABASE_URL"] = DSN
for _k in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_PRISMA_URL", "DATABASE_URL_POOLED", "POSTGRES_URL_NON_POOLING"):
    os.environ.pop(_k, None)

import scripts.data_opt_latency_server as probes  # noqa: E402

REPS = 7


def make_client(storage, epoch):
    from fastapi.testclient import TestClient

    from api_app.analyst_source import FixtureAnalystSource
    from api_app.main import create_app
    from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
    from tests._chain import load_long_dated
    from tests._role_session import grant_role
    grant_role(storage, "superuser", owner_id="solo")
    snap = load_long_dated("tests/fixtures/xyz_v7_butterfly_moderate.json")
    return TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        analyst_source=FixtureAnalystSource(str(ROOT / "tests/fixtures/analyst_targets_fixture.json")),
        cron_secret="x", fetch=lambda s: snap, rate_loader=_sample_rate_loader,
        dividend_loader=_sample_dividend_loader, clock=lambda: epoch))


def timed(client, url):
    rec = {}
    token = probes._REQ.set(rec)
    t0 = time.perf_counter()
    r = client.get(url)
    rec["wall_ms"] = (time.perf_counter() - t0) * 1000
    probes._REQ.reset(token)
    assert r.status_code == 200, r.text[:300]
    return r.json(), rec


def install_projection(storage_cls, page_symbols_ref):
    """L1 投影的兩個讀取方法（只在這個行程內替換）。"""
    from api_app import consensus_cache

    orig_by_id = storage_cls.consensus_snapshots_by_id
    orig_trend = consensus_cache.trend_views
    cols = storage_cls._SNAP_COLS.replace("snapshot,", "(snapshot - 'history') || jsonb_build_object('history', '[]'::jsonb),")
    assert cols != storage_cls._SNAP_COLS, storage_cls._SNAP_COLS

    def by_id_projected(self, snapshot_ids):
        ids = list(dict.fromkeys(snapshot_ids))
        if not ids:
            return {}
        with self._connect() as conn:
            rows = conn.execute(f"SELECT {cols} FROM consensus_versions WHERE snapshot_id = ANY(%s)", (ids,)).fetchall()
        return {r[6]: self._snap(r) for r in rows}

    def trend_full(storage, source, items, published, symbols, opportunity, **kw):
        # 走勢圖要畫的那幾列：補讀完整快照（含歷史序列），其餘維持投影後的版本。
        wanted = [s for s in dict.fromkeys(symbols) if s in published]
        full = orig_by_id(storage, [published[s].snapshot_id for s in wanted])
        merged = {**published, **{s: full[published[s].snapshot_id] for s in wanted if published[s].snapshot_id in full}}
        page_symbols_ref.extend(wanted)
        return orig_trend(storage, source, items, merged, symbols, opportunity, **kw)

    an_cols = storage_cls._ANALYSIS_COLUMNS
    projected_result = (
        "CASE WHEN jsonb_typeof(result->'families') = 'object' THEN jsonb_set(result, '{families}', "
        "(SELECT coalesce(jsonb_object_agg(f.key, CASE WHEN jsonb_typeof(f.value->'rows') = 'array' "
        "THEN jsonb_set(f.value, '{rows}', coalesce((SELECT jsonb_agg(x) FROM (SELECT x FROM "
        "jsonb_array_elements(f.value->'rows') WITH ORDINALITY AS t(x, i) WHERE i = 1) s), '[]'::jsonb)) "
        "ELSE f.value END), '{}'::jsonb) FROM jsonb_each(result->'families') f)) ELSE result END")
    an_projected = an_cols.replace("result,", f"{projected_result} AS result,")
    assert an_projected != an_cols, an_cols

    def analyses_projected(self, symbols):
        from api_app.storage import OpportunityAnalysisRecord
        symbols = list(dict.fromkeys(symbols))
        if not symbols:
            return {}
        with self._connect() as conn:
            rows = conn.execute(f"SELECT {an_projected} FROM opportunity_analysis WHERE symbol = ANY(%s)",
                                (symbols,)).fetchall()
        return {r[0]: OpportunityAnalysisRecord(*r) for r in rows}

    orig_analyses = storage_cls.opportunity_analyses_for
    storage_cls.consensus_snapshots_by_id = by_id_projected
    storage_cls.opportunity_analyses_for = analyses_projected
    consensus_cache.trend_views = trend_full                    # main 透過 `consensus_cache.trend_views` 呼叫，替換即生效

    def restore():
        storage_cls.consensus_snapshots_by_id = orig_by_id
        storage_cls.opportunity_analyses_for = orig_analyses
        consensus_cache.trend_views = orig_trend
    return restore


def fingerprint_cost(storage):
    """版本指紋：已發布指標的雜湊＋策略結果最後計算時間＋最近一次發布掃描。1 個 SQL。"""
    sql = ("SELECT md5(coalesce(string_agg(symbol || ':' || snapshot_id, ',' ORDER BY symbol), '')), "
           "(SELECT max(computed_at) FROM opportunity_analysis), (SELECT count(*) FROM opportunity_analysis), "
           "(SELECT max(published_at) FROM scan_runs) FROM consensus_published")
    times = []
    for _ in range(REPS):
        rec = {}
        token = probes._REQ.set(rec)
        t0 = time.perf_counter()
        with storage._connect() as conn:
            row = conn.execute(sql).fetchone()
        times.append((time.perf_counter() - t0) * 1000)
        probes._REQ.reset(token)
    return {"sql": sql, "median_ms": statistics.median(times), "value_bytes": sum(len(str(v)) for v in row)}


def run(client, urls):
    out = {}
    for url in urls:
        recs, body = [], None
        for _ in range(REPS):
            body, rec = timed(client, url)
            recs.append(rec)
        out[url] = {"body": body,
                    **{k: statistics.median([r.get(k, 0) for r in recs]) for k in ("wall_ms", "db_ms", "conn_ms", "ser_ms", "n", "dbb", "conns")},
                    "resp_bytes": len(json.dumps(body, ensure_ascii=False).encode())}
    return out


def main(out_path: str | None) -> None:
    from api_app.storage import postgres as pgmod
    epoch = probes.freeze_clock()
    probes.install_db_probes()
    probes.install_serialize_probe()
    probes.DELAY["stmt"] = float(os.environ.get("OC_STMT_DELAY_MS", "0"))
    probes.DELAY["connect"] = float(os.environ.get("OC_CONNECT_DELAY_MS", "0"))
    storage = pgmod.PostgresStorage(DSN)
    client = make_client(storage, epoch)
    from tests._universe import set_watchlist
    with pgmod.psycopg.connect(DSN, autocommit=True) as conn:
        watch = [r[0] for r in conn.execute("SELECT symbol FROM opportunity_analysis ORDER BY symbol LIMIT 7").fetchall()]
    set_watchlist(client, watch)
    urls = [f"/api/opportunity/leaderboard?families={f}&sort={s}&limit=10"
            for f in ("vertical-spread", "single-leg") for s in ("return", "cost")]
    base = run(client, urls)
    page_symbols: list[str] = []
    restore = install_projection(pgmod.PostgresStorage, page_symbols)
    try:
        proj = run(client, urls)
    finally:
        restore()
    detail_url = f"/api/opportunity/leaderboard/{watch[0]}?family=vertical-spread"
    detail = run(client, [detail_url])[detail_url]
    report = {"delay": dict(probes.DELAY), "reps": REPS, "watch": watch, "cases": {}}
    for url in urls:
        b, p = base[url], proj[url]
        same = json.dumps(b["body"], sort_keys=True, ensure_ascii=False) == json.dumps(p["body"], sort_keys=True, ensure_ascii=False)
        report["cases"][url] = {"identical_response": same,
                                "baseline": {k: v for k, v in b.items() if k != "body"},
                                "layer1": {k: v for k, v in p.items() if k != "body"}}
        print(f"{url}: identical={same}  dbb {b['dbb']:,} → {p['dbb']:,}  wall {b['wall_ms']:.0f} → {p['wall_ms']:.0f} ms "
              f"(db {b['db_ms']:.0f}→{p['db_ms']:.0f}, sql {b['n']}→{p['n']})")
    report["detail"] = {k: v for k, v in detail.items() if k != "body"}
    report["fingerprint"] = fingerprint_cost(storage)
    print("detail:", report["detail"])
    print("fingerprint:", report["fingerprint"]["median_ms"], "ms")
    if out_path:
        Path(out_path).write_text(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
