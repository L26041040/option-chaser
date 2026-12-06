#!/usr/bin/env python
"""研究 A／D：真實 Yahoo 選擇權鏈的「無套利一致性」檢查，以及它對「最佳策略」收益率的影響（不打上游）。

同一時刻的真實掛牌報價不可能出現無風險套利；鏈上若出現，代表其中至少一腿的 bid／ask **不是同一時刻的報價（陳舊）**。
只檢查不需要任何模型的硬性界線（不是收益率上限、不是任意門檻）：

  A1  ask 低於內含價值（美式選擇權：買進立刻履約就賺）          call: ask < S − K；put: ask < K − S
  A2  bid 高於上界                                              call: bid > S；put: bid > K
  A3  跨履約價倒掛（買低履約價 call 的 ask < 賣高履約價 call 的 bid ⇒ 收錢建立只賺不賠的價差；put 反向）
  A4  價差超過寬度（賣出價差收到的錢 > 兩腿履約價差）

輸出每檔鏈有多少合約捲入這些不可能的報價，以及「把這些合約拿掉之後」同一套選取規則的最佳收益率差多少。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-data-correctness/quote_sanity.py
"""
from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path

from option_chaser import filters
from option_chaser.data.snapshot import snapshot_from_dict

HERE = Path(__file__).parent
OUT = HERE / "quote-sanity.json"
TOL = 0.05                                   # 一個最小跳動單位的容忍


def violations(contracts, spot: float) -> tuple[dict[str, set[str]], list[tuple[str, str]]]:
    """回傳（{規則: 捲入的合約代碼}, 互相矛盾的合約配對）。`contracts`＝同一到期日、已通過產品 A／B 層過濾的合約。"""
    out = {k: set() for k in ("A1_ask_below_intrinsic", "A2_bid_above_bound",
                              "A3_cross_strike_inversion", "A4_spread_exceeds_width")}
    pairs: list[tuple[str, str]] = []
    for c in contracts:
        intrinsic = max((spot - c.strike) if c.option_type == "call" else (c.strike - spot), 0.0)
        if c.ask < intrinsic - max(TOL, 0.01 * intrinsic):
            out["A1_ask_below_intrinsic"].add(c.contract_symbol)
        if c.bid > (spot if c.option_type == "call" else c.strike) + TOL:
            out["A2_bid_above_bound"].add(c.contract_symbol)
    for kind in ("call", "put"):
        group = sorted((c for c in contracts if c.option_type == kind), key=lambda c: c.strike)
        for lo, hi in combinations(group, 2):
            if lo.strike == hi.strike:
                continue
            cheap, dear = (lo, hi) if kind == "call" else (hi, lo)   # 理論上 cheap 比 dear 貴
            width = hi.strike - lo.strike
            if cheap.ask < dear.bid - TOL:                           # 買「應該較貴」的還比賣「應該較便宜」的便宜
                out["A3_cross_strike_inversion"].update({cheap.contract_symbol, dear.contract_symbol})
                pairs.append((cheap.contract_symbol, dear.contract_symbol))
            if cheap.bid - dear.ask > width + TOL:
                out["A4_spread_exceeds_width"].update({cheap.contract_symbol, dear.contract_symbol})
                pairs.append((cheap.contract_symbol, dear.contract_symbol))
    return out, pairs


def offenders(contracts, spot: float) -> list[str]:
    """哪些合約的報價是「壞的那一邊」：一對互相矛盾的報價裡看不出誰陳舊，但陳舊的那一張會和**很多**張矛盾。
    貪婪法：反覆拿掉「捲入最多矛盾」的合約，直到整條鏈沒有矛盾——拿掉的就是最小的一組可疑報價。"""
    remaining = list(contracts)
    removed: list[str] = []
    while True:
        v, pairs = violations(remaining, spot)
        singles = v["A1_ask_below_intrinsic"] | v["A2_bid_above_bound"]
        if not pairs and not singles:
            return removed
        count: dict[str, int] = {}
        for a, b in pairs:
            count[a] = count.get(a, 0) + 1
            count[b] = count.get(b, 0) + 1
        for sym in singles:
            count[sym] = count.get(sym, 0) + 1000        # 單張就不可能的，先拿掉
        worst = max(sorted(count), key=lambda k: count[k])
        removed.append(worst)
        remaining = [c for c in remaining if c.contract_symbol != worst]


