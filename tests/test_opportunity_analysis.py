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
from tests._refresh_pass import cron
from tests._chain import load_long_dated
from tests._universe import set_custom_universe, set_watchlist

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


MONTH = "2027-09"
ENABLED = ["single-leg", "vertical-spread"]


def test_an_analysis_is_needed_only_when_there_is_no_result_for_the_current_inputs():
    """單筆與補齊（沒有人按「刷新全部」時的內部接縫）：沒有結果、或算結果時的輸入變了才需要；
    **不依日期**（換交易日不需要）、**沒有任何檔數上限**。"""
    rec = _rec("A", target_month=MONTH,
               result={"selection_rule": oa.SELECTION_RULE, "families": {"single-leg": {}}, "enabled_families": ENABLED})
    assert not oa.needs_analysis(rec, 100.0, MONTH, ENABLED, NOW)        # 輸入沒變
    assert not oa.needs_analysis(dataclasses.replace(rec, trading_day="2026-01-02"),
                                 100.0, MONTH, ENABLED, NOW)             # 換交易日也不需要
    assert oa.needs_analysis(rec, 101.0, MONTH, ENABLED, NOW)            # 目標價變了
    assert oa.needs_analysis(rec, 100.0, "2027-10", ENABLED, NOW)        # 目標月份變了
    assert oa.needs_analysis(rec, 100.0, MONTH, ENABLED + ["butterfly"], NOW)   # 策略類型增加
    assert oa.needs_analysis(None, 100.0, MONTH, ENABLED, NOW)           # 從沒算過
    assert not oa.needs_analysis(None, None, MONTH, ENABLED, NOW)        # 沒有平均目標價


def test_a_failure_or_a_quote_shortfall_in_cooldown_is_not_retried_until_the_cooldown_ends():
    now = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
    failed = oa.failure_record(None, symbol="X", trading_day=TD, now=now, error="抓取失敗")
    assert failed.next_retry_at == "2026-09-28T15:15:00Z"
    assert not oa.needs_analysis(failed, 100.0, MONTH, ENABLED, "2026-09-28T15:10:00Z")
    assert oa.needs_analysis(failed, 100.0, MONTH, ENABLED, "2026-09-28T15:16:00Z")
    quote = oa.failure_record(None, symbol="X", trading_day=TD, now=now, error="報價不足",
                              status=oa.QUOTE_INSUFFICIENT, next_retry_at="2026-09-28T15:15:00Z")
    assert not oa.needs_analysis(quote, 100.0, MONTH, ENABLED, "2026-09-28T15:10:00Z")


def test_there_is_no_cap_on_how_many_symbols_need_analysis():
    needing = [s for s in (f"S{i:03d}" for i in range(500))
               if oa.needs_analysis(None, 100.0, MONTH, ENABLED, NOW)]
    assert len(needing) == 500


def test_no_mean_shows_unavailable():
    assert oa.display_status(None, None, TD, NOW) == oa.STATUS_UNAVAILABLE


def test_a_failure_keeps_the_previous_result_and_its_original_times():
    """更新失敗：上一份結果與它的原始時間（算完時間、抓取時間、結果裡的五種時間）原樣保留，不被
    本次嘗試的時間覆蓋；本次嘗試另記（`attempted_at`、`status`、`error`）。這份結果的狀態不變
    （輸入沒變就仍是已完成），**不是**過期。"""
    times = {"target_published_latest": "2026-09-20", "target_published_median": "2026-09-01",
             "spot_time": "2026-09-25T20:00:00+00:00", "option_quote_time": None}
    prev = _rec("X", trading_day="2026-09-25", computed_at="2026-09-25T20:30:00Z",
                chain_as_of="2026-09-25T20:29:00+00:00",
                result={"selection_rule": oa.SELECTION_RULE, "families": {"butterfly": {}}, "times": times})
    now = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
    failed = oa.failure_record(prev, symbol="X", trading_day=TD, now=now, error="e")
    assert failed.result == prev.result and failed.computed_at == prev.computed_at
    assert failed.chain_as_of == prev.chain_as_of
    assert failed.attempted_at == "2026-09-28T15:00:00Z" and failed.error == "e"
    assert oa.display_status(failed, 100.0, TD, "2026-09-28T16:00:00Z") == oa.STATUS_DONE


def test_the_statuses():
    assert oa.display_status(_rec("A"), 100.0, TD, NOW) == oa.STATUS_DONE
    assert oa.display_status(_rec("A", status=oa.NO_CANDIDATES), 100.0, TD, NOW) \
        == oa.STATUS_NO_CANDIDATES
    assert oa.display_status(None, 100.0, TD, NOW) == oa.STATUS_QUEUED
    assert oa.display_status(None, None, TD, NOW) == oa.STATUS_UNAVAILABLE


def test_there_is_no_date_based_stale_status_any_more():
    """前一個交易日算的結果、同一個平均目標價——美東日期換了不會讓它變成「過期」：沒有任何
    自動動作會因為過期而重算，標「過期」是不誠實的。"""
    old_day = _rec("A", trading_day="2026-09-25")
    assert oa.display_status(old_day, 100.0, TD, NOW) == oa.STATUS_DONE
    assert oa.display_status(old_day, 100.0, "2027-01-04", "2027-01-04T15:00:00Z") \
        == oa.STATUS_DONE
    assert not hasattr(oa, "STATUS_STALE")


