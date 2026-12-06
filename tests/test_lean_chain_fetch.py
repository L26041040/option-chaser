"""V3.1-T6（#426）：精簡（兩段式）選擇權鏈抓取、跳過已知失敗的 Cboe、Yahoo 429 停止。

釘住：
- 每檔 Yahoo 選擇權頁面請求數 ≤ 1 ＋ 六點規則選中的到期日數；AMD 形狀（23 個到期日）≤ 6；
- 精簡抓取只抓「引擎之後會留下來窮舉」的到期日——同一份完整鏈，完整抓取與精簡抓取的分析結果
  逐欄位相同（等價性）；
- 沒有錨點（或開關關掉）＝完整抓取，行為與以前一模一樣；
- Cboe 連續失敗達門檻就被跳過（上游 0 次、不扣全站保護額度），冷卻結束後探測一次：成功恢復、
  失敗立刻再冷卻；
- Yahoo 429：遵守 `Retry-After`、這一檔失敗後整輪停止、之後每一檔 0 次上游（不重試轟炸）。
"""
from __future__ import annotations

import dataclasses
import itertools
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api_app import chain_backoff
from api_app import main as main_module
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser import service
from option_chaser.data import yahoo_options, yf
from option_chaser.data.yahoo_options import YahooOptionsClient, needed_epochs
from option_chaser.models import (AnalysisParams, FetchError, RateLimitedError)
from option_chaser.store import serialize_result
from option_chaser.timeframe import (TargetMonth, calendar_anchor, select_expiries,
                                     tradable_expiries)
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._yahoo_pages import DAY, SyntheticYahoo, _epoch, amd_shape_expiries

NOW = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)     # 資料日 2026-09-28（美東）


def _anchor(key: str) -> date:
    return calendar_anchor(TargetMonth.from_key(key))


def _client(transport, **kw) -> YahooOptionsClient:
    return YahooOptionsClient(transport, min_interval=0, **kw)


def _lean(transport, *months):
    return _client(transport).fetch_chain(
        "AMD", now=lambda: NOW, anchors=[_anchor(m) for m in months])


def _full(transport):
    return _client(transport).fetch_chain("AMD", now=lambda: NOW)


# ---------- 請求數 ----------

def test_the_amd_shape_chain_needs_at_most_six_requests():
    """研究實測 AMD 要 23 個請求；精簡抓取只需要 1 ＋ 六點規則選中的到期日（≤ 6）。"""
    full_t, lean_t = SyntheticYahoo(), SyntheticYahoo()
    _full(full_t)
    snap = _lean(lean_t, "2027-09")
    assert len(full_t.option_calls) == 23
    assert len(lean_t.option_calls) <= 6
    # 抓到的到期日正好是引擎之後會用的那些（再加第一頁附帶的最近一個）
    expected = select_expiries(
        tradable_expiries([d.isoformat() for d in amd_shape_expiries()], DAY),
        _anchor("2027-09")).expiries
    assert set(expected) <= {c.expiry for c in snap.contracts}
    assert len({c.expiry for c in snap.contracts}) <= 6


@pytest.mark.parametrize("month", ["2026-10", "2026-12", "2027-06", "2027-09",
                                   "2027-12", "2028-06", "2028-12", "2029-03"])
def test_requests_never_exceed_one_plus_the_selected_expiries(month):
    transport = SyntheticYahoo()
    _lean(transport, month)
    selected = select_expiries(
        tradable_expiries([d.isoformat() for d in amd_shape_expiries()], DAY),
        _anchor(month)).expiries
    assert len(selected) <= 5
    assert len(transport.option_calls) <= 1 + len(selected)
    assert len(transport.dates_requested) == len(set(transport.dates_requested))   # 不重複抓


def test_without_anchors_the_fetch_is_the_full_chain_as_before():
    transport = SyntheticYahoo()
    snap = _client(transport).fetch_chain("AMD", now=lambda: NOW)
    assert len(transport.option_calls) == 23
    assert len({c.expiry for c in snap.contracts}) == 23
    # `anchors=()`（呼叫端沒有可用月份）同樣是完整抓取
    transport = SyntheticYahoo()
    _client(transport).fetch_chain("AMD", now=lambda: NOW, anchors=())
    assert len(transport.option_calls) == 23


