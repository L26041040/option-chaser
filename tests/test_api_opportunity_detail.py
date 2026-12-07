"""LIVE-T2（#399）：個股共識詳細資料端點 `GET /api/opportunity/consensus-detail/{symbol}`。

- 只限 SU／SA（Normal 403）；只讀全站共識快取，**不打上游**。
- 內容：目前有效集合（券商、原始目標價、發布日、分割換算後的值）、平均／
  標準差／D／自身歷史 midrank 百分位、每月 D 序列與合格點數、不合格原因；
  `gate` 依這位使用者的門檻算，與共識清單同一份。
- 輸入是錄下的真實 Yahoo 回應（`tests/fixtures/yahoo/`，回放、不連外），
  經每日更新 cron 寫進快取——與部署環境同一條路徑、同一組規則。
"""
from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from api_app import main as main_module
from api_app.analyst_source import FixtureAnalystSource, YahooAnalystSource
from api_app.consensus_cache import RefreshPolicy
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser.consensus import ConsensusRules
from option_chaser.data.yahoo_analyst import FIRM_ALIASES
from tests._role_session import grant_role
from tests.test_yahoo_analyst_source import ReplayTransport
from tests._refresh_pass import cron, publish_latest
from tests._universe import set_custom_universe

CRON = {"Authorization": "Bearer test-secret"}
_DEFAULT = {"mode": "default", "provider": None}
DAY = date(2026, 11, 21)


class NoUpstream:
    """快取已寫好之後換上的來源：任何抓取都是錯誤（證明詳細資料不打上游）。"""

    name = "yahoo-udh"
    is_fixture = False

    def fetch(self, symbol, today):
        raise AssertionError(f"detail endpoint hit upstream for {symbol}")


def _client(storage, source, *, role="superuser", owner="solo"):
    if role != "normal":
        grant_role(storage, role, owner_id=owner)
    return TestClient(create_app(
        identity_resolver=lambda: owner, storage=storage, analyst_source=source,
        cron_secret="test-secret", consensus_rules=ConsensusRules(aliases=FIRM_ALIASES),
        consensus_refresh_policy=RefreshPolicy(call_spacing_seconds=0)))


@pytest.fixture
def cached(monkeypatch):
    """NVDA／AAPL／BABA／WDFC／TSM 的真實樣本經每日 cron 寫進快取（評估日 2026-11-21）。"""
    monkeypatch.setattr(main_module, "ny_today", lambda: DAY)
    storage = MemoryStorage()
    client = _client(storage, YahooAnalystSource(transport=ReplayTransport()))
    set_custom_universe(client, ["NVDA", "AAPL", "BABA", "WDFC", "TSM"])
    r = cron(client)
    assert r.status_code == 200, r.text
    publish_latest(storage)          # 排行榜與展開只讀已發布版本：模擬一次掃描發布
    return storage


def _detail(client, symbol):
    r = client.get(f"/api/opportunity/consensus-detail/{symbol}")
    assert r.status_code == 200, r.text
    return r.json()


def test_detail_shows_how_the_consensus_was_computed_from_real_targets(cached):
    body = _detail(_client(cached, NoUpstream()), "NVDA")
    item = body["item"]
    assert item["symbol"] == "NVDA" and item["status"] == "ok"
    assert item["as_of"] == "2026-11-21"
    assert item["n_analysts"] == len(body["effective"]) == 35
    assert body["detail_available"] is True
    # 每位券商一列：原始目標價、發布日、分割換算後的值
    bernstein = next(e for e in body["effective"] if e["firm"] == "Bernstein")
    assert bernstein == {"firm": "Bernstein", "analyst_key": "bernstein",
                         "target_price": 200.0, "adjusted_price": 200.0,
                         "published_on": "2026-11-12", "action": "Lowers",
                         "prior_target": 400.0}
    # 平均／標準差／D／百分位與清單同一份
    listing = next(i for i in _client(cached, NoUpstream())
                   .get("/api/opportunity/consensus").json()["items"]
                   if i["symbol"] == "NVDA")
    assert item == listing


