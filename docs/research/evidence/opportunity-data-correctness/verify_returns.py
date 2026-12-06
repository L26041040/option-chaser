#!/usr/bin/env python
"""研究 A：機會排行榜收益率的逐筆獨立驗算（不打上游、不連任何資料庫）。

輸入：`inputs/<SYM>.json`——2026-12-01 美股盤中抓下來的 12 檔**真實 Yahoo 選擇權鏈**與當時的**真實分析師平均目標價**
（`build_inputs.py` 由 WAYFINDER-001 保存的引擎輸入轉出）。

做法：把這些真實輸入餵進 V3.1 的**產品程式本身**（`create_app` → 手動掃描 → 發布 → 排行榜 API → 存成劇本 → 劇本庫刷新），
再用一個**不呼叫引擎任何函式**的簡單算式重算每一筆「最佳策略」：

    單腿：  成本 = 買腿 Ask；      到期價值 = max(±(目標價 − 履約價), 0)
    價差：  成本 = 買腿 Ask − 賣腿 Bid；到期價值 = clamp(±(目標價 − 買腿履約價), 0, 兩腿履約價差)
    報酬率 = (到期價值 − 成本) ÷ 成本；每口金額 = 每股 × 100

比對七層：原始鏈報價 → 引擎輸入（快照）→ 引擎輸出（view）→ 保存的記錄 → 排行榜 API → 前端顯示字串 → 劇本庫同條件分析。

    PYTHONPATH=. .venv/bin/python docs/research/evidence/opportunity-data-correctness/verify_returns.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from api_app import clock, consensus_cache
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser import filters
from option_chaser.data.snapshot import snapshot_from_dict
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._role_session import grant_role
from tests._universe import set_custom_universe

HERE = Path(__file__).parent
INPUTS = HERE / "inputs"
OUT = HERE / "verify-returns.json"
BASE_FIXTURE = Path("tests/fixtures/analyst_targets_fixture.json")
DAY = date(2026, 12, 1)                       # 快照的資料日（美東）
NOW = datetime(2026, 12, 1, 18, 5, tzinfo=timezone.utc)   # 13:05 ET，盤中
FAMILIES = ["single-leg", "vertical-spread"]
SHIFT = (DAY - date(2026, 9, 28)).days        # 測試 fixture 的基準日 → 快照資料日


def freeze_today() -> None:
    """跟測試同一個手法：把 `ny_today()` 固定在快照的資料日，目標月份＝2027-12（與當時相同）。"""
    original = clock.ny_today
    for module in list(sys.modules.values()):
        if getattr(module, "ny_today", None) is original:
            module.ny_today = lambda: DAY


def analyst_fixture(inputs: dict) -> str:
    """分析師資料：沿用測試 fixture「AAA」的形狀（7 家券商、60 個月歷史、通過系統預設門檻），
    把價格等比例縮放到**當時的真實平均目標價**、日期平移到快照資料日。共識的平均值因此等於真實平均。"""
    doc = json.loads(BASE_FIXTURE.read_text(encoding="utf-8"))
    shape = doc["symbols"]["AAA"]
    symbols = {}
    for sym, inp in inputs.items():
        scale = inp["target_price"] / 120.0
        records = [{**r, "target_price": f"{float(r['target_price']) * scale:.8f}",
                    "published_on": (date.fromisoformat(r["published_on"]) + timedelta(days=SHIFT)).isoformat()}
                   for r in shape["records"]]
        symbols[sym] = {**shape, "records": records,
                        "history_from": (date.fromisoformat(shape["history_from"]) + timedelta(days=SHIFT)).isoformat(),
                        "quote": {"price": f"{inp['snapshot']['spot']:.4f}", "at": inp["snapshot"]["fetched_at"]}}
    path = Path(tempfile.mkdtemp(prefix="oc-research-")) / "analyst.json"
    path.write_text(json.dumps({**doc, "symbols": symbols}), encoding="utf-8")
    return str(path)


def leg_quote(snap, expiry: str, leg: dict) -> dict:
    """原始鏈上這一腿的報價（引擎輸入就是它）。"""
    [c] = [c for c in snap.contracts if c.expiry == expiry and c.option_type == leg["option_type"]
           and abs(c.strike - leg["strike"]) < 1e-9]
    mid = (c.bid + c.ask) / 2
    return {"contract": c.contract_symbol, "side": leg["side"], "type": c.option_type, "strike": c.strike,
            "bid": c.bid, "ask": c.ask, "last": c.last, "volume": c.volume, "open_interest": c.open_interest,
            "iv": round(c.implied_volatility, 4) if c.implied_volatility else None,
            "bid_ask_spread_pct_of_mid": round((c.ask - c.bid) / mid * 100, 1) if mid else None}


def independent(row: dict, snap, target: float) -> dict:
    """獨立算式：只用鏈上的 bid／ask 與目標價，不呼叫引擎。"""
    legs = [leg_quote(snap, row["expiry"], leg) for leg in row["legs"]]
    buy = next(l for l in legs if l["side"] == "buy")
    sign = 1 if buy["type"] == "call" else -1
    if len(legs) == 1:
        cost = buy["ask"]
        value = max(sign * (target - buy["strike"]), 0.0)
        cost_mid = (buy["bid"] + buy["ask"]) / 2
        width = None
    else:
        sell = next(l for l in legs if l["side"] == "sell")
        width = abs(sell["strike"] - buy["strike"])
        cost = buy["ask"] - sell["bid"]
        cost_mid = (buy["bid"] + buy["ask"]) / 2 - (sell["bid"] + sell["ask"]) / 2
        value = min(max(sign * (target - buy["strike"]), 0.0), width)
    profit = value - cost
    return {"legs": legs, "width": width, "cost_per_share": round(cost, 6),
            "cost_per_contract": round(cost * 100, 4), "value_at_target_per_share": round(value, 6),
            "profit_per_share": round(profit, 6), "return": profit / cost,
            "cost_mid_per_share": round(cost_mid, 6),
            "return_if_filled_at_mid": (value - cost_mid) / cost_mid if cost_mid > 0 else None}


def stale_flags(snap, expiry: str, legs: list[dict]) -> dict:
    """品質標示（產品只標不刪）：買賣價差寬、與相鄰履約價不一致（疑似陳舊報價）、零成交量。"""
    same = [c for c in snap.contracts if c.expiry == expiry and filters.quote_ok(c) and filters.iv_ok(c)]
    flagged = filters.monotonicity_violations(same)
    return {"monotonicity_violation": [l["contract"] for l in legs if l["contract"] in flagged],
            "zero_volume_legs": [l["contract"] for l in legs if not l["volume"]],
            "wide_legs_over_20pct": [l["contract"] for l in legs
                                     if (l["bid_ask_spread_pct_of_mid"] or 0) > 20]}


def frontend(row: dict) -> dict:
    """前端顯示（`src/scenarios.ts::formatReturn`、`src/contractUnits.ts`）：同一個數字乘 100、四捨五入一位。"""
    return {"return_text": f"{row['target_return'] * 100:.1f}%",
            "cost_per_contract": round(row["entry_cost"] * 100, 2),
            "max_loss_per_contract": row["max_loss_per_contract"]}


def main() -> None:
    inputs = {p.stem: json.loads(p.read_text()) for p in sorted(INPUTS.glob("*.json"))}
    snaps = {s: snapshot_from_dict(i["snapshot"]) for s, i in inputs.items()}
    freeze_today()
    storage = MemoryStorage()
    grant_role(storage, "superuser", owner_id="solo")
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage, fetch=lambda symbol: snaps[symbol],
        analyst_source=FixtureAnalystSource(analyst_fixture(inputs)), cron_secret="x",
        rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader,
        consensus_refresh_policy=consensus_cache.RefreshPolicy(
            call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000),
        daily_cpu_budget_seconds=10_000.0, clock=lambda: NOW.timestamp()))
    set_custom_universe(client, sorted(inputs))

    body = client.post("/api/opportunity/scan", json={"scope": "all"}).json()
    for _ in range(200):
        if body["done"] or body.get("stopped_reason"):
            break
        body = client.post("/api/opportunity/scan", json={"scan_id": body["scan"]["scan_id"]}).json()
    assert body["done"], body
    records = storage.opportunity_analyses()
    board = client.get("/api/opportunity/leaderboard", params={"limit": 50}).json()

    out, mismatches = {}, []
    for symbol, inp in inputs.items():
        snap, target = snaps[symbol], inp["target_price"]
        rec = records.get(symbol)
        entry_out = {"spot": snap.spot, "spot_time": snap.spot_as_of, "fetched_at": snap.fetched_at,
                     "analyst_mean_target_real": target, "target_month": inp["target_month"],
                     "all_expiries": inp["all_expiries"], "selected_expiries": inp["selected_expiries"],
                     "record_status": rec.status if rec else None,
                     "target_used_by_engine": rec.target_price if rec else None,
                     "direction": (rec.result or {}).get("direction") if rec else None,
                     "family_status": (rec.result or {}).get("family_status") if rec else None,
                     "families": {}}
        for family in FAMILIES:
            entries = [e for e in board["picks"]["boards"][family]["entries"] if e["symbol"] == symbol]
            if not entries or entries[0]["best"] is None:
                entry_out["families"][family] = {"best": None,
                                                "status": entries[0]["result_state"] if entries else "not_listed"}
                continue
            api_row = entries[0]["best"]
            stored_row = rec.result["families"][family]["rows"][0]
            detail = client.get(f"/api/opportunity/leaderboard/{symbol}", params={"family": family}).json()
            ind = independent(api_row, snap, rec.target_price)
            # 第 7 層：存成劇本 → 劇本庫手動刷新 → 同一個家族的代表候選
            sid = client.post("/api/scenarios", json=api_row["scenario"]).json()["id"]
            card = client.post(f"/api/scenarios/{sid}/refresh", params={"manual": True}).json()
            rep = card.get("representative_candidate") or {}
            same_candidate = (rep.get("expiry") == api_row["expiry"]
                              and [(l["strike"], l["option_type"]) for l in rep.get("legs", [])]
                              == [(l["strike"], l["option_type"]) for l in api_row["legs"]])
            checks = {
                "stored_equals_api": stored_row == api_row,
                "cost_matches": abs(ind["cost_per_share"] - api_row["entry_cost"]) < 1e-9,
                "return_matches": abs(ind["return"] - api_row["target_return"]) < 1e-9,
                "max_loss_is_cost_x100": abs(api_row["max_loss_per_contract"] - ind["cost_per_contract"]) < 1e-6,
                "expiry_not_before_target_month": api_row["expiry"] >= inp["target_month"] + "-01",
                "scenario_same_candidate": same_candidate,
                "scenario_same_return": (abs((rep.get("baseline_return") or 0) - api_row["target_return"]) < 1e-9
                                         if same_candidate else None),
            }
            for name in ("stored_equals_api", "cost_matches", "return_matches", "max_loss_is_cost_x100",
                         "expiry_not_before_target_month"):
                if not checks[name]:
                    mismatches.append((symbol, family, name))
            entry_out["families"][family] = {
                "subtype": api_row["subtype"], "expiry": api_row["expiry"],
                "buffer_days": api_row["buffer_days"], "kept": entries[0]["kept"],
                "engine_and_api": {"entry_cost": api_row["entry_cost"], "target_return": api_row["target_return"],
                                   "max_loss_per_contract": api_row["max_loss_per_contract"],
                                   "breakeven": api_row["breakeven"]},
                "independent": ind, "frontend": frontend(api_row),
                "quality_flags": stale_flags(snap, api_row["expiry"], ind["legs"]),
                "top_rows_returns": [round(r["target_return"], 4) for r in detail["rows"]],
                "top_rows_costs": [r["entry_cost"] for r in detail["rows"]],
                "scenario_library": {"expiry": rep.get("expiry"), "legs": rep.get("legs"),
                                     "baseline_return": rep.get("baseline_return")},
                "checks": checks,
            }
        out[symbol] = entry_out
    OUT.write_text(json.dumps({"data_day": DAY.isoformat(), "note": "real Yahoo chains 2026-12-01 market hours; "
                               "real analyst mean targets; product code V3.1", "mismatches": mismatches,
                               "symbols": out}, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"{'sym':5} {'family':16} {'subtype':17} {'expiry':10} {'legs':24} {'cost':>7} {'value':>7} "
          f"{'ret(engine)':>11} {'ret(indep)':>10} {'ret@mid':>8} {'top10 rets':30} flags")
    for symbol, e in out.items():
        for family, f in e["families"].items():
            if f.get("best", "x") is None:
                print(f"{symbol:5} {family:16} — {f['status']}")
                continue
            ind = f["independent"]
            legs = " / ".join(f"{l['side'][0].upper()}{l['strike']:g}{l['type'][0].upper()}" for l in ind["legs"])
            flags = ",".join(k for k, v in f["quality_flags"].items() if v)
            mid = ind["return_if_filled_at_mid"]
            print(f"{symbol:5} {family:16} {f['subtype']:17} {f['expiry']} {legs:24} {ind['cost_per_share']:7.2f} "
                  f"{ind['value_at_target_per_share']:7.2f} {f['engine_and_api']['target_return'] * 100:10.1f}% "
                  f"{ind['return'] * 100:9.1f}% {(mid or 0) * 100:7.1f}% "
                  f"{str([round(x * 100) for x in f['top_rows_returns'][:6]]):30} {flags}")
    print("mismatches:", mismatches or "none")


if __name__ == "__main__":
    main()
