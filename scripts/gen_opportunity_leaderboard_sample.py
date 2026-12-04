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
    chain = load_snapshot(str(CHAIN_FIXTURE))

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
        client.put("/api/settings", json={
            "market_data": _DEFAULT, "historical_iv": _DEFAULT,
            "opportunity_search": {"universe_id": "custom",
                                   "custom_symbols": SYMBOLS}}).raise_for_status()
        for symbol in ("DDD", "AAA"):
            client.post("/api/opportunity/watchlist", json={"symbol": symbol}).raise_for_status()
        for _ in range(10):
            body = client.get("/api/cron/consensus-refresh",
                              headers={"Authorization": "Bearer sample"}).json()
            if "option_analysis" in body:
                break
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
