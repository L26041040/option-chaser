"""FINAL-ROADMAP（#459／#460／#461／#462／#463）：對 S&P 500 母體做**一次**只讀的 Yahoo quoteSummary 倒檔。

沿用 repo 既有 `YahooClient`（cookie→crumb→quoteSummary；一般瀏覽器 User-Agent；無繞過）。**每檔 1 個請求**
（modules=upgradeDowngradeHistory,financialData,recommendationTrend；不抓 chart），每檔間隔 1.2 秒，429 就退避。
每檔記下分類（無覆蓋／有事件／各種失敗），供 #462 量測五類狀態；事件供 #459／#460／#461；計時供 #463 基準。

輸出 `yahoo_universe.json`（gitignored）。用法：PYTHONPATH=<repo> python yahoo_universe_dump.py [N_LIMIT]
"""
from __future__ import annotations
import json, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
from api_app.sp500_constituents import CONSTITUENTS
from option_chaser.symbols import yahoo_symbol
from option_chaser.data.yahoo_analyst import YahooClient, YahooError
from urllib.parse import quote

URL = ("https://query2.finance.yahoo.com/v10/finance/quoteSummary/{s}"
       "?modules=upgradeDowngradeHistory,financialData,recommendationTrend")
NY = ZoneInfo("America/New_York")

def raw_num(d, k):
    v = (d or {}).get(k)
    if isinstance(v, dict):
        v = v.get("raw")
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None

def classify(body: str):
    try:
        j = json.loads(body)
    except Exception:
        return "bad_json", None
    qs = j.get("quoteSummary") or {}
    res = qs.get("result")
    if not res or not isinstance(res[0], dict):
        return "empty_result", {"error": qs.get("error")}
    e = res[0]
    hist = (e.get("upgradeDowngradeHistory") or {}).get("history")
    fd = e.get("financialData") or {}
    n = raw_num(fd, "numberOfAnalystOpinions"); mean = raw_num(fd, "targetMeanPrice")
    rt = ((e.get("recommendationTrend") or {}).get("trend") or [])
    rt0 = rt[0] if rt else {}
    info = {"fd_n": n, "fd_mean": mean, "fd_high": raw_num(fd, "targetHighPrice"), "fd_low": raw_num(fd, "targetLowPrice"),
            "rec_key": fd.get("recommendationKey"), "price": raw_num(fd, "currentPrice"),
            "rt0": {k: rt0.get(k) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")} if rt0 else None,
            "modules": sorted(e.keys())}
    if not isinstance(hist, list):
        return ("no_coverage" if not n and not mean else "module_missing_with_consensus"), info
    events = []
    for r in hist:
        pt = raw_num(r, "currentPriceTarget"); ep = r.get("epochGradeDate")
        if ep is None: continue
        d = datetime.fromtimestamp(float(ep), tz=ZoneInfo("UTC")).astimezone(NY).date().isoformat()
        events.append({"firm": r.get("firm"), "date": d, "action": r.get("action"), "to": r.get("toGrade"), "from": r.get("fromGrade"),
                       "pt": pt, "prior": raw_num(r, "priorPriceTarget"), "pta": r.get("priceTargetAction")})
    info["rows"] = len(hist); info["events"] = events
    return ("ok_events" if events else "empty_history"), info

def main(limit):
    syms = [row[0] for row in CONSTITUENTS]
    if limit: syms = syms[:limit]
    client = YahooClient(); out = {}; t_all = time.monotonic()
    for i, sym in enumerate(syms):
        if i: time.sleep(1.2)
        t0 = time.monotonic(); retries = 0
        while True:
            try:
                body = client.get_with_crumb(URL.format(s=quote(yahoo_symbol(sym))), f"quoteSummary {sym}")
                cls, info = classify(body)
                out[sym] = {"class": cls, "info": info, "secs": round(time.monotonic() - t0, 3), "bytes": len(body)}
                break
            except YahooError as e:
                ra = getattr(e, "retry_after", None)
                if getattr(e, "rate_limited", False) or ra:
                    retries += 1
                    if retries > 8:
                        out[sym] = {"class": "rate_limited", "info": {"retry_after": ra}, "secs": round(time.monotonic() - t0, 3)}; break
                    print('429 on', sym, 'retry', retries, file=sys.stderr, flush=True)
                    time.sleep(min(float(ra or 90), 180)); continue
                msg = str(e)
                kind = "not_found" if "沒有這個 symbol" in msg else ("upstream_failure")
                out[sym] = {"class": kind, "info": {"msg": msg[:120]}, "secs": round(time.monotonic() - t0, 3)}; break
        if (i + 1) % 25 == 0:
            print(i + 1, "/", len(syms), "elapsed", round(time.monotonic() - t_all), "s", file=sys.stderr, flush=True)
            json.dump({"fetched_at": datetime.now(NY).isoformat(), "symbols": out}, open("yahoo_universe.json", "w"))
    json.dump({"fetched_at": datetime.now(NY).isoformat(), "symbols": out, "total_secs": round(time.monotonic() - t_all, 1)},
              open("yahoo_universe.json", "w"))
    print("done", len(out), file=sys.stderr)

if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
