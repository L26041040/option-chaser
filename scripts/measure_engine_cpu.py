#!/usr/bin/env python
"""V3.1-T7（#427）：引擎 CPU 的前後量測（停用 Butterfly 前後；報告／Heatmap 是否必要）。

    PYTHONPATH=. .venv/bin/python scripts/measure_engine_cpu.py [--out FILE] [--profile]

固定輸入（可重現、零網路）：`tests/_yahoo_pages.py` 的合成 chain，AMD 形狀——23 個到期日、
目標月份 2027-12 的六點視窗選 5 個到期日，每個到期日 `--strikes` 個履約價（預設 121，
約等於研究量測裡 AMD 選中到期日的 1,260 張合約）、spot 461.09、平均目標價 598.05（+29.7%）。
合成報價是平滑的近似，不是真實行情；結果用來比較「同一份輸入、前後」，不是預測真實 CPU。

比較（皆為 `time.process_time()`，取 `--repeat` 次的最小值；程式測得 CPU，**不是** Vercel
Active CPU）：

- `six_subtypes`：停用 Butterfly 之前的產品（單腿＋價差＋Butterfly 全部啟用）；
- `four_subtypes`：V3.1 的產品（單腿＋價差，全站政策 `enabled_strategy_families`）；
- `four_subtypes+serialize`：再加上 `store.serialize_result`（背景分析存結果前會做）；
- 每個到期日的候選數與排行榜實際會用到的欄位（`opportunity_search.family_rows`）。
"""
from __future__ import annotations

import argparse
import cProfile
import io
import json
import pstats
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from api_app import opportunity_search
from option_chaser import service
from option_chaser.data.yahoo_options import YahooOptionsClient
from option_chaser.models import AnalysisParams
from option_chaser.store import serialize_result
from option_chaser.timeframe import TargetMonth, calendar_anchor
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._yahoo_pages import SyntheticYahoo

SPOT, TARGET, MONTH = 461.09, 598.0526, "2027-12"
SIX = ("long-call", "long-put", "bull-call-spread", "bear-put-spread", "call-fly", "put-fly")
FOUR = ("long-call", "long-put", "bull-call-spread", "bear-put-spread")
NOW = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)


def _snapshot(strikes_each_side: int):
    anchor = calendar_anchor(TargetMonth.from_key(MONTH))
    transport = SyntheticYahoo(spot=SPOT, strikes_each_side=strikes_each_side)
    return YahooOptionsClient(transport, min_interval=0).fetch_chain(
        "AMD", now=lambda: NOW, anchors=[anchor])


def _run(snap, strategies):
    params = AnalysisParams(target_price=TARGET, target_month=MONTH, strategy=strategies[0])
    request = service.AnalysisRequest(symbol="AMD", base_params=params,
                                      strategies=tuple(strategies))
    return service.run_with_snapshot(
        request, snap, rate_curve_loader=_sample_rate_loader,
        dividend_loader=_sample_dividend_loader)


def _cpu(fn, repeat: int) -> tuple[float, object]:
    best, value = float("inf"), None
    for _ in range(repeat):
        c0 = time.process_time()
        value = fn()
        best = min(best, time.process_time() - c0)
    return best, value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--strikes", type=int, default=60, help="每側履約價數（總數＝2n+1）")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()

    snap = _snapshot(args.strikes)
    contracts = len(snap.contracts)
    six_cpu, six = _cpu(lambda: _run(snap, SIX), args.repeat)
    four_cpu, four = _cpu(lambda: _run(snap, FOUR), args.repeat)
    ser_cpu, _ = _cpu(lambda: serialize_result(four, "measure", capital=None), args.repeat)

    def per_strategy(result):
        return {r.strategy: {"status": r.status, "candidates": len(r.candidates)}
                for r in result.results}

    report = {
        "input": {"symbol": "AMD(synthetic)", "contracts_in_snapshot": contracts,
                  "expiries": len({c.expiry for c in snap.contracts}), "spot": SPOT,
                  "target_price": TARGET, "target_month": MONTH},
        "cpu_seconds": {
            "six_subtypes": round(six_cpu, 3),
            "four_subtypes": round(four_cpu, 3),
            "serialize_result": round(ser_cpu, 3),
            "four_subtypes+serialize": round(four_cpu + ser_cpu, 3)},
        "butterfly_removed_pct": round(100 * (1 - four_cpu / six_cpu), 1),
        "strategies_six": per_strategy(six), "strategies_four": per_strategy(four)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.profile:
        profiler = cProfile.Profile()
        profiler.runcall(lambda: serialize_result(_run(snap, FOUR), "p", capital=None))
        buf = io.StringIO()
        pstats.Stats(profiler, stream=buf).sort_stats("cumulative").print_stats(18)
        print(buf.getvalue())
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
