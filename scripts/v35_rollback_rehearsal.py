#!/usr/bin/env python
"""V3.5 與正式版（V3.4，`6e52900`）的回滾／升級相容演練（只在**本機隔離的 Postgres** 上跑，絕不碰正式庫）。

V3.5 沒有任何 DDL；風險在**資料內容**：V3.5 多了 `quotes`／`analyst` 兩種掃描模式（記在 `scan_runs.v32`）、
分析記錄的 `quote` 欄、劇本 origin 的策略清單與兩個系統設定鍵。這支腳本用兩份真的程式碼（目前這一版＝V3.5；
`--prod-tree`＝`git worktree add --detach <dir> 6e52900`）輪流對同一個 Postgres 庫做事：

  A. 正式版建立資料：完整掃描、手動建立並分析一個劇本、從排行榜存一個劇本；
  B. **升級**：V3.5 讀得到舊劇本與舊掃描結果、金融數字不變；跑 `quotes` 掃描、存劇本、設定自動更新頻率，
     並留下一個做到一半的 `analyst` 掃描；
  C. **回滾**：正式版對 V3.5 留下的庫讀排行榜／明細／共識／劇本全部 200；照發布流程放棄未完成掃描後自己掃完一輪。
     另開一份庫的複本量「忘了放棄、正式版直接按繼續」會發生什麼；
  D. **再升級**：V3.5 讀得到正式版回滾期間寫的結果，劇本一個不少。

安全：只接受本機 Postgres；只建立／刪除 `oc_rehearsal_` 開頭的資料庫；不讀 `DATABASE_URL`；行情與分析師資料全是假來源。

用法：
  git worktree add --detach /tmp/prodtree 6e52900
  .venv/bin/python scripts/v35_rollback_rehearsal.py --prod-tree /tmp/prodtree \\
      --out docs/research/evidence/v35/rollback-rehearsal.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts.v31_migration_rehearsal import (DEFAULT_ADMIN, _drop, _dsn_for, _guard, _json,  # noqa: E402
                                             _recreate, _run)

NAME = "oc_rehearsal_v35"

_PRELUDE = r'''
import sys, os, json
sys.path.insert(0, os.environ['OC_TREE'])
os.chdir(os.environ['OC_TREE'])
import api_app
assert os.path.realpath(api_app.__file__).startswith(os.path.realpath(os.environ['OC_TREE']))
from api_app import consensus_cache
from api_app.storage.postgres import PostgresStorage
from tests._scan_env import Env
from tests._role_session import grant_role
# 同 `tests/conftest.py`：假資料是 2026-09-28 前後的，「今天」要跟著凍結，否則全部過期。
from api_app import clock as _clock
from tests._frozen_clock import FROZEN_NY_TODAY
_real = _clock.ny_today
for _m in list(sys.modules.values()):
    if getattr(_m, 'ny_today', None) is _real:
        setattr(_m, 'ny_today', lambda: FROZEN_NY_TODAY)
db = PostgresStorage(os.environ['OC_DSN'])
db._ensure_schema()
from datetime import timedelta
def later(env, hours):
    """各階段的時間往後走（仍是同一個交易日）：時鐘若不動，上一階段同一秒抓過的分析師資料會被算成「這一輪已完成」。"""
    env.now = env.now + timedelta(hours=hours)
    return env
WATCH = ['AMZN', 'MSFT', 'NVDA']

def raw_scans():
    import psycopg
    with psycopg.connect(os.environ['OC_DSN'], autocommit=True) as c:
        return [[r[0], r[1], (r[2] or {}).get('mode')] for r in
                c.execute("SELECT scan_id, status, v32 FROM scan_runs ORDER BY started_at")]

def finance(env):
    """排行榜上每一列的金融結果（每一類的最佳策略與條件收益率、成本）。"""
    board = env.board()
    out = {}
    for group in ('watch', 'picks'):
        for fam, b in board[group]['boards'].items():
            for e in b['entries']:
                best = e.get('best')
                out[f"{group}/{fam}/{e['symbol']}"] = None if best is None else [
                    best['candidate_key'], best['target_return'], best['entry_cost']]
    return out

def origins(env):
    return {s['id']: (env.client.get(f"/api/scenarios/{s['id']}").json().get('origin') or {}).get('scenario')
            for s in env.client.get('/api/scenarios').json()}

def best_row(env, family=None):
    board = env.board()
    for fam, b in board['picks']['boards'].items():
        if family and fam != family:
            continue
        for e in b['entries']:
            if e.get('best'):
                return fam, e
    raise SystemExit('排行榜上沒有任何最佳策略')

def reads(env, extra_ids=()):
    """回滾／升級後的唯讀面：每個端點的狀態碼。"""
    out = {}
    def get(label, path):
        r = env.client.get(path)
        out[label] = r.status_code if r.status_code == 200 else f"{r.status_code} {r.text[:160]}"
        return r
    get('scan', '/api/opportunity/scan')
    board = get('leaderboard', '/api/opportunity/leaderboard').json()
    for fam, b in board['picks']['boards'].items():
        for e in b['entries']:
            get(f"detail/{fam}/{e['symbol']}", f"/api/opportunity/leaderboard/{e['symbol']}?family={fam}")
    get('consensus', '/api/opportunity/consensus')
    get('watchlist', '/api/opportunity/watchlist')
    get('settings', '/api/settings')
    rows = get('scenarios', '/api/scenarios').json()
    for s in rows:
        get(f"scenario/{s['id']}", f"/api/scenarios/{s['id']}")
    out['scenario_ids'] = sorted(s['id'] for s in rows)
    return out
'''

_A_PROD_SEEDS = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db)
last = env.drive()[-1]
fam, e = best_row(env)
saved = env.client.post('/api/opportunity/save-as-scenario', json={
    'symbol': e['symbol'], 'family': fam, 'candidate_key': e['best']['candidate_key']})
manual = env.client.post('/api/scenarios', json={
    'symbol': 'AAPL', 'target_price': e['consensus']['mean'], 'target_month': '2027-09',
    'strategies': ['single-leg']})
refreshed = env.client.post(f"/api/scenarios/{manual.json()['id']}/refresh")
print(json.dumps({'scan': last['scan']['status'], 'save': saved.status_code, 'create': manual.status_code,
                  'refresh': refreshed.status_code, 'finance': finance(env), 'origins': origins(env),
                  'reads': reads(env)}, ensure_ascii=False))
'''

_B_V35_UPGRADE = _PRELUDE + r'''
env = Env(watch=WATCH, storage=db)
out = {'reads': reads(env), 'finance_before_new_scan': finance(env),
       'family_returns': {s['id']: s.get('family_returns') for s in env.client.get('/api/scenarios').json()}}
# 只更新行情（V3.5 新模式）
with env.spy.window() as w:
    rs = env.drive({'scope': 'all', 'mode': 'quotes'})
out['quotes_scan'] = {'status': rs[-1]['scan']['status'], 'mode': rs[-1]['scan'].get('mode'),
                      'analyst_fetches': sum(w.analyst.values()), 'chain_fetches': sum(w.chain.values())}
out['finance_after_quotes'] = finance(env)
fam, e = best_row(env)
saved = env.client.post('/api/opportunity/save-as-scenario', json={
    'symbol': e['symbol'], 'family': fam, 'candidate_key': e['best']['candidate_key']})
out['save'] = saved.status_code
out['saved_origin'] = (saved.json().get('origin') or {}).get('scenario')
grant_role(db, 'superadmin', owner_id='solo')
out['set_frequency'] = env.client.put('/api/opportunity/analyst-auto-update',
                                      json={'frequency': 'monthly'}).status_code
# 留下一個做到一半的「只更新分析師資料」掃描：一次只處理 1 檔。
one = consensus_cache.RefreshPolicy(call_spacing_seconds=0, batch_size=1, daily_upstream_cap=10_000)
env2 = later(Env(watch=WATCH, storage=db, consensus_refresh_policy=one), 1)
grant_role(db, 'superadmin', owner_id='solo')
r = env2.post({'scope': 'all', 'mode': 'analyst'})
out['open_analyst'] = {'http': r.status_code, 'status': (r.json().get('scan') or {}).get('status'),
                       'mode': (r.json().get('scan') or {}).get('mode')}
out['raw_scans'] = raw_scans()
out['scenario_ids'] = sorted(s['id'] for s in env.client.get('/api/scenarios').json())
print(json.dumps(out, ensure_ascii=False))
'''

_C_PROD_ROLLBACK = _PRELUDE + r'''
env = later(Env(watch=WATCH, storage=db), 2)
st = env.state()
cur = st['scan']
out = {'reads': reads(env), 'finance': finance(env),
       'sees_open': None if cur is None else {'scan_id': cur['scan_id'], 'status': cur['status']}}
if cur is not None:
    out['abandon'] = env.client.post('/api/opportunity/scan/abandon',
                                     json={'scan_id': cur['scan_id']}).status_code
with env.spy.window() as w:
    rs = env.drive()
out['prod_new_scan'] = {'http': sorted({r['status_code'] for r in rs}), 'status': rs[-1]['scan']['status'],
                        'chain_fetches': sum(w.chain.values())}
out['finance_after_prod_scan'] = finance(env)
out['raw_scans'] = raw_scans()
print(json.dumps(out, ensure_ascii=False))
'''

_C2_PROD_CONTINUES_OPEN = _PRELUDE + r'''
env = later(Env(watch=WATCH, storage=db), 2)
cur = env.state()['scan']
out = {'sees_open': cur is not None}
if cur is not None:
    before = len(db.published_consensus(None))
    with env.spy.window() as w:
        rs = env.drive({'scan_id': cur['scan_id']})
    out.update({'http': sorted({r['status_code'] for r in rs}), 'status': rs[-1]['scan']['status'],
                'chain_fetches': sum(w.chain.values()), 'analyst_fetches': sum(w.analyst.values()),
                'pointers_before': before, 'pointers_after': len(db.published_consensus(None)),
                'reads': reads(env)})
print(json.dumps(out, ensure_ascii=False))
'''

_D_V35_AGAIN = _PRELUDE + r'''
env = later(Env(watch=WATCH, storage=db), 3)
grant_role(db, 'superadmin', owner_id='solo')
view = env.client.get('/api/opportunity/consensus').json()
out = {'reads': reads(env), 'finance': finance(env),
       'frequency': (view.get('auto_update') or {}).get('frequency'), 'raw_scans': raw_scans()}
rs = env.drive({'scope': 'all', 'mode': 'quotes'})
out['quotes_scan'] = rs[-1]['scan']['status']
print(json.dumps(out, ensure_ascii=False))
'''


def _all_200(reads: dict) -> tuple[bool, str]:
    bad = {k: v for k, v in reads.items() if k != "scenario_ids" and v != 200}
    return not bad, f"{len(reads) - 1} 個讀取" if not bad else str(bad)[:300]


def _clone(admin: str, name: str, template: str) -> None:
    _recreate(admin, name, template=template)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-dsn", default=DEFAULT_ADMIN)
    ap.add_argument("--prod-tree", required=True, help="正式版（6e52900）的 git worktree 路徑")
    ap.add_argument("--out")
    args = ap.parse_args()
    _guard(args.admin_dsn)
    new, prod = str(REPO), str(Path(args.prod_tree).resolve())
    checks: list[tuple[str, bool, str]] = []
    report: dict = {}

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

    main_db, clone_db = f"{NAME}_main", f"{NAME}_clone"
    _recreate(args.admin_dsn, main_db)
    dsn = _dsn_for(args.admin_dsn, main_db)
    try:
        a = report["A_prod_seeds"] = _json(_run(prod, _A_PROD_SEEDS, dsn, timeout=900))
        check("A 正式版建立資料：掃描完成、手動劇本與存成劇本都成功",
              a["scan"] == "complete" and a["save"] == 201 and a["create"] == 201 and a["refresh"] == 200,
              f"scan={a['scan']} save={a['save']} create={a['create']} refresh={a['refresh']}")

        b = report["B_v35_upgrade"] = _json(_run(new, _B_V35_UPGRADE, dsn, timeout=900))
        check("B 升級：舊劇本、舊掃描結果、明細全部讀得到", *_all_200(b["reads"]))
        check("B 升級：舊結果的最佳策略、收益率、成本一個字不變", b["finance_before_new_scan"] == a["finance"],
              f"{len(a['finance'])} 列")
        check("B 升級：舊劇本一個不少", set(a["reads"]["scenario_ids"]) <= set(b["reads"]["scenario_ids"]))
        fr = b["family_returns"]
        check("B 升級：舊劇本的雙策略欄位照實呈現（有結果的給數字、沒選的寫未選擇）",
              all(v and set(v) == {"single-leg", "vertical-spread"} for v in fr.values())
              and any(f["state"] == "ok" for v in fr.values() for f in v.values())
              and any(f["state"] == "not_selected" for v in fr.values() for f in v.values()),
              str({k: {f: s["state"] for f, s in v.items()} for k, v in fr.items()}))
        q = b["quotes_scan"]
        check("B V3.5 只更新行情：完成、0 次分析師資料請求、金融結果不變（行情相同）",
              q["status"] == "complete" and q["mode"] == "quotes" and q["analyst_fetches"] == 0
              and b["finance_after_quotes"] == a["finance"], str(q))
        check("B V3.5 存劇本帶全部啟用類型、設定自動更新頻率成功",
              b["save"] == 201 and sorted(b["saved_origin"]["strategies"]) == ["single-leg", "vertical-spread"]
              and b["set_frequency"] == 200, str(b["saved_origin"]))
        o = b["open_analyst"]
        check("B 留下一個做到一半的 analyst 掃描", o["mode"] == "analyst" and o["status"] == "running",
              str(o))

        _clone(args.admin_dsn, clone_db, main_db)          # C2 用：放棄之前的庫的複本

        c = report["C_prod_rollback"] = _json(_run(prod, _C_PROD_ROLLBACK, dsn, timeout=900))
        check("C 回滾：正式版讀 V3.5 留下的排行榜／明細／共識／劇本全部 200", *_all_200(c["reads"]))
        check("C 回滾：劇本一個不少（含 V3.5 建立的）", set(c["reads"]["scenario_ids"]) >= set(b["scenario_ids"]))
        check("C 回滾：排行榜金融結果與回滾前一致", c["finance"] == b["finance_after_quotes"])
        check("C 回滾：照發布流程放棄未完成掃描後，正式版自己掃完一輪",
              c.get("abandon", 200) == 200 and c["prod_new_scan"]["status"] == "complete"
              and c["prod_new_scan"]["http"] == [200], str({"abandon": c.get("abandon"), **c["prod_new_scan"]}))

        c2 = report["C2_prod_continues_open_analyst_scan"] = _json(
            _run(prod, _C2_PROD_CONTINUES_OPEN, _dsn_for(args.admin_dsn, clone_db), timeout=900))
        if c2["sees_open"]:
            check("C2 忘了放棄而直接按繼續：不報錯、讀取正常、已發布共識不遺失（代價見 chain_fetches）",
                  c2["http"] == [200] and _all_200(c2["reads"])[0] and c2["pointers_after"] >= c2["pointers_before"],
                  f"status={c2['status']} chain_fetches={c2['chain_fetches']} analyst={c2['analyst_fetches']}")
        else:
            check("C2 正式版看不到 V3.5 的未完成掃描", True)

        d = report["D_v35_again"] = _json(_run(new, _D_V35_AGAIN, dsn, timeout=900))
        check("D 再升級：全部讀得到、劇本一個不少、自動更新頻率設定保留",
              _all_200(d["reads"])[0] and set(d["reads"]["scenario_ids"]) >= set(c["reads"]["scenario_ids"])
              and d["frequency"] == "monthly", f"frequency={d['frequency']}")
        check("D 再升級：回滾期間正式版寫的結果，V3.5 讀起來一致，且能繼續只更新行情",
              d["finance"] == c["finance_after_prod_scan"] and d["quotes_scan"] == "complete")
    finally:
        _drop(args.admin_dsn, main_db)
        _drop(args.admin_dsn, clone_db)

    failed = [x for x in checks if not x[1]]
    report["checks"] = [{"name": n, "ok": ok, "detail": det} for n, ok, det in checks]
    report["passed"], report["failed"] = len(checks) - len(failed), len(failed)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{report['passed']}/{len(checks)} 通過")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
