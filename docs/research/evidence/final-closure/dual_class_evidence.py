"""#461 雙股別：真實 Yahoo 資料的「各自計算 vs 合併（R2）」對照。每個股別只抓一次（6 檔 × 2 個請求），間隔 2 秒；只讀。
用法：PYTHONPATH=<repo> python dual_class_evidence.py > dual_class_evidence.json
"""
from __future__ import annotations
import json, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
from api_app import dual_class
from api_app.analyst_source import YahooAnalystSource
from option_chaser.consensus import ConsensusRules, compute_snapshot
from option_chaser.data.yahoo_analyst import FIRM_ALIASES

TODAY = datetime.now(ZoneInfo("America/New_York")).date()
RULES = ConsensusRules(aliases=FIRM_ALIASES)


class Cache:
    def __init__(self, real): self.real, self.data = real, {}
    def fetch(self, symbol):
        if symbol not in self.data:
            self.data[symbol] = self.real.fetch(symbol)
        return self.data[symbol]


src = YahooAnalystSource(sibling_spacing_seconds=0, sleep=lambda _s: None)
src.client = Cache(src.client)
out = {"as_of": TODAY.isoformat(), "groups": []}


def view(res, symbol):
    s = compute_snapshot(res.records, res.splits, TODAY, RULES, symbol=symbol, coverage=res.coverage, source=src.name,
                         cross_check=res.cross_check, weekly_closes=res.weekly_closes)
    return {"status": s.status, "n_analysts": s.n_analysts, "mean": str(s.mean) if s.mean is not None else None,
            "dispersion": round(float(s.dispersion), 4) if s.dispersion is not None else None,
            "percentile": round(float(s.percentile), 4) if s.percentile is not None else None,
            "history_points": s.history_points, "yahoo_n": res.cross_check.n_from_source if res.cross_check else None,
            "price": str(res.quote.price) if res.quote else None, "pooled_from": list(res.pooled_from)}


for g in dual_class.GROUPS:
    row = {"company": g.company, "members": list(g.members), "separate": {}, "pooled": {}}
    for sym in g.members:
        time.sleep(2)
        data = src.client.fetch(sym)                       # 只抓一次（快取）
        own = src.to_provider_result(sym, data, fetched_on=TODAY)
        row["separate"][sym] = view(own, sym)
    for sym in g.members:
        pooled = src.fetch(sym, TODAY)                      # 兄弟股別走快取，不再多打請求
        row["pooled"][sym] = view(pooled, sym) if pooled.error is None else {"error": pooled.error}
    out["groups"].append(row)
print(json.dumps(out, ensure_ascii=False, indent=1))