def test_needed_epochs_is_exactly_the_engine_selection_and_unions_the_months():
    exps = amd_shape_expiries()
    epochs = tuple(_epoch(d) for d in exps)
    for month in ("2027-03", "2027-09", "2028-12"):
        got = needed_epochs(epochs, [_anchor(month)], DAY)
        want = select_expiries(tradable_expiries([d.isoformat() for d in exps], DAY),
                               _anchor(month)).expiries
        assert [datetime.fromtimestamp(e, tz=timezone.utc).date().isoformat()
                for e in got] == sorted(want)
    both = needed_epochs(epochs, [_anchor("2027-03"), _anchor("2027-09")], DAY)
    a = set(needed_epochs(epochs, [_anchor("2027-03")], DAY))
    b = set(needed_epochs(epochs, [_anchor("2027-09")], DAY))
    assert set(both) == a | b and list(both) == sorted(both)


def test_expiries_that_are_not_tradable_are_never_requested():
    """已到期／當日到期的合約引擎不分析，精簡抓取也不去要它們（只有第一頁附帶一個）。"""
    exps = [DAY - timedelta(days=7), DAY] + [d for d in amd_shape_expiries()[3:]]
    transport = SyntheticYahoo(exps)
    _lean(transport, "2027-03")
    assert _epoch(DAY - timedelta(days=7)) not in transport.dates_requested
    assert _epoch(DAY) not in transport.dates_requested


def test_a_chain_with_nothing_tradable_still_returns_the_first_page_for_the_engine():
    transport = SyntheticYahoo([DAY - timedelta(days=3), DAY])
    snap = _lean(transport, "2027-03")
    assert len(transport.option_calls) == 1
    assert snap.contracts                      # 引擎走既有的「無可交易到期日」分支


# ---------- 等價性 ----------

def _analyze(snap, month: str, strategies):
    p = AnalysisParams(target_price=118.0, target_month=month, strategy=strategies[0])
    req = service.AnalysisRequest(symbol="AMD", base_params=p, strategies=tuple(strategies))
    result = service.run_with_snapshot(
        req, snap, rate_curve_loader=_sample_rate_loader,
        dividend_loader=_sample_dividend_loader)
    return serialize_result(result, "equivalence", capital=None)


@pytest.mark.parametrize("month", ["2026-12", "2027-09", "2027-12"])
def test_full_and_lean_chains_give_identical_analysis_results(month):
    strategies = ["long-call", "bull-call-spread"]
    full = _full(SyntheticYahoo())
    lean = _lean(SyntheticYahoo(), month)
    assert len(lean.contracts) < len(full.contracts)
    a, b = _analyze(full, month, strategies), _analyze(lean, month, strategies)
    assert a == b                                           # 逐欄位相同
    assert any(r["candidates"] for r in a["results"])       # 不是兩邊都空


def test_one_lean_chain_for_two_target_months_serves_both():
    """同一檔的多個目標月份：給聯集，一次抓夠，兩個月份的分析各自與完整鏈相同。"""
    full = _full(SyntheticYahoo())
    lean = _lean(SyntheticYahoo(), "2026-12", "2027-12")
    for month in ("2026-12", "2027-12"):
        assert (_analyze(full, month, ["long-call", "bull-call-spread"])
                == _analyze(lean, month, ["long-call", "bull-call-spread"]))


# ---------- 429 ----------

def test_a_429_page_stops_the_fetch_and_carries_retry_after():
    exps = amd_shape_expiries()
    needed = needed_epochs([_epoch(d) for d in exps], [_anchor("2027-09")], DAY)
    transport = SyntheticYahoo(status_by_date={needed[1]: (429, {"Retry-After": "120"})})
    with pytest.raises(RateLimitedError) as e:
        _lean(transport, "2027-09")
    assert e.value.retry_after_seconds == 120
    # 429 那一頁之後不再送任何頁面請求（沒有重試、沒有往後硬抓）
    assert f"date={needed[1]}" in transport.option_calls[-1]


