"""V3.1-T10（#431）量測：報價健全性對 #169 的 12 條真實鏈的影響（離線、0 上游請求）。

每檔、每個六點規則選中的到期日，比較 `OC_QUOTE_SOUNDNESS=0`（只標示）與 `=1`（保守排除）：
- 合約層：規格非標準／未確認、越過價格界線的張數；可執行矛盾牽涉的價格面數；
- 候選層：單腿因 Ask 矛盾不能買進的張數、價差因矛盾價格面不能配對的組數；
- 最佳單腿與最佳價差（策略、履約價、收益率），並以獨立算術驗算開啟後的最佳候選。

研究數字只是參考（Owner 裁決 A），本腳本照實輸出、不比對任何預期百分比。

用法：PYTHONPATH=. .venv/bin/python scripts/measure_quote_soundness.py [輸出 JSON 路徑]
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from option_chaser import filters, service  # noqa: E402
from option_chaser.data.snapshot import snapshot_from_dict  # noqa: E402
from option_chaser.models import AnalysisParams, derive_direction  # noqa: E402
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader  # noqa: E402

INPUTS = Path("docs/research/evidence/opportunity-data-correctness/inputs")
OUT = Path("docs/research/evidence/v3.1-shared-calculator/quote-soundness.json")


def _run(snap, strategy, target, month):
    req = service.AnalysisRequest(symbol=snap.symbol, strategies=(strategy,),
                                  base_params=AnalysisParams(strategy=strategy, target_price=target,
                                                             target_month=month))
    return service.run_with_snapshot(req, snap, rate_curve_loader=_sample_rate_loader,
                                     dividend_loader=_sample_dividend_loader).results[0]


def _independent_return(v, target):
    """不經引擎的算術：成本＝買腿 Ask（−賣腿 Bid）；達標價值＝到期內含價值（價差封頂在寬度）。"""
    if hasattr(v, "long_leg"):
        lng, sht = v.long_leg, v.short_leg
        sign = 1 if lng.option_type == "call" else -1
        cost = lng.ask - sht.bid
        width = abs(sht.strike - lng.strike)
        value = min(max(sign * (target - lng.strike), 0.0), width)
    else:
        c = v.contract
        sign = 1 if c.option_type == "call" else -1
        cost = c.ask
        value = max(sign * (target - c.strike), 0.0)
    return (value - cost) / cost


def _label(v):
    if v is None:
        return None
    if hasattr(v, "long_leg"):
        return f"{v.long_leg.strike:g}/{v.short_leg.strike:g}"
    return f"{v.contract.strike:g}{v.contract.option_type[0].upper()}"


def _best(res, expiry):
    cv = next((cv for cv in res.expiry_best if service._expiry_of(cv) == expiry), None)
    return cv


def measure_symbol(path: Path) -> dict:
    d = json.loads(path.read_text())
    snap = snapshot_from_dict(d["snapshot"])
    target, month = d["target_price"], d["target_month"]
    bullish = derive_direction(target, snap.spot) == "bullish"
    single, spread = ("long-call", "bull-call-spread") if bullish else ("long-put", "bear-put-spread")
    kind = "call" if bullish else "put"
    out = {"symbol": snap.symbol, "spot": snap.spot, "target_price": target, "target_month": month,
           "direction": "bullish" if bullish else "bearish", "expiries": []}
    runs = {}
    for flag in ("0", "1"):
        os.environ["OC_QUOTE_SOUNDNESS"] = flag
        runs[flag] = (_run(snap, single, target, month), _run(snap, spread, target, month))
    os.environ.pop("OC_QUOTE_SOUNDNESS", None)
    single_on, spread_on = runs["1"]
    stages = {s.label: s for s in single_on.filter_report.stages} if single_on.filter_report else {}
    for expiry in d["selected_expiries"]:
        same = [c for c in snap.contracts if c.expiry == expiry and c.option_type == kind]
        sound = [c for c in same if filters.quote_ok(c) and filters.iv_ok(c)
                 and filters.contract_spec(c, snap.symbol) == filters.SPEC_STANDARD
                 and filters.price_bound_violation(c, snap.spot) is None]
        conflicts = filters.executable_conflicts(sound)
        row = {"expiry": expiry, "contracts": len(same),
               "spec_nonstandard": sum(filters.contract_spec(c, snap.symbol) == filters.SPEC_NONSTANDARD
                                       for c in same),
               "spec_unknown": sum(filters.contract_spec(c, snap.symbol) == filters.SPEC_UNKNOWN
                                   for c in same),
               "price_bound": sum(1 for c in same if filters.quote_ok(c)
                                  and filters.price_bound_violation(c, snap.spot) is not None),
               "conflict_price_faces": len(conflicts),
               "single_ask_conflicted": sum((c.contract_symbol, "ask") in conflicts for c in sound)}
        for name, idx in (("single", 0), ("spread", 1)):
            before, after = _best(runs["0"][idx], expiry), _best(runs["1"][idx], expiry)
            row[f"best_{name}_flag_only"] = (None if before is None else
                                             {"pick": _label(before.valuation),
                                              "return": round(before.baseline_return, 6)})
            row[f"best_{name}_sound"] = (None if after is None else
                                         {"pick": _label(after.valuation),
                                          "return": round(after.baseline_return, 6),
                                          "independent_return": round(
                                              _independent_return(after.valuation, target), 6)})
            row[f"best_{name}_changed"] = (row[f"best_{name}_flag_only"] != (
                None if after is None else {"pick": _label(after.valuation),
                                            "return": round(after.baseline_return, 6)}))
        out["expiries"].append(row)
    out["spread_pairs_removed_quote_conflict"] = spread_on.pair_report.removed_quote_conflict \
        if spread_on.pair_report else 0
    out["single_stage_removed"] = {k: v.removed for k, v in stages.items()}
    return out


def main(argv: list[str]) -> None:
    out_path = Path(argv[1]) if len(argv) > 1 else OUT
    rows = [measure_symbol(p) for p in sorted(INPUTS.glob("*.json"))]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"source": str(INPUTS), "rows": rows}, ensure_ascii=False,
                                   indent=1) + "\n", encoding="utf-8")
    print(f"{'sym':5} {'expiry':10} {'n':>4} {'bnd':>3} {'cf':>3} {'s-ask':>5} | "
          f"{'single flag-only':>18} {'single sound':>18} | {'spread flag-only':>20} {'spread sound':>20}")
    for r in rows:
        for e in r["expiries"]:
            def f(x):
                return "—" if x is None else f"{x['pick']} {x['return'] * 100:.1f}%"
            print(f"{r['symbol']:5} {e['expiry']:10} {e['contracts']:>4} {e['price_bound']:>3} "
                  f"{e['conflict_price_faces']:>3} {e['single_ask_conflicted']:>5} | "
                  f"{f(e['best_single_flag_only']):>18} {f(e['best_single_sound']):>18} | "
                  f"{f(e['best_spread_flag_only']):>20} {f(e['best_spread_sound']):>20}")
    print(f"寫入 {out_path}")


if __name__ == "__main__":
    main(sys.argv)
