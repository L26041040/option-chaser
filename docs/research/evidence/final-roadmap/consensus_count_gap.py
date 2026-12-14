"""#459：Yahoo 自家共識人數（financialData.numberOfAnalystOpinions）vs. 本系統從 upgradeDowngradeHistory 重建的有效券商數。

每檔：各視窗（月）內「每家券商最新一筆有目標價的事件」的人數 N_w 與平均 mean_w，對照 fd_n、fd_mean、recommendationTrend 本月總數。
全部用倒檔裡的原始事件（未做分割換算；分割檔另行標記），不改任何統計規則——只做**量測**。
用法：python consensus_count_gap.py <universe.json> [asof=2026-12-14]
輸出：JSON（summary）；逐檔明細寫到 consensus_count_gap_rows.csv（gitignored 之外可提交，體積小）。
"""
from __future__ import annotations
import csv, json, statistics as S, sys
from collections import Counter
from datetime import date, timedelta

path = sys.argv[1]
ASOF = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date(2026, 12, 14)
d = json.load(open(path))["symbols"]


def norm(f: str) -> str:
    return " ".join((f or "").casefold().split())


def months_ago(m: int) -> date:
    y, mo = divmod(ASOF.year * 12 + ASOF.month - 1 - m, 12)
    day = min(ASOF.day, 28)
    return date(y, mo + 1, day)


def window_stats(events, months):
    """視窗內每家券商最新一筆有目標價的事件 → (人數, 平均)。"""
    lo = months_ago(months) if months else date(1900, 1, 1)
    latest = {}
    for e in events:
        if e["pt"] is None or e["pt"] <= 0:
            continue
        dt = date.fromisoformat(e["date"])
        if dt < lo or dt > ASOF:
            continue
        k = norm(e["firm"])
        if k not in latest or dt > latest[k][0]:
            latest[k] = (dt, e["pt"])
    n = len(latest)
    return n, (sum(v[1] for v in latest.values()) / n if n else None)


WINDOWS = (3, 6, 12, 18, 24, 36, 60, 0)
rows = []
for sym, v in d.items():
    if v["class"] != "ok_events":
        continue
    info = v["info"]; ev = info["events"]
    fd_n, fd_mean = info.get("fd_n"), info.get("fd_mean")
    rt0 = info.get("rt0") or {}
    rt_total = sum(x for x in rt0.values() if isinstance(x, int)) if rt0 else None
    row = {"symbol": sym, "fd_n": fd_n, "fd_mean": fd_mean, "rt_total": rt_total, "rows": len(ev)}
    for w in WINDOWS:
        n, m = window_stats(ev, w)
        row[f"n_{w or 'all'}"] = n
        row[f"mean_{w or 'all'}"] = round(m, 2) if m else None
    # 12 個月內有任何事件（含只有評級）的券商數
    lo12 = months_ago(12).isoformat()
    row["firms_any_event_12"] = len({norm(e["firm"]) for e in ev if e["date"] >= lo12})
    row["firms_rating_only_12"] = row["firms_any_event_12"] - row["n_12"]
    # 最貼近 fd_n 的視窗（1–60 個月逐月）
    if fd_n:
        best = min(range(1, 61), key=lambda w: (abs(window_stats(ev, w)[0] - fd_n), w))
        row["best_window_months"] = best
    rows.append(row)

with_n = [r for r in rows if r["fd_n"]]
def ratio(r, w): return r[f"n_{w}"] / r["fd_n"]

summary = {"asof": ASOF.isoformat(), "symbols_ok": len(rows), "symbols_with_fd_n": len(with_n)}
summary["ratio_n_over_fd_n_median"] = {str(w or "all"): round(S.median(ratio(r, w or "all") for r in with_n), 3) for w in WINDOWS}
summary["ratio_n_over_fd_n_mean"] = {str(w or "all"): round(S.mean(ratio(r, w or "all") for r in with_n), 3) for w in WINDOWS}
summary["share_n_ge_fd_n"] = {str(w or "all"): round(sum(1 for r in with_n if r[f"n_{w or 'all'}"] >= r["fd_n"]) / len(with_n), 3) for w in WINDOWS}
summary["share_n_ge_5_at_12m"] = round(sum(1 for r in rows if r["n_12"] >= 5) / len(rows), 3)
summary["share_fd_n_ge_5"] = round(sum(1 for r in with_n if r["fd_n"] >= 5) / len(with_n), 3)
bw = [r["best_window_months"] for r in with_n if "best_window_months" in r]
summary["best_window_months"] = {"median": S.median(bw), "p25": sorted(bw)[len(bw) // 4], "p75": sorted(bw)[3 * len(bw) // 4],
                                 "histogram_<=12/13-24/25-36/37-60": [sum(1 for x in bw if x <= 12), sum(1 for x in bw if 13 <= x <= 24),
                                                                       sum(1 for x in bw if 25 <= x <= 36), sum(1 for x in bw if x >= 37)]}
# rt_total 與 fd_n
rt = [(r["rt_total"], r["fd_n"]) for r in with_n if r["rt_total"]]
summary["recommendationTrend_total_vs_fd_n"] = {"n": len(rt), "ratio_median": round(S.median(a / b for a, b in rt), 3),
                                                  "share_equal": round(sum(1 for a, b in rt if a == b) / len(rt), 3)}
# 平均目標價貼近度（每個視窗：與 fd_mean 相差 ≤5% 的股票比例；排除分割疑似：視窗平均與 fd_mean 差 >60% 的另外計）
def close(r, w, tol):
    m = r[f"mean_{w}"]; return m is not None and r["fd_mean"] and abs(m / r["fd_mean"] - 1) <= tol
summary["mean_within_5pct_of_fd_mean"] = {str(w or "all"): round(sum(1 for r in with_n if close(r, w or "all", .05)) / len(with_n), 3) for w in WINDOWS}
summary["mean_within_10pct_of_fd_mean"] = {str(w or "all"): round(sum(1 for r in with_n if close(r, w or "all", .10)) / len(with_n), 3) for w in WINDOWS}
summary["rating_only_firms_12m_median"] = S.median(r["firms_rating_only_12"] for r in rows)
# 低覆蓋（12m n<5 但 fd_n>=5）的原因分層
low = [r for r in with_n if r["n_12"] < 5 <= r["fd_n"]]
summary["n12_below_5_but_fd_n_ge_5"] = {"count": len(low),
    "would_reach_5_at_18m": sum(1 for r in low if r["n_18"] >= 5), "at_24m": sum(1 for r in low if r["n_24"] >= 5),
    "at_36m": sum(1 for r in low if r["n_36"] >= 5), "never_even_all_time": sum(1 for r in low if r["n_all"] < 5)}
print(json.dumps(summary, ensure_ascii=False, indent=2))
out = path.replace(".json", "").rsplit("/", 1)
with open((out[0] + "/" if len(out) > 1 else "") + "consensus_count_gap_rows.csv", "w", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
