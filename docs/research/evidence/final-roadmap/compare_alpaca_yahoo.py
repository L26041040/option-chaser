"""#458：Alpaca News（fiscal.ai 標題）事件 × Yahoo 事件逐事件比對。輸入：alpaca_events.jsonl（gitignored）、
../analyst-source-expansion/yahoo_events.json（gitignored）。方法與回報#184 相同：同券商（firms.py 正規化）、±3 天、目標價 ±0.5%，兩輪配對。"""
import json, sys, collections, datetime as dt
from decimal import Decimal
sys.path.insert(0, "../analyst-source-expansion")
from firms import firm_key
A = [json.loads(l) for l in open("alpaca_events.jsonl")]
Y = json.load(open("../analyst-source-expansion/yahoo_events.json"))
A = [e for e in A if e["win"] == "12m"]
# 已知的跨股誤標：銀行本身是被標註的股票（JPM）時，「JPMorgan Chase 調高 X 目標價」是券商動作而非 JPM 的目標價
A = [e for e in A if not (e["sym"] == "JPM" and firm_key(e["firm"]) == "jpmorgan")]
# 雙股別：GOOG 的 Yahoo 事件史很舊，Alpaca 的 GOOG 事件實際對應 GOOGL 事件——對照時兩者聯集
Y["GOOG"]["events"] = Y["GOOG"]["events"] + Y["GOOGL"]["events"]
lo_all = dt.date.fromisoformat(min(e["date"] for e in A))
rows = []; tot = collections.Counter(); verbs = collections.Counter(); a_only_verbs = collections.Counter(); a_only_all = []
for sym in sorted({e["sym"] for e in A} | set(Y)):
    if sym not in Y or "events" not in Y[sym]: continue
    ya = [{"firm": e["firm"], "date": dt.date.fromisoformat(e["date"]), "t": Decimal(e["target"])} for e in Y[sym]["events"]]
    aa = [{"firm": e["firm"], "date": dt.date.fromisoformat(e["date"]), "t": Decimal(str(e["target"])), "verb": e["verb"], "prior": e["prior"], "h": e["headline"]} for e in A if e["sym"] == sym]
    ya = [e for e in ya if e["date"] >= lo_all and e["date"] <= dt.date(2026, 12, 14)]
    used = set(); hit = {}
    def cands(e): return [c for c in ya if firm_key(c["firm"]) == firm_key(e["firm"]) and abs((c["date"] - e["date"]).days) <= 3 and id(c) not in used]
    for e in aa:
        same = [c for c in cands(e) if abs(c["t"] - e["t"]) <= e["t"] * Decimal("0.005")]
        if same: c = min(same, key=lambda c: abs((c["date"] - e["date"]).days)); used.add(id(c)); hit[id(e)] = c
    for e in aa:
        if id(e) in hit: continue
        p = cands(e)
        if p: c = min(p, key=lambda c: abs((c["date"] - e["date"]).days)); used.add(id(c)); hit[id(e)] = c
    m = sum(1 for e in aa if id(e) in hit and abs(hit[id(e)]["t"] - e["t"]) <= e["t"] * Decimal("0.005"))
    conf = sum(1 for e in aa if id(e) in hit) - m
    a_only = [e for e in aa if id(e) not in hit]; y_only = [c for c in ya if id(c) not in used]
    for e in aa: verbs[e["verb"]] += 1
    for e in a_only: a_only_verbs[e["verb"]] += 1; a_only_all.append((sym, e["date"].isoformat(), e["firm"], e["verb"], str(e["t"]), e["h"][:90]))
    rows.append((sym, len(ya), len(aa), m, conf, len(a_only), len(y_only), len({firm_key(e["firm"]) for e in aa}), len({firm_key(c["firm"]) for c in ya})))
    for k, v in zip(("yahoo", "alpaca", "match", "conf", "a_only", "y_only"), rows[-1][1:7]): tot[k] += v
print("window", lo_all, "→ 2026-12-14（Alpaca 資料庫最早 2026-04-29）")
print("sym | Yahoo事件 | Alpaca事件 | 吻合 | 目標價不同 | 僅Alpaca | 僅Yahoo | Alpaca券商數 | Yahoo券商數")
for r in rows: print(" | ".join(map(str, r)))
print("合計", dict(tot))
t = tot["alpaca"]
print("Alpaca 事件 %d：Yahoo 有同券商±3天 %d (%.1f%%)；目標價相同 %d (%.1f%%)；不同 %d；Yahoo 沒有 %d (%.1f%%)" % (t, t - tot["a_only"], 100 * (t - tot["a_only"]) / t, tot["match"], 100 * tot["match"] / t, tot["conf"], tot["a_only"], 100 * tot["a_only"] / t))
print("Yahoo 事件(同窗) %d：Alpaca 找得到 %d (%.1f%%)；Yahoo 有 Alpaca 沒有 %d" % (tot["yahoo"], tot["yahoo"] - tot["y_only"], 100 * (tot["yahoo"] - tot["y_only"]) / tot["yahoo"], tot["y_only"]))
print("Alpaca 事件動作分佈", dict(verbs)); print("僅Alpaca 動作分佈", dict(a_only_verbs))
for x in a_only_all[:25]: print("  僅Alpaca:", x)