def test_detail_carries_the_monthly_dispersion_series_and_qualified_count(cached):
    body = _detail(_client(cached, NoUpstream()), "NVDA")
    series = body["series"]
    assert len(series) == 60
    assert series[0]["on"] == "2021-11-30" and series[-1]["on"] == "2026-10-30"
    assert body["qualified_points"] == body["item"]["history_points"] == 60
    first = series[0]
    assert set(first) == {"on", "n_analysts", "mean", "stdev", "dispersion",
                          "qualified", "reason"}
    assert first["qualified"] is True and first["reason"] is None
    assert 0 < first["dispersion"] < 1


@pytest.mark.parametrize("symbol, status, reason_codes, n, points", [
    # 低覆蓋股：12 個月內只剩 DA Davidson 一家（2026-07-10，305）
    ("WDFC", "insufficient_analysts",
     ["insufficient_analysts", "stale", "insufficient_history"], 1, 0),
    # ADR：Yahoo 事件史短，合格歷史點只有 10 個
    ("TSM", "insufficient_history", ["insufficient_history"], 9, 10),
])
def test_insufficient_stock_shows_concrete_reasons_and_is_never_selected(
        cached, symbol, status, reason_codes, n, points):
    client = _client(cached, NoUpstream())
    # 門檻放到最寬：資料不足的股票仍不入選
    r = client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"percentile_max": 100, "dispersion_max": 100}})
    assert r.status_code == 200, r.text
    body = _detail(client, symbol)
    item = body["item"]
    assert item["status"] == status
    assert [x.split(":", 1)[0] for x in item["reasons"]] == reason_codes
    assert item["gate"] == {"first": False, "second": False, "selected": False,
                            "reasons": item["reasons"]}
    assert len(body["effective"]) == item["n_analysts"] == n
    assert body["qualified_points"] == points


def test_detail_reads_the_cache_only_and_never_calls_upstream(cached):
    client = _client(cached, NoUpstream())
    for symbol in ("NVDA", "AAPL", "BABA", "ZZZQ"):
        assert client.get(f"/api/opportunity/consensus-detail/{symbol}").status_code == 200


def test_symbol_never_refreshed_says_so_with_no_numbers(cached):
    body = _detail(_client(cached, NoUpstream()), "ZZZQ")
    assert body["item"]["status"] == "no_data"
    assert body["item"]["reasons"] == ["no_data: 尚未更新"]
    assert body["item"]["gate"]["selected"] is False
    assert body["effective"] == [] and body["series"] == []
    assert body["qualified_points"] == 0 and body["detail_available"] is False


def test_lowercase_symbol_is_normalised_and_garbage_is_rejected(cached):
    client = _client(cached, NoUpstream())
    assert _detail(client, "nvda")["item"]["symbol"] == "NVDA"
    assert client.get("/api/opportunity/consensus-detail/%3Cscript%3E").status_code == 400
    assert client.get("/api/opportunity/consensus-detail/" + "A" * 20).status_code == 400


def test_normal_user_is_refused(cached):
    client = _client(cached, NoUpstream(), role="normal", owner="someone-else")
    r = client.get("/api/opportunity/consensus-detail/NVDA")
    assert r.status_code == 403


def test_failed_refresh_without_any_earlier_data_reports_the_source_error(cached):
    # 母體裡的 MSFT 沒有錄製樣本 → 回放 404 → 來源回報失敗、沒有任何 Snapshot
    item = _detail(_client(cached, NoUpstream()), "MSFT")["item"]
    assert item["status"] == "source_error"
    assert item["reasons"][0].startswith("source_error:")


def test_unconfigured_source_says_not_configured():
    client = _client(MemoryStorage(), None)
    body = _detail(client, "NVDA")
    assert body["source"]["configured"] is False
    assert body["message"] == "尚未設定分析師資料來源"
    assert body["item"] is None and body["effective"] == [] and body["series"] == []


