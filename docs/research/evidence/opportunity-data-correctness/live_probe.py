#!/usr/bin/env python
"""研究 D：小樣本真實上游探測（每個來源一檔、各一次；遇到 429／403 就記錄，不重試、不規避）。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-data-correctness/live_probe.py CFG 2028-01-21

輸出：每個來源能不能從這個環境取得、同一到期日每個履約價的 bid／ask／成交量／未平倉，以及來源有沒有給報價時間。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

OUT = Path(__file__).with_name("live-probe.json")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
      "Accept": "application/json, text/plain, */*"}


def get(url: str) -> tuple[int, str, dict]:
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300], dict(e.headers)
    except Exception as e:                                   # noqa: BLE001 — 探測：任何失敗都照實記錄
        return 0, f"{type(e).__name__}: {e}", {}


def probe_cboe(symbol: str, expiry: str) -> dict:
    t0 = time.time()
    status, body, headers = get(f"https://cdn.cboe.com/api/global/delayed_quotes/options/{symbol}.json")
    out = {"status": status, "seconds": round(time.time() - t0, 2), "requests": 1}
    if status != 200:
        return {**out, "error": body[:200], "server": headers.get("Server") or headers.get("server")}
    data = json.loads(body)
    d = data.get("data", {})
    out.update(timestamp=data.get("timestamp"), spot=d.get("current_price"), contracts_total=len(d.get("options", [])),
               fields=sorted(d["options"][0].keys()) if d.get("options") else [])
    code = date.fromisoformat(expiry).strftime("%y%m%d")
    rows = {}
    for o in d.get("options", []):
        occ = o["option"]
        if occ[len(symbol):len(symbol) + 6] == code:
            kind, strike = occ[len(symbol) + 6], int(occ[len(symbol) + 7:]) / 1000
            rows[f"{kind}{strike:g}"] = {"bid": o.get("bid"), "ask": o.get("ask"), "volume": o.get("volume"),
                                         "oi": o.get("open_interest"), "last_trade_time": o.get("last_trade_time"),
                                         "iv": o.get("iv")}
    out["rows"] = rows
    return out


def probe_nasdaq(symbol: str, expiry: str) -> dict:
    t0 = time.time()
    url = (f"https://api.nasdaq.com/api/quote/{symbol}/option-chain?assetclass=stocks&limit=400"
           f"&fromdate={expiry}&todate={expiry}&excode=oprac&callput=callput&money=all&type=all")
    status, body, _ = get(url)
    out = {"status": status, "seconds": round(time.time() - t0, 2), "requests": 1}
    if status != 200:
        return {**out, "error": body[:200]}
    data = json.loads(body).get("data") or {}
    out["last_trade"] = data.get("lastTrade")
    rows = {}
    for r in (data.get("table") or {}).get("rows") or []:
        strike = r.get("strike")
        if not strike:
            continue
        rows[f"C{float(strike):g}"] = {"bid": r.get("c_Bid"), "ask": r.get("c_Ask"), "volume": r.get("c_Volume"),
                                       "oi": r.get("c_Openinterest")}
        rows[f"P{float(strike):g}"] = {"bid": r.get("p_Bid"), "ask": r.get("p_Ask"), "volume": r.get("p_Volume"),
                                       "oi": r.get("p_Openinterest")}
    out["rows"] = rows
    return out


def probe_yahoo(symbol: str, expiry: str) -> dict:
    from option_chaser.data import yahoo_options
    t0 = time.time()
    try:
        snap = yahoo_options.fetch_chain(symbol, anchors=[date.fromisoformat(expiry)])
    except Exception as e:                                   # noqa: BLE001
        return {"status": "error", "seconds": round(time.time() - t0, 2), "error": f"{type(e).__name__}: {e}"[:300]}
    rows = {f"{c.option_type[0].upper()}{c.strike:g}": {"bid": c.bid, "ask": c.ask, "volume": c.volume,
                                                        "oi": c.open_interest, "last": c.last}
            for c in snap.contracts if c.expiry == expiry}
    return {"status": 200, "seconds": round(time.time() - t0, 2), "spot": snap.spot, "spot_time": snap.spot_as_of,
            "option_quote_time": snap.option_quote_time, "contracts_total": len(snap.contracts), "rows": rows}


def main() -> None:
    symbol, expiry = sys.argv[1], sys.argv[2]
    result = {"probed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "symbol": symbol,
              "expiry": expiry, "sources": {}}
    for name, fn in (("cboe", probe_cboe), ("nasdaq", probe_nasdaq), ("yahoo", probe_yahoo)):
        result["sources"][name] = fn(symbol, expiry)
        s = result["sources"][name]
        print(name, "status", s.get("status"), "seconds", s.get("seconds"), "rows", len(s.get("rows", {})),
              s.get("error", "")[:160])
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