# ---- 增益分類：對每個「僅Alpaca」事件，看 Yahoo 對同一券商的最新狀態 ----
print("\n== 僅Alpaca 事件的增益分類（對照 Yahoo 同券商最新一筆；Yahoo 抓取日 2026-12-13）==")
cat = collections.Counter(); gain_rows = []; new_firm = collections.defaultdict(set); newer_target = []
for sym in sorted({e["sym"] for e in A}):
    if sym not in Y or "events" not in Y[sym]: continue
    yev = [{"k": firm_key(e["firm"]), "date": dt.date.fromisoformat(e["date"]), "t": Decimal(e["target"]), "firm": e["firm"]} for e in Y[sym]["events"]]
    latest = {}
    for e in sorted(yev, key=lambda x: x["date"]):
        latest[e["k"]] = e
    for e in A:
        if e["sym"] != sym: continue
        k = firm_key(e["firm"]); d = dt.date.fromisoformat(e["date"]); t = Decimal(str(e["target"]))
        # 是否已被前面的吻合配對消耗：重算（同券商±3天）
        near = [c for c in yev if c["k"] == k and abs((c["date"] - d).days) <= 3]
        if near: continue                                        # 已吻合
        lt = latest.get(k)
        if lt is None:
            c = "新券商（Yahoo 事件史完全沒有這家）"; new_firm[sym].add(k)
        elif lt["date"] >= d:
            c = "Yahoo 較新或同日有別筆（Alpaca 為舊事件）"
        elif abs(lt["t"] - t) <= t * Decimal("0.005"):
            c = "目標價相同、只有日期不同（再確認／重複發布）"
        else:
            c = "Yahoo 同券商最新目標價不同且較舊（Yahoo 漏掉這次調整？）"; newer_target.append((sym, e["firm"], d.isoformat(), str(t), lt["date"].isoformat(), str(lt["t"])))
        cat[c] += 1
for k, v in cat.most_common(): print(" ", v, k)
print("新券商（逐檔）：", {s: sorted(v) for s, v in new_firm.items()})
print("Yahoo 可能漏掉的調整（Alpaca 日期晚於 Yahoo 同券商最新、目標價不同）：")
for x in newer_target: print("  ", x)

# ---- 合併效果：Yahoo 12 個月有效集合 vs Yahoo∪Alpaca（每家取兩邊最新一筆；GOOG 對照 GOOGL∪GOOG 事件）----
import statistics
print("\n== 合併效果（12 個月有效集合；截止日 2026-12-14；每家券商取最新一筆）==")
print("sym | Yahoo n | 合併 n | Yahoo mean | 合併 mean | mean 變化 | Yahoo σ/mean | 合併 σ/mean | 目標價被更新的券商數 | 新增券商數")
cut = dt.date(2026, 12, 14) - dt.timedelta(days=365)
def eff(events):
    last = {}
    for e in sorted(events, key=lambda x: x["date"]):
        last[e["k"]] = e
    return {k: e for k, e in last.items() if e["date"] >= cut}
def stats(s):
    v = [float(e["t"]) for e in s.values()]
    if len(v) < 2: return len(v), (v[0] if v else None), None
    m = statistics.mean(v); return len(v), m, statistics.stdev(v) / m
summ = []
for sym in sorted({e["sym"] for e in A}):
    base_syms = [sym] + (["GOOGL"] if sym == "GOOG" else [])
    yev = []
    for b in base_syms:
        if b in Y and "events" in Y[b]:
            yev += [{"k": firm_key(e["firm"]), "date": dt.date.fromisoformat(e["date"]), "t": Decimal(e["target"])} for e in Y[b]["events"]]
    aev = [{"k": firm_key(e["firm"]), "date": dt.date.fromisoformat(e["date"]), "t": Decimal(str(e["target"]))} for e in A if e["sym"] == sym]
    ye = eff(yev); ue = eff(yev + aev)
    n1, m1, d1 = stats(ye); n2, m2, d2 = stats(ue)
    upd = sum(1 for k in ue if k in ye and ue[k]["t"] != ye[k]["t"]); new = sum(1 for k in ue if k not in ye)
    f = lambda x: "-" if x is None else ("%.3f" % x if x < 5 else "%.2f" % x)
    print(f"{sym}{'(∪GOOGL)' if sym == 'GOOG' else ''} | {n1} | {n2} | {f(m1)} | {f(m2)} | {('%+.2f%%' % (100*(m2-m1)/m1)) if m1 else '-'} | {f(d1)} | {f(d2)} | {upd} | {new}")