def test_pages_are_spaced_by_the_minimum_interval():
    clock = {"t": 100.0}
    sleeps: list[float] = []

    def sleep(seconds):
        sleeps.append(seconds)
        clock["t"] += seconds

    client = YahooOptionsClient(SyntheticYahoo(), min_interval=0.1, sleep=sleep,
                                monotonic=lambda: clock["t"])
    client.fetch_chain("AMD", now=lambda: NOW, anchors=[_anchor("2027-09")])
    assert sleeps and all(abs(s - 0.1) < 1e-9 for s in sleeps)
    assert len(sleeps) == 5                                 # 6 個頁面請求之間 5 次間隔


# ---------- 整合（正式 `_default_fetch` 路徑） ----------

class Scripted:
    def __init__(self, snap=None, error: Exception | None = None):
        self.snap, self.error, self.calls = snap, error, 0

    def __call__(self, symbol, *args, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.snap


def _scenario(symbol="AMD"):
    return {"symbol": symbol, "target_price": 118.0, "target_month": "2027-09",
            "strategies": ["single-leg", "vertical-spread"]}


@pytest.fixture
def default_path(monkeypatch):
    """`fetch=` 不覆寫＝走正式的 Cboe → Yahoo 降級鏈；Cboe 用 `cboe_fetch=` 注入、Yahoo 用
    monkeypatch 注入。回傳 helper。"""
    monkeypatch.setattr(main_module, "ny_today", lambda: DAY)
    chain = _full(SyntheticYahoo(spot=100.0))
    yahoo = Scripted(chain)
    cboe = Scripted(error=FetchError("Cboe 抓取失敗（AMD）: HTTP 403"))
    seen_anchors: list = []
    seen_baseline_only: list = []

    def yahoo_fetch(symbol, anchors=None, baseline_only=False):
        seen_anchors.append(anchors)
        seen_baseline_only.append(baseline_only)
        return yahoo(symbol)

    monkeypatch.setattr(yahoo_options, "fetch_chain", yahoo_fetch)
    monkeypatch.setattr(yf, "available", lambda: False)
    clock = {"offset": timedelta(0)}
    real_now = chain_backoff._now
    monkeypatch.setattr(chain_backoff, "_now", lambda: real_now() + clock["offset"])

    def build(**kw):
        storage = MemoryStorage()
        client = TestClient(create_app(
            identity_resolver=lambda: "solo", storage=storage, cboe_fetch=cboe,
            rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader,
            **kw))
        return client, storage

    return dict(build=build, yahoo=yahoo, cboe=cboe, anchors=seen_anchors,
                clock=clock, chain=chain)


def _refresh(client, symbol="AMD", *, sid=None):
    sid = sid or client.post("/api/scenarios", json=_scenario(symbol)).json()["id"]
    return client.post(f"/api/scenarios/{sid}/refresh"), sid


def _metric(storage, name, source):
    return sum(e.count for e in storage.metric_summary()
               if e.metric == name and e.source == source)


def test_cboe_is_skipped_after_consecutive_failures_without_spending_the_fuse(default_path):
    client, storage = default_path["build"](cboe_skip_threshold=2,
                                            global_vendor_daily_budget=5)
    cboe, yahoo = default_path["cboe"], default_path["yahoo"]
    sid = None
    for _ in range(2):                                        # 前兩次：Cboe 照常先試、失敗
        r, sid = _refresh(client, sid=sid)
        assert r.status_code == 200, r.text
    assert (cboe.calls, yahoo.calls) == (2, 2)
    # 門檻到了：第三次起直接跳過 Cboe（上游 0 次）。若 Cboe 還被試，全站 5 次預算在第三次
    # 的 Yahoo 之前就會用完（2＋2＋1＋1 > 5）；跳過時只花 1 次，第三次成功。
    r, _ = _refresh(client, sid=sid)
    assert r.status_code == 200, r.text
    assert (cboe.calls, yahoo.calls) == (2, 3)
    assert _metric(storage, "chain_fetch_count", "cboe") == 2     # 跳過不計 fetch、不扣額度
    assert _metric(storage, "chain_fetch_count", "yahoo") == 3


def test_a_skipped_cboe_recovers_after_the_cooldown_and_restores_the_order(default_path):
    client, _ = default_path["build"](cboe_skip_threshold=2,
                                      cboe_skip_cooldown=timedelta(minutes=30))
    cboe, yahoo = default_path["cboe"], default_path["yahoo"]
    sid = None
    for _ in range(3):
        _, sid = _refresh(client, sid=sid)
    assert cboe.calls == 2                                    # 第三次已被跳過
    default_path["clock"]["offset"] = timedelta(minutes=31)   # 冷卻結束
    cboe.error, cboe.snap = None, default_path["chain"]       # Cboe 恢復
    r, _ = _refresh(client, sid=sid)
    assert r.status_code == 200
    assert cboe.calls == 3 and yahoo.calls == 3               # 探測一次、成功，Yahoo 沒再被用
    r, _ = _refresh(client, sid=sid)
    assert cboe.calls == 4 and yahoo.calls == 3               # 原本的順序恢復


def test_a_failed_probe_after_the_cooldown_blocks_cboe_again(default_path):
    client, _ = default_path["build"](cboe_skip_threshold=2,
                                      cboe_skip_cooldown=timedelta(minutes=30))
    cboe = default_path["cboe"]
    sid = None
    for _ in range(3):
        _, sid = _refresh(client, sid=sid)
    default_path["clock"]["offset"] = timedelta(minutes=31)
    _refresh(client, sid=sid)                                 # 探測：Cboe 仍然失敗
    assert cboe.calls == 3
    _refresh(client, sid=sid)                                 # 立刻又是冷卻中
    assert cboe.calls == 3


def test_the_skip_can_be_disabled(default_path):
    client, _ = default_path["build"](cboe_skip_threshold=0)
    cboe = default_path["cboe"]
    sid = None
    for _ in range(4):
        _, sid = _refresh(client, sid=sid)
    assert cboe.calls == 4


def test_scenarios_keep_the_full_chain_and_the_lean_switch_is_explicit(default_path):
    """劇本（舊選擇權頁）的「原始資料」把整份快照交給使用者稽核——預設不精簡（anchors＝None）；
    `lean_scenario_fetch=True` 才把目標月份的錨點傳給 Yahoo。"""
    client, _ = default_path["build"]()
    _refresh(client)
    assert default_path["anchors"] == [None]
    client2, _ = default_path["build"](lean_scenario_fetch=True)
    _refresh(client2)
    assert default_path["anchors"][-1] == (_anchor("2027-09"),)
    client3, _ = default_path["build"](lean_scenario_fetch=True, lean_chain_fetch=False)
    _refresh(client3)
    assert default_path["anchors"][-1] is None                # 總開關關閉＝完整抓取


def test_a_429_stops_the_whole_run_and_no_later_symbol_hits_yahoo(default_path):
    default_path["yahoo"].error = RateLimitedError("Yahoo 選擇權限流（AAA）",
                                                   retry_after_seconds=120)
    # 一次處理的組數開大：停下來必須是「限流」造成的，不是逐組漸進回應的預設上限。
    client, storage = default_path["build"](refresh_run_group_limit=10)
    ids = [client.post("/api/scenarios", json=_scenario(s)).json()["id"]
           for s in ("AAA", "BBB", "CCC")]
    r = client.post("/api/scenarios/refresh-run", json={"scenario_ids": ids, "manual": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stopped_reason"] == "rate_limited"
    assert [x["scenario_id"] for x in body["results"]] == [ids[0]]
    assert body["results"][0]["ok"] is False and body["results"][0]["stage"] == "rate_limited"
    assert body["remaining"] == ids[1:]                       # 沒輪到的保留
    assert default_path["yahoo"].calls == 1                   # 一次 429 之後不再碰上游
    # 立刻再試一次：封鎖窗內，Yahoo 仍然 0 次新請求
    again = client.post("/api/scenarios/refresh-run", json={"scenario_ids": ids, "manual": True})
    assert again.json()["stopped_reason"] == "rate_limited"
    assert default_path["yahoo"].calls == 1
    runs = storage.list_job_runs(limit=10)
    assert {r.stopped_reason for r in runs if r.job == "scenario_refresh"} == {"rate_limited"}
    # `Retry-After` 到期（120 秒）之後才再放行一次
    default_path["clock"]["offset"] = timedelta(seconds=121)
    default_path["yahoo"].error = None
    default_path["yahoo"].snap = default_path["chain"]
    ok = client.post("/api/scenarios/refresh-run", json={"scenario_ids": ids, "manual": True})
    assert ok.json().get("stopped_reason") != "rate_limited"
    assert default_path["yahoo"].calls >= 2


def test_a_plain_fetch_failure_is_not_treated_as_rate_limiting():
    assert main_module.is_rate_limit_stop(RateLimitedError("x"))
    assert main_module.is_rate_limit_stop(chain_backoff.BlockedByBackoff("x"))
    assert not main_module.is_rate_limit_stop(FetchError("Yahoo 沒有這個 symbol 的選擇權資料"))
    assert not main_module.is_rate_limit_stop(chain_backoff.SkippedUnavailable("cboe 冷卻中"))


def test_scenario_failures_of_other_kinds_do_not_stop_the_run(default_path):
    default_path["yahoo"].error = FetchError("Yahoo 沒有這個 symbol 的選擇權資料")
    client, _ = default_path["build"](refresh_run_group_limit=10)
    ids = [client.post("/api/scenarios", json=_scenario(s)).json()["id"]
           for s in ("AAA", "BBB")]
    body = client.post("/api/scenarios/refresh-run",
                       json={"scenario_ids": ids, "manual": True}).json()
    assert body.get("stopped_reason") is None
    assert [x["ok"] for x in body["results"]] == [False, False]
    assert default_path["yahoo"].calls == 2                   # 各自試一次，沒有被誤判成限流


# ---------- 機會路徑（預設精簡） ----------

ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
FIXTURE_SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]


def _opportunity_app(**kw):
    from api_app.analyst_source import FixtureAnalystSource
    from tests._role_session import grant_role
    from tests._universe import set_custom_universe
    storage = MemoryStorage()
    grant_role(storage, "superuser", owner_id="solo")
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        analyst_source=FixtureAnalystSource(ANALYST_FIXTURE), cron_secret="test-secret",
        rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader, **kw))
    set_custom_universe(client, FIXTURE_SYMBOLS)
    return client, storage


