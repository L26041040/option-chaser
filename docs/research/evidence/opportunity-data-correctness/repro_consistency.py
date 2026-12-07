"""研究 B：掃描一致性（B1）與逾時覆蓋舊結果（B2）的可重現測試（記憶體後端、零網路；不改任何產品程式）。

**這些測試在「缺陷存在」時通過**——每個測試的斷言就是缺陷本身的行為；修好之後它們應該失敗（屆時改寫成正向測試）。

    PYTHONPATH=. .venv/bin/python -m pytest -q -p no:cacheprovider \
        docs/research/evidence/opportunity-data-correctness/repro_consistency.py -s
"""
from __future__ import annotations

import copy
import json
import time

from fastapi.testclient import TestClient

import option_chaser.service as service
from api_app import consensus_cache
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import load_long_dated
from tests._role_session import grant_role
from tests._scan_env import ANALYST_FIXTURE, CHAIN_FIXTURE, FIXTURE_SYMBOLS
from tests._universe import set_custom_universe

import sys

import pytest

from api_app import clock
from tests._frozen_clock import FROZEN_NY_TODAY

_REAL_NY_TODAY = clock.ny_today


@pytest.fixture(autouse=True)
def _freeze_ny_today(monkeypatch):
    """與 `tests/conftest.py` 同一個手法：測試 fixture 的日期以 2026-09-28 為基準。"""
    for module in list(sys.modules.values()):
        if getattr(module, "ny_today", None) is _REAL_NY_TODAY:
            monkeypatch.setattr(module, "ny_today", lambda: FROZEN_NY_TODAY)


SCAN, BOARD = "/api/opportunity/scan", "/api/opportunity/leaderboard"


class World:
    def __init__(self):
        self.storage = MemoryStorage()
        grant_role(self.storage, "superuser", owner_id="solo")
        self.source = FixtureAnalystSource(ANALYST_FIXTURE)
        self.chain = load_long_dated(CHAIN_FIXTURE)
        self.client = TestClient(create_app(
            identity_resolver=lambda: "solo", storage=self.storage, analyst_source=self.source,
            cron_secret="x", fetch=lambda symbol: self.chain, rate_loader=_sample_rate_loader,
            dividend_loader=_sample_dividend_loader,
            consensus_refresh_policy=consensus_cache.RefreshPolicy(
                call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000),
            daily_cpu_budget_seconds=10_000.0))            # 時鐘用真實時間（與正式環境一致）
        set_custom_universe(self.client, list(FIXTURE_SYMBOLS))

    def step(self, body):
        return self.client.post(SCAN, json=body).json()

    def scan_to_end(self):
        r = self.step({"scope": "all"})
        while not r["done"] and not r.get("stopped_reason"):
            r = self.step({"scan_id": r["scan"]["scan_id"]})
        assert r["done"], r
        return r

    def board(self):
        return self.client.get(BOARD).json()

    def entry(self, symbol, family="single-leg"):
        return next(e for e in self.board()["picks"]["boards"][family]["entries"] if e["symbol"] == symbol)

    def raise_targets(self, symbol, factor):
        """上游的分析師資料變了：這檔每一筆目標價 ×factor（分歧率不變，平均目標價 ×factor）。"""
        entry = self.source._symbols[symbol]
        entry["records"] = [{**r, "target_price": f"{float(r['target_price']) * factor:.4f}"}
                            for r in entry["records"]]

    def break_consensus(self, symbol):
        """上游的分析師資料變了：這檔有一家券商把目標價喊到 5 倍 → 分歧率超過門檻、不再是系統推薦。"""
        entry = self.source._symbols[symbol]
        records = copy.deepcopy(entry["records"])
        records[-1]["target_price"] = f"{float(records[-1]['target_price']) * 5:.2f}"
        entry["records"] = records


# ---------- B1：掃描期間混用新舊資料 ----------

def test_B1_mid_scan_the_leaderboard_already_shows_the_new_consensus_next_to_the_old_strategies():
    w = World()
    w.scan_to_end()
    before = w.entry("AAPL")
    old_mean, old_return = before["consensus"]["mean"], before["best"]["target_return"]
    assert before["status"] == "done"

    w.raise_targets("AAPL", 1.25)                       # 上游目標價調高 25%
    time.sleep(1.1)
    first = w.step({"scope": "all"})                    # 第二次掃描：這一批只做完「更新分析師資料」＋凍結名單
    assert first["scan"]["status"] == "running" and first["scan"]["published_at"] is None
    assert first["scan"]["step"] == "options"           # 選擇權一檔都還沒算

    mid = w.entry("AAPL")
    # 缺陷：掃描還沒發布，排行榜的共識已經是新的……
    assert mid["consensus"]["mean"] == old_mean * 1.25
    # ……但策略與收益率仍是上一輪用舊目標價算的（同一列兩種版本）
    assert mid["best"]["target_return"] == old_return
    assert mid["best"]["consensus"]["mean"] == old_mean
    # 這一列的狀態也在發布前就變了（已完成 → 待重新分析）
    assert mid["status"] == "needs_reanalysis"
    print("\nB1a  mid-scan AAPL: consensus.mean", old_mean, "→", mid["consensus"]["mean"],
          "| best.target_return still", round(old_return, 4), "| status", before["status"], "→", mid["status"])