def test_fixture_source_detail_is_flagged_as_fixture():
    storage = MemoryStorage()
    client = _client(storage, FixtureAnalystSource("tests/fixtures/analyst_targets_fixture.json"))
    client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom", "custom_symbols": ["AAA"]}})
    cron(client)
    publish_latest(storage)
    body = _detail(client, "AAA")
    assert body["source"] == {"configured": True, "name": "fixture", "is_fixture": True}
    assert body["detail_available"] is True


def test_detail_from_another_day_than_the_snapshot_is_not_shown_as_current(cached):
    """V3.1-T14（#435）起明細依已發布快照的 `snapshot_id` 讀取：那一版沒有明細、或明細的日期對不上
    快照（例如 #435 之前中斷的寫入），都不拿來冒充目前的明細，摘要數字照常。"""
    from dataclasses import replace
    snap = cached.latest_consensus_snapshots(["NVDA"], source="yahoo-udh")["NVDA"]
    newer = replace(snap, snapshot_id="nvda-v2", computed_at="2026-11-21T23:00:00+00:00")
    cached.save_consensus_snapshot(newer)
    cached.publish_consensus({"NVDA": "nvda-v2"}, published_at="2026-11-21T23:00:00+00:00")
    client = _client(cached, NoUpstream())
    body = _detail(client, "NVDA")                    # 這一版沒有明細
    assert body["item"]["snapshot_id"] == "nvda-v2"
    assert body["detail_available"] is False
    assert body["effective"] == [] and body["series"] == []
    assert body["item"]["status"] == "ok"            # 摘要數字照常（來自 Snapshot）
    rec = cached.get_consensus_detail_by_id(snap.snapshot_id)
    cached.save_consensus_detail(replace(rec, as_of="2026-11-20", snapshot_id="nvda-v2"))
    body = _detail(client, "NVDA")                    # 明細日期與快照不同
    assert body["detail_available"] is False and body["effective"] == []


def test_opportunity_detail_sample_matches_the_live_response():
    """`contracts/opportunity_detail_sample.json` 是前端 vitest／e2e 的 mock：
    必須與現在的後端逐欄相同（真實 NVDA 樣本、評估日 2026-11-21）。"""
    import json
    from pathlib import Path

    from scripts.gen_opportunity_detail_sample import build_sample
    sample_path = Path("contracts/opportunity_detail_sample.json")
    assert sample_path.exists(), "請跑 scripts/gen_opportunity_detail_sample.py"
    assert json.loads(sample_path.read_text(encoding="utf-8")) == build_sample(), (
        "scripts/gen_opportunity_detail_sample.py 重產，並確認前端 mock 跟著更新")


def test_daily_refresh_uses_the_fetched_weekly_closes_to_clear_false_split_flags(monkeypatch):
    # AMD Piper Sandler 300 → 600、INTC Evercore ISI 45 → 131：沒有分割，週線
    # 也沒有對應的跳動。每日更新把同一次抓到的收盤交給引擎（不多打上游）。
    monkeypatch.setattr(main_module, "ny_today", lambda: date(2026, 11, 22))
    storage = MemoryStorage()
    transport = ReplayTransport()
    client = _client(storage, YahooAnalystSource(transport=transport))
    r = client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom",
                               "custom_symbols": ["AMD", "INTC"]}})
    assert r.status_code == 200, r.text
    assert cron(client).status_code == 200
    publish_latest(storage)
    assert sum("/chart/AMD" in u for u in transport.calls) == 1     # 不多打上游
    reader = _client(storage, NoUpstream())
    for symbol in ("AMD", "INTC"):
        body = _detail(reader, symbol)
        assert body["item"]["status"] == "ok", body["item"]["gate"]["reasons"]
        assert body["item"]["rules_version"] == "provisional-split-price"
        assert not [p for p in body["series"] if p["reason"] == "split_unresolved"]


# ---------- V2-01（#404）：股權類別代號 ----------

