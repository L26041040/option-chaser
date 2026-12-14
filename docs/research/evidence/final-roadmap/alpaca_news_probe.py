"""#458（FINAL-A1）：Alpaca 免費 News API 實測（內容來自 Benzinga）。**只在 GitHub Actions 執行**，憑證來自 repository secrets
（環境變數 APCA_API_KEY_ID／APCA_API_SECRET_KEY）；本程式**不印、不記、不存任何憑證與請求標頭**（只印限流標頭）。

做三件事：
1. 深度探測：最早一篇新聞日期（幾個代表股票）。
2. 近 12 個月：對樣本股票分頁抓全部新聞標題，解析「券商＋新目標價（＋前次）」事件（嚴格解析，與回報#184 的研究腳本同規則）。
3. 歷史窗口抽樣：3 檔 × 2021／2022／2023 各兩個月，量測歷史可得性。
輸出到標準輸出：`ALPACA_EVENT {json}` 每個事件一行，`ALPACA_SUMMARY {json}` 彙總。
"""
from __future__ import annotations
import json, os, re, sys, time, urllib.request, urllib.error, urllib.parse
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

BASE = "https://data.alpaca.markets/v1beta1/news"
KEY = os.environ.get("APCA_API_KEY_ID", ""); SEC = os.environ.get("APCA_API_SECRET_KEY", "")
NY = ZoneInfo("America/New_York")
SYMS = sys.argv[1].split(",") if len(sys.argv) > 1 else \
    "AAPL,MSFT,NVDA,AMZN,GOOGL,GOOG,COF,WMT,AVGO,JPM,BABA,TSM,NVO,ASML,WDFC,ERIE,EXPD,NWSA,FDS,LKQ".split(",")
calls = 0; rl = {}; SAMPLES = {}

def get(params, tries=6):
    global calls
    url = BASE + "?" + urllib.parse.urlencode(params)
    for a in range(tries):
        req = urllib.request.Request(url, headers={"APCA-API-KEY-ID": KEY, "APCA-API-SECRET-KEY": SEC, "accept": "application/json"})
        try:
            calls += 1
            with urllib.request.urlopen(req, timeout=40) as r:
                for h in ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset"):
                    if r.headers.get(h): rl[h] = r.headers.get(h)
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(e.headers.get("Retry-After") or 10)); continue
            body = e.read().decode(errors="replace")[:200]
            return {"_error": e.code, "_body": body}
        except Exception as e:                      # noqa: BLE001
            time.sleep(3)
    return {"_error": "retries_exhausted"}

VERB = r"(Maintains|Reiterates|Upgrades|Downgrades|Initiates|Assumes|Resumes|Reinstates|Raises|Lowers|Announces|Sets|Adjusts|Terminates|Starts|Begins|Cuts|Boosts|Lifts|Keeps|Reaffirms|Increases|Decreases|Reduces|Updates|Hikes|Drops)"
FIRM_RE = re.compile(r"^(.*?)\s+" + VERB + r"\b")
NUM = r"([0-9][0-9,]*\.?[0-9]*)(K)?"
PT_RE = [re.compile(r"Price Target (?:To|Of|At) \$" + NUM, re.I), re.compile(r"\$" + NUM + r" Price Target", re.I),
         re.compile(r"Price Target(?: From \$[0-9][0-9,]*\.?[0-9]*K?)? To \$" + NUM, re.I)]
PRIOR_RE = re.compile(r"From \$" + NUM, re.I)
def num(m):
    v = Decimal(m.group(1).replace(",", "")); return float(v * 1000 if m.group(2) else v)

def parse(h):
    if not re.search(r"price target", h, re.I): return None
    if re.match(r"^\d+ (Biggest|Stocks|Analyst)|Biggest Price Target|Price Target Changes|Analyst Ratings|Top Analyst|Mid-Day|Pre-Market|Movers|Upgrades And Downgrades", h, re.I): return ("roundup",)
    m = FIRM_RE.match(h)
    if not m: return ("nofirm",)
    firm = m.group(1).strip(); verb = m.group(2)
    if len(firm) > 32 or re.search(r"['’]s |:|\d|\bBelieves\b|\bUPDATE\b|\bReasons\b", firm): return ("crossticker",)
    t = None
    for r in PT_RE:
        mm = r.search(h)
        if mm: t = num(mm); break
    if t is None: return ("notarget",)
    pm = PRIOR_RE.search(h)
    return ("ok", firm, verb, t, num(pm) if pm else None)

def page_all(sym, start, end, max_pages=400):
    """分頁抓某檔某區間的全部新聞（sort=desc）。回傳 (articles, pages, error)。"""
    out = []; tok = None; pages = 0
    while pages < max_pages:
        p = {"symbols": sym, "start": start, "end": end, "limit": 50, "sort": "desc", "include_content": "false"}
        if tok: p["page_token"] = tok
        d = get(p); pages += 1
        if "_error" in d: return out, pages, d
        out += d.get("news", [])
        tok = d.get("next_page_token")
        if not tok: break
        time.sleep(0.35)
    return out, pages, None

