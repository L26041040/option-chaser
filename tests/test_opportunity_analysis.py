"""選擇權背景分析（V3-03／#412）。

釘住（#412 票面＋規格修訂）：
- 分析師資料這一輪沒事做時，同一個排程接著算選擇權；結果存起來，頁面直接讀。
- 系統推薦（預設門檻）、我的關注（不受門檻）、個人門檻（有額度）三組。
- 同一交易日、同一平均目標價不重算（上游 0 次）；目標價變了或換交易日就過期重算。
- 新關注、從沒算過的先算；失敗冷卻重試、用完等下一個交易日；每日上限。
- 存下的代表策略與手動搜尋對同一份資料的結果逐欄相同。
- 六種狀態。
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api_app import opportunity_analysis as oa
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage import OpportunityAnalysisRecord
from api_app.storage.memory import MemoryStorage
from option_chaser.data.snapshot import load_snapshot
from option_chaser.models import FetchError
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._role_session import grant_role

ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
FIXTURE_SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
CRON = {"Authorization": "Bearer test-secret"}
_DEFAULT = {"mode": "default", "provider": None}
TD = "2026-09-28"
NOW = "2026-09-28T15:00:00Z"


# ---------- 純函式 ----------

def _rec(symbol, **kw):
    base = dict(symbol=symbol, status=oa.DONE, attempted_day=TD, attempted_at=NOW,
                computed_at=NOW, trading_day=TD, target_price=100.0)
    base.update(kw)
    return OpportunityAnalysisRecord(**base)


def test_fresh_only_on_the_same_trading_day_with_the_same_mean():
    assert oa.is_fresh(_rec("A"), 100.0, TD)
    assert not oa.is_fresh(_rec("A"), 101.0, TD)                  # 目標價變了
    assert not oa.is_fresh(_rec("A"), 100.0, "2026-09-29")        # 換交易日
    assert not oa.is_fresh(None, 100.0, TD)


def test_plan_orders_new_watch_then_never_computed_then_oldest():
    records = {"OLD": _rec("OLD", trading_day="2026-09-20", computed_at="2026-09-20T15:00:00Z"),
               "NEWER": _rec("NEWER", trading_day="2026-09-25", computed_at="2026-09-25T15:00:00Z")}
    means = {s: 100.0 for s in ("OLD", "NEWER", "NEVER", "WATCH", "FRESH")}
    records["FRESH"] = _rec("FRESH")
    out = oa.plan(recommended=["OLD", "NEWER", "NEVER", "FRESH"],
                  watched={"WATCH": "2026-09-28T01:00:00Z"}, personal=[],
                  means=means, records=records, trading_day=TD, now_iso=NOW)
    assert out == [("WATCH", "watched"), ("NEVER", "recommended"),
                   ("OLD", "recommended"), ("NEWER", "recommended")]


def test_plan_respects_the_daily_cap_and_the_personal_cap():
    policy = oa.AnalysisPolicy(daily_cap=5, personal_daily_cap=2)
    records = {"DONE1": _rec("DONE1", attempts=2),
               "P0": _rec("P0", trading_day="2026-09-27", attempted_day="2026-09-27")}
    means = {s: 100.0 for s in ("R1", "R2", "P1", "P2", "P3", "P0", "DONE1")}
    out = oa.plan(recommended=["R1", "R2"], watched={}, personal=["P1", "P2", "P3", "R1"],
                  means=means, records=records, trading_day=TD, now_iso=NOW, policy=policy)
    # 今天已用 2 次 → 剩 3；個人門檻每天最多 2 檔（P0 今天沒算過，不佔額度）。
    # 推薦先、個人門檻後。
    assert out == [("R1", "recommended"), ("R2", "recommended"), ("P1", "personal")]


def test_no_mean_is_never_planned_and_shows_unavailable():
    assert oa.plan(recommended=["X"], watched={}, personal=[], means={"X": None},
                   records={}, trading_day=TD, now_iso=NOW) == []
    assert oa.display_status(None, None, TD, NOW) == oa.STATUS_UNAVAILABLE


def test_failures_cool_down_retry_and_stop_for_the_day():
    policy = oa.AnalysisPolicy(max_retries=1, retry_cooldown_seconds=900)
    now = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
    first = oa.failure_record(None, symbol="X", trading_day=TD, now=now,
                              error="抓取失敗", policy=policy)
    assert first.attempts == 1 and first.next_retry_at == "2026-09-28T15:15:00Z"
    assert not oa.is_due(first, 100.0, TD, "2026-09-28T15:10:00Z", policy)   # 冷卻中
    assert oa.display_status(first, 100.0, TD, "2026-09-28T15:10:00Z", policy) == oa.STATUS_FAILED
    assert oa.is_due(first, 100.0, TD, "2026-09-28T15:16:00Z", policy)
    second = oa.failure_record(first, symbol="X", trading_day=TD, now=now, error="抓取失敗",
                               policy=policy)
    assert second.attempts == 2 and second.next_retry_at is None           # 用完
    assert not oa.is_due(second, 100.0, TD, "2026-09-28T23:00:00Z", policy)
    assert oa.is_due(second, 100.0, "2026-09-29", "2026-09-29T15:00:00Z", policy)  # 下一個交易日


def test_a_failure_keeps_the_previous_result_and_it_shows_as_stale_once_retryable():
    prev = _rec("X", trading_day="2026-09-25", result={"families": {"butterfly": {}}})
    now = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
    failed = oa.failure_record(prev, symbol="X", trading_day=TD, now=now, error="e")
    assert failed.result == prev.result and failed.computed_at == prev.computed_at
    assert oa.display_status(failed, 100.0, TD, "2026-09-28T16:00:00Z") == oa.STATUS_STALE


def test_six_statuses():
    assert oa.display_status(_rec("A"), 100.0, TD, NOW) == oa.STATUS_DONE
    assert oa.display_status(_rec("A", status=oa.NO_CANDIDATES), 100.0, TD, NOW) \
        == oa.STATUS_NO_CANDIDATES
    assert oa.display_status(None, 100.0, TD, NOW) == oa.STATUS_QUEUED
    assert oa.display_status(_rec("A", trading_day="2026-09-25"), 100.0, TD, NOW) \
        == oa.STATUS_STALE
    assert oa.display_status(None, None, TD, NOW) == oa.STATUS_UNAVAILABLE


# ---------- 整合：同一個排程、真的引擎 ----------

class CountingFetch:
    def __init__(self, fail=()):
        self.snap = load_snapshot(CHAIN_FIXTURE)
        self.calls: list[str] = []
        self.fail = set(fail)

    def __call__(self, symbol):
        self.calls.append(symbol)
        if symbol in self.fail:
            raise FetchError(f"{symbol} 抓取失敗（測試）")
        return self.snap


def _app(storage=None, *, fetch=None, policy=None, owners=("solo",), **kw):
    storage = storage or MemoryStorage()
    for owner in owners:
        grant_role(storage, "superuser", owner_id=owner)
    fetch = fetch or CountingFetch()
    kw.setdefault("rate_loader", _sample_rate_loader)
    kw.setdefault("dividend_loader", _sample_dividend_loader)
    if policy is not None:
        kw["opportunity_analysis_policy"] = policy
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        analyst_source=FixtureAnalystSource(ANALYST_FIXTURE), cron_secret="test-secret",
        fetch=fetch, **kw))
    return client, storage, fetch


def _custom_universe(client, symbols=FIXTURE_SYMBOLS, **extra):
    r = client.put("/api/settings", json={
        "market_data": _DEFAULT, "historical_iv": _DEFAULT,
        "opportunity_search": {"universe_id": "custom", "custom_symbols": symbols, **extra}})
    assert r.status_code == 200, r.text


def _cron(client):
    r = client.get("/api/cron/consensus-refresh", headers=CRON)
    assert r.status_code == 200, r.text
    return r.json()


def _until_analysis(client, rounds=10):
    for _ in range(rounds):
        body = _cron(client)
        if "option_analysis" in body:
            return body
    raise AssertionError("排程一直沒進到選擇權分析")


def test_the_cron_analyzes_after_the_analyst_pass_and_stores_per_family_rows():
    client, storage, fetch = _app()
    _custom_universe(client)
    body = _until_analysis(client)
    analysis = body["option_analysis"]
    # 預設門檻下自訂清單入選 AAA、EEE（個人門檻＝預設 → 算在個人組，額度內）。
    assert sorted(p["symbol"] for p in analysis["processed"]) == ["AAA", "EEE"]
    rec = storage.opportunity_analyses()["AAA"]
    assert rec.status == oa.DONE and rec.trading_day and rec.target_price
    families = rec.result["families"]
    # V3.1（#421）：Butterfly 全站停用——背景分析只算啟用的兩個 family。
    assert set(families) == {"single-leg", "vertical-spread"}
    for fam in families.values():
        returns = [r["target_return"] for r in fam["rows"]]
        assert returns == sorted(returns, reverse=True)      # 報酬由高到低
        assert fam["kept"] >= len(fam["rows"]) >= 1
    assert rec.elapsed_seconds is not None and rec.cpu_seconds is not None
    # 報價日期＝這份報價抓取的時間（展開明細的「報價日期」；本機真實資料實測時
    # 曾因讀錯欄位而一律空白）。
    assert rec.chain_as_of == fetch.snap.fetched_at and rec.chain_source


def test_stored_representatives_equal_the_manual_search_field_by_field():
    client, storage, _ = _app()
    _custom_universe(client)
    _until_analysis(client)
    stored = storage.opportunity_analyses()["AAA"].result["families"]
    search = client.post("/api/opportunity/search", json={"symbols": ["AAA"]}).json()
    for row in search["rows"]:
        first = stored[row["family"]]["rows"][0]
        for key in ("subtype", "candidate_key", "legs", "expiry", "entry_cost",
                    "max_loss_per_contract", "target_return", "breakeven",
                    "buffer_days", "target_month", "scenario"):
            assert first[key] == row[key], (row["family"], key)


def test_same_day_same_mean_is_not_recomputed():
    client, _, fetch = _app()
    _custom_universe(client)
    _until_analysis(client)
    before = len(fetch.calls)
    body = _cron(client)
    assert body["option_analysis"]["processed"] == []
    assert len(fetch.calls) == before                     # 上游 0 次


def test_a_changed_mean_makes_the_result_stale_and_it_is_recomputed(monkeypatch):
    client, storage, fetch = _app()
    _custom_universe(client)
    _until_analysis(client)
    rec = storage.opportunity_analyses()["AAA"]
    storage.save_opportunity_analysis(dataclasses.replace(rec, target_price=rec.target_price + 1))
    body = _cron(client)
    assert [p["symbol"] for p in body["option_analysis"]["processed"]] == ["AAA"]


def test_watched_symbols_are_analyzed_regardless_of_the_gate_and_first():
    client, storage, fetch = _app()
    _custom_universe(client)
    for symbol in ("DDD", "BBB"):          # 都沒過門檻，但有平均目標價
        assert client.post("/api/opportunity/watchlist", json={"symbol": symbol}).status_code == 201
    body = _until_analysis(client)
    done = [p["symbol"] for p in body["option_analysis"]["processed"]]
    assert set(done[:2]) == {"DDD", "BBB"}   # 新關注先算（同一秒加入時依代號）
    assert "AAA" in done


def test_a_failure_is_recorded_without_blocking_others_and_retried_after_cooldown():
    fetch = CountingFetch(fail={"AAA"})
    client, storage, _ = _app(fetch=fetch)
    _custom_universe(client)
    client.post("/api/opportunity/watchlist", json={"symbol": "EEE"})
    body = _until_analysis(client)
    statuses = {p["symbol"]: p["status"] for p in body["option_analysis"]["processed"]}
    assert statuses["AAA"] == oa.FAILED and statuses["EEE"] == oa.DONE
    rec = storage.opportunity_analyses()["AAA"]
    assert rec.error and rec.next_retry_at
    again = _cron(client)                                  # 冷卻中：不重試
    assert "AAA" not in [p["symbol"] for p in again["option_analysis"]["processed"]]


def test_the_daily_cap_stops_the_queue():
    client, storage, fetch = _app(policy=oa.AnalysisPolicy(daily_cap=1))
    _custom_universe(client)
    for symbol in ("DDD", "BBB"):
        client.post("/api/opportunity/watchlist", json={"symbol": symbol})
    _until_analysis(client)
    _cron(client)
    assert len(storage.opportunity_analyses()) == 1        # 今天只准 1 次


def test_the_analysis_is_skipped_while_another_run_holds_the_lock():
    from api_app import consensus_cache
    client, storage, fetch = _app()
    _custom_universe(client)
    _until_analysis(client)
    storage.save_opportunity_analysis(dataclasses.replace(
        storage.opportunity_analyses()["AAA"], trading_day="2026-01-02"))
    import time
    assert storage.acquire_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, "other",
                                                   now=time.time(), ttl_seconds=600)
    before = len(fetch.calls)
    body = _cron(client)
    assert body.get("stopped_reason") == "another_run_active" or \
        body.get("option_analysis", {}).get("stopped_reason") == "another_run_active"
    assert len(fetch.calls) == before


def test_background_work_skips_per_user_quota_but_obeys_the_global_fuse(monkeypatch):
    """背景系統工作沒有使用者身分：不扣每位使用者的額度（否則一般匿名額度
    一下就用完）；全站供應商保護照樣先擋。"""
    client, storage, fetch = _app(owner_vendor_quota=(0, 0, 0))
    _custom_universe(client)
    body = _until_analysis(client)
    assert {p["status"] for p in body["option_analysis"]["processed"]} == {oa.DONE}

    from api_app import main as main_module
    fused, storage2, fetch2 = _app()
    _custom_universe(fused)
    for _ in range(10):                    # 分析師資料先跑完（它不經過抓鏈關卡）
        if "option_analysis" in (body := _cron(fused)):
            break
    storage2.save_opportunity_analysis(dataclasses.replace(
        storage2.opportunity_analyses()["AAA"], trading_day="2026-01-02"))
    fetch2.calls.clear()
    monkeypatch.setattr(main_module.vendor_fuse, "tripped", lambda *a, **k: True)
    body = _cron(fused)
    analysis = body["option_analysis"]
    assert analysis["stopped_reason"] == "fused"
    assert fetch2.calls == []


def test_daily_digest_reports_analysis_progress_and_failures(monkeypatch):
    fetch = CountingFetch(fail={"AAA"})
    client, storage, _ = _app(fetch=fetch)
    _custom_universe(client)
    _until_analysis(client)
    from api_app import digest as digest_module
    captured = {}
    monkeypatch.setattr(digest_module, "send_digest",
                        lambda text, **k: captured.setdefault("text", text), raising=False)
    from api_app import opportunity_analysis
    counts = opportunity_analysis.digest_counts(
        storage.opportunity_analyses(), next(iter(storage.opportunity_analyses().values())).attempted_day)
    assert counts["failed"] == 1 and counts["done"] == 1
    text = digest_module.build_digest_text(digest_module.DigestSnapshot(
        date="2026-09-28", owners_active=0, owners_abandoned=0,
        owners_eligible_for_hard_delete=0, owners_protected=0, owners_total=0,
        scenarios_total=0, scenarios_average_per_owner=0.0, cleanup_owners_deleted_today=0,
        cleanup_rows_deleted_today=0, alerts=(), option_analysis=counts))
    assert "選擇權背景分析" in text and "失敗：1" in text and "CPU" in text


def test_personal_threshold_extras_show_pending_not_queued():
    """#412 修訂：只因個人門檻入選、走有額度待計算流程的股票顯示「待計算」，
    跟系統排程本來就會算的「計算中」分得開；兩者都不是「沒有機會」。"""
    assert oa.display_status(None, 100.0, TD, NOW, scheduled=False) == oa.STATUS_PENDING
    assert oa.display_status(None, 100.0, TD, NOW, scheduled=True) == oa.STATUS_QUEUED
    # 算過了就照實際結果，不再是待計算。
    assert oa.display_status(_rec("A"), 100.0, TD, NOW, scheduled=False) == oa.STATUS_DONE


def test_each_cron_run_prints_a_one_line_summary_without_secrets(capsys):
    """正式站驗收：每次排程在 runtime log 留一行 `cron-summary` JSON——分析師
    資料這一輪的計數與停止原因、背景分析每檔的狀態、經過時間與 CPU 時間；
    不含密鑰。"""
    import json
    client, _, _ = _app()
    _custom_universe(client)
    _until_analysis(client)
    lines = [line for line in capsys.readouterr().out.splitlines()
             if line.startswith("cron-summary ")]
    assert lines, "每次排程都要印一行摘要"
    summaries = [json.loads(line.removeprefix("cron-summary ")) for line in lines]
    assert all("consensus" in s and "elapsed_seconds" in s for s in summaries)
    first = summaries[0]["consensus"]
    assert first["succeeded"] is not None and first["failed"] is not None
    assert first["succeeded"] + first["failed"] == first["processed"]
    analysed = [p for s in summaries for p in s.get("option_analysis", {}).get("processed", [])]
    assert {p["symbol"] for p in analysed} >= {"AAA", "EEE"}
    for p in analysed:
        assert p["status"] and p["elapsed_seconds"] is not None and p["cpu_seconds"] is not None
    assert "test-secret" not in "\n".join(lines) and "Bearer" not in "\n".join(lines)