def test_B1_mid_scan_the_recommended_membership_changes_before_anything_is_published():
    w = World()
    w.scan_to_end()
    before = w.board()
    assert "GOOGL" in before["picks"]["symbols"]

    w.break_consensus("GOOGL")
    time.sleep(1.1)
    first = w.step({"scope": "all"})
    assert first["scan"]["published_at"] is None
    mid = w.board()
    # 缺陷：發布之前，系統推薦的成員就少了一檔（排行榜在掃描中提前改變）
    assert "GOOGL" not in mid["picks"]["symbols"]
    assert mid["scan"]["scan_id"] != first["scan"]["scan_id"]      # 頂端標示仍是上一輪的發布
    print("\nB1b  picks before:", before["picks"]["symbols"], "| mid-scan (unpublished):", mid["picks"]["symbols"])


def test_B1_the_strategy_keeps_the_frozen_target_while_the_row_shows_a_later_consensus():
    """凍結名單存的是凍結當下的平均目標價；之後共識再變（例如另一位管理者按了「更新分析師資料」），
    策略照凍結值算，但排行榜顯示最新共識——發布後同一列仍是兩個版本。"""
    w = World()
    first = w.step({"scope": "all"})                    # 分析師資料＋凍結
    frozen = {e["symbol"]: e["mean"] for e in w.storage.get_scan_run(first["scan"]["scan_id"]).frozen_scope}
    w.raise_targets("AAPL", 1.25)
    time.sleep(1.1)
    upd = w.client.post("/api/opportunity/consensus/update", json={})    # 另一次手動「更新分析師資料（全部）」
    assert upd.status_code == 200, upd.text
    while upd.json().get("remaining"):
        upd = w.client.post("/api/opportunity/consensus/update", json={"since": upd.json().get("run_since")})
    body = first
    while not body["done"] and not body.get("stopped_reason"):
        body = w.step({"scan_id": body["scan"]["scan_id"]})
    assert body["done"]
    row = w.entry("AAPL")
    rec = w.storage.opportunity_analyses()["AAPL"]
    assert rec.target_price == frozen["AAPL"]                       # 策略用的是凍結的舊目標價
    assert row["consensus"]["mean"] == frozen["AAPL"] * 1.25        # 列上顯示的是新的共識
    assert row["status"] == "needs_reanalysis"                      # 剛發布就是「待重新分析」
    print("\nB1c  published AAPL: strategy target", rec.target_price, "| displayed consensus", row["consensus"]["mean"],
          "| status right after publish:", row["status"])


def test_B1_publish_is_not_atomic_a_reader_between_two_saves_sees_a_mixed_version():
    w = World()
    w.scan_to_end()
    old = {s: r.computed_at for s, r in w.storage.opportunity_analyses().items()}
    w.raise_targets("AAPL", 1.25)
    w.raise_targets("GOOGL", 1.25)
    seen = []
    real_save = w.storage.save_opportunity_analysis

    def spying_save(record):
        real_save(record)
        board = w.board()                                # 另一個請求在兩次寫入之間讀排行榜
        seen.append({e["symbol"]: e["computed_at"] for e in board["picks"]["boards"]["single-leg"]["entries"]})

    w.storage.save_opportunity_analysis = spying_save
    time.sleep(1.1)                                      # 讓第二輪的時間戳與第一輪不同
    w.scan_to_end()
    mixed = [s for s in seen if len({(v == old.get(k)) for k, v in s.items() if k in old}) > 1]
    # 缺陷：發布是逐檔寫入，中途讀到的排行榜同時有「新一輪」與「上一輪」的結果
    assert mixed, seen
    print("\nB1d  reads during publish that mixed old and new results:", len(mixed), "of", len(seen))


# ---------- B2：逾時覆蓋舊結果 ----------

def test_B2_a_timed_out_rescan_replaces_the_previous_valid_result(monkeypatch):
    w = World()
    w.scan_to_end()
    before = w.storage.opportunity_analyses()["AAPL"]
    old_entry = w.entry("AAPL")
    assert before.status == "done" and before.result["families"]["single-leg"]["rows"]

    real = service.run_with_snapshot

    def always_times_out(request, snap, *args, **kwargs):
        kwargs["deadline_seconds"] = 0.0                # 引擎安全上限立刻到：每個策略都標 timed_out
        return real(request, snap, *args, **kwargs)

    monkeypatch.setattr(service, "run_with_snapshot", always_times_out)
    time.sleep(1.1)
    final = w.scan_to_end()
    after = w.storage.opportunity_analyses()["AAPL"]
    new_entry = w.entry("AAPL")
    # 缺陷：上一份有效結果被這次「沒算完」的結果整份取代
    assert after.result["families"] == {}                            # 舊策略不見了
    assert new_entry["best"] is None and old_entry["best"] is not None   # 舊收益率不見了
    assert after.computed_at != before.computed_at                   # 舊的分析完成時間被覆蓋
    assert after.chain_as_of != before.chain_as_of or after.computed_at != before.computed_at
    assert new_entry["last_attempt"] is None                         # 也沒有「最近嘗試逾時」的紀錄
    assert new_entry["family_status"]["code"] == "timed_out"         # 畫面只剩「計算逾時」
    assert final["scan"]["metrics"]["options"]["valid"] == 0         # 完成率正確地不把它算有效……
    print("\nB2   AAPL before:", before.status, "rows", len(before.result["families"]["single-leg"]["rows"]),
          "computed_at", before.computed_at, "| after timed-out rescan: families", after.result["families"],
          "computed_at", after.computed_at, "status", after.status, "| last_attempt", new_entry["last_attempt"])