def _analyst_ready(client):
    """跑排程接縫（分析師資料更新＋選擇權背景分析）直到分析師資料都進來。"""
    from tests._refresh_pass import cron
    for _ in range(10):
        body = cron(client).json()
        if "option_analysis" in body and body["option_analysis"]["processed"] == []:
            break


def test_opportunity_search_and_background_analysis_fetch_lean_by_default(monkeypatch):
    """機會掃描與補齊（不存原始快照）預設就精簡：每一檔只要目標月份（今天所在月份＋12 個月）
    的**基準到期日**（V3.1-T11／#432：`baseline_only=True`，正常每檔 2 次主要請求）；劇本路徑
    則維持完整抓取（上面那條測試）。"""
    from tests._chain import load_long_dated
    monkeypatch.setattr(main_module, "ny_today", lambda: DAY)
    chain = load_long_dated(CHAIN_FIXTURE)
    seen: list = []
    modes: list = []

    def yahoo_fetch(symbol, anchors=None, baseline_only=False):
        seen.append(anchors)
        modes.append(baseline_only)
        return chain

    monkeypatch.setattr(yahoo_options, "fetch_chain", yahoo_fetch)
    monkeypatch.setattr(yf, "available", lambda: False)
    cboe = Scripted(error=FetchError("Cboe 抓取失敗：HTTP 403"))
    client, _ = _opportunity_app(cboe_fetch=cboe)
    _analyst_ready(client)                                  # 背景選擇權分析
    assert seen and all(a == (_anchor("2027-09"),) for a in seen)
    before = len(seen)
    r = client.post("/api/opportunity/search", json={})     # 手動搜尋
    assert r.status_code == 200, r.text
    assert len(seen) > before and all(a == (_anchor("2027-09"),) for a in seen[before:])
    before = len(seen)
    assert client.post("/api/opportunity/watchlist", json={"symbol": "DDD"}).status_code == 201
    assert len(seen) > before and all(a == (_anchor("2027-09"),) for a in seen[before:])
    assert modes and all(modes)                              # 機會的每一次抓取都只要基準期


