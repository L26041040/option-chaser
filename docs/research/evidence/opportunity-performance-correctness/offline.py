#!/usr/bin/env python
"""研究用離線分析（不打上游）：讀 `measure.py` 存下來的引擎輸入，重跑引擎。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-performance-correctness/offline.py \
        --snapshots /tmp/snaps --out /tmp/offline.json [--profile AMD,COF]

輸出：
- 每檔、每個策略類型、每個到期日的最佳「股價達到平均目標價時的策略報酬」與 buffer_days
  （同一檔股票、同一個目標價，換到期日報酬差多少）。
- 引擎各階段的 CPU 時間：三種策略各自多久；只算基準到期日要多久。
- `--profile`：cProfile 前幾名函式（看時間花在哪）。
"""
from __future__ import annotations

import argparse
import cProfile
import dataclasses
import io
import json
import pickle
import pstats
import time
from datetime import date
from pathlib import Path

from option_chaser import service
from option_chaser.models import STRATEGY_FAMILY
from option_chaser.timeframe import TargetMonth, calendar_anchor


def run(inp, *, only_expiries=None, strategies=None):
    req, snap = inp["request"], inp["snapshot"]
    if only_expiries is not None:
        snap = dataclasses.replace(snap, contracts=tuple(
            c for c in snap.contracts if c.expiry in only_expiries))
    if strategies is not None:
        req = dataclasses.replace(req, strategies=tuple(strategies))
    rate, div = inp["rate"], inp["dividend"]
    c0 = time.process_time()
    result = service.run_with_snapshot(
        req, snap, rate_curve_loader=(lambda today: rate) if rate else None,
        dividend_loader=(lambda symbol, today: div) if div else None,
        deadline_seconds=None)
    return result, time.process_time() - c0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshots", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--profile", default="")
    args = parser.parse_args()
    out = {}
    for path in sorted(Path(args.snapshots).glob("*.pkl")):
        inp = pickle.loads(path.read_bytes())
        req, snap = inp["request"], inp["snapshot"]
        symbol = snap.symbol
        anchor = calendar_anchor(TargetMonth.from_key(req.base_params.target_month))
        result, cpu_all = run(inp)
        per_expiry = {}
        for g in result.expiry_groups:
            fam_best = {}
            for row in g.rows:
                fam = STRATEGY_FAMILY[row.strategy]
                cv = row.candidate
                if fam not in fam_best or cv.baseline_return > fam_best[fam]["return"]:
                    cost = cv.baseline_pnl / cv.baseline_return if cv.baseline_return else None
                    fam_best[fam] = {"return": round(cv.baseline_return, 4),
                                     "cost_per_share": round(cost, 4) if cost else None,
                                     "strategy": row.strategy}
            per_expiry[g.expiry] = {"buffer_days": g.buffer_days, "best": fam_best}
        entry = {
            "spot": snap.spot, "target_price": round(req.base_params.target_price, 4),
            "target_month": req.base_params.target_month, "anchor": anchor.isoformat(),
            "upside_pct": round((req.base_params.target_price / snap.spot - 1) * 100, 2),
            "baseline_expiry": result.baseline_expiry,
            "baseline_buffer_days": ((date.fromisoformat(result.baseline_expiry) - anchor).days
                                     if result.baseline_expiry else None),
            "per_expiry_best": per_expiry,
            "cpu_all_expiries_all_families": round(cpu_all, 3),
            "n_qualified": {r.strategy: r.n_qualified for r in result.results
                            if r.status != "skipped_direction"},
        }
        active = [r.strategy for r in result.results if r.status != "skipped_direction"]
        by_family_cpu = {}
        for s in active:
            _, cpu = run(inp, strategies=[s])
            by_family_cpu[s] = round(cpu, 3)
        entry["cpu_by_strategy"] = by_family_cpu
        if result.baseline_expiry:
            _, cpu_base = run(inp, only_expiries={result.baseline_expiry})
            entry["cpu_baseline_expiry_only"] = round(cpu_base, 3)
        out[symbol] = entry
        print(symbol, entry["cpu_all_expiries_all_families"], by_family_cpu,
              entry.get("cpu_baseline_expiry_only"), flush=True)

    profiles = {}
    for symbol in [s for s in args.profile.split(",") if s]:
        inp = pickle.loads((Path(args.snapshots) / f"{symbol}.pkl").read_bytes())
        pr = cProfile.Profile()
        pr.enable()
        run(inp)
        pr.disable()
        buf = io.StringIO()
        pstats.Stats(pr, stream=buf).strip_dirs().sort_stats("tottime").print_stats(18)
        profiles[symbol] = buf.getvalue()
        print(buf.getvalue()[:2500])
    Path(args.out).write_text(json.dumps({"symbols": out, "profiles": profiles},
                                         ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
