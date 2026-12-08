"""V3.1-T8（#425）驗收 15：容量與完成率的現實檢查。

43 檔系統推薦＋30 檔一般關注，每檔選擇權分析約 1.6 秒程式 CPU（研究實測平均 1.59 秒）：在每日 300 秒內
全部做完，選擇權有效分析完成率 100%（≥ 95%）；加上 5 檔 AMD 等級大型股（每檔 55 秒）時，掃描因每日預算
中斷、剩餘留在待辦，**分母不縮小**；換日後手動繼續能做完，已完成的結果沒有遺失。
"""
import json
from datetime import date
from pathlib import Path

import api_app.main as main_module
from api_app.search_universe import SP500_SYMBOLS
from tests._scan_env import _DIR, BASE_ANALYST_FIXTURE, Env

REC = list(SP500_SYMBOLS[:43])                 # 系統推薦（共識通過系統預設門檻）
WATCHERS = list(SP500_SYMBOLS[43:73])          # 一般關注（有平均目標價，但沒過推薦門檻）
NORMAL_CPU, HEAVY_CPU = 1.6, 55.0


def _scaled_fixture() -> str:
    doc = json.loads(Path(BASE_ANALYST_FIXTURE).read_text(encoding="utf-8"))
    recommended, ordinary = doc["symbols"]["AAA"], doc["symbols"]["BBB"]
    symbols = {**{s: recommended for s in REC}, **{s: ordinary for s in WATCHERS}}
    path = _DIR / "analyst_scaled.json"
    path.write_text(json.dumps({**doc, "symbols": symbols}), encoding="utf-8")
    return str(path)


def _env(heavy=()):
    env = Env(budget=300.0, watch=WATCHERS, custom=REC[:1], analyst_path=_scaled_fixture())

    def fetch(symbol):
        env.cpu["t"] += HEAVY_CPU if symbol in heavy else NORMAL_CPU
        return env.chain

    env.spy._fetch_fn = fetch
    return env


def test_43_recommended_plus_30_watched_all_finish_within_the_daily_budget():
    env = _env()
    final = env.drive(max_calls=200)[-1]
    scan = final["scan"]
    assert scan["status"] == "complete" and final["done"] is True, scan
    options = scan["metrics"]["options"]
    assert options["population"] == 43                         # 推薦母體＝凍結名單中通過系統門檻的全部
    assert options["rate"] >= 0.95 and options["rate"] == 1.0   # 目標 100%
    assert set(env.targets()) == set(REC) | set(WATCHERS)
    used = env.client.get("/api/opportunity/scan").json()["budget"]["used"]
    assert used <= 300.0                                        # 在每日預算內做完（73 × 1.6 ≈ 117 秒）


def test_five_amd_class_stocks_interrupt_the_scan_keep_the_rest_pending_and_never_shrink_the_denominator(
        monkeypatch):
    heavy = set(REC[:5])
    env = _env(heavy=heavy)
    rs = env.drive(max_calls=200)
    last = rs[-1]
    scan = last["scan"]
    assert scan["status"] == "interrupted" and scan["interrupt"]["reason"] == "daily_cpu", scan
    options = scan["metrics"]["options"]
    assert options["population"] == 43                          # 母體不因中斷縮小
    assert options["rate"] < 1.0 and options["pending"] > 0     # 剩餘留在待辦，沒有被丟棄
    # V3.2（逐檔發布）：中斷時已完成的每一檔都已經發布、還在待辦的一檔都沒有發布（不是「中斷就全不發布」）。
    finished = {i.symbol for i in env.storage.list_scan_items(scan["scan_id"]) if i.status == "done"}
    assert finished and set(env.published()) == finished
    assert scan["published"]["strategies"] <= len(finished)

    # 換日後手動繼續：同一個掃描、做完剩下的，最後全部都在。
    monkeypatch.setattr(main_module, "ny_today", lambda: date(2026, 9, 29))
    env.cpu["t"] = 0.0
    final = env.drive({"scan_id": scan["scan_id"]}, max_calls=200)[-1]
    assert final["scan"]["scan_id"] == scan["scan_id"] and final["scan"]["status"] == "complete", final
    assert set(env.published()) >= set(REC) | set(WATCHERS)