def best(contracts, target: float, direction: str) -> dict:
    """產品同一套選取（單腿 Ask；價差 買 Ask − 賣 Bid、net_mid > 0、net_worst < 寬度；報酬最高者）。"""
    kind = "call" if direction == "bullish" else "put"
    sign = 1 if kind == "call" else -1
    legs = [c for c in contracts if c.option_type == kind]
    single = (max((((max(sign * (target - c.strike), 0) - c.ask) / c.ask, c) for c in legs),
                  key=lambda x: x[0]) if legs else None)
    spreads = []
    for a, b in combinations(sorted(legs, key=lambda c: c.strike), 2):
        if a.strike == b.strike:
            continue
        lng, sht = (a, b) if kind == "call" else (b, a)
        if not filters.spread_structural_ok(lng, sht):
            continue
        cost = lng.ask - sht.bid
        if cost <= 0:
            continue
        width = abs(sht.strike - lng.strike)
        value = min(max(sign * (target - lng.strike), 0), width)
        spreads.append(((value - cost) / cost, lng, sht, cost))
    top = max(spreads, key=lambda s: s[0]) if spreads else None
    return {"single": ({"return": single[0], "strike": single[1].strike, "ask": single[1].ask}
                       if single and single[0] > 0 else None),
            "spread": ({"return": top[0], "long": top[1].strike, "short": top[2].strike, "cost": round(top[3], 4)}
                       if top and top[0] > 0 else None)}


def main() -> None:
    report = {}
    print(f"{'sym':5} {'expiry':10} {'ok':>4} {'A1':>3} {'A2':>3} {'A3':>3} {'A4':>3} {'susp':>4} {'%':>5}  "
          f"{'best single':>12} {'clean':>7}  {'best spread':>22} {'clean':>22}")
    for path in sorted((HERE / "inputs").glob("*.json")):
        inp = json.loads(path.read_text())
        snap = snapshot_from_dict(inp["snapshot"])
        target, spot = inp["target_price"], snap.spot
        direction = "bullish" if target > spot else "bearish"
        first_day = inp["target_month"] + "-01"
        eligible = [e for e in inp["selected_expiries"] if e >= first_day]
        sym = {"spot": spot, "target": target, "direction": direction, "expiries": {}}
        for expiry in eligible[:1]:                       # 產品選的那一期：不早於目標月份、最接近錨點
            ok = [c for c in snap.contracts if c.expiry == expiry and filters.quote_ok(c) and filters.iv_ok(c)]
            v, _pairs = violations(ok, spot)
            involved = set().union(*v.values())
            bad = set(offenders(ok, spot))
            clean = [c for c in ok if c.contract_symbol not in bad]
            b_all, b_clean = best(ok, target, direction), best(clean, target, direction)
            sym["expiries"][expiry] = {
                "qualified_contracts": len(ok), "violations": {k: sorted(x) for k, x in v.items()},
                "contracts_in_any_violation": len(involved),
                "suspect_contracts": sorted(bad),
                "suspect_quotes": [{"contract": c.contract_symbol, "strike": c.strike, "type": c.option_type,
                                    "bid": c.bid, "ask": c.ask, "last": c.last, "volume": c.volume,
                                    "open_interest": c.open_interest,
                                    "intrinsic": round(max((spot - c.strike) if c.option_type == "call"
                                                           else (c.strike - spot), 0.0), 2)}
                                   for c in ok if c.contract_symbol in bad],
                "share_suspect": round(len(bad) / len(ok), 4) if ok else None,
                "best_with_all_quotes": b_all, "best_without_impossible_quotes": b_clean}

            def fmt_single(b):
                return "—" if not b["single"] else f"{b['single']['return'] * 100:6.1f}%"

            def fmt_spread(b):
                s = b["spread"]
                return "—" if not s else f"{s['long']:g}/{s['short']:g} {s['return'] * 100:7.1f}%"

            print(f"{inp['symbol']:5} {expiry} {len(ok):4} {len(v['A1_ask_below_intrinsic']):3} "
                  f"{len(v['A2_bid_above_bound']):3} {len(v['A3_cross_strike_inversion']):3} "
                  f"{len(v['A4_spread_exceeds_width']):3} {len(bad):4} "
                  f"{(len(bad) / len(ok) * 100 if ok else 0):4.0f}%  {fmt_single(b_all):>12} {fmt_single(b_clean):>7}  "
                  f"{fmt_spread(b_all):>22} {fmt_spread(b_clean):>22}")
        report[inp["symbol"]] = sym
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
