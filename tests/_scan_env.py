"""V3.1-T8（#425）：手動全量掃描測試的共用環境（記憶體後端、零網路）。

`Env` 把鏈抓取（`spy.chain`）、分析師資料抓取（`spy.analyst`）與引擎呼叫（`spy.install_engine`）
都計數，時鐘（`now`）與「程式測得 CPU」（`cpu`，每次抓鏈加 `cpu_per_fetch`）都可控——預算耗盡、
中斷與續跑因此是決定性的，不靠真實時間。
"""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from api_app import consensus_cache
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import load_long_dated
from tests._role_session import grant_role
from tests._spy import Spy
from tests._universe import set_custom_universe, set_watchlist

BASE_ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
# 分析師資料 fixture 的代號是 AAA…GGG（不在 S&P 500，所以不會是「系統推薦」）。掃描測試要有「系統
# 推薦」的股票，所以把它們改名成真的 S&P 500 代號：AAA／EEE 形狀的（共識通過系統預設門檻）就是系統推薦。
# （原 GGG 是「上游回錯誤」的資料，預設不放進來，需要的測試自己用 `analyst_fixture_with_errors`。）
RENAME = {"AAA": "AAPL", "BBB": "MSFT", "CCC": "NVDA", "DDD": "AMZN",
          "EEE": "GOOGL", "FFF": "META"}
FIXTURE_SYMBOLS = list(RENAME.values())
RECOMMENDED = ["AAPL", "GOOGL"]                  # 系統預設門檻下入選的（原 AAA、EEE）
SCAN = "/api/opportunity/scan"
BOARD = "/api/opportunity/leaderboard"
START = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)      # 週一盤中


class Who:
    def __init__(self, current="solo"):
        self.current = current

    def __call__(self):
        return self.current


_DIR = Path(tempfile.mkdtemp(prefix="scan-fixtures-"))


def _write_fixture(name: str, errors=()) -> str:
    doc = json.loads(Path(BASE_ANALYST_FIXTURE).read_text(encoding="utf-8"))
    symbols = {RENAME[k]: v for k, v in doc["symbols"].items() if k in RENAME}
    for s in errors:
        symbols[s] = {"error": "模擬更新失敗"}
    path = _DIR / name
    path.write_text(json.dumps({**doc, "symbols": symbols}), encoding="utf-8")
    return str(path)


ANALYST_FIXTURE = _write_fixture("analyst.json")


def analyst_fixture_with_errors(symbols) -> str:
    """分析師資料 fixture 的副本：`symbols` 這幾檔回錯誤（更新失敗）。"""
    return _write_fixture("analyst_errors_" + "_".join(sorted(symbols)) + ".json", symbols)


class Env:
    def __init__(self, *, budget: float | None = None, watch=(), owners=("solo",),
                 analyst_path: str = ANALYST_FIXTURE, cpu_per_fetch: float = 0.0,
                 custom=FIXTURE_SYMBOLS, storage=None, **app_kw):
        # 一天內可以連續掃兩次（每次 ~503 檔分析師資料）：預設上限開大；測上限的測試自己傳。
        policy = app_kw.pop("consensus_refresh_policy", None) or consensus_cache.RefreshPolicy(
            call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000)
        # `storage`（V3.1-T14／#435）：Postgres contract 測試注入真的 Postgres 後端。
        self.storage = storage if storage is not None else MemoryStorage()
        for owner in owners:
            grant_role(self.storage, "superuser", owner_id=owner)
        self.who = Who(owners[0])
        self.cpu = {"t": 0.0}
        self.cpu_per_fetch = cpu_per_fetch
        self.chain = load_long_dated(CHAIN_FIXTURE)
        self.fail: dict[str, Exception] = {}
        self.now = START

        def fetch(symbol):
            self.cpu["t"] += self.cpu_per_fetch
            if symbol in self.fail:
                raise self.fail[symbol]
            return self.chain

        self.spy = Spy(fetch_fn=fetch)
        self.client = TestClient(create_app(
            identity_resolver=self.who, storage=self.storage,
            analyst_source=self.spy.analyst(FixtureAnalystSource(analyst_path)),
            cron_secret="test-secret", fetch=self.spy.fetch,
            rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader,
            consensus_refresh_policy=policy,
            daily_cpu_budget_seconds=budget, clock=lambda: self.now.timestamp(), **app_kw))
        self.client.app.state.job_gate._process_time = lambda: self.cpu["t"]
        for owner in owners:
            set_custom_universe(self.client, list(custom), owner=owner)
            if watch:
                set_watchlist(self.client, list(watch), owner=owner)

    # ---- 動作 ----
    def post(self, body=None):
        return self.client.post(SCAN, json=body if body is not None else {"scope": "all"})

    def state(self):
        return self.client.get(SCAN).json()

    def board(self):
        return self.client.get(BOARD).json()

    def drive(self, body=None, *, max_calls: int = 60) -> list[dict]:
        """前端的續跑迴圈：開（或繼續）一個掃描，依回應一直呼叫到走完或中斷。回傳每次回應。"""
        out: list[dict] = []
        r = self.post(body)
        for _ in range(max_calls):
            data = r.json()
            out.append({"status_code": r.status_code, **data})
            if r.status_code != 200 or data.get("done"):
                break
            scan = data["scan"]
            if scan["status"] != "running" or data.get("stopped_reason"):
                break
            r = self.post({"scan_id": scan["scan_id"]})
        return out

    def fetches(self) -> int:
        return sum(self.spy.counts.chain.values())

    def published(self) -> dict:
        return self.storage.opportunity_analyses()

    def targets(self) -> list[str]:
        """入選名單（掃描的選擇權待辦範圍）：V3.2 逐檔篩選的結果＝非 `filtered` 的掃描項目。"""
        scan = self.storage.open_scan_run() or self.storage.latest_published_scan()
        return [i.symbol for i in self.storage.list_scan_items(scan.scan_id)
                if i.status != "filtered"]