def test_share_class_custom_list_refreshes_from_yahoo_and_detail_accepts_both_spellings(
        monkeypatch):
    """自訂清單存 `BRK-B`、`BF.B` → canonical `BRK.B`／`BF.B`；cron 走真實 Yahoo
    adapter（2026-11-24 錄下的 `BRK-B`／`BF-B` 回應回放）寫進快取；詳細頁用
    `BRK-B` 或 `BRK.B` 查都是同一筆。"""
    monkeypatch.setattr(main_module, "ny_today", lambda: DAY)
    storage = MemoryStorage()
    transport = ReplayTransport()
    client = _client(storage, YahooAnalystSource(transport=transport))
    r = client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom",
                               "custom_symbols": ["BRK-B", "BF.B", "GOOGL"]}})
    assert r.status_code == 200, r.text
    assert r.json()["opportunity_search"]["custom_symbols"] == ["BRK.B", "BF.B", "GOOGL"]
    assert cron(client).status_code == 200
    publish_latest(storage)
    upstream = [u for u in transport.calls if "quoteSummary" in u]
    assert any("/BRK-B?" in u for u in upstream) and any("/BF-B?" in u for u in upstream)
    assert not any("/BRK.B?" in u or "/BF.B?" in u for u in transport.calls)

    reader = _client(storage, NoUpstream())
    for spelling in ("BRK-B", "BRK.B", "brk-b"):
        item = _detail(reader, spelling)["item"]
        assert item["symbol"] == "BRK.B"
        assert item["as_of"] == DAY.isoformat()
        assert item["status"] not in ("no_data", "source_error")
    bf = _detail(reader, "BF-B")
    assert bf["item"]["symbol"] == "BF.B" and bf["effective"]


# ---------- V3.1-T16（#437）：第一層衍生值——同一份已發布快照、同一個 midrank ----------

def test_first_level_values_come_from_the_same_snapshot_and_the_same_midrank(cached):
    from decimal import Decimal

    from option_chaser.consensus import percentile_threshold
    body = _detail(_client(cached, NoUpstream()), "NVDA")
    item = body["item"]
    snap = cached.consensus_snapshots_by_id([item["snapshot_id"]])[item["snapshot_id"]].snapshot
    adjusted = [e["adjusted_price"] for e in body["effective"]]
    assert body["range"] == {"low": float(snap["low"]), "mean": float(snap["mean"]),
                             "high": float(snap["high"])}
    assert body["range"]["low"] == pytest.approx(min(adjusted))
    assert body["range"]["high"] == pytest.approx(max(adjusted))
    as_of = date.fromisoformat(item["as_of"])
    fresh = body["fresh"]
    assert fresh["days"] == 90 and fresh["total"] == item["n_analysts"] == len(body["effective"])
    assert fresh["count"] == sum(
        1 for e in body["effective"]
        if (as_of - date.fromisoformat(e["published_on"])).days <= 90)
    cross = body["cross_check"]
    assert cross["yahoo_mean"] == float(snap["cross_check"]["consensus_mean_from_source"])
    assert cross["yahoo_n"] == snap["cross_check"]["n_from_source"]
    assert cross["ours_mean"] == item["mean"] and cross["ours_n"] == item["n_analysts"]
    assert cross["diff"] == pytest.approx(item["mean"] - cross["yahoo_mean"])
    assert "非獨立第三方驗證" in cross["note"]
    thr = body["pr_threshold"]
    history = [Decimal(d) for _, d in snap["history"]]
    assert thr == percentile_threshold(
        history, Decimal(str(body["thresholds"]["percentile_max"])) / 100)
    # 今天的第一道門檻結果與這條線一致（同一個函式，不是另算一份）。
    d = Decimal(snap["dispersion"])
    if not thr["all_pass"]:
        line = Decimal(str(thr["dispersion"]))
        assert (d <= line if thr["inclusive"] else d < line) == item["gate"]["first"]


@pytest.mark.parametrize("symbol", ["WDFC", "TSM"])
def test_insufficient_history_has_no_pr_line(cached, symbol):
    body = _detail(_client(cached, NoUpstream()), symbol)
    # 有效月份不足 h_min（TSM 只有 10 個月，仍算得出 midrank 但不排序）→ 不畫 PR 門檻線。
    assert body["item"]["history_points"] < body["rules"]["h_min"]
    assert body["pr_threshold"] is None
