#!/usr/bin/env python
"""V3.2 掃描狀態與 V3.1 的回滾相容演練（只在**本機隔離的 Postgres** 上跑，絕不碰正式庫）。

為什麼要演練：V3.2（#443）的資料庫變更是純加法，但**不能因此就說回滾安全**——回滾後的 V3.1 程式碰到 V3.2
留下的「進行到一半的掃描」會怎樣，要實測。這支腳本用**兩份真的程式碼**（目前這一版＝V3.2；`--v31-tree`＝V3.1
正式版 `6e2620b` 的 `git worktree`）輪流對同一個 Postgres 庫做事，每一步都是實測，不是紙面推演：

  A. V3.2 跑一個掃描、中途被每日 CPU 預算中斷（留下 `interrupted_v2` 掃描、已逐檔發布的共識與策略）；
  B. **回滾**：V3.1 程式對同一個庫開機——讀排行榜、掃描狀態、共識清單、劇本；V3.1 看不到 V3.2 的未完成掃描
     （`scan` 為空、可以開自己的新掃描，唯一索引不衝突），而且不會有任何 500；V3.1 自己跑完一個掃描；
  C. **再升級**：V3.2 對同一個庫開機——V3.2 的未完成掃描還在、可以繼續，已完成的股票 0 次重抓；
  D. V3.1 形狀的**未完成掃描**（停在選擇權步驟，暫存結果還沒發布）→ V3.2 繼續時一次性轉換：暫存結果被
     發布、已完成的不重抓、轉換可重入；
  E. V3.1 形狀的未完成掃描（停在分析師資料步驟，分析師上游上限）→ V3.2 轉換並繼續：已成功更新的共識被發布、
     不重抓。

安全：只接受 127.0.0.1／localhost／::1；只建立／刪除名稱以 `oc_rehearsal_` 開頭的資料庫；不讀 `DATABASE_URL`。

用法：
  git worktree add --detach /tmp/v31tree 6e2620b
  .venv/bin/python scripts/v32_rollback_rehearsal.py --v31-tree /tmp/v31tree \\
      --out docs/research/evidence/v3.2/rollback-rehearsal.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts.v31_migration_rehearsal import (DEFAULT_ADMIN, _admin, _dsn_for, _drop, _guard,  # noqa: E402
                                              _json, _recreate, _run)

NAME = "oc_rehearsal_v32"

# 在子程序裡跑：`OC_TREE` 指到要測的那一版（V3.2 或 V3.1），用那一版自己的 `tests/_scan_env.Env`（記憶體後端
# 換成 Postgres 後端），所以兩個版本跑的是同一套驅動程式。
_PRELUDE = (
    "import sys, os, json\n"
    "sys.path.insert(0, os.environ['OC_TREE'])\n"
    "os.chdir(os.environ['OC_TREE'])\n"
    "import api_app\n"
    "assert os.path.realpath(api_app.__file__).startswith(os.path.realpath(os.environ['OC_TREE']))\n"
    "from api_app.storage.postgres import PostgresStorage\n"
    "from tests._scan_env import Env\n"
    "db = PostgresStorage(os.environ['OC_DSN'])\n"
    "db._ensure_schema()\n"
    "WATCH = ['AMZN', 'MSFT', 'NVDA']\n"
    "def raw_scans():\n"
    "    import psycopg\n"
    "    with psycopg.connect(os.environ['OC_DSN'], autocommit=True) as c:\n"
    "        return [list(r) for r in c.execute(\"SELECT scan_id, status, step, interrupt_reason FROM scan_runs ORDER BY started_at\")]\n"
    "def ptrs():\n"
    "    return len(db.published_consensus(None))\n"
    "def results():\n"
    "    return {s: [r.status, r.consensus_snapshot_id is not None] for s, r in sorted(db.opportunity_analyses().items())}\n"
)

# A：V3.2 跑到一半被每日 CPU 預算中斷。
_A_V32_PARTIAL = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db, budget=3.0, cpu_per_fetch=1.0)
rs = env.drive()
last = rs[-1]
sc = last["scan"]
items = db.list_scan_items(sc["scan_id"])
print(json.dumps({
    "api_status": sc["status"], "stopped_reason": last.get("stopped_reason"),
    "raw_scans": raw_scans(),
    "items": {"done": sorted(i.symbol for i in items if i.status == "done"),
              "pending": sorted(i.symbol for i in items if i.status == "pending"),
              "filtered": sum(1 for i in items if i.status == "filtered")},
    "published_pointers": ptrs(), "results": results(),
    "chain_fetches": dict(env.spy.counts.chain)}))
'''

# B：回滾——V3.1 程式對 V3.2 留下的庫。
_B_V31_ON_V32 = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db)
out = {}
def get(name, path):
    r = env.client.get(path)
    out[name] = r.status_code if r.status_code == 200 else f"{r.status_code} {r.text[:120]}"
    return r
st = get("GET /api/opportunity/scan", "/api/opportunity/scan").json()
out["v31_sees_open_scan"] = st["scan"] is not None
out["v31_can_start"] = st.get("can_start")
board = get("GET /api/opportunity/leaderboard", "/api/opportunity/leaderboard").json()
get("GET /api/opportunity/consensus", "/api/opportunity/consensus")
get("GET /api/scenarios", "/api/scenarios")
rows = {}
for fam, b in board["watch"]["boards"].items():
    for e in b["entries"]:
        rows[e["symbol"]] = [e["status"], e.get("best") is not None]
out["v31_watch_rows"] = rows
before = raw_scans()
rs = env.drive()            # V3.1 自己開新掃描並跑完
out["v31_new_scan_status"] = rs[-1]["scan"]["status"]
out["v31_new_scan_http"] = [r["status_code"] for r in rs]
out["raw_scans_after"] = raw_scans()
out["results"] = results()
print(json.dumps(out, ensure_ascii=False))
'''

# C：再升級——V3.2 對（V3.2 中斷、V3.1 完成過一個掃描的）庫。
_C_V32_RESUME = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db)
st = env.state()
cur = st["scan"]
out = {"v32_sees_open_scan": cur is not None and cur["status"] == "interrupted",
       "v32_open_is_v2": bool(cur and cur.get("v2")), "legacy_open_scans": [r for r in raw_scans() if r[1] in ("running", "interrupted")]}
items = db.list_scan_items(cur["scan_id"])
done_before = sorted(i.symbol for i in items if i.status == "done")
with env.spy.window() as w:
    rs = env.drive({"scan_id": cur["scan_id"]})
out["final_status"] = rs[-1]["scan"]["status"]
out["done_before_refetched"] = {s: w.chain.get(s, 0) for s in done_before}
out["chain_fetches_in_resume"] = dict(w.chain)
out["raw_scans_after"] = raw_scans()
print(json.dumps(out, ensure_ascii=False))
'''

# D：V3.1 形狀、停在選擇權步驟（暫存結果未發布）。
_D_V31_OPTIONS_INTERRUPTED = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db, budget=3.0, cpu_per_fetch=1.0)
rs = env.drive()
sc = rs[-1]["scan"]
items = db.list_scan_items(sc["scan_id"])
print(json.dumps({
    "api_status": sc["status"], "step": sc["step"], "stopped_reason": rs[-1].get("stopped_reason"),
    "raw_scans": raw_scans(),
    "staged_done": sorted(i.symbol for i in items if i.status == "done" and i.record),
    "published_results_before": results(), "chain_fetches": dict(env.spy.counts.chain)}))
'''

_D_V32_CONVERT = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db)
st = env.state()
cur = st["scan"]
out = {"seen_as_legacy": bool(cur and cur.get("legacy")), "raw_before": raw_scans()}
items = db.list_scan_items(cur["scan_id"])
staged = sorted(i.symbol for i in items if i.status == "done" and i.record)
with env.spy.window() as w:
    r = env.post({"scan_id": cur["scan_id"]})          # 第一次繼續 → 一次性轉換
    out["first_http"] = r.status_code
    out["results_right_after_first_batch"] = results()
    rs = env.drive({"scan_id": cur["scan_id"]}) if r.json().get("scan", {}).get("status") == "running" else [r.json()]
out["staged_before"] = staged
out["staged_refetched"] = {s: w.chain.get(s, 0) for s in staged}
final = rs[-1]["scan"]
out["final_status"] = final["status"]
out["converted_from"] = (db.get_scan_run(cur["scan_id"]).v32 or {}).get("converted_from")
out["raw_after"] = raw_scans()
out["records_cleared"] = all(i.record is None for i in db.list_scan_items(cur["scan_id"]))
out["results_after"] = results()
print(json.dumps(out, ensure_ascii=False))
'''

# E：V3.1 形狀、停在分析師資料步驟（分析師上游上限）。
_E_V31_ANALYST_INTERRUPTED = _PRELUDE + r'''
from api_app import consensus_cache
policy = consensus_cache.RefreshPolicy(call_spacing_seconds=0, batch_size=600, daily_upstream_cap=8)
env = Env(watch=WATCH, storage=db, consensus_refresh_policy=policy)
rs = env.drive()
sc = rs[-1]["scan"]
print(json.dumps({"api_status": sc["status"], "step": sc["step"],
                  "stopped_reason": rs[-1].get("stopped_reason"), "raw_scans": raw_scans(),
                  "analyst_calls": sum(env.spy.counts.analyst.values()), "published_pointers": ptrs()}))
'''

_E_V32_CONVERT = _PRELUDE + r'''
from api_app import consensus_cache
policy = consensus_cache.RefreshPolicy(call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000)
env = Env(watch=WATCH, storage=db, consensus_refresh_policy=policy)
cur = env.state()["scan"]
out = {"seen_as_legacy": bool(cur and cur.get("legacy")), "published_before": ptrs()}
run = db.get_scan_run(cur["scan_id"])
from datetime import datetime
def _t(x):
    return datetime.fromisoformat(x.replace("Z", "+00:00")) if x else None
states = db.consensus_refresh_states()
since = _t(run.analyst_since)
already = sorted(s for s, st in states.items() if st.last_success_at and _t(st.last_success_at) >= since)
with env.spy.window() as w:
    rs = env.drive({"scan_id": cur["scan_id"]})
out["final_status"] = rs[-1]["scan"]["status"]
out["analyst_refetched_of_already_updated"] = {s: w.analyst.get(s, 0) for s in already}
out["already_updated_count"] = len(already)
out["published_after"] = ptrs()
out["converted_from"] = (db.get_scan_run(cur["scan_id"]).v32 or {}).get("converted_from")
print(json.dumps(out, ensure_ascii=False))
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-dsn", default=DEFAULT_ADMIN)
    ap.add_argument("--v31-tree", required=True, help="V3.1 正式版（6e2620b）的 git worktree 路徑")
    ap.add_argument("--out")
    args = ap.parse_args()
    _guard(args.admin_dsn)
    v32 = str(REPO)
    v31 = str(Path(args.v31_tree).resolve())
    report: dict = {"tree_v32": v32, "tree_v31": v31}
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

    def fresh(label: str) -> str:
        db = f"{NAME}_{label}"
        _recreate(args.admin_dsn, db)
        return _dsn_for(args.admin_dsn, db)

    created: list[str] = []
    try:
        # ---------------- A → B → C：V3.2 中斷 → 回滾 V3.1 → 再升級 V3.2 ----------------
        dsn = fresh("abc"); created.append(f"{NAME}_abc")
        a = _json(_run(v32, _A_V32_PARTIAL, dsn, timeout=600)); report["A_v32_partial"] = a
        check("A V3.2 掃描被 CPU 預算中斷，狀態值是 interrupted_v2（V3.1 認不得的那一代）",
              a["api_status"] == "interrupted" and a["stopped_reason"] == "daily_cpu"
              and any(r[1] == "interrupted_v2" for r in a["raw_scans"]), str(a["raw_scans"]))
        check("A 中斷前已逐檔發布：有共識指標、有策略結果、仍有待辦",
              a["published_pointers"] > 0 and len(a["items"]["done"]) > 0 and len(a["items"]["pending"]) > 0,
              f"指標 {a['published_pointers']}、完成 {a['items']['done']}、待辦 {a['items']['pending']}")

        b = _json(_run(v31, _B_V31_ON_V32, dsn, timeout=900)); report["B_v31_on_v32_data"] = b
        check("B 回滾：V3.1 看不到 V3.2 的未完成掃描、可以開新掃描",
              b["v31_sees_open_scan"] is False and b["v31_can_start"] is True)
        check("B 回滾：V3.1 讀排行榜／掃描狀態／共識清單／劇本全部 200",
              all(b[k] == 200 for k in ("GET /api/opportunity/scan", "GET /api/opportunity/leaderboard",
                                         "GET /api/opportunity/consensus", "GET /api/scenarios")),
              str({k: b[k] for k in b if k.startswith("GET")}))
        check("B 回滾：V3.1 自己跑完一個新掃描（唯一索引不與 V3.2 的未完成掃描衝突）",
              b["v31_new_scan_status"] == "complete" and all(c == 200 for c in b["v31_new_scan_http"]),
              str(b["raw_scans_after"]))
        check("B 回滾：V3.2 的未完成掃描原封不動（沒被 V3.1 動過）",
              any(r[1] == "interrupted_v2" for r in b["raw_scans_after"]))

        c = _json(_run(v32, _C_V32_RESUME, dsn, timeout=900)); report["C_v32_after_rollback"] = c
        check("C 再升級：V3.2 找得到自己的未完成掃描、V3.1 掃描已是終局（沒有 V3.1 形狀的未完成掃描）",
              c["v32_sees_open_scan"] and c["v32_open_is_v2"] and c["legacy_open_scans"] == [])
        check("C 再升級：續跑完成；續跑前已完成的股票 0 次重抓",
              c["final_status"] in ("complete", "partial")
              and all(n == 0 for n in c["done_before_refetched"].values()),
              str(c["done_before_refetched"]))

        # ---------------- D：V3.1 形狀、選擇權步驟 → V3.2 轉換 ----------------
        dsn = fresh("d"); created.append(f"{NAME}_d")
        d1 = _json(_run(v31, _D_V31_OPTIONS_INTERRUPTED, dsn, timeout=600)); report["D_v31_interrupted"] = d1
        check("D V3.1 掃描停在選擇權步驟、有暫存結果未發布（V3.1 形狀：status=interrupted）",
              d1["api_status"] == "interrupted" and d1["step"] == "options" and d1["staged_done"]
              and any(r[1] == "interrupted" for r in d1["raw_scans"]),
              f"暫存 {d1['staged_done']}、已發布結果 {d1['published_results_before']}")
        d2 = _json(_run(v32, _D_V32_CONVERT, dsn, timeout=900)); report["D_v32_convert"] = d2
        check("D V3.2 看得到它是 V3.1 形狀（legacy）", d2["seen_as_legacy"])
        check("D 第一次繼續：暫存結果先被發布（轉換），已暫存的股票 0 次重抓",
              all(s in d2["results_right_after_first_batch"] for s in d2["staged_before"])
              and all(n == 0 for n in d2["staged_refetched"].values()),
              f"暫存 {d2['staged_before']}、重抓 {d2['staged_refetched']}")
        check("D 轉換後掃描完成、狀態值換成 V3.2 一代、暫存已清除、轉換來源有記錄",
              d2["final_status"] in ("complete", "partial") and d2["converted_from"] == "v3.1"
              and d2["records_cleared"] and not any(r[1] in ("running", "interrupted") for r in d2["raw_after"]),
              str(d2["raw_after"]))

        # ---------------- E：V3.1 形狀、分析師資料步驟 → V3.2 轉換 ----------------
        dsn = fresh("e"); created.append(f"{NAME}_e")
        e1 = _json(_run(v31, _E_V31_ANALYST_INTERRUPTED, dsn, timeout=600)); report["E_v31_interrupted"] = e1
        check("E V3.1 掃描停在分析師資料步驟（上游上限）、什麼都還沒發布",
              e1["step"] == "analyst" and e1["stopped_reason"] == "upstream_cap" and e1["published_pointers"] == 0,
              str(e1))
        e2 = _json(_run(v32, _E_V32_CONVERT, dsn, timeout=900)); report["E_v32_convert"] = e2
        check("E V3.2 轉換並繼續：已成功更新的股票 0 次重抓分析師資料，共識被發布",
              e2["seen_as_legacy"] and e2["already_updated_count"] > 0
              and all(n == 0 for n in e2["analyst_refetched_of_already_updated"].values())
              and e2["published_after"] > e2["published_before"] and e2["converted_from"] == "v3.1",
              str(e2))
    finally:
        for n in created:
            _drop(args.admin_dsn, n)

    failed = [c for c in checks if not c[1]]
    report["checks"] = [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks]
    report["passed"] = len(checks) - len(failed)
    report["failed"] = len(failed)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report['passed']}/{len(checks)} 通過")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
