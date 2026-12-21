"""V3.5-PERF-01（#480）有界限的唯讀上游量測：股價取得路徑與批次可行性。

只送 GET、固定小量請求（約 20 個）、請求間隔 ≥ 1 秒、遇到 429 立即停止（不重試）；
不寫資料庫、不碰 Production。輸出 JSON 到 stdout 與 --out。
量到什麼就寫什麼：失敗也如實記錄。
用法：PYTHONPATH=. python scripts/measure_v35_baseline.py --out docs/research/evidence/v35/perf-baseline/live-probe.json
"""
from __future__ import annotations

import argparse, json, statistics, sys, time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from option_chaser.data import yahoo_analyst as ya
from option_chaser.data import yahoo_options as yo

SYMBOLS = ["AAPL", "KO", "COF"]                    # 大型／穩定／金融：與 #426 研究的取樣風格一致
BATCH20 = ["AAPL", "MSFT", "KO", "JPM", "COF", "XOM", "PG", "JNJ", "V", "WMT",
           "HD", "BAC", "CVX", "PFE", "CSCO", "ORCL", "INTC", "T", "MRK", "DIS"]


class Counting:
    """包住 UrllibTransport：計請求數、位元組、牆鐘；遇到 429 記下並讓呼叫端停止。"""

    def __init__(self):
        self.inner = ya.UrllibTransport()
        self.log: list[dict] = []

    def get(self, url):
        t0 = time.perf_counter()
        resp = self.inner.get(url)
        self.log.append({"url": url.split("?")[0].replace("https://", ""),
                         "query": url.split("?", 1)[1][:80] if "?" in url else "",
                         "status": resp.status, "bytes": len(resp.body or ""),
                         "seconds": round(time.perf_counter() - t0, 3)})
        return resp


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True)
    out_path = ap.parse_args().out
    tr = Counting(); client = ya.YahooClient(tr); oc = yo.YahooOptionsClient(client=client)
    res: dict = {"started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "symbols": SYMBOLS, "per_symbol": {}, "batch": {}}
    stop = False
    try:
        for sym in SYMBOLS:
            row: dict = {}
            # 1) 選擇權鏈第一頁（含 quote.regularMarketPrice / regularMarketTime）＋基準到期日一頁
            first = oc._page(sym, None)
            target = datetime.now(timezone.utc) + timedelta(days=365)
            epochs = sorted(first.expiration_dates, key=lambda e: abs(e - target.timestamp()))
            second = oc._page(sym, epochs[0]) if epochs else None
            row["options_first_page"] = {"spot": first.spot, "spot_time": first.spot_time,
                                         "expiries": len(first.expiration_dates),
                                         "contracts_first": sum(len(v) for v in first.rows.values())}
            row["options_baseline_page_contracts"] = sum(len(v) for v in second.rows.values()) if second else None
            time.sleep(1.0)
            # 2) chart 端點（與分析師資料同一支；這裡用短區間只為比對現價，分析師更新實際用 15 年週線）
            body = client.get_with_crumb(
                f"https://query2.finance.yahoo.com/v8/finance/chart/{quote(sym)}?range=5d&interval=1d", "chart")
            meta = json.loads(body)["chart"]["result"][0]["meta"]
            row["chart_meta"] = {"price": meta.get("regularMarketPrice"), "time": meta.get("regularMarketTime")}
            row["same_price_and_time"] = (row["options_first_page"]["spot"] == row["chart_meta"]["price"]
                                          and row["options_first_page"]["spot_time"] == row["chart_meta"]["time"])
            res["per_symbol"][sym] = row
            time.sleep(1.0)
        # 3) 批次可行性：一個請求問 20 檔
        sym_list = ",".join(BATCH20)
        for name, url, crumb in (
            ("spark_batch20", f"https://query1.finance.yahoo.com/v8/finance/spark?symbols={sym_list}&range=1d&interval=1d", False),
            ("v7_quote_batch20", f"https://query2.finance.yahoo.com/v7/finance/quote?symbols={sym_list}", True),
        ):
            t0 = time.perf_counter()
            try:
                body = client.get_with_crumb(url, name) if crumb else _plain(tr, url)
                data = json.loads(body)
                if name.startswith("spark"):
                    items = data.get("spark", {}).get("result") or []
                    got = [r.get("symbol") for r in items]
                    sample = items[0].get("response", [{}])[0].get("meta", {}) if items else {}
                    res["batch"][name] = {"ok": True, "symbols_returned": len(got),
                                          "sample_meta_has_price": "regularMarketPrice" in sample,
                                          "sample_meta_has_time": "regularMarketTime" in sample,
                                          "seconds": round(time.perf_counter() - t0, 3), "bytes": len(body)}
                else:
                    items = data.get("quoteResponse", {}).get("result") or []
                    res["batch"][name] = {"ok": True, "symbols_returned": len(items),
                                          "sample_fields": sorted(k for k in (items[0] if items else {})
                                                                  if k in ("regularMarketPrice", "regularMarketTime")),
                                          "seconds": round(time.perf_counter() - t0, 3), "bytes": len(body)}
            except Exception as e:  # noqa: BLE001 — 如實記錄失敗
                res["batch"][name] = {"ok": False, "error": str(e)[:160],
                                      "seconds": round(time.perf_counter() - t0, 3)}
            time.sleep(1.0)
    except ya.YahooError as e:
        res["stopped"] = {"reason": str(e)[:200], "rate_limited": bool(getattr(e, "rate_limited", False))}
    res["requests"] = tr.log
    res["request_count"] = len(tr.log)
    res["total_bytes"] = sum(r["bytes"] for r in tr.log)
    res["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    json.dump(res, open(out_path, "w"), ensure_ascii=False, indent=1)
    print(json.dumps({k: res[k] for k in ("per_symbol", "batch", "request_count", "total_bytes") if k in res}
                     | ({"stopped": res["stopped"]} if "stopped" in res else {}), ensure_ascii=False, indent=1))
    return 0


def _plain(tr: Counting, url: str) -> str:
    resp = tr.get(url)
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    return resp.body


if __name__ == "__main__":
    sys.exit(main())
