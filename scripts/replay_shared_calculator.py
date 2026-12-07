"""V3.1-T18（#439）：12 檔真實選擇權鏈離線重放（回報#169 保存的 2026-12-01 盤中真實 Yahoo 鏈；0 上游請求）。

逐檔輸出：目標價、基準到期日與錨點差距、原始合約數、排除合約數與原因、因可執行矛盾而不能配對的價差數、最佳單腿與
最佳 Spread（機會路徑）、研究時（#169，V3.1 施工前）與最新收益率、獨立算術驗算、計算機（劇本庫路徑）＝機會一致性、
CPU 與經過時間、上游請求數。

改善因素分開量（同一條鏈、同一台機器、同一次執行，不混用不同條件）：
  C0 V3.1 施工前：單腿＋Spread＋Butterfly、六點視窗、報價健全性關閉（只標示）
  C1 Butterfly 停用：單腿＋Spread、六點視窗、報價健全性關閉            → 因素 1＝C0−C1
  C2 唯一基準期運算：單腿＋Spread、只算基準到期日、報價健全性關閉      → 因素 3＝C1−C2
  C3 報價健全性：單腿＋Spread、只算基準到期日、報價健全性開啟（＝現行） → 因素 4＝C3 對 C2
  因素 2 到期日抓取精簡：Yahoo 主要請求數（完整抓取／六點視窗／只抓基準期），不涉及 CPU。
CPU＝`time.process_time()`（程式測得，不是 Vercel Active CPU），每個條件取 3 次的中位數。

研究數字只是參考（Owner 裁決 A）：本腳本照實輸出，不比對任何預期百分比。

用法：PYTHONPATH=. .venv/bin/python scripts/replay_shared_calculator.py [輸出 JSON 路徑]
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api_app import opportunity_search  # noqa: E402
from option_chaser import service, store  # noqa: E402
from option_chaser.data.snapshot import snapshot_from_dict  # noqa: E402
from option_chaser.models import AnalysisParams, derive_direction  # noqa: E402
from option_chaser.timeframe import TargetMonth, calendar_anchor  # noqa: E402
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader  # noqa: E402

EVIDENCE = Path("docs/research/evidence/opportunity-data-correctness")
INPUTS = EVIDENCE / "inputs"
RESEARCH = EVIDENCE / "verify-returns.json"
OUT = Path("docs/research/evidence/v3.1-shared-calculator/replay-12-chains.json")
REPEAT = 3
_ITEM_KEYS = ("mean", "n_analysts", "dispersion", "percentile", "as_of", "coverage", "price",
              "price_date", "price_at", "price_kind", "target_upside_pct", "target_upside_reason",
              "status", "history_points", "snapshot_id")


def _run(snap, strategies, target, month, scope, soundness):
    os.environ["OC_QUOTE_SOUNDNESS"] = "1" if soundness else "0"
    try:
        req = service.AnalysisRequest(
            symbol=snap.symbol, strategies=tuple(strategies), expiry_scope=scope,
            base_params=AnalysisParams(strategy=strategies[0], target_price=target,
                                       target_month=month))
        cpu0, t0 = time.process_time(), time.monotonic()
        result = service.run_with_snapshot(req, snap, rate_curve_loader=_sample_rate_loader,
                                           dividend_loader=_sample_dividend_loader)
        return result, time.process_time() - cpu0, time.monotonic() - t0
    finally:
        os.environ.pop("OC_QUOTE_SOUNDNESS", None)


def _timed(snap, strategies, target, month, scope, soundness):
    runs = [_run(snap, strategies, target, month, scope, soundness) for _ in range(REPEAT)]
    return (runs[-1][0], round(statistics.median(r[1] for r in runs), 4),
            round(statistics.median(r[2] for r in runs), 4))


def _independent(verify: dict) -> float:
    """不經引擎的算術：成本＝各腿採用權利金加減；達標價值＝到期內含價值（價差自然封頂）。"""
    legs = verify["legs"]
    sign = 1 if legs[0]["option_type"] == "call" else -1
    cost = sum((1 if g["side"] == "buy" else -1) * g["quantity"] * g["premium"] for g in legs)
    value = sum((1 if g["side"] == "buy" else -1) * g["quantity"]
                * max(sign * (verify["target_price"] - g["strike"]), 0.0) for g in legs)
    return (value - cost) / cost


def _pick(row: dict | None) -> dict | None:
    if row is None:
        return None
    legs = "/".join(f"{g['strike']:g}{g['option_type'][0].upper()}" for g in row["legs"])
    v = row["verify"]
    return {"strategy": row["subtype"], "legs": legs, "expiry": row["expiry"],
            "return": round(row["target_return"], 6),
            "independent_return": round(_independent(v), 6),
            "cost_per_contract": v["cost_per_contract"],
            "value_per_contract": v["value_per_contract"],
            "contracts": [g["contract_symbol"] for g in v["legs"]]}


_SAME = ("natural_cost", "baseline_value", "baseline_pnl", "baseline_return", "breakeven",
         "capital_per_contract", "max_loss_per_contract", "legs")


def _consistent(opp_view: dict, calc_view: dict, keys: list[str]) -> bool:
    """計算機（劇本庫的六點視窗路徑）與機會（只算基準期）對同一個候選算出的每個欄位都相同。"""
    calc = calc_view["candidate_pool"]
    opp = opp_view["candidate_pool"]
    return all(k in calc and all(calc[k][f] == opp[k][f] for f in _SAME) for k in keys)


def replay(path: Path, research: dict) -> dict:
    d = json.loads(path.read_text())
    snap = snapshot_from_dict(d["snapshot"])
    target, month = d["target_price"], d["target_month"]
    bullish = derive_direction(target, snap.spot) == "bullish"
    single, spread, fly = (("long-call", "bull-call-spread", "call-fly") if bullish
                           else ("long-put", "bear-put-spread", "put-fly"))
    kind = "call" if bullish else "put"
    W, B = service.EXPIRY_SCOPE_WINDOW, service.EXPIRY_SCOPE_BASELINE

    c0, cpu0, el0 = _timed(snap, (single, spread, fly), target, month, W, False)
    c1, cpu1, el1 = _timed(snap, (single, spread), target, month, W, False)
    c2, cpu2, el2 = _timed(snap, (single, spread), target, month, B, False)
    c3, cpu3, el3 = _timed(snap, (single, spread), target, month, B, True)
    calc, _, _ = _timed(snap, (single, spread), target, month, W, True)   # 劇本庫（計算機）路徑

    views = {name: store.serialize_result(r, scenario_id=f"R-{name}", capital=None)
             for name, r in (("c2", c2), ("c3", c3), ("calc", calc))}
    item = {k: None for k in _ITEM_KEYS} | {"mean": target}
    scenario = {"symbol": snap.symbol, "target_price": target, "target_month": month,
                "strategies": ["single-leg", "vertical-spread"]}

    def best_by_family(view):
        rows = opportunity_search.family_rows(view, item=item, scenario=scenario, limit=1)
        return {f: (v["rows"][0] if v["rows"] else None) for f, v in rows.items()}

    new = best_by_family(views["c3"])
    flag_only = best_by_family(views["c2"])
    baseline = views["c3"].get("baseline_expiry")
    anchor = calendar_anchor(TargetMonth.from_key(month))
    same_expiry = [c for c in snap.contracts if c.expiry == baseline and c.option_type == kind]
    # 合約層的排除只取單腿那一份（價差的腿過同一組合約過濾，加總會重複計算）；價差另計配對層的矛盾。
    single_res = next(r for r in c3.results if r.strategy == single)
    stages = {st.label: st.removed for st in (single_res.filter_report.stages
                                             if single_res.filter_report else ()) if st.removed}
    pair_conflicts = sum(r.pair_report.removed_quote_conflict for r in c3.results
                         if r.pair_report is not None)
    keys = [r["candidate_key"] for r in new.values() if r is not None]
    rs = research.get(snap.symbol, {})
    original = {f: ({"strategy": v.get("subtype"), "expiry": v.get("expiry"),
                     "return": round(v["engine_and_api"]["target_return"], 6)}
                    if v and v.get("engine_and_api") else None)
                for f, v in (rs.get("families") or {}).items()}
    n_all, n_window = len(d["all_expiries"]), len(d["selected_expiries"])
    return {
        "symbol": snap.symbol, "direction": "bullish" if bullish else "bearish",
        "spot": snap.spot, "target_price": target, "target_month": month,
        "anchor": anchor.isoformat(), "baseline_expiry": baseline,
        "gap_days": (date.fromisoformat(baseline) - anchor).days if baseline else None,
        "contracts_total": len(snap.contracts),
        "contracts_baseline_same_type": len(same_expiry),
        "single_leg_excluded_by_stage": stages,
        "spread_pairs_removed_quote_conflict": pair_conflicts,
        "best_new": {f: _pick(r) for f, r in new.items()},
        "best_flag_only_baseline": {f: _pick(r) for f, r in flag_only.items()},
        "original_research_v31": original,
        "calculator_equals_opportunity": _consistent(views["c3"], views["calc"], keys),
        "cpu_seconds": {"C0_pre_v31_window_with_butterfly": cpu0, "C1_no_butterfly": cpu1,
                        "C2_baseline_only": cpu2, "C3_quote_soundness_current": cpu3},
        "elapsed_seconds": {"C0": el0, "C1": el1, "C2": el2, "C3": el3},
        "yahoo_main_requests": {"full_chain": n_all, "six_point_window": 1 + n_window,
                                "baseline_only": 2},
    }


def main(argv: list[str]) -> None:
    out_path = Path(argv[1]) if len(argv) > 1 else OUT
    research = json.loads(RESEARCH.read_text())["symbols"]
    rows = [replay(p, research) for p in sorted(INPUTS.glob("*.json"))]
    totals = {k: round(sum(r["cpu_seconds"][k] for r in rows), 4)
              for k in rows[0]["cpu_seconds"]}
    requests = {k: sum(r["yahoo_main_requests"][k] for r in rows)
                for k in rows[0]["yahoo_main_requests"]}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"source": str(INPUTS), "repeat": REPEAT,
                                    "cpu_totals": totals, "yahoo_main_request_totals": requests,
                                    "rows": rows}, ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8")

    def f(p):
        return "—" if p is None else f"{p['legs']} {p['return'] * 100:.1f}%"

    def o(p):
        return "—" if p is None else f"{p['return'] * 100:.1f}%"

    print(f"{'sym':5} {'baseline':10} {'gap':>5} | {'single new':>18} {'#169':>7} | "
          f"{'spread new':>20} {'#169':>7} | ok  cpu C0→C3")
    for r in rows:
        bn, orig = r["best_new"], r["original_research_v31"]
        print(f"{r['symbol']:5} {r['baseline_expiry'] or '—':10} {r['gap_days'] or 0:>5} | "
              f"{f(bn.get('single-leg')):>18} {o(orig.get('single-leg')):>7} | "
              f"{f(bn.get('vertical-spread')):>20} {o(orig.get('vertical-spread')):>7} | "
              f"{'Y' if r['calculator_equals_opportunity'] else 'N'}  "
              f"{r['cpu_seconds']['C0_pre_v31_window_with_butterfly']:.2f}→"
              f"{r['cpu_seconds']['C3_quote_soundness_current']:.2f}")
    print("CPU totals:", totals)
    print("Yahoo main requests:", requests)
    print(f"寫入 {out_path}")


if __name__ == "__main__":
    main(sys.argv)
