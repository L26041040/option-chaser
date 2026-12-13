"""研究用：Benzinga 衍生歷史資料集（HF 公開下載，2009–2020）對 Yahoo upgradeDowngradeHistory 的跨來源比對。
輸入：raw_analyst_ratings.jsonl（不入庫，440 MB；見報告）＋ yahoo_events.json。輸出：benzinga_vs_yahoo.json 與標準輸出表。"""
import json, re, sys, collections, datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo
sys.path.insert(0, ".")
from firms import firm_key

NY = ZoneInfo("America/New_York")
RAW = sys.argv[1]
YJ = json.load(open("yahoo_events.json"))
SYMS = [s for s, v in YJ.items() if "events" in v]
# Benzinga 的 stock 欄位與 Yahoo 符號相同（本集合內）
VERB = r"(Maintains|Reiterates|Upgrades|Downgrades|Initiates|Assumes|Resumes|Reinstates|Raises|Lowers|Announces|Sets|Adjusts|Terminates|Starts|Begins|Cuts|Boosts|Lifts|Keeps|Reaffirms|Reports|Increases|Decreases|Names|Rates|Updates|Reduces|Expects|Sees|Says|Target|Reissues|Re-iterates|Remains|Moves|Drops|Hikes|Initiated)"
FIRM_RE = re.compile(r"^(.*?)\s+" + VERB + r"\b")
NUM = r"([0-9][0-9,]*\.?[0-9]*)(K)?"
PT_RE = [re.compile(r"Price Target (?:To|Of|At) \$" + NUM, re.I),
         re.compile(r"\$" + NUM + r" Price Target", re.I),
         re.compile(r"Price Target(?: From \$[0-9][0-9,]*\.?[0-9]*K?)? To \$" + NUM, re.I)]
PRIOR_RE = re.compile(r"From \$" + NUM, re.I)
def num(mm):
    v = Decimal(mm.group(1).replace(",", ""))
    return v * 1000 if mm.group(2) else v

def parse_headline(h):
    if not re.search(r"price target", h, re.I): return None
    if re.match(r"^\d+ (Biggest|Stocks|Analyst)|Biggest Price Target|Price Target Changes|Analyst Ratings|Top Analyst|Mid-Day|Pre-Market|Movers|Upgrades And Downgrades", h, re.I): return ("roundup",)
    m = FIRM_RE.match(h)
    if not m: return ("nofirm",)
    firm = m.group(1).strip()
    if len(firm) > 32 or re.search(r"['’]s |:|\d|\bBelieves\b|\bUPDATE\b|\bReasons\b", firm):
        return ("crossticker",)        # 一則標題同時談到別家公司／分析師評論文章，不是單一券商事件
    tgt = None
    for r in PT_RE:
        mm = r.search(h)
        if mm: tgt = num(mm); break
    if tgt is None: return ("notarget",)
    pm = PRIOR_RE.search(h)
    prior = num(pm) if pm else None
    return ("ok", firm, tgt, prior)

def ny_date(s):
    try:
        d = dt.datetime.fromisoformat(s)
    except Exception:
        return None
    if d.tzinfo: d = d.astimezone(NY)
    return d.date()

want = set(SYMS)
bz = {s: [] for s in SYMS}
stats = collections.Counter()
per = collections.Counter()
with open(RAW, encoding="utf-8", errors="replace") as f:
    for line in f:
        # 快速前置過濾：只看目標股票
        i = line.find('"stock": "')
        if i < 0: continue
        j = line.find('"', i + 10)
        sym = line[i + 10:j]
        stats["rows_total"] += 1
        if sym not in want: continue
        try: r = json.loads(line)
        except Exception: continue
        per[sym] += 1
        p = parse_headline(r.get("headline") or "")
        if p is None: continue
        stats["pt_headlines_selected"] += 1
        if p[0] != "ok":
            stats["pt_" + p[0]] += 1
            continue
        d = ny_date(r["date"])
        if d is None: continue
        stats["pt_parsed"] += 1
        bz[sym].append({"firm": p[1], "target": p[2], "prior": p[3], "date": d, "headline": r["headline"]})
print("stats", dict(stats))

