"""#461 雙股別（離線版）：用 S&P 500 倒檔裡的事件，對照「各自計算」與「R2 合併」的目前共識（12 個月窗口、h_min=1，不含 PR 歷史）。
合併方式與 `YahooAnalystSource._pool_siblings` 相同：兄弟股別的事件改掛自己的代號，引擎對同一家券商只取最新一筆。
用法：PYTHONPATH=<repo> python dual_class_offline.py <yahoo_universe.json> > dual_class_offline.json
"""
from __future__ import annotations
import json, sys
from datetime import date
from decimal import Decimal
from api_app import dual_class
from option_chaser.consensus import AnalystTargetRecord, ConsensusRules, compute_snapshot
from option_chaser.data.yahoo_analyst import FIRM_ALIASES

d = json.load(open(sys.argv[1]))["symbols"]
TODAY = date(2026, 12, 14)
RULES = ConsensusRules(h_min=1, aliases=FIRM_ALIASES)


def recs(sym, as_symbol):
    out = []
    for e in d[sym]["info"]["events"]:
        if e["pt"] is None:
            continue
        out.append(AnalystTargetRecord(symbol=as_symbol, analyst_key=e["firm"], firm=e["firm"], target_price=Decimal(str(e["pt"])),
                                       published_on=date.fromisoformat(e["date"]), source="yahoo",
                                       prior_target=Decimal(str(e["prior"])) if e.get("prior") else None))
    return out


def snap(records, sym):
    s = compute_snapshot(records, [], TODAY, RULES, symbol=sym)
    return {"status": s.status, "n_analysts": s.n_analysts, "mean": str(s.mean) if s.mean is not None else None,
            "stdev": str(s.stdev) if s.stdev is not None else None,
            "dispersion": round(float(s.dispersion), 4) if s.dispersion is not None else None,
            "freshness_share": round(float(s.freshness_share), 3) if s.freshness_share is not None else None}


out = []
for g in dual_class.GROUPS:
    row = {"company": g.company, "members": list(g.members), "yahoo_price": {m: d[m]["info"].get("price") for m in g.members},
           "yahoo_n": {m: d[m]["info"].get("fd_n") for m in g.members}, "separate": {}, "pooled": {}}
    for m in g.members:
        row["separate"][m] = snap(recs(m, m), m)
        pooled = recs(m, m)
        for mate in g.members:
            if mate != m:
                pooled += recs(mate, m)
        row["pooled"][m] = snap(pooled, m)
    out.append(row)
print(json.dumps(out, ensure_ascii=False, indent=1))
