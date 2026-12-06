#!/usr/bin/env python
"""研究 A／D：Yahoo 選擇權 bid／ask 是不是「現在的報價」？（小樣本真實上游：每檔 1 個請求。）

對 `inputs/` 的每一檔（2026-12-01 13:00 ET 盤中抓的鏈），重新抓**同一個到期日**的原始 Yahoo 頁面，逐張合約比較：
- bid／ask 是否與 12/01 一模一樣（期間股價已變動）；
- 這張合約 12/01 之後有沒有成交（原始欄位 `lastTradeDate`——產品目前沒有解析這個欄位）。

若「沒有新成交的合約 bid／ask 完全沒變、有新成交的才變」，代表 Yahoo 給的 bid／ask 是**該合約上次更新時的報價**，
不是同一時刻的市場報價——同一條鏈上每張合約的報價時間各不相同。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-data-correctness/staleness_probe.py
"""
from __future__ import annotations

import calendar
import json
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

from option_chaser.data.yahoo_analyst import YahooClient, YahooError
from option_chaser.data.yahoo_options import OPTIONS_URL

HERE = Path(__file__).parent
OUT = HERE / "staleness-probe.json"


def epoch_of(expiry: str) -> int:
    d = date.fromisoformat(expiry)
    return calendar.timegm((d.year, d.month, d.day, 0, 0, 0))


def main() -> None:
    client = YahooClient()
    report = {"probed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "symbols": {}}
    print(f"{'sym':5} {'expiry':10} {'spot 12/01':>10} {'spot now':>9} {'n':>4} | {'no trade since':>14} {'quote same':>10} "
          f"| {'traded since':>12} {'quote same':>10} | contractSize")
    for path in sorted((HERE / "inputs").glob("*.json")):
        inp = json.loads(path.read_text())
        first_day = inp["target_month"] + "-01"
        eligible = [e for e in inp["selected_expiries"] if e >= first_day]
        if not eligible:
            continue
        expiry, symbol = eligible[0], inp["symbol"]
        snap_at = datetime.fromisoformat(inp["snapshot"]["fetched_at"]).timestamp()
        old = {c["contract_symbol"]: c for c in inp["snapshot"]["contracts"] if c["expiry"] == expiry}
        time.sleep(1.2)
        try:
            body = client.get_with_crumb(OPTIONS_URL.format(symbol=quote(symbol)) + f"?date={epoch_of(expiry)}",
                                         "選擇權資料")
        except YahooError as e:
            report["symbols"][symbol] = {"error": str(e), "rate_limited": e.rate_limited}
            print(symbol, "ERROR", e)
            if e.rate_limited:
                break                                   # 遇到 429 就停，不重試
            continue
        result = json.loads(body)["optionChain"]["result"][0]
        q = result["quote"]
        rows = [r for opt in result["options"] for r in opt.get("calls", []) + opt.get("puts", [])]
        stats = {"untraded": 0, "untraded_same": 0, "traded": 0, "traded_same": 0}
        detail, sizes, ages = [], {}, []
        now = time.time()
        for r in rows:
            sizes[r.get("contractSize")] = sizes.get(r.get("contractSize"), 0) + 1
            prev = old.get(r["contractSymbol"])
            ltd = r.get("lastTradeDate")
            if ltd:
                ages.append((now - ltd) / 86400)
            if prev is None or ltd is None:
                continue
            same = (prev["bid"] == r.get("bid") and prev["ask"] == r.get("ask"))
            traded = ltd > snap_at
            stats["traded" if traded else "untraded"] += 1
            if same:
                stats["traded_same" if traded else "untraded_same"] += 1
            detail.append({"contract": r["contractSymbol"], "strike": r["strike"],
                           "bid_1201": prev["bid"], "ask_1201": prev["ask"], "bid_now": r.get("bid"),
                           "ask_now": r.get("ask"), "volume_1201": prev["volume"], "volume_now": r.get("volume"),
                           "last_trade_utc": datetime.fromtimestamp(ltd, timezone.utc).isoformat(timespec="minutes"),
                           "traded_since_snapshot": traded, "quote_identical": same})
        ages.sort()
        report["symbols"][symbol] = {
            "expiry": expiry, "spot_1201": inp["snapshot"]["spot"], "spot_now": q.get("regularMarketPrice"),
            "market_state": q.get("marketState"), "rows": len(rows), "contract_sizes": sizes, **stats,
            "last_trade_age_days": {"median": round(ages[len(ages) // 2], 1) if ages else None,
                                    "p90": round(ages[int(len(ages) * 0.9)], 1) if ages else None,
                                    "max": round(ages[-1], 1) if ages else None,
                                    "older_than_5_days": sum(1 for a in ages if a > 5),
                                    "older_than_30_days": sum(1 for a in ages if a > 30)},
            "contracts": detail}
        u, us, t, ts = stats["untraded"], stats["untraded_same"], stats["traded"], stats["traded_same"]
        print(f"{symbol:5} {expiry} {inp['snapshot']['spot']:10.2f} {q.get('regularMarketPrice'):9.2f} {len(rows):4} | "
              f"{u:14} {us:6} ({(us / u * 100 if u else 0):3.0f}%) | {t:12} {ts:6} ({(ts / t * 100 if t else 0):3.0f}%) | {sizes}")
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
