"""ANALYST-SOURCE-EXPANSION-RESEARCH-001：把 Yahoo upgradeDowngradeHistory 的原始事件完整倒出（只讀外部、不連資料庫）。

沿用 repo 既有客戶端 `option_chaser.data.yahoo_analyst.YahooClient`（cookie→crumb→quoteSummary，
一般瀏覽器 User-Agent，無任何繞過）。每檔之間間隔 1.5 秒。輸出 `yahoo_events.json`：
{symbol: {fetched_on, history_rows, consensus_mean, analyst_count, splits, events:[{firm,target,prior,date,action}]}}

用法：PYTHONPATH=<repo> python yahoo_events_dump.py SYMBOL...
"""
from __future__ import annotations
import json, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
from option_chaser.data.yahoo_analyst import YahooClient, YahooError

def main(symbols):
    client = YahooClient()
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    out = {}
    for i, sym in enumerate(symbols):
        if i:
            time.sleep(1.5)
        try:
            d = client.fetch(sym)
        except YahooError as e:
            out[sym] = {"error": str(e), "retry_after": e.retry_after}
            print(sym, "FAILED", e, file=sys.stderr)
            continue
        s = d.summary
        out[sym] = {
            "fetched_on": today,
            "history_rows": s.history_rows,
            "consensus_mean": str(s.consensus_mean) if s.consensus_mean is not None else None,
            "analyst_count": s.analyst_count,
            "splits": [[x.effective_on.isoformat(), str(x.ratio)] for x in d.splits],
            "events": [{"firm": t.firm, "target": str(t.target_price), "prior": (str(t.prior_target) if t.prior_target is not None else None),
                        "date": t.published_on.isoformat(), "action": t.action} for t in s.targets],
        }
        print(sym, "ok rows", s.history_rows, "targets", len(s.targets), "yahoo_n", s.analyst_count, file=sys.stderr)
    json.dump(out, open("yahoo_events.json", "w"), ensure_ascii=False)

if __name__ == "__main__":
    main(sys.argv[1:])