def iso(d): return d.strftime("%Y-%m-%dT%H:%M:%SZ")
def to_ndate(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(NY).date().isoformat()

def main():
    if not KEY or not SEC:
        print("ALPACA_SUMMARY", json.dumps({"fatal": "missing_credentials_in_env"})); return 1
    now = datetime.now(timezone.utc)
    summary = {"started": iso(now), "symbols": SYMS}
    # 1) 深度探測
    depth = {}
    for s in ("AAPL", "NVDA", "COF", "WDFC"):
        d = get({"symbols": s, "start": "2010-01-01T00:00:00Z", "limit": 1, "sort": "asc"})
        depth[s] = (d.get("news") or [{}])[0].get("created_at") if "_error" not in d else d
        time.sleep(0.35)
    summary["depth_earliest"] = depth
    # 不指定股票：整個資料庫最早一篇與來源分佈（前 200 篇）
    d0 = get({"start": "2010-01-01T00:00:00Z", "limit": 50, "sort": "asc"})
    summary["global_earliest"] = [(a.get("created_at"), a.get("source")) for a in (d0.get("news") or [])[:5]] if "_error" not in d0 else d0
    d1 = get({"limit": 50, "sort": "desc"})
    summary["global_latest_sources"] = sorted({a.get("source") for a in (d1.get("news") or [])}) if "_error" not in d1 else d1
    # 其他來源是否存在：用過去一年區間、不指定股票抽 3 頁
    summary["other_year_probe"] = {}
    for yr in ("2024-03-01", "2025-03-01"):
        d2 = get({"start": yr + "T00:00:00Z", "end": yr[:7] + "-31T23:59:59Z" if False else yr + "T23:59:59Z", "limit": 5, "sort": "asc"})
        summary["other_year_probe"][yr] = len(d2.get("news") or []) if "_error" not in d2 else d2
    # 2) 近 12 個月
    start12 = iso(now - timedelta(days=366)); per = {}
    for s in SYMS:
        t0 = time.monotonic()
        arts, pages, err = page_all(s, start12, iso(now))
        stat = {"articles": len(arts), "pages": pages, "error": err, "secs": round(time.monotonic() - t0, 1),
                "sources": {}, "pt_headlines": 0, "parsed": 0, "skipped": {}}
        for a in arts:
            stat["sources"][a.get("source")] = stat["sources"].get(a.get("source"), 0) + 1
            h = a.get("headline") or ""; p = parse(h)
            if p is None: continue
            stat["pt_headlines"] += 1
            if p[0] != "ok":
                stat["skipped"][p[0]] = stat["skipped"].get(p[0], 0) + 1
                if len(SAMPLES.setdefault(p[0], [])) < 8: SAMPLES[p[0]].append(f"{s} {to_ndate(a['created_at'])} | {h[:150]}")
                continue
            stat["parsed"] += 1
            print("ALPACA_EVENT", json.dumps({"sym": s, "win": "12m", "date": to_ndate(a["created_at"]), "created_at": a["created_at"],
                  "firm": p[1], "verb": p[2], "target": p[3], "prior": p[4], "src": a.get("source"), "nsyms": len(a.get("symbols") or []),
                  "headline": h[:140]}, ensure_ascii=False), flush=True)
        per[s] = stat
        print("progress", s, stat["articles"], stat["parsed"], file=sys.stderr, flush=True)
    summary["per_symbol_12m"] = per
    # 3) 歷史窗口抽樣
    hist = {}
    for s in ("AAPL", "NVDA", "COF"):
        for y in (2021, 2022, 2023):
            a_start = f"{y}-03-01T00:00:00Z"; a_end = f"{y}-04-30T23:59:59Z"
            arts, pages, err = page_all(s, a_start, a_end, max_pages=120)
            n_pt = 0; n_ok = 0
            for a in arts:
                p = parse(a.get("headline") or "")
                if p is None: continue
                n_pt += 1
                if p[0] == "ok":
                    n_ok += 1
                    print("ALPACA_EVENT", json.dumps({"sym": s, "win": f"{y}-0304", "date": to_ndate(a["created_at"]), "created_at": a["created_at"],
                          "firm": p[1], "verb": p[2], "target": p[3], "prior": p[4], "src": a.get("source"), "nsyms": len(a.get("symbols") or []),
                          "headline": (a.get("headline") or "")[:140]}, ensure_ascii=False), flush=True)
            hist[f"{s}-{y}"] = {"articles": len(arts), "pages": pages, "error": err, "pt_headlines": n_pt, "parsed": n_ok}
    summary["history_samples"] = hist
    summary["unparsed_samples"] = SAMPLES
    summary["api_calls"] = calls; summary["rate_limit_headers_last"] = rl
    summary["finished"] = iso(datetime.now(timezone.utc))
    print("ALPACA_SUMMARY", json.dumps(summary, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    sys.exit(main())