def test_opportunity_search_stops_on_a_429_and_does_not_hit_the_next_symbols(monkeypatch):
    monkeypatch.setattr(main_module, "ny_today", lambda: DAY)
    calls: list[str] = []

    def limited(symbol):
        calls.append(symbol)
        raise RateLimitedError(f"Yahoo 選擇權限流（{symbol}）", retry_after_seconds=60)

    client, _ = _opportunity_app(fetch=limited)
    _analyst_ready(client)
    before = len(calls)
    r = client.post("/api/opportunity/search", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stopped_reason"] == "rate_limited"
    assert calls[before:] == ["AAA"]                         # 後面的檔不再打上游
    assert body["remaining"] == ["EEE"]                      # 留給使用者稍後續跑
    assert [f["symbol"] for f in body["failures"]] == ["AAA"]


# ---------- 劇本路徑：完整抓取不變；開了精簡，分析結果與詳細頁仍相同 ----------

def _scenario_through_real_client(monkeypatch, **app_kw):
    """正式的 Yahoo adapter（共用 client 換成假 transport）＋ Cboe 被擋 → 走 `_default_fetch`。"""
    monkeypatch.setattr(main_module, "ny_today", lambda: DAY)
    transport = SyntheticYahoo()
    monkeypatch.setattr(yahoo_options, "_shared", YahooOptionsClient(transport, min_interval=0))
    monkeypatch.setattr(yf, "available", lambda: False)
    # 注意：`fetch_chain` 的 `now` 是真實時間——引擎的資料日取自快照的 fetched_at，所以這裡
    # 把 Yahoo 的 now 換成固定的 NOW，才能讓兩次執行的 `analyzed_at` 一致。
    real = YahooOptionsClient.fetch_chain
    monkeypatch.setattr(YahooOptionsClient, "fetch_chain",
                        lambda self, symbol, *, now=None, anchors=None:
                        real(self, symbol, now=lambda: NOW, anchors=anchors))
    storage = MemoryStorage()
    client = TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        cboe_fetch=Scripted(error=FetchError("Cboe 抓取失敗：HTTP 403")),
        rate_loader=_sample_rate_loader, dividend_loader=_sample_dividend_loader, **app_kw))
    r, sid = _refresh(client)
    assert r.status_code == 200, r.text
    return client, storage, sid, transport


