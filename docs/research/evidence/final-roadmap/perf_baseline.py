"""#463 分析師資料更新路徑的**基準量測**（只量、不改行為；優化只提案）。

輸入：yahoo_universe.json（#459 倒檔；gitignored）。對真實形狀的事件窗口量：
  A. `parse_quote_summary` 的 CPU（用事件重建 quoteSummary 回應主體）
  B. `refresh_symbols` 一檔的 CPU 與牆鐘（compute_snapshot＋60 個月歷史重算＋寫入），分 Memory／本機 Postgres
  C. 每檔寫入量（snapshot／detail JSON 位元組、資料庫語句數）
上游網路時間與回應大小來自倒檔本身（`secs`、`bytes`）。本機 Postgres 只用 `OC_TEST_DATABASE_URL`，不碰 Production。
用法：PYTHONPATH=<repo> OC_TEST_DATABASE_URL=... python perf_baseline.py <universe.json> [N]
"""
from __future__ import annotations
import json, os, statistics as S, sys, time
from datetime import date, datetime, timezone
from decimal import Decimal

import psycopg
from api_app import analyst_source, consensus_cache
from api_app.analyst_source import ProviderResult
from api_app.consensus_cache import RefreshPolicy
from api_app.storage.memory import MemoryStorage
from api_app.storage.postgres import PostgresStorage
from option_chaser.consensus import AnalystTargetRecord
from option_chaser.data.yahoo_analyst import parse_quote_summary

path = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 60
TODAY = date(2026, 12, 14)
d = json.load(open(path))["symbols"]
ok = [(s, v) for s, v in d.items() if v["class"] == "ok_events"]


def body_from(info: dict) -> str:
    hist = []
    for e in info["events"]:
        ep = int(datetime.fromisoformat(e["date"]).replace(tzinfo=timezone.utc).timestamp())
        row = {"epochGradeDate": ep, "firm": e["firm"], "toGrade": e.get("to"), "fromGrade": e.get("from"),
               "action": e.get("action")}
        if e.get("pt") is not None:
            row["currentPriceTarget"] = e["pt"]
        if e.get("prior") is not None:
            row["priorPriceTarget"] = e["prior"]
        if e.get("pta"):
            row["priceTargetAction"] = e["pta"]
        hist.append(row)
    fd = {k: {"raw": v} for k, v in (("targetMeanPrice", info.get("fd_mean")), ("numberOfAnalystOpinions", info.get("fd_n"))) if v}
    return json.dumps({"quoteSummary": {"result": [{"upgradeDowngradeHistory": {"history": hist}, "financialData": fd}]}})


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))]


# ---- A. parse CPU（全部 ok 的 symbol）
parse_ms, body_kb = [], []
for s, v in ok:
    body = body_from(v["info"])
    t = time.process_time(); parse_quote_summary(body); parse_ms.append((time.process_time() - t) * 1000)
    body_kb.append(len(body) / 1024)
print(json.dumps({"A_parse_quote_summary_cpu_ms": {"n": len(parse_ms), "mean": round(S.mean(parse_ms), 2),
      "p95": round(pct(parse_ms, .95), 2), "max": round(max(parse_ms), 2)},
      "rebuilt_body_kb": {"mean": round(S.mean(body_kb), 1)}}))


class Src:
    name = "yahoo"; is_fixture = False

    def __init__(self, recs): self.recs = recs; self.n = 0

    def fetch(self, symbol, today):
        return ProviderResult(records=self.recs[symbol], coverage="complete")


def recs_for(s, info):
    out = []
    for e in info["events"]:
        if e.get("pt") is None:
            continue
        out.append(AnalystTargetRecord(symbol=s, analyst_key=e["firm"], firm=e["firm"], target_price=Decimal(str(e["pt"])),
                                       published_on=date.fromisoformat(e["date"]), source="yahoo", action=e.get("pta") or e.get("action"),
                                       prior_target=Decimal(str(e["prior"])) if e.get("prior") else None))
    return out


sample = ok[:: max(1, len(ok) // N)][:N]
recs = {s: recs_for(s, v["info"]) for s, v in sample}
has_pt = sum(1 for r in recs.values() if r)
print(json.dumps({"B_sample_symbols": len(sample), "with_target_records": has_pt}))


def run(storage, label, count_sql=False):
    stm = {"n": 0}
    if count_sql:
        orig = psycopg.Connection.execute

        def counted(self, *a, **k):
            stm["n"] += 1
            return orig(self, *a, **k)
        psycopg.Connection.execute = counted
    cpu, wall = [], []
    pol = RefreshPolicy(call_spacing_seconds=0, daily_upstream_cap=10 ** 6)
    for s, _ in sample:
        src = Src(recs)
        c0, w0 = time.process_time(), time.perf_counter()
        consensus_cache.refresh_symbols(storage, src, [s], TODAY, budget_exhausted=lambda: False, policy=pol,
                                        clock=lambda: 1.8e9, sleep=lambda _s: None)
        cpu.append((time.process_time() - c0) * 1000); wall.append((time.perf_counter() - w0) * 1000)
    if count_sql:
        psycopg.Connection.execute = orig
    res = {"label": label, "n": len(cpu), "cpu_ms_mean": round(S.mean(cpu), 1), "cpu_ms_p95": round(pct(cpu, .95), 1),
           "wall_ms_mean": round(S.mean(wall), 1), "wall_ms_p95": round(pct(wall, .95), 1)}
    if count_sql:
        res["sql_statements_per_symbol"] = round(stm["n"] / len(cpu), 1)
    return res


print(json.dumps(run(MemoryStorage(), "B_memory_storage")))
url = os.environ.get("OC_TEST_DATABASE_URL")
if url:
    pg = PostgresStorage(url); pg._ensure_schema()
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("TRUNCATE consensus_snapshots, consensus_details, consensus_versions, consensus_detail_versions, "
                  "consensus_refresh_state, consensus_refresh_leases, consensus_published, rate_limits RESTART IDENTITY")
    print(json.dumps(run(pg, "B_local_postgres", count_sql=True)))
    with psycopg.connect(url, autocommit=True) as c:
        sz = {t: c.execute(f"SELECT pg_total_relation_size('{t}'), (SELECT count(*) FROM {t}) ").fetchone()
              for t in ("consensus_snapshots", "consensus_details", "consensus_versions", "consensus_detail_versions")}
    print(json.dumps({"C_bytes_after_sample": {t: {"bytes": a, "rows": b, "bytes_per_row": round(a / max(b, 1))} for t, (a, b) in sz.items()}}))
