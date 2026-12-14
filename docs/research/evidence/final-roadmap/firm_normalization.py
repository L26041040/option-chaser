"""#460：券商身分正規化的**證據**分析（只讀倒檔；不改任何統計規則）。

對 S&P 500 倒檔（yahoo_universe.json）裡所有券商名稱：
  1. 名稱清單（出現的 symbol 數、事件數、首末日期）。
  2. 候選配對（舊名 A → 新名 B），只接受兩類**確定性證據**：
     handoff：同一檔股票上，A 的最後一筆目標價 == B 第一筆事件的 priorPriceTarget（精確相等），A 之後沒有事件、
              B 之前沒有事件，且兩者首末日期相距 ≤ 120 天。
     same_day_dup：同一檔、同一天兩個名稱都有事件且目標價完全相同（同一份報告被登兩次）。
     反證 conflict：同一檔上 A、B 在 30 天以上的重疊期內都各自更新（代表是兩個同時存在的研究團隊）。
  3. 採認規則：handoff ≥ 3 檔（或 same_day_dup ≥ 3 檔）且 conflict = 0 → 「確認」；有證據但不足 → 「不確定」（維持不合併）；
     只有名稱相似、沒有證據 → 「只是相似」（維持不合併）。
用法：python firm_normalization.py <universe.json>   輸出 firm_normalization_evidence.json 與摘要。
"""
from __future__ import annotations
import json, re, sys
from collections import defaultdict
from datetime import date

path = sys.argv[1]
d = json.load(open(path))["symbols"]


def norm(f: str) -> str:
    return " ".join((f or "").casefold().split())


# 每檔每個名稱的事件（只要有目標價的）
by_sym: dict[str, dict[str, list[tuple[date, float, float | None]]]] = {}
names: dict[str, dict] = {}
for sym, v in d.items():
    if v["class"] != "ok_events":
        continue
    per: dict[str, list] = defaultdict(list)
    for e in v["info"]["events"]:
        n = norm(e["firm"])
        dt = date.fromisoformat(e["date"])
        s = names.setdefault(n, {"raw": set(), "symbols": set(), "events": 0, "first": "9999", "last": "0000", "with_pt": 0})
        s["raw"].add(e["firm"]); s["symbols"].add(sym); s["events"] += 1
        s["first"] = min(s["first"], e["date"]); s["last"] = max(s["last"], e["date"])
        if e["pt"] is not None:
            s["with_pt"] += 1
            per[n].append((dt, e["pt"], e.get("prior")))
    for n in per:
        per[n].sort(key=lambda x: x[0])
    by_sym[sym] = per

# 名稱相似度鍵（只用來產生候選，不是合併依據）
SUFFIX = re.compile(r"\b(securities|capital markets|capital|co\.?|company|inc\.?|llc|ltd\.?|usa|us|research|partners|group|the)\b")


def sim_key(n: str) -> str:
    k = re.sub(r"[^a-z0-9 ]+", " ", n)
    k = SUFFIX.sub(" ", k)
    return " ".join(k.split())


pairs: dict[tuple[str, str], dict] = {}


def pair(a, b):
    return pairs.setdefault((a, b), {"handoff": [], "same_day_dup": [], "conflict": [], "textual": False})


# 文字相似的候選（同 sim_key 或其中一個是另一個的前綴字）
keys: dict[str, list[str]] = defaultdict(list)
for n in names:
    keys[sim_key(n)].append(n)
for k, lst in keys.items():
    if len(lst) > 1:
        for a in lst:
            for b in lst:
                if a != b:
                    pair(a, b)["textual"] = True
tokens = {n: sim_key(n).split() for n in names}
for a in names:
    for b in names:
        if a != b and tokens[a] and tokens[b] and len(tokens[a]) < len(tokens[b]) and tokens[b][:len(tokens[a])] == tokens[a] and len(tokens[a][0]) > 3:
            pair(a, b)["textual"] = True

