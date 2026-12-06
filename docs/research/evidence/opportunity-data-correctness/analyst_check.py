#!/usr/bin/env python
"""研究 A（分析師端）：平均目標價的獨立驗算——不打上游。

輸入：`tests/fixtures/yahoo/*.quote_summary.json`（2026-11-22／23 錄下的真實 Yahoo 回應）。

對每一檔比較三個數字：
1. **獨立算式**：直接讀原始 JSON 的 `upgradeDowngradeHistory.history`，每家券商取最新一筆、
   只留 12 個月內的，算平均／最低／最高／樣本標準差÷平均（不經過產品程式的任何函式）。
2. **產品**：`YahooAnalystSource` → `compute_snapshot()`（部署環境同一組規則）。
3. **Yahoo 自己顯示的共識**：同一個回應的 `financialData.targetMeanPrice`／`numberOfAnalystOpinions`
   （Yahoo 頁面上的數字；資料供應商與 upgradeDowngradeHistory 不同）。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-data-correctness/analyst_check.py
"""
from __future__ import annotations

import json
import statistics
from datetime import date, datetime, timezone
from pathlib import Path

from option_chaser.consensus import ConsensusRules, compute_snapshot
from option_chaser.data.yahoo_analyst import FIRM_ALIASES
from tests.test_yahoo_analyst_source import TODAY, _fetch

FIXTURES = Path("tests/fixtures/yahoo")
OUT = Path(__file__).with_name("analyst-check.json")
RULES = ConsensusRules(aliases=FIRM_ALIASES)


def minus_months(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    day = min(d.day, [31, 29 if y % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m])
    return date(y, m + 1, day)


def independent(symbol: str, as_of: date) -> dict:
    doc = json.loads((FIXTURES / f"{symbol}.quote_summary.json").read_text())
    res = doc["quoteSummary"]["result"][0]
    rows = res.get("upgradeDowngradeHistory", {}).get("history") or []
    latest: dict[str, tuple[date, float]] = {}
    for r in rows:
        price = r.get("currentPriceTarget")
        if not price or price <= 0:
            continue
        day = datetime.fromtimestamp(r["epochGradeDate"], tz=timezone.utc).date()
        if day > as_of:
            continue
        firm = r["firm"]
        if firm not in latest or day > latest[firm][0]:
            latest[firm] = (day, float(price))
    cutoff = minus_months(as_of, 12)
    live = {f: v for f, v in latest.items() if v[0] >= cutoff}
    prices = [v[1] for v in live.values()]
    fd = res.get("financialData") or {}

    def raw(key):
        v = fd.get(key)
        return v.get("raw") if isinstance(v, dict) else v

    out = {"n": len(prices)}
    if prices:
        mean = statistics.fmean(prices)
        out.update(mean=round(mean, 4), low=min(prices), high=max(prices),
                   dispersion=(round(statistics.stdev(prices) / mean, 4) if len(prices) > 1 else None))
    out["yahoo_summary"] = {"mean": raw("targetMeanPrice"), "median": raw("targetMedianPrice"),
                            "low": raw("targetLowPrice"), "high": raw("targetHighPrice"),
                            "n": raw("numberOfAnalystOpinions"), "price": raw("currentPrice")}
    return out


def product(symbol: str, as_of: date) -> dict:
    result, _ = _fetch(symbol)
    if result.error:
        return {"error": result.error}
    snap = compute_snapshot(result.records, result.splits, as_of, RULES, coverage=result.coverage,
                            weekly_closes=result.weekly_closes)
    prices = [float(e.target_price) for e in snap.effective]
    return {"status": snap.status, "n": len(prices),
            "mean": (round(float(snap.mean), 4) if snap.mean is not None else None),
            "low": min(prices) if prices else None, "high": max(prices) if prices else None,
            "dispersion": (round(float(snap.dispersion), 4) if snap.dispersion is not None else None),
            "history_points": snap.history_points, "reasons": list(snap.reasons)[:4],
            "splits": [(s.effective_on.isoformat(), float(s.ratio)) for s in result.splits][-3:]}


def main() -> None:
    rows = {}
    for path in sorted(FIXTURES.glob("*.quote_summary.json")):
        symbol = path.name.split(".")[0]
        ind, prod = independent(symbol, TODAY), product(symbol, TODAY)
        y = ind.pop("yahoo_summary")
        row = {"independent": ind, "product": prod, "yahoo_summary": y}
        if prod.get("mean") and ind.get("mean"):
            row["product_vs_independent_pct"] = round((prod["mean"] / ind["mean"] - 1) * 100, 3)
        if prod.get("mean") and y.get("mean"):
            row["product_vs_yahoo_summary_pct"] = round((prod["mean"] / y["mean"] - 1) * 100, 2)
            row["upside_product_pct"] = round((prod["mean"] / y["price"] - 1) * 100, 1) if y.get("price") else None
            row["upside_yahoo_summary_pct"] = round((y["mean"] / y["price"] - 1) * 100, 1) if y.get("price") else None
        rows[symbol] = row
    OUT.write_text(json.dumps({"as_of": TODAY.isoformat(), "rows": rows}, ensure_ascii=False, indent=1))
    print(f"{'sym':6} {'ind n/mean':>16} {'prod n/mean':>16} {'yahoo n/mean':>16} {'prod-ind%':>9} {'prod-yh%':>9}  status")
    for s, r in rows.items():
        i, p, y = r["independent"], r["product"], r["yahoo_summary"]
        print(f"{s:6} {i.get('n'):>4}/{i.get('mean', 0) or 0:>10.2f} {p.get('n') or 0:>4}/{p.get('mean') or 0:>10.2f} "
              f"{y.get('n') or 0:>4}/{y.get('mean') or 0:>10.2f} {r.get('product_vs_independent_pct', '—'):>9} "
              f"{r.get('product_vs_yahoo_summary_pct', '—'):>9}  {p.get('status')} {p.get('reasons')}")


if __name__ == "__main__":
    main()
