"""重產機會頁排行榜的契約樣本 `contracts/opportunity_leaderboard_sample.json`
（V3-04／#413）。

一次真實 `GET /api/opportunity/leaderboard` 的完整回應：記憶體 storage、
**測試資料來源**（`FixtureAnalystSource`，ticker AAA…GGG）、掃描範圍設成自訂
清單、「我的關注」加 DDD（沒過門檻）與 AAA（同時在推薦裡）；跑排程直到背景
分析做完。選擇權鏈用固定 fixture，EEE 模擬抓鏈失敗——樣本因此同時有已完成、
失敗、跨區標示。評估日與時間都固定。

**不連任何資料庫、不打任何外部網路**。後端測試逐欄比對；前端 vitest／e2e 的
mock 直接載入這份樣本。

    PYTHONPATH=. .venv/bin/python scripts/gen_opportunity_leaderboard_sample.py
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from api_app import main as main_module
from api_app.analyst_source import FixtureAnalystSource
from api_app.storage.memory import MemoryStorage
from option_chaser.data.snapshot import load_snapshot
from option_chaser.models import FetchError
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import load_long_dated
from tests._universe import set_custom_universe

ANALYST_FIXTURE = Path("tests/fixtures/analyst_targets_fixture.json")
CHAIN_FIXTURE = Path("tests/fixtures/xyz_v7_butterfly_moderate.json")
OUT = Path("contracts/opportunity_leaderboard_sample.json")
DETAIL_OUT = Path("contracts/opportunity_leaderboard_detail_sample.json")
AS_OF = date(2026, 9, 28)
NOW = datetime(2026, 9, 28, 16, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-09-28T16:00:00Z"
SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
_DEFAULT = {"mode": "default", "provider": None}


def build_samples() -> tuple[dict, dict]:
    from tests._role_session import grant_role
    storage = MemoryStorage()
    grant_role(storage, "superuser", owner_id="solo")
    chain = load_long_dated(str(CHAIN_FIXTURE))   # 到期日搬到遠期：最佳策略到期日不得早於目標月份（#424）

    def fetch(symbol: str):
        if symbol == "EEE":
            raise FetchError("測試資料模擬上游失敗")
        return chain

    saved = (main_module.ny_today, main_module.now_utc_iso)
    main_module.ny_today = lambda: AS_OF
    main_module.now_utc_iso = lambda: NOW_ISO
    try:
        client = TestClient(main_module.create_app(
            identity_resolver=lambda: "solo", storage=storage, fetch=fetch,
            rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader,
            analyst_source=FixtureAnalystSource(ANALYST_FIXTURE),
            cron_secret="sample", clock=lambda: NOW.timestamp()))
        set_custom_universe(client, SYMBOLS)   # 直接寫 storage：PUT 新增代號會補齊（#430）
        for symbol in ("DDD", "AAA"):
            client.post("/api/opportunity/watchlist", json={"symbol": symbol}).raise_for_status()
        for _ in range(10):
            body = client.app.state.refresh_pass()   # 內部 seam（沒有排程路由）
            if "option_analysis" in body:
                break
        from tests._refresh_pass import publish_latest
        publish_latest(storage)              # 排行榜只讀已發布版本：模擬一次掃描發布（含分析失敗的那一檔）
        board = client.get("/api/opportunity/leaderboard")
        board.raise_for_status()
        detail = client.get("/api/opportunity/leaderboard/AAA", params={"family": "vertical-spread"})
        detail.raise_for_status()
        return board.json(), detail.json()
    finally:
        main_module.ny_today, main_module.now_utc_iso = saved


def main() -> None:
    board, detail = build_samples()
    OUT.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    DETAIL_OUT.write_text(json.dumps(detail, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    print(f"wrote {OUT} and {DETAIL_OUT}")


if __name__ == "__main__":
    main()