# 證據：對每檔、每一對「（A 沒有事件於 B 之後）」的名稱組找 handoff／dup／conflict；
# 為了不做 O(n^2 × symbols)，只在「該檔同時出現兩個名稱」的配對上比對
for sym, per in by_sym.items():
    ns = list(per)
    for i, a in enumerate(ns):
        for b in ns:
            if a == b:
                continue
            ea, eb = per[a], per[b]
            a_last, b_first = ea[-1], eb[0]
            # handoff：A 最後一筆之後 B 才開始
            if ea[-1][0] <= eb[0][0] and (eb[0][0] - ea[-1][0]).days <= 120 and eb[0][2] is not None and abs(eb[0][2] - ea[-1][1]) < 1e-9:
                pair(a, b)["handoff"].append(sym)
            # same_day_dup
            # 同一天、新目標價相同、**前次目標價也相同且有值**才算重複登錄（只有新目標價相同在大型股上常是巧合）
            da = {x[0]: (x[1], x[2]) for x in ea}; db = {x[0]: (x[1], x[2]) for x in eb}
            same = [t for t in da if t in db and da[t][1] is not None and db[t][1] is not None and abs(da[t][0] - db[t][0]) < 1e-9 and abs(da[t][1] - db[t][1]) < 1e-9]
            if same and a < b:
                pair(a, b)["same_day_dup"].append(sym)
            # conflict：重疊期內雙方都各自有事件，且 A 在 B 首筆之後 > 30 天仍有事件
            if a < b or True:
                if ea[-1][0] > eb[0][0] and (ea[-1][0] - eb[0][0]).days > 30 and eb[-1][0] > ea[0][0] and any(
                        x[0] > eb[0][0] and (x[0] - eb[0][0]).days > 30 for x in ea) and any(x[0] < ea[-1][0] for x in eb):
                    pair(a, b)["conflict"].append(sym)

rows = []
for (a, b), p in pairs.items():
    h, s_, c = len(set(p["handoff"])), len(set(p["same_day_dup"])), len(set(p["conflict"]))
    if not (h or s_ or p["textual"]):
        continue
    if (h >= 3 or s_ >= 3) and c == 0:
        verdict = "confirmed"
    elif h or s_:
        verdict = "uncertain"
    else:
        verdict = "similar_only"
    rows.append({"old": a, "new": b, "handoff_symbols": h, "same_day_dup_symbols": s_, "conflict_symbols": c,
                 "textual": p["textual"], "verdict": verdict,
                 "old_raw": sorted(names[a]["raw"])[:2], "new_raw": sorted(names[b]["raw"])[:2],
                 "old_span": [names[a]["first"], names[a]["last"]], "new_span": [names[b]["first"], names[b]["last"]]})
order = {"confirmed": 0, "uncertain": 1, "similar_only": 2}
rows.sort(key=lambda r: (order[r["verdict"]], -r["handoff_symbols"] - r["same_day_dup_symbols"]))

# 既有別名表的佐證
sys.path.insert(0, ".")
from option_chaser.data.yahoo_analyst import FIRM_ALIASES  # noqa: E402
existing = []
for a, b in FIRM_ALIASES.items():
    na, nb = norm(a), norm(b)
    r = next((x for x in rows if x["old"] == na and x["new"] == nb), None)
    existing.append({"old": a, "new": b, "in_dump": na in names, "new_in_dump": nb in names,
                     "handoff": r["handoff_symbols"] if r else 0, "same_day_dup": r["same_day_dup_symbols"] if r else 0,
                     "conflict": r["conflict_symbols"] if r else 0})

out = {"distinct_firm_names": len(names), "pairs_considered": len(rows),
       "confirmed": [r for r in rows if r["verdict"] == "confirmed"],
       "uncertain": [r for r in rows if r["verdict"] == "uncertain"][:60],
       "similar_only_count": sum(1 for r in rows if r["verdict"] == "similar_only"),
       "similar_only_sample": [r for r in rows if r["verdict"] == "similar_only"][:40],
       "existing_aliases_evidence": existing,
       "top_names": sorted(({"name": n, "symbols": len(s["symbols"]), "events": s["events"], "first": s["first"], "last": s["last"]}
                            for n, s in names.items()), key=lambda x: -x["symbols"])[:25]}
json.dump(out, open(path.rsplit("/", 1)[0] + "/firm_normalization_evidence.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps({k: (v if not isinstance(v, list) else len(v)) for k, v in out.items()}, ensure_ascii=False))
print("existing aliases:", json.dumps(existing, ensure_ascii=False))
detail = []
for r in out["confirmed"]:
    a, b = r["old"], r["new"]
    ex = []
    for sym, per in by_sym.items():
        if a in per and b in per:
            ex.append({"symbol": sym, "old_last": [str(per[a][-1][0]), per[a][-1][1]], "new_first": [str(per[b][0][0]), per[b][0][1], per[b][0][2]],
                       "old_n": len(per[a]), "new_n": len(per[b])})
    detail.append({"old": a, "new": b, "examples": ex[:6], "both_names_symbols": len(ex)})
out["confirmed_detail"] = detail
json.dump(out, open(path.rsplit("/", 1)[0] + "/firm_normalization_evidence.json", "w"), ensure_ascii=False, indent=1)
print("detail:", json.dumps(detail, ensure_ascii=False)[:2500])
print("confirmed:", json.dumps([(r["old"], r["new"], r["handoff_symbols"], r["same_day_dup_symbols"]) for r in out["confirmed"]], ensure_ascii=False))
print("uncertain:", json.dumps([(r["old"], r["new"], r["handoff_symbols"], r["same_day_dup_symbols"], r["conflict_symbols"]) for r in out["uncertain"][:30]], ensure_ascii=False))