def test_scenario_refresh_keeps_the_full_chain_and_raw_data_by_default(monkeypatch):
    client, _, sid, transport = _scenario_through_real_client(monkeypatch)
    assert len(transport.option_calls) == 23                  # 完整抓取，與以前相同
    raw = client.get(f"/api/scenarios/{sid}/raw-data").json()
    assert len({c["expiry"] for c in raw["contracts"]}) == 23
    assert raw["meta"]["contract_count"] == len(raw["contracts"])


def test_scenario_detail_output_is_identical_with_the_lean_switch_on(monkeypatch):
    """golden：同一個劇本、同一份鏈，精簡抓取開著，詳細頁（`latest_result.view`）逐欄位相同——
    差別只在「原始資料」分頁的合約數（只含分析用到的到期日），所以這個開關預設關閉。"""
    _, s_full, sid_full, t_full = _scenario_through_real_client(monkeypatch)
    _, s_lean, sid_lean, t_lean = _scenario_through_real_client(
        monkeypatch, lean_scenario_fetch=True)
    assert len(t_full.option_calls) == 23 and len(t_lean.option_calls) <= 6
    full = s_full.latest_result(sid_full, owner="solo").view
    lean = s_lean.latest_result(sid_lean, owner="solo").view

    def strip(view):
        v = dict(view)
        for key in ("scenario_id", "analyzed_at"):
            v.pop(key, None)
        v["meta"] = {k: x for k, x in v["meta"].items() if k != "contract_count"}
        return v

    assert strip(full) == strip(lean)
