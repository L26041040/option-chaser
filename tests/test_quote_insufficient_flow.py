"""V3.1-T2（#423）：報價不足的完整流程、五種時間、休市標示——整合測試（記憶體後端、零網路）。

釘住：
- 全部買價為 0 的鏈 → 「報價不足」；上一份結果逐欄位不變、上游請求計入 `upstream_requests` 且等於
  實際請求數、冷卻內再試 0 次上游並回 `next_retry_at`、冷卻後成功恢復；
- 盤前與盤中各一份 DUK 形狀的鏈：盤前報價不足、盤中正常分析（不被寫成「無合格策略」）；
- 五種時間互不冒充、更新失敗不覆蓋原始時間、`last_attempt` 照實標示；
- 休市（週六）打開排行榜：0 次上游，標「上次有效結果／選擇權報價時間未知」，不標成最新；
- 劇本路徑與機會搜尋同樣遵守。
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from api_app import consensus_cache
from api_app import opportunity_analysis as oa
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage.memory import MemoryStorage
from option_chaser.models import FetchError
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import load_long_dated
from tests._refresh_pass import cron
from tests._role_session import grant_role
from tests._spy import Spy
from tests._universe import set_custom_universe

ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
FIXTURE_SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
BOARD = "/api/opportunity/leaderboard"
START = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)      # 週一 11:00 EDT（市場開著）
SATURDAY = datetime(2026, 12, 5, 17, 0, tzinfo=timezone.utc)   # 週六 12:00 EST


def _zero_bids(snap, *, keep_every: int | None = None):
    return dataclasses.replace(snap, contracts=tuple(
        c if (keep_every is not None and i % keep_every == 0)
        else dataclasses.replace(c, bid=0.0)
        for i, c in enumerate(snap.contracts)))


class Env:
    """可切換鏈內容與時間的測試環境；`spy.counts.chain` 數實際抓取（＝上游請求）次數。"""

    def __init__(self, **app_kw):
        self.good = load_long_dated(CHAIN_FIXTURE)
        self.snap = self.good
        self.now = START
        self.spy = Spy(fetch_fn=lambda symbol: self.snap)
        self.storage = MemoryStorage()
        grant_role(self.storage, "superuser", owner_id="solo")
        self.client = TestClient(create_app(
            identity_resolver=lambda: "solo", storage=self.storage,
            analyst_source=FixtureAnalystSource(ANALYST_FIXTURE), cron_secret="test-secret",
            fetch=self.spy.fetch, rate_loader=_sample_rate_loader,
            dividend_loader=_sample_dividend_loader,
            consensus_refresh_policy=consensus_cache.RefreshPolicy(
                call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000),
            clock=lambda: self.now.timestamp(), **app_kw))
        set_custom_universe(self.client, FIXTURE_SYMBOLS)

    def fetches(self) -> int:
        return sum(self.spy.counts.chain.values())

    def pass_(self):
        return cron(self.client)

    def settle(self):
        """分析師資料與選擇權分析都跑到沒事做為止。"""
        for _ in range(10):
            body = self.pass_().json()
            if "option_analysis" in body and body["option_analysis"]["processed"] == []:
                break

    def record(self, symbol="DDD"):
        return self.storage.opportunity_analyses()[symbol]

    def rescan(self, scope="watch"):
        """使用者手動按「刷新全部」並跑到走完或中斷（V3.1-T8／#425）。有結果之後，重新分析只有這條路
        （沒有任何自動或依日期的重算）；`scope=watch` 只掃我的關注（這個環境只有 DDD）。"""
        body = self.client.post("/api/opportunity/scan", json={"scope": scope}).json()
        for _ in range(60):
            if body["done"] or body.get("stopped_reason"):
                break
            body = self.client.post("/api/opportunity/scan",
                                    json={"scan_id": body["scan"]["scan_id"]}).json()
        return body

    def entry(self, symbol="DDD", family="vertical-spread", section="watch"):
        body = self.client.get(BOARD).json()
        return next(e for e in body[section]["boards"][family]["entries"]
                    if e["symbol"] == symbol)

    def runs(self, job="option_analysis"):
        return [r for r in self.storage.list_job_runs(limit=50) if r.job == job]


def _watched_env(**kw) -> Env:
    env = Env(**kw)
    assert env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"}).status_code == 201
    env.settle()
    assert env.record().status == oa.DONE
    return env


# ---------- 報價不足：保留舊結果、計入請求、冷卻、恢復 ----------

def test_all_zero_bids_is_quote_insufficient_and_keeps_the_previous_result_exactly():
    env = _watched_env()
    before = env.record()
    env.snap = _zero_bids(env.good)
    fetched_before = env.fetches()

    env.rescan()

    after = env.record()
    assert after.status == oa.QUOTE_INSUFFICIENT
    # 上一份結果逐欄位不變（結果、算完時間、抓取時間、時間欄位都原樣）
    assert after.result == before.result
    assert (after.computed_at, after.chain_as_of, after.chain_source, after.target_price,
            after.target_month, after.consensus_as_of) == (
        before.computed_at, before.chain_as_of, before.chain_source, before.target_price,
        before.target_month, before.consensus_as_of)
    # 這次嘗試另記：時間、原因、可再試時間（15 分鐘後）
    assert after.attempted_at == "2026-09-28T15:00:00Z"
    assert "報價不足" in after.error
    assert after.next_retry_at == "2026-09-28T15:15:00Z"
    # 請求已經發生：實際抓了一次，並計入這一輪執行紀錄的 upstream_requests（等於實際請求數）
    assert env.fetches() - fetched_before == 1
    attempt_run = next(r for r in env.runs() if r.started_at >= "2026-09-28T15:00:00")
    assert attempt_run.upstream_requests == 1               # 等於實際請求數
    # 排行榜：舊結果照常顯示，另帶「最近嘗試」；狀態不是「無合格策略」
    entry = env.entry()
    # V3.2：這次掃描已先把新版本的共識逐檔發布了，策略還是舊共識算的——舊結果照常列出（不是消失、不是
    # 「無合格策略」），但標成「策略為上一版」、不排名，不會和新共識錯配。
    assert entry["best"] is not None and entry["state"] == "stale_strategy"
    assert entry["rank_eligible"] is False
    assert entry["last_attempt"]["status"] == "quote_insufficient"
    assert entry["last_attempt"]["at"] == "2026-09-28T15:00:00Z"
    assert entry["last_attempt"]["next_retry_at"] == "2026-09-28T15:15:00Z"
    assert entry["times"]["computed_at"] == before.computed_at
    assert entry["times"]["fetched_at"] == before.chain_as_of


def test_within_the_cooldown_a_second_attempt_makes_zero_upstream_requests():
    env = _watched_env()
    env.snap = _zero_bids(env.good)
    env.rescan()
    first = env.record()
    fetched = env.fetches()

    env.now = START + timedelta(minutes=5)        # 冷卻內
    env.rescan()

    assert env.fetches() == fetched                # 0 次上游
    second = env.record()
    assert (second.attempted_at, second.next_retry_at, second.attempts) == (
        first.attempted_at, first.next_retry_at, first.attempts)   # 沒有新的一次嘗試


def test_after_the_cooldown_a_good_chain_is_analysed_again_and_clears_the_flag():
    env = _watched_env()
    env.snap = _zero_bids(env.good)
    env.rescan()
    assert env.record().status == oa.QUOTE_INSUFFICIENT
    env.now = START + timedelta(minutes=16)       # 冷卻結束
    env.snap = env.good                            # 開盤了
    env.rescan()
    done = env.record()
    assert done.status == oa.DONE and done.error is None and done.next_retry_at is None
    assert done.computed_at is not None and done.result["families"]
    assert env.entry()["last_attempt"] is None
    assert env.storage.get_system_setting("quote_attempt:DDD:baseline")["value"] == {}   # 冷卻已清（機會＝基準期範圍）


def test_a_quote_insufficient_symbol_with_no_previous_result_shows_its_own_status():
    env = Env()
    env.snap = _zero_bids(env.good)
    assert env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"}).status_code == 201
    env.settle()
    rec = env.record()
    assert rec.status == oa.QUOTE_INSUFFICIENT and rec.result is None
    entry = env.entry()
    assert entry["status"] == oa.STATUS_QUOTE_INSUFFICIENT         # 不是「無合格策略」
    assert entry["best"] is None and entry["valid_completion"] is False
    assert entry["error"] and entry["last_attempt"]["status"] == "quote_insufficient"


def test_the_watch_add_response_says_quote_insufficient_and_a_second_add_does_not_refetch():
    env = Env()
    env.snap = _zero_bids(env.good)
    body = env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"}).json()
    assert body["auto_fill"]["option"]["status"] == "quote_insufficient"
    assert body["auto_fill"]["option"]["next_retry_at"] == "2026-09-28T15:15:00Z"
    fetched = env.fetches()
    env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})   # 再加一次（已在清單）
    assert env.fetches() == fetched                  # 冷卻內：0 次上游
    # 冷卻內手動再補齊同一檔（內部補齊路徑）：同樣 0 次上游，回報 next_retry_at 與原因
    again = env.client.post("/api/opportunity/watchlist", json={"symbol": "EEE"}).json()
    assert again["auto_fill"]["option"]["status"] == "quote_insufficient"   # 另一檔：自己的一次
    assert env.fetches() == fetched + 1


# ---------- 盤前 vs 盤中（DUK 形狀） ----------

def test_pre_market_and_intraday_chains_go_through_the_whole_pipeline():
    pre = Env()
    pre.snap = _zero_bids(pre.good, keep_every=16)           # 盤前：只剩零星幾張有買價
    pre.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    pre.settle()
    assert pre.record().status == oa.QUOTE_INSUFFICIENT
    assert pre.record().result is None                       # 沒有被寫成「沒有策略」

    mid = Env()                                              # 盤中：fixture 本身的買價分佈
    mid.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    mid.settle()
    assert mid.record().status == oa.DONE
    assert mid.record().result["families"]


def test_the_threshold_is_configurable():
    env = Env(quote_min_valid_ratio=1.01)            # 比任何比例都高：一定報價不足
    env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    env.settle()
    assert env.record().status == oa.QUOTE_INSUFFICIENT
    env2 = Env(quote_min_valid_ratio=0.0)
    env2.snap = _zero_bids(env2.good)
    env2.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    env2.settle()
    assert env2.record().status != oa.QUOTE_INSUFFICIENT   # 0＝停用檢查（回到引擎自己的過濾）


# ---------- 機會搜尋與劇本庫 ----------

def test_opportunity_search_lists_a_quote_insufficient_symbol_and_does_not_refetch_it():
    env = Env()
    env.settle()
    env.snap = _zero_bids(env.good)
    before = env.fetches()
    r = env.client.post("/api/opportunity/search", json={"symbols": ["AAA"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows"] == []
    assert [(f["symbol"], f["reason"]) for f in body["failures"]] == [("AAA", "quote_insufficient")]
    assert body["failures"][0]["next_retry_at"] == "2026-09-28T15:15:00Z"
    assert env.fetches() - before == 1
    again = env.client.post("/api/opportunity/search", json={"symbols": ["AAA"]}).json()
    assert env.fetches() - before == 1                       # 冷卻內：0 次新的上游請求
    assert [f["reason"] for f in again["failures"]] == ["quote_insufficient"]


def test_a_scenario_refresh_with_insufficient_quotes_keeps_the_previous_result():
    env = Env()
    sc = {"symbol": "AAA", "target_price": 118.0, "target_month": "2027-09",
          "strategies": ["single-leg", "vertical-spread"]}
    sid = env.client.post("/api/scenarios", json=sc).json()["id"]
    assert env.client.post(f"/api/scenarios/{sid}/refresh").status_code == 200
    before = env.storage.latest_result(sid, owner="solo")
    env.snap = _zero_bids(env.good)
    fetched = env.fetches()
    r = env.client.post(f"/api/scenarios/{sid}/refresh")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["stage"] == "quote_insufficient" and detail["next_retry_at"]
    assert env.storage.latest_result(sid, owner="solo").view == before.view   # 舊結果不變
    assert env.fetches() - fetched == 1
    r2 = env.client.post(f"/api/scenarios/{sid}/refresh")                      # 冷卻內
    assert r2.status_code == 429 and r2.json()["detail"]["stage"] == "quote_insufficient"
    assert r2.json()["detail"]["next_retry_at"] == detail["next_retry_at"]
    assert env.fetches() - fetched == 1


# ---------- 五種時間 ----------

def _with_times(snap, **times):
    return dataclasses.replace(snap, **times)


def test_the_five_times_are_kept_apart_and_never_impersonate_each_other():
    env = Env()
    # 上游有股票現價時間、沒有選擇權報價時間（Yahoo 的現況）
    env.snap = _with_times(env.good, fetched_at="2026-09-28T14:59:00+00:00",
                           spot_as_of="2026-09-28T14:58:30+00:00", option_quote_time=None)
    env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    env.settle()
    t = env.entry()["times"]
    assert t["spot_time"] == "2026-09-28T14:58:30+00:00"
    assert t["option_quote_time"] is None                  # 不得用股票現價時間頂替
    assert t["fetched_at"] == "2026-09-28T14:59:00+00:00"
    assert t["computed_at"]                                 # 分析完成時間（引擎算完寫入的時刻）
    assert t["target_published_latest"] and t["target_published_median"]   # 來自共識，不是抓取日
    assert t["target_published_latest"] >= t["target_published_median"]
    assert t["target_published_latest"] != t["fetched_at"][:10]
    detail = env.client.get(f"{BOARD}/DDD", params={"family": "vertical-spread"}).json()
    assert detail["times"] == t and detail["chain_as_of"] == t["fetched_at"]


def test_a_reliable_option_quote_time_is_shown_as_the_upstream_value():
    env = Env()
    env.snap = _with_times(env.good, fetched_at="2026-09-28T14:59:00+00:00",
                           spot_as_of="2026-09-28T14:58:30+00:00",
                           option_quote_time="2026-09-28T14:45:00+00:00")
    env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    env.settle()
    t = env.entry()["times"]
    assert t["option_quote_time"] == "2026-09-28T14:45:00+00:00"
    non_empty = [t[k] for k in ("spot_time", "option_quote_time", "fetched_at", "computed_at")]
    assert len(set(non_empty)) == 4                         # 四個時間戳互不共用同一個值
    assert env.entry()["recency"] == "latest_session"        # 週一 11:00 EDT，報價屬目前時段


def test_a_failed_update_keeps_the_original_five_times():
    env = _watched_env()
    original = env.entry()["times"]
    env.now = START + timedelta(hours=1)
    env.spy._fetch_fn = lambda symbol: (_ for _ in ()).throw(FetchError("上游暫時失敗"))
    env.rescan()
    entry = env.entry()
    assert entry["times"] == original                       # 不被本次嘗試的時間覆蓋
    assert entry["last_attempt"]["status"] == "failed"
    assert entry["last_attempt"]["at"] == "2026-09-28T16:00:00Z"
    assert entry["best"] is not None and entry["state"] == "stale_strategy"      # 舊結果仍在，標示策略為上一版（V3.2）
    assert entry["rank_eligible"] is False


# ---------- 休市顯示 ----------

def test_opening_the_leaderboard_on_a_saturday_shows_the_last_result_with_zero_requests():
    env = _watched_env()
    env.now = SATURDAY
    fetched, analyst = env.fetches(), sum(env.spy.counts.analyst.values())
    body = env.client.get(BOARD).json()
    entry = next(e for e in body["watch"]["boards"]["vertical-spread"]["entries"]
                 if e["symbol"] == "DDD")
    assert env.fetches() == fetched and sum(env.spy.counts.analyst.values()) == analyst
    assert body["market_open"] is False
    # 報價時間未知（fixture 沒有）：不宣稱最新、不宣稱屬於最近時段；抓取時間照實給
    assert entry["recency"] == "unknown" and entry["times"]["option_quote_time"] is None
    assert entry["times"]["fetched_at"] and entry["status"] == oa.STATUS_DONE
    assert entry["best"] is not None                          # 結果還在，沒有因為休市被藏起來


def test_a_known_option_quote_time_from_friday_is_the_last_valid_result_on_a_saturday():
    env = Env()
    env.snap = _with_times(env.good, fetched_at="2026-12-04T20:55:00+00:00",
                           option_quote_time="2026-12-04T20:50:00+00:00")
    env.client.post("/api/opportunity/watchlist", json={"symbol": "DDD"})
    env.settle()
    env.now = SATURDAY
    entry = env.entry()
    assert entry["recency"] == "last_valid"
    env.now = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)    # 下下週一盤中：已是較舊
    assert env.entry()["recency"] == "older"


def test_market_open_follows_the_clock_only():
    env = Env()
    assert env.client.get(BOARD).json()["market_open"] is True            # 週一 11:00 EDT
    env.now = datetime(2026, 9, 28, 13, 29, tzinfo=timezone.utc)          # 09:29 EDT
    assert env.client.get(BOARD).json()["market_open"] is False
    env.now = datetime(2026, 9, 28, 13, 30, tzinfo=timezone.utc)          # 09:30 EDT
    assert env.client.get(BOARD).json()["market_open"] is True


def test_closed_market_page_opens_make_zero_upstream_requests_for_both_pages():
    """休市期間（週六）打開機會頁與劇本庫：只讀已保存資料——0 次上游、0 次引擎；顯示上次抓取結果。"""
    env = _watched_env()
    sc = {"symbol": "AAA", "target_price": 118.0, "target_month": "2027-09",
          "strategies": ["single-leg", "vertical-spread"]}
    sid = env.client.post("/api/scenarios", json=sc).json()["id"]
    assert env.client.post(f"/api/scenarios/{sid}/refresh").status_code == 200
    env.now = SATURDAY
    with env.spy.window() as w:
        assert env.client.get("/api/scenarios").status_code == 200            # 劇本庫
        assert env.client.get(f"/api/scenarios/{sid}").status_code == 200     # 劇本詳細頁
        assert env.client.get(f"/api/scenarios/{sid}/raw-data").status_code == 200
        board = env.client.get(BOARD)                                          # 機會頁
        assert board.status_code == 200 and board.json()["market_open"] is False
        assert env.client.get(f"{BOARD}/DDD", params={"family": "vertical-spread"}).status_code == 200
    assert w.total == 0
    detail = env.client.get(f"/api/scenarios/{sid}").json()
    meta = detail["latest_result"]["meta"]
    assert meta["fetched_at"] and meta["option_quote_time"] is None        # 抓取時間照實、報價時間未知