def ymd(s): return dt.date.fromisoformat(s)
result = {}
rows = []
for sym in SYMS:
    y = YJ[sym]
    ev = [{"firm": e["firm"], "target": Decimal(e["target"]), "date": ymd(e["date"])} for e in y["events"]]
    splits = [(ymd(a), Decimal(b)) for a, b in y["splits"]]
    b = sorted(bz[sym], key=lambda x: x["date"])
    # 去重（同日同券商同目標）
    def dedupe(lst):
        seen = set(); out = []
        for e in lst:
            k = (firm_key(e["firm"]), e["date"], e["target"])
            if k in seen: continue
            seen.add(k); out.append(e)
        return out
    ev = dedupe(ev); b = dedupe(b)
    y_first = min((e["date"] for e in ev), default=None)
    b_first = min((e["date"] for e in b), default=None); b_last = max((e["date"] for e in b), default=None)
    # 重疊視窗
    capped = y["history_rows"] >= 900          # 疑似被約 1,000 列上限截斷：最早那一天可能只有一部分列
    lo = (max(y_first + dt.timedelta(days=1) if capped else y_first, b_first)) if y_first and b_first else None
    hi = b_last
    yo = [e for e in ev if lo and lo <= e["date"] <= hi]
    bo = [e for e in b if lo and lo <= e["date"] <= hi]
    ykeys = collections.defaultdict(list)
    for e in yo: ykeys[firm_key(e["firm"])].append(e)
    matched = conflicts = split_basis = 0
    ex_conf = []; ex_split = []
    bz_only = []; used = set()
    # 兩輪配對：第一輪只配「同券商、±3 天、目標價相同」；第二輪才讓剩下的事件配「同券商、±3 天、最近日期」
    # （避免同券商在幾天內連續調整時，先到先配把正確的一對拆散）
    hits = {}
    def cands_of(e):
        return [c for c in ykeys.get(firm_key(e["firm"]), []) if abs((c["date"] - e["date"]).days) <= 3 and id(c) not in used]
    for e in bo:
        same = [c for c in cands_of(e) if abs(c["target"] - e["target"]) <= e["target"] * Decimal("0.005")]
        if same:
            hit = min(same, key=lambda c: abs((c["date"] - e["date"]).days)); used.add(id(hit)); hits[id(e)] = hit
    for e in bo:
        if id(e) in hits: continue
        pool = cands_of(e)
        if pool:
            hit = min(pool, key=lambda c: abs((c["date"] - e["date"]).days)); used.add(id(hit)); hits[id(e)] = hit
    for e in bo:
        hit = hits.get(id(e))
        if hit is None:
            bz_only.append(e); continue
        if abs(hit["target"] - e["target"]) <= e["target"] * Decimal("0.005"):
            matched += 1
        else:
            ratio = (max(hit["target"], e["target"]) / min(hit["target"], e["target"]))
            if any(abs(ratio - r) / r < Decimal("0.03") or abs(ratio - 1 / r) < Decimal("0.03") for _, r in splits if r > 1):
                split_basis += 1
                ex_split.append((e['firm'], str(e['date']), str(e['target']), str(hit['date']), str(hit['target'])))
            else:
                conflicts += 1
                ex_conf.append((e['firm'], str(e['date']), str(e['target']), str(hit['date']), str(hit['target'])))
    y_only = [c for c in yo if id(c) not in used]
    # 「僅 Benzinga」裡有多少其實是券商名稱對不上（同股、±3 天、目標價相同，但 firm_key 不同）
    alias_suspect = []
    for e in bz_only:
        for c in y_only:
            if abs((c["date"] - e["date"]).days) <= 3 and abs(c["target"] - e["target"]) <= e["target"] * Decimal("0.005"):
                alias_suspect.append((e["firm"], c["firm"], str(e["date"]), str(e["target"]))); break
    # 近 12 個月有效券商（每家最新一筆）
    today = ymd(y["fetched_on"]); cutoff = today - dt.timedelta(days=365)
    latest = {}
    for e in sorted(ev, key=lambda x: x["date"]):
        latest[firm_key(e["firm"])] = e
    eff = {k: e for k, e in latest.items() if e["date"] >= cutoff}
    row = {
        "symbol": sym, "yahoo_rows": y["history_rows"], "yahoo_pt_events": len(ev),
        "yahoo_firms_all": len({firm_key(e["firm"]) for e in ev}), "yahoo_first": str(y_first),
        "yahoo_effective_12m": len(eff), "yahoo_consensus_n": y["analyst_count"],
        "bz_pt_events": len(b), "bz_firms": len({firm_key(e["firm"]) for e in b}),
        "bz_first": str(b_first), "bz_last": str(b_last),
        "overlap": [str(lo), str(hi)] if lo else None,
        "ov_yahoo": len(yo), "ov_bz": len(bo), "matched": matched, "split_basis": split_basis, "conflict": conflicts,
        "bz_only": len(bz_only), "yahoo_only": len(y_only),
        "bz_only_firms": collections.Counter(firm_key(e["firm"]) for e in bz_only).most_common(6),
        "yahoo_only_firms": collections.Counter(firm_key(e["firm"]) for e in y_only).most_common(6),
        "bz_only_alias_suspect": len(alias_suspect), "bz_only_alias_examples": alias_suspect[:6],
        "bz_only_examples": [(e["firm"], str(e["date"]), str(e["target"]), e["headline"][:90]) for e in bz_only[:8]],
        "conflict_examples": ex_conf[:8], "split_examples": ex_split[:4],
        "bz_events_before_yahoo": len([e for e in b if y_first and e["date"] < y_first]),
        "bz_distinct_months_before_yahoo": len({(e["date"].year, e["date"].month) for e in b if y_first and e["date"] < y_first}),
        "bz_events_in_current_60m_window": len([e for e in b if e["date"] >= dt.date(2021, 12, 13)]),
        "bz_months_before_yahoo": ((y_first.year - b_first.year) * 12 + y_first.month - b_first.month) if (y_first and b_first and b_first < y_first) else 0,
    }
    result[sym] = row; rows.append(row)
json.dump(result, open("benzinga_vs_yahoo.json", "w"), ensure_ascii=False, default=str, indent=1)
hdr = "sym | Y列 | Y目標事件 | Y券商 | Y最早 | Y有效12m | Yahoo共識n | BZ目標事件 | BZ券商 | BZ最早 | BZ最晚 | 重疊視窗 | 重疊Y | 重疊BZ | 吻合 | 分割基準差 | 衝突 | 僅BZ | 僅Y | BZ比Y多出的月數"
print(hdr)
for r in rows:
    print(" | ".join(str(x) for x in [r["symbol"], r["yahoo_rows"], r["yahoo_pt_events"], r["yahoo_firms_all"], r["yahoo_first"], r["yahoo_effective_12m"], r["yahoo_consensus_n"], r["bz_pt_events"], r["bz_firms"], r["bz_first"], r["bz_last"], ("%s~%s" % tuple(r["overlap"])) if r["overlap"] else "-", r["ov_yahoo"], r["ov_bz"], r["matched"], r["split_basis"], r["conflict"], r["bz_only"], r["yahoo_only"], r["bz_months_before_yahoo"]]))