def test_changed_inputs_show_as_needs_reanalysis_and_nothing_else_triggers_it():
    """待重新分析＝算結果時的輸入和現在不同：平均目標價、目標月份、啟用的策略類型。"""
    rec = _rec("A", target_month="2027-09",
               result={"selection_rule": oa.SELECTION_RULE, "families": {"single-leg": {}}, "enabled_families": ["single-leg"]})
    assert oa.display_status(rec, 100.0, TD, NOW, month="2027-09",
                             enabled=["single-leg"]) == oa.STATUS_DONE
    assert oa.display_status(rec, 105.0, TD, NOW) == oa.STATUS_NEEDS_REANALYSIS     # 目標價
    assert oa.display_status(rec, 100.0, TD, NOW, month="2027-10") \
        == oa.STATUS_NEEDS_REANALYSIS                                              # 目標月份
    assert oa.display_status(rec, 100.0, TD, NOW, enabled=["single-leg", "vertical-spread"]) \
        == oa.STATUS_NEEDS_REANALYSIS                       # 全域政策新啟用了策略類型
    assert oa.display_status(rec, 100.0, TD, NOW, enabled=[]) == oa.STATUS_DONE   # 被停用不算
    # 舊結果沒存 `enabled_families` 就不判斷、不誤標
    assert oa.display_status(_rec("A"), 100.0, TD, NOW, enabled=["single-leg"]) \
        == oa.STATUS_DONE


def test_quote_insufficient_keeps_the_result_and_without_one_it_is_its_own_status():
    now = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
    prev = _rec("X", result={"selection_rule": oa.SELECTION_RULE, "families": {"single-leg": {}}})
    retry_at = "2026-09-28T15:15:00Z"
    kept = oa.failure_record(prev, symbol="X", trading_day=TD, now=now, error="報價不足",
                             status=oa.QUOTE_INSUFFICIENT, next_retry_at=retry_at)
    assert kept.status == oa.QUOTE_INSUFFICIENT and kept.next_retry_at == retry_at
    assert kept.result == prev.result and kept.computed_at == prev.computed_at
    assert oa.display_status(kept, 100.0, TD, NOW) == oa.STATUS_DONE      # 舊結果照常顯示
    fresh = oa.failure_record(None, symbol="Y", trading_day=TD, now=now, error="報價不足",
                              status=oa.QUOTE_INSUFFICIENT, next_retry_at=retry_at)
    assert oa.display_status(fresh, 100.0, TD, NOW) == oa.STATUS_QUOTE_INSUFFICIENT
    failed = oa.failure_record(None, symbol="Z", trading_day=TD, now=now, error="e")
    assert oa.display_status(failed, 100.0, TD, NOW) == oa.STATUS_FAILED


# ---------- 整合：同一個排程、真的引擎 ----------

class CountingFetch:
    def __init__(self, fail=()):
        self.snap = load_long_dated(CHAIN_FIXTURE)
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
    set_custom_universe(client, symbols, **extra)


def _cron(client):
    r = cron(client)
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
    set_watchlist(client, ["DDD", "BBB"])   # 都沒過門檻，但有平均目標價（直接寫入：不觸發補齊）
    body = _until_analysis(client)
    done = [p["symbol"] for p in body["option_analysis"]["processed"]]
    assert set(done[:2]) == {"DDD", "BBB"}   # 新關注先算（同一秒加入時依代號）
    assert "AAA" in done


def test_a_failure_is_recorded_without_blocking_others_and_retried_after_cooldown():
    fetch = CountingFetch(fail={"AAA"})
    client, storage, _ = _app(fetch=fetch)
    _custom_universe(client)
    set_watchlist(client, ["EEE"])
    body = _until_analysis(client)
    statuses = {p["symbol"]: p["status"] for p in body["option_analysis"]["processed"]}
    assert statuses["AAA"] == oa.FAILED and statuses["EEE"] == oa.DONE
    rec = storage.opportunity_analyses()["AAA"]
    assert rec.error and rec.next_retry_at
    again = _cron(client)                                  # 冷卻中：不重試
    assert "AAA" not in [p["symbol"] for p in again["option_analysis"]["processed"]]


def test_every_target_is_analysed_there_is_no_daily_cap():
    client, storage, fetch = _app()
    _custom_universe(client)
    set_watchlist(client, ["DDD", "BBB"])
    _until_analysis(client)
    assert {"AAA", "EEE", "DDD", "BBB"} <= set(storage.opportunity_analyses())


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
    for _ in range(3):                     # 只跑分析師資料（它不經過抓鏈關卡）；選擇權分析還沒算
        cron(fused, options=False)
    assert storage2.opportunity_analyses() == {}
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




def test_a_result_from_the_old_selection_rule_needs_reanalysis():
    """V3.1-T11（#432）：沒存選取規則版本的結果是「到期日不得早於目標月份」舊規則算的——
    照原樣保留、不改寫，但標「待重新分析」；新規則的結果不受影響。"""
    old = _rec("A", target_month=MONTH, result={"families": {"single-leg": {}},
                                                "enabled_families": ENABLED})
    new = _rec("A", target_month=MONTH, result={"selection_rule": oa.SELECTION_RULE,
                                                "families": {"single-leg": {}},
                                                "enabled_families": ENABLED})
    assert oa.inputs_changed(old, 100.0, MONTH, ENABLED) is True
    assert oa.inputs_changed(new, 100.0, MONTH, ENABLED) is False
    # 失敗紀錄（沒有結果）不受影響。
    assert oa.inputs_changed(_rec("A", result=None), 100.0, MONTH, ENABLED) is False
