#!/usr/bin/env python
"""V3 → V3.1 資料庫遷移與回滾演練（只在**本機隔離的 Postgres** 上跑，絕不碰正式庫）。

做什麼（每一步都是對真實 Postgres 的實測，不是紙面推演）：
  1. 用 **V3 正式站那一版的程式**（`--v3-tree`，一份 `git worktree`）建出 V3 schema 並寫入有代表性的資料；
  2. 用**目前這一版程式**跑 `_ensure_schema()`（真正的冷啟動遷移路徑），比對遷移前後每張表的列數與內容指紋；
  3. 冪等：再跑兩次，指紋不變；
  4. 交易一致性：遷移批次中途失敗（另一個連線持有鎖＋`lock_timeout`），確認這一批**全有或全無**；
  5. 並行冷啟動：N 個程序同時跑 `_ensure_schema()`，重複 R 回合，統計錯誤；
  6. 回滾相容：用 V3 程式對「已遷移的庫」做它會做的讀寫（共識、劇本、機會結果、冷啟動遷移），看哪些失敗；
  7. 回滾後再升級：V3 在回滾期間寫的資料、V3.1 先前寫的資料，再跑 V3.1 遷移後是否都在；
  8. 回滾相容（應用層）：V3 的整個 FastAPI 應用在「V3.1 寫過資料的庫」上開機，打劇本、機會排行榜、共識清單，
     看有沒有 500（V3.1 寫的 `partial`／`timed_out` 狀態、版本欄位、`origin` 對舊程式是不認得的東西）。

安全：只接受 127.0.0.1／localhost／::1；只建立／刪除名稱以 `oc_rehearsal_` 開頭的資料庫；不讀 `DATABASE_URL`。

用法：
  git worktree add --detach /tmp/v3tree 45a4eb1        # V3 正式站那一版
  .venv/bin/python scripts/v31_migration_rehearsal.py --v3-tree /tmp/v3tree \
      --label after --out docs/research/evidence/v3.1-closeout/migration-rehearsal-after.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import psycopg

REPO = Path(__file__).resolve().parent.parent
DEFAULT_ADMIN = "postgresql://postgres@127.0.0.1:55432/postgres"
PREFIX = "oc_rehearsal_"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

# 遷移前（V3）就存在、而且 V3 程式讀寫的欄位——指紋只看這些，所以「新增欄位／新表」不會讓指紋變。
V3_COLUMNS = {
    "scenarios": "id, symbol, direction, target_price, target_month, notes, strategies, "
                 "created_at, archived_at, best_price, worst_price, owner_id",
    "consensus_snapshots": "symbol, as_of, source, is_fixture, snapshot, computed_at",
    "consensus_details": "symbol, as_of, source, detail, computed_at",
    "opportunity_analysis": "symbol, status, attempted_day, attempted_at, attempts, next_retry_at, "
                            "error, computed_at, trading_day, target_price, target_month, "
                            "consensus_as_of, chain_source, chain_as_of, elapsed_seconds, "
                            "cpu_seconds, result",
    "consensus_refresh_state": "symbol, source, attempted_day, attempted_at, error",
}

# 在子程序裡跑（`sys.path[0]` 指到指定的程式樹，所以 import 到的是那一版）。
_PRELUDE = (
    "import sys, json, os\n"
    "sys.path.insert(0, os.environ['OC_TREE'])\n"
    "os.chdir(os.environ['OC_TREE'])\n"
    "import api_app\n"
    "assert os.path.realpath(api_app.__file__).startswith(os.path.realpath(os.environ['OC_TREE'])), "
    "api_app.__file__\n"
    "from api_app.storage.postgres import PostgresStorage\n"
    "from api_app.storage import (Scenario, ConsensusSnapshotRecord, ConsensusDetailRecord, "
    "OpportunityAnalysisRecord)\n"
    "dsn = os.environ['OC_DSN']\n"
    "db = PostgresStorage(dsn)\n"
)

_SEED_V3 = _PRELUDE + r'''
db._ensure_schema()
for owner in ("owner-a", "owner-b"):
    for n, sym in enumerate(("AAPL", "MSFT", "NVDA")):
        db.create_scenario(Scenario(
            id=f"{owner}-{sym}", symbol=sym, direction="bullish", target_price=100.0 + n,
            target_month="2027-12", notes=f"seed {owner}", strategies=("long_call",),
            created_at="2026-11-20T00:00:00+00:00", owner_id=owner))
for sym in ("AAPL", "MSFT", "NVDA", "TSM"):
    for day in ("2026-11-20", "2026-11-25", "2026-12-01"):
        db.save_consensus_snapshot(ConsensusSnapshotRecord(
            symbol=sym, as_of=day, source="yahoo", is_fixture=False,
            snapshot={"mean": "123.4", "history": [[f"2026-{m:02d}-01", "0.05"] for m in range(1, 13)]},
            computed_at=f"{day}T15:00:00+00:00"))
    db.save_consensus_detail(ConsensusDetailRecord(
        symbol=sym, as_of="2026-12-01", source="yahoo",
        detail={"effective": [{"firm": "x", "target": "100"}], "series": []},
        computed_at="2026-12-01T15:00:00+00:00"))
for sym, status in (("AAPL", "done"), ("MSFT", "done"), ("NVDA", "failed")):
    db.save_opportunity_analysis(OpportunityAnalysisRecord(
        symbol=sym, status=status, attempted_day="2026-12-01",
        attempted_at="2026-12-01T16:00:00+00:00", computed_at="2026-12-01T16:00:00+00:00",
        trading_day="2026-12-01", target_price=123.4, target_month="2027-12",
        consensus_as_of="2026-12-01", result={"families": {}}))
print(json.dumps({"seeded": True}))
'''

_V3_ON_MIGRATED = _PRELUDE + r'''
out = {}
def attempt(name, fn):
    try:
        fn()
        out[name] = "ok"
    except Exception as e:  # noqa: BLE001
        out[name] = f"{type(e).__name__}: {str(e).splitlines()[0][:160]}"
attempt("cold_start_ensure_schema", db._ensure_schema)
attempt("save_consensus_snapshot_same_day_overwrite", lambda: db.save_consensus_snapshot(
    ConsensusSnapshotRecord(symbol="AAPL", as_of="2026-12-01", source="yahoo", is_fixture=False,
                            snapshot={"mean": "999", "history": []},
                            computed_at="2026-12-02T01:00:00+00:00")))
attempt("save_consensus_snapshot_new_day", lambda: db.save_consensus_snapshot(
    ConsensusSnapshotRecord(symbol="AAPL", as_of="2026-12-02", source="yahoo", is_fixture=False,
                            snapshot={"mean": "1000", "history": []},
                            computed_at="2026-12-02T15:00:00+00:00")))
attempt("save_consensus_detail", lambda: db.save_consensus_detail(ConsensusDetailRecord(
    symbol="AAPL", as_of="2026-12-02", source="yahoo", detail={"effective": [], "series": []},
    computed_at="2026-12-02T15:00:00+00:00")))
attempt("latest_consensus_snapshots", lambda: db.latest_consensus_snapshots(["AAPL"], source="yahoo"))
attempt("create_and_list_scenario", lambda: (db.create_scenario(Scenario(
    id="after-rollback", symbol="AAPL", direction="bullish", target_price=1.0,
    target_month="2027-12", notes="v3 after rollback", strategies=("long_call",),
    created_at="2026-12-03T00:00:00+00:00", owner_id="owner-a")), db.list_scenarios(owner="owner-a")))
attempt("save_opportunity_analysis", lambda: db.save_opportunity_analysis(OpportunityAnalysisRecord(
    symbol="AAPL", status="done", attempted_day="2026-12-03",
    attempted_at="2026-12-03T16:00:00+00:00", computed_at="2026-12-03T16:00:00+00:00",
    trading_day="2026-12-03", target_price=1.0, target_month="2027-12",
    consensus_as_of="2026-12-02", result={"families": {}})))
print(json.dumps(out))
'''

_V31_WRITES = _PRELUDE + r'''
db._ensure_schema()
base = dict(symbol="MSFT", as_of="2026-12-01", source="yahoo", is_fixture=False)
for n in (1, 2):                       # V3.1 的行為：同一天兩次刷新＝兩個版本
    db.save_consensus_snapshot(ConsensusSnapshotRecord(
        **base, snapshot={"mean": str(200 + n), "history": []},
        computed_at=f"2026-12-01T1{n}:00:00+00:00", snapshot_id=f"v31-msft-{n}"))
    db.save_consensus_detail(ConsensusDetailRecord(
        symbol="MSFT", as_of="2026-12-01", source="yahoo", detail={"effective": [], "series": [n]},
        computed_at=f"2026-12-01T1{n}:00:00+00:00", snapshot_id=f"v31-msft-{n}"))
print(json.dumps({"written": 2}))
'''

_V31_VIEW = _PRELUDE + r'''
db._ensure_schema()
latest = db.latest_consensus_snapshots(["AAPL", "MSFT", "NVDA", "TSM"], source="yahoo")
by_id = db.consensus_snapshots_by_id(["v31-msft-1", "v31-msft-2"])
det = {s: db.get_consensus_detail(s) for s in ("AAPL", "MSFT")}
print(json.dumps({
    "latest": {s: [r.as_of, r.computed_at, r.snapshot["mean"]] for s, r in sorted(latest.items())},
    "v31_versions_present": sorted(by_id),
    "detail_latest": {s: (d.as_of, d.computed_at) if d else None for s, d in det.items()},
    "scenarios_owner_a": sorted(s.id for s in db.list_scenarios(owner="owner-a")),
    "analysis": {s: r.status for s, r in sorted(db.opportunity_analyses().items())},
}))
'''

_V31_APP_ROWS = _PRELUDE + r'''
db._ensure_schema()
at = "2026-12-03T16:00:00+00:00"
for sym, status, sid, fam in (
        ("AAPL", "done", "v31-aapl", {"single-leg": {"code": "no_candidates"}}),
        ("MSFT", "partial", "v31-msft-1", {"single-leg": {"code": "timed_out"}}),
        ("NVDA", "timed_out", "v31-msft-2", {"vertical-spread": {"code": "timed_out"}})):
    db.save_opportunity_analysis(OpportunityAnalysisRecord(
        symbol=sym, status=status, attempted_day="2026-12-03", attempted_at=at, computed_at=at,
        trading_day="2026-12-03", target_price=100.0, target_month="2027-12",
        consensus_as_of="2026-12-01", chain_source="yahoo", chain_as_of=at,
        result={"families": {}, "family_status": fam, "enabled_families": ["single-leg"],
                "selection_rule": "baseline-expiry-v1",
                "expiry_selection": {"expiry": "2027-12-17", "gap_days": 0},
                "times": {"spot_time": at, "option_quote_time": None}},
        consensus_snapshot_id=sid))
db.publish_consensus({"AAPL": "v31-aapl", "MSFT": "v31-msft-1"}, published_at=at)
db.create_scenario(Scenario(
    id="v31-origin", symbol="AAPL", direction="bullish", target_price=100.0, target_month="2027-12",
    notes="from opportunity", strategies=("long_call",), created_at=at, owner_id="solo",
    origin={"scope_label": "來自機會的基準到期日分析", "consensus_snapshot_id": "v31-aapl",
            "missing": {"full_analysis": "尚未產生"}, "recommendation": {"symbol": "AAPL"}}))
print(json.dumps({"rows": 3}))
'''

_V3_APP = _PRELUDE + r'''
from fastapi.testclient import TestClient
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from tests._role_session import grant_role
class Who:
    def __call__(self):
        return "solo"
db._ensure_schema()
grant_role(db, "superuser", owner_id="solo")
client = TestClient(create_app(
    identity_resolver=Who(), storage=db, cron_secret="x",
    analyst_source=FixtureAnalystSource("tests/fixtures/analyst_targets_fixture.json")))
out = {}
for name, path in (("GET /api/scenarios", "/api/scenarios"),
                   ("GET /api/scenarios/<含 origin 的劇本>", "/api/scenarios/v31-origin"),
                   ("GET /api/opportunity/leaderboard", "/api/opportunity/leaderboard"),
                   ("GET /api/opportunity/consensus", "/api/opportunity/consensus")):
    r = client.get(path)
    out[name] = "200" if r.status_code == 200 else f"{r.status_code} {r.text[:140]}"
print(json.dumps(out, ensure_ascii=False))
'''

_MIGRATE = _PRELUDE + r'''
go = float(os.environ.get("OC_GO", "0"))
while go and __import__("time").time() < go:
    pass
db._ensure_schema()
print(json.dumps({"migrated": True}))
'''


def _guard(dsn: str) -> None:
    host = urlparse(dsn).hostname
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"拒絕：只接受本機 Postgres（拿到 {host!r}）")


def _dsn_for(admin: str, name: str, extra: str = "") -> str:
    u = urlparse(admin)
    return f"{u.scheme}://{u.netloc}/{name}{extra}"


def _admin(admin: str):
    return psycopg.connect(admin, autocommit=True)


def _recreate(admin: str, name: str, template: str | None = None) -> None:
    assert name.startswith(PREFIX), name
    with _admin(admin) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else ""))


def _drop(admin: str, name: str) -> None:
    assert name.startswith(PREFIX), name
    with _admin(admin) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _run(tree: str, code: str, dsn: str, *, env_extra: dict | None = None, timeout: int = 180):
    env = {**os.environ, "OC_TREE": tree, "OC_DSN": dsn, **(env_extra or {})}
    for k in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING", "NEON_DATABASE_URL"):
        env.pop(k, None)                 # 演練不讀任何正式庫設定
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                       timeout=timeout)
    return p


def _json(p) -> dict:
    if p.returncode != 0:
        tail = (p.stderr or p.stdout).strip().splitlines()[-1:] or ["?"]
        raise RuntimeError(f"子程序失敗：{tail[0][:300]}")
    return json.loads(p.stdout.strip().splitlines()[-1])


def fingerprint(dsn: str) -> dict:
    """每張表的列數＋V3 欄位內容指紋（schema 加欄位／加表不影響指紋）。"""
    out: dict = {"tables": {}, "content": {}}
    with psycopg.connect(dsn, autocommit=True) as c:
        tables = [r[0] for r in c.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1")]
        for t in tables:
            out["tables"][t] = c.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
        for t, cols in V3_COLUMNS.items():
            if t in tables:
                out["content"][t] = c.execute(
                    f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) "
                    f"FROM (SELECT {cols} FROM {t}) x").fetchone()[0]
    return out


def _columns(dsn: str) -> set[tuple[str, str]]:
    with psycopg.connect(dsn, autocommit=True) as c:
        return {(r[0], r[1]) for r in c.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public'")}


def _constraints(dsn: str, table: str) -> list[str]:
    with psycopg.connect(dsn, autocommit=True) as c:
        return sorted(r[0] for r in c.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = %s::regclass AND contype IN ('p','u')", (table,)))


def migration_added_columns() -> list[tuple[str, str]]:
    """目前版本 `_MIGRATIONS` 裡所有 `ADD COLUMN IF NOT EXISTS` 的（表, 欄）。"""
    sys.path.insert(0, str(REPO))
    from api_app.storage import postgres as pg
    return re.findall(r"ALTER TABLE (\w+)\s+ADD COLUMN IF NOT EXISTS (\w+)", pg._MIGRATIONS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-dsn", default=DEFAULT_ADMIN)
    ap.add_argument("--v3-tree", required=True, help="V3 正式站那一版的 git worktree 路徑")
    ap.add_argument("--label", default="run")
    ap.add_argument("--out")
    ap.add_argument("--procs", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=6)
    a = ap.parse_args()
    _guard(a.admin_dsn)
    v3, cur = str(Path(a.v3_tree).resolve()), str(REPO)
    report: dict = {"label": a.label, "steps": {}}
    seed_db, work_db = f"{PREFIX}v3seed", f"{PREFIX}work"

    # 1. V3 種子庫（用 V3 程式）
    _recreate(a.admin_dsn, seed_db)
    seed_dsn = _dsn_for(a.admin_dsn, seed_db)
    _json(_run(v3, _SEED_V3, seed_dsn))
    before = fingerprint(seed_dsn)
    report["steps"]["1_v3_seeded"] = {"rows": before["tables"]}

    # 2. 遷移：V3 → 目前版本
    _recreate(a.admin_dsn, work_db, template=seed_db)
    dsn = _dsn_for(a.admin_dsn, work_db)
    cols_before = _columns(dsn)
    t0 = time.monotonic()
    _json(_run(cur, _MIGRATE, dsn))
    elapsed = round(time.monotonic() - t0, 2)
    after = fingerprint(dsn)
    lost = {t: (n, after["tables"].get(t)) for t, n in before["tables"].items()
            if after["tables"].get(t) != n}
    changed = {t: (before["content"][t], after["content"].get(t)) for t in before["content"]
               if before["content"][t] != after["content"].get(t)}
    report["steps"]["2_migrate"] = {
        "elapsed_s": elapsed,
        "pre_existing_tables_with_changed_row_count": lost,
        "v3_column_fingerprint_changed": sorted(changed),
        "constraints_consensus_snapshots": _constraints(dsn, "consensus_snapshots"),
        "constraints_consensus_details": _constraints(dsn, "consensus_details"),
        "new_tables": sorted(set(after["tables"]) - set(before["tables"])),
        "new_columns": sorted(f"{t}.{c}" for t, c in _columns(dsn) - cols_before
                              if t in before["tables"]),
        "pass": not lost and not changed}

    # 3. 冪等
    _json(_run(cur, _MIGRATE, dsn))
    _json(_run(cur, _MIGRATE, dsn))
    again = fingerprint(dsn)
    report["steps"]["3_idempotent"] = {"pass": again == after}

    # 4. 交易一致性：另一個連線持有 consensus_snapshots 的 ACCESS EXCLUSIVE 鎖，遷移批次逾時失敗
    _recreate(a.admin_dsn, work_db, template=seed_db)
    cols_v3 = _columns(dsn)
    added = [(t, c) for t, c in migration_added_columns() if (t, c) not in cols_v3]
    blocker = psycopg.connect(dsn, autocommit=False)
    blocker.execute("LOCK TABLE consensus_snapshots IN ACCESS EXCLUSIVE MODE")
    try:
        p = _run(cur, _MIGRATE, _dsn_for(a.admin_dsn, work_db, "?options=-c%20lock_timeout%3D400"))
    finally:
        blocker.rollback()
        blocker.close()
    partial = sorted(f"{t}.{c}" for t, c in added if (t, c) in _columns(dsn))
    report["steps"]["4_atomic_on_midway_failure"] = {
        "migrate_exit": p.returncode,
        "error": next((ln.strip() for ln in reversed(p.stderr.strip().splitlines())
                       if "Error" in ln or "errors." in ln), "")[:200],
        "migration_columns_applied_despite_failure": partial,
        "pass": p.returncode != 0 and not partial}
    _json(_run(cur, _MIGRATE, dsn))      # 鎖放掉之後重跑：能完成
    report["steps"]["4_atomic_on_midway_failure"]["retry_after_unlock_ok"] = \
        all((t, c) in _columns(dsn) for t, c in added)

    # 5. 並行冷啟動
    errors: list[str] = []
    for r in range(a.rounds):
        _recreate(a.admin_dsn, work_db, template=seed_db)
        go = time.time() + 2.0
        procs = [subprocess.Popen(
            [sys.executable, "-c", _MIGRATE],
            env={**{k: v for k, v in os.environ.items() if k not in (
                "DATABASE_URL", "POSTGRES_URL")}, "OC_TREE": cur, "OC_DSN": dsn,
                 "OC_GO": str(go)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(a.procs)]
        for pr in procs:
            _, err = pr.communicate(timeout=180)
            if pr.returncode != 0:
                errors.append(f"round {r}: " + ((err.strip().splitlines() or ["?"])[-1])[:200])
        fp = fingerprint(dsn)
        if fp["content"] != after["content"] or any(
                fp["tables"].get(t) != n for t, n in after["tables"].items()):
            errors.append(f"round {r}: 遷移後內容與單程序結果不同")
    report["steps"]["5_concurrent_cold_start"] = {
        "processes": a.procs, "rounds": a.rounds, "errors": errors, "pass": not errors}

    # 6. 回滾相容：V3 程式對「已遷移的庫」讀寫
    _recreate(a.admin_dsn, work_db, template=seed_db)
    _json(_run(cur, _MIGRATE, dsn))
    _json(_run(cur, _V31_WRITES, dsn))   # V3.1 在線上時產生的同日多版本
    v31_fp = fingerprint(dsn)
    old = _json(_run(v3, _V3_ON_MIGRATED, dsn))
    report["steps"]["6_old_code_on_migrated_schema"] = {
        "results": old, "pass": all(v == "ok" for v in old.values())}

    # 7. 回滾後再升級
    _json(_run(cur, _MIGRATE, dsn))
    view = _json(_run(cur, _V31_VIEW, dsn))
    expect_ok = (view["v31_versions_present"] == ["v31-msft-1", "v31-msft-2"]
                 and "after-rollback" in view["scenarios_owner_a"]
                 and view["latest"].get("AAPL", [None])[0] == "2026-12-02")
    report["steps"]["7_roll_forward_again"] = {
        "view": view, "v31_rows_before_rollback": v31_fp["tables"],
        "pass": expect_ok,
        "note": "V3.1 的同日兩個版本與 V3 回滾期間寫的新資料都在"}

    # 8. 回滾相容（應用層）：V3 整個應用在 V3.1 寫過資料的庫上開機並服務
    _recreate(a.admin_dsn, work_db, template=seed_db)
    _json(_run(cur, _MIGRATE, dsn))
    _json(_run(cur, _V31_APP_ROWS, dsn))
    app = _json(_run(v3, _V3_APP, dsn))
    report["steps"]["8_v3_app_serves_v31_data"] = {
        "results": app, "pass": all(v == "200" for v in app.values())}

    _drop(a.admin_dsn, work_db)
    _drop(a.admin_dsn, seed_db)
    report["all_pass"] = all(s.get("pass") for s in report["steps"].values() if "pass" in s)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text + "\n")
    print(text)
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
