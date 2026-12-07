"""統一狀態目錄的可達性（V3.1-T9／#428）：目錄裡每個代碼都能由真實輸入產生，並且被 API 照實標出。

每個後端可產生的代碼有一個函式（記憶體後端、零網路），回傳它在 API 回應裡實際觀察到的代碼集合；
純前端狀態（補齊中、尚無資料的白話說明、選擇權報價時間未知的畫面文案）由對應的 vitest 守住，
這裡只登記證據位置，並確認目錄沒有「沒人能到達」的代碼。
"""
import dataclasses
from datetime import datetime, timezone

import pytest

from api_app import opportunity_analysis as oa
from api_app import scan, status_catalogue
from option_chaser.models import FetchError
from tests._scan_env import FIXTURE_SYMBOLS, Env as ScanEnv, analyst_fixture_with_errors
from tests._universe import set_watchlist
from tests.test_api_opportunity_selection import (
    EG_SHAPE, Chain, _analyse, _app, _board, _rescan)
from tests._refresh_pass import cron, publish_latest
from tests.test_strategy_policy_api import _app as _policy_app
from tests.test_strategy_policy_api import _legacy_butterfly_scenario

NOW_ISO = "2026-09-28T16:00:00Z"


def _entry(client, symbol="AAA", family="single-leg", section="picks"):
    return next(e for e in _board(client)[section]["boards"][family]["entries"]
                if e["symbol"] == symbol)


def _no_iv(chain: Chain) -> Chain:
    chain.snap = dataclasses.replace(chain.snap, contracts=tuple(
        dataclasses.replace(c, implied_volatility=None) for c in chain.snap.contracts))
    return chain


def _zero_bids(chain: Chain) -> Chain:
    chain.snap = dataclasses.replace(chain.snap, contracts=tuple(
        dataclasses.replace(c, bid=0.0) for c in chain.snap.contracts))
    return chain


# ---------- 計算面／明確結果（排行榜每一列的 result_state） ----------

def reach_done():
    client, _ = _app(Chain())
    _analyse(client)
    return {_entry(client)["result_state"]}


def reach_no_candidates():
    client, _ = _app(_no_iv(Chain()))
    _analyse(client)
    return {_entry(client)["result_state"]}


def reach_expiry_insufficient():
    """V3.1-T11（#432）起新結果不再產生「選擇權到期日不足」（EG 形狀改用最近的到期日）；這個
    代碼只留給舊紀錄——舊紀錄照原樣顯示這個原因，同時整列是「待重新分析」。"""
    client, storage = _app(Chain(EG_SHAPE))
    _analyse(client)
    assert _entry(client)["result_state"] != "expiry_insufficient"      # 新規則下照常分析
    rec = storage.opportunity_analyses()["AAA"]
    storage.save_opportunity_analysis(dataclasses.replace(rec, result={
        "families": {}, "family_status": {"single-leg": {
            "code": "expiry_insufficient", "label": "選擇權到期日不足",
            "message": "可用的到期日都早於目標月份（#424 舊規則）"}}}))
    entry = _entry(client)
    assert entry["status"] == "needs_reanalysis"
    return {entry["family_status"]["code"]}


def reach_direction_unclear():
    client, _ = _app(Chain(spot=120.0))
    _analyse(client)
    return {_entry(client)["result_state"]}


def reach_no_profitable_strategy():
    client, storage = _app(Chain())
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    losing = {**rec.result["families"]["single-leg"]["rows"][0], "target_return": -0.082}
    storage.save_opportunity_analysis(dataclasses.replace(rec, result={   # 沒有 family_status
        **rec.result, "family_status": {},
        "families": {"single-leg": {"kept": 1, "rows": [losing]}}}))
    return {_entry(client)["result_state"]}


def reach_partial():
    """V3.1-T13（#434）：第一次分析就有策略類型逾時、另一個算完 → 部分完成（可看、不排名）。"""
    client, storage = _app(Chain())
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    storage.save_opportunity_analysis(dataclasses.replace(rec, status="partial", result={
        **rec.result, "family_status": {"vertical-spread": {
            "code": "timed_out", "label": "計算逾時", "message": "逾時（測試）"}},
        "families": {"single-leg": rec.result["families"]["single-leg"]}}))
    return {_entry(client)["result_state"]}


def reach_timed_out():
    client, storage = _app(Chain(), analysis_deadline_seconds=0.0)
    _analyse(client)
    return {_entry(client)["result_state"]}


def reach_quote_insufficient():
    client, storage = _app(_zero_bids(Chain()))
    _analyse(client)
    publish_latest(storage)          # 沒有結果版本的失敗類狀態：模擬掃描發布（凍結的共識版本）
    return {_entry(client)["result_state"]}


def reach_failed():
    def boom(symbol):
        raise FetchError("upstream down")
    client, storage = _app(boom)
    _analyse(client)
    publish_latest(storage)          # 分析失敗的這檔沒有結果版本：模擬掃描發布（凍結的共識版本）
    return {_entry(client)["result_state"]}


def reach_queued():
    client, _ = _app(Chain())
    set_watchlist(client, ["AAA"])               # 我的關注：還沒有結果＝計算中（不是「沒有機會」）
    cron(client, options=False)                  # 只建分析師資料，還沒算選擇權
    return {_entry(client, section="watch")["result_state"]}


def reach_pending():
    return {oa.display_status(None, 120.0, "2026-09-28", NOW_ISO, scheduled=False)}


def reach_unavailable():
    return {oa.display_status(None, None, "2026-09-28", NOW_ISO)}


def reach_needs_reanalysis():
    client, storage = _app(Chain())
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    storage.save_opportunity_analysis(dataclasses.replace(rec, target_price=rec.target_price + 5))
    return {_entry(client)["result_state"]}


def reach_strategy_disabled():
    c, storage = _policy_app()
    sc = _legacy_butterfly_scenario(storage)
    row = next(r for r in c.get("/api/scenarios").json() if r["id"] == sc.id)
    return {"strategy_disabled"} if row["strategy_policy"]["all_disabled"] else set()


# ---------- 掃描面與發布面 ----------

def reach_scan_running():
    env = ScanEnv()
    body = env.post({"scope": "all"}).json()
    return {f"scan_{body['scan']['status']}"} if not body["done"] else set()


def reach_scan_interrupted():
    env = ScanEnv(budget=2.0, cpu_per_fetch=2.0)
    last = env.drive()[-1]
    return {f"scan_{last['scan']['status']}"}


def reach_scan_abandoned():
    env = ScanEnv(budget=2.0, cpu_per_fetch=2.0)
    last = env.drive()[-1]
    body = env.client.post("/api/opportunity/scan/abandon",
                           json={"scan_id": last["scan"]["scan_id"]}).json()
    return {f"scan_{env.storage.get_scan_run(last['scan']['scan_id']).status}"} \
        if body["scan"]["status"] == scan.ABANDONED else set()


def _published_banner(env: ScanEnv) -> str:
    return env.board()["scan"]["banner"]["kind"]


def reach_publish_complete():
    env = ScanEnv()
    assert env.drive()[-1]["done"]
    return {f"publish_{_published_banner(env)}"}


def reach_publish_partial():
    env = ScanEnv()
    for symbol in FIXTURE_SYMBOLS:                # 選擇權資料都抓不到：這輪不是每一檔都有效完成
        env.fail[symbol] = FetchError("down")
    assert env.drive()[-1]["done"]
    return {f"publish_{_published_banner(env)}"}


def reach_publish_incomplete():
    env = ScanEnv(analyst_path=analyst_fixture_with_errors(["MSFT"]))   # 分析師資料有一檔更新失敗
    assert env.drive()[-1]["done"]
    return {f"publish_{_published_banner(env)}"}


BACKEND = {
    "done": reach_done,
    "no_candidates": reach_no_candidates,
    "expiry_insufficient": reach_expiry_insufficient,
    "no_profitable_strategy": reach_no_profitable_strategy,
    "partial": reach_partial,
    "direction_unclear": reach_direction_unclear,
    "timed_out": reach_timed_out,
    "quote_insufficient": reach_quote_insufficient,
    "failed": reach_failed,
    "queued": reach_queued,
    "pending": reach_pending,
    "unavailable": reach_unavailable,
    "needs_reanalysis": reach_needs_reanalysis,
    "strategy_disabled": reach_strategy_disabled,
    "scan_running": reach_scan_running,
    "scan_interrupted": reach_scan_interrupted,
    "scan_abandoned": reach_scan_abandoned,
    "publish_complete": reach_publish_complete,
    "publish_partial": reach_publish_partial,
    "publish_incomplete": reach_publish_incomplete,
}

# 只在畫面上出現的狀態：證據是這些 vitest（`src/`）。
FRONTEND = {
    "no_data": "WatchlistPanel.test.tsx：watchStatus 把資料狀態說成白話",
    "filling": "OpportunityPage.test.tsx：加入關注時顯示「補齊中」",
    "fill_failed": "statusCatalogue.test.ts：補齊失敗的說明含「補齊失敗」",
    "option_quote_time_unknown": "dataTimes.test.ts：選擇權報價時間未知",
}


def test_every_catalogue_code_has_a_reachability_proof():
    assert set(BACKEND) | set(FRONTEND) == set(status_catalogue.BY_CODE)
    assert not set(BACKEND) & set(FRONTEND)


@pytest.mark.parametrize("code", sorted(BACKEND))
def test_each_backend_state_is_reached_by_real_input(code):
    assert BACKEND[code]() == {code}


def test_a_timed_out_family_is_never_reported_as_no_qualified_strategy():
    client, storage = _app(Chain(), analysis_deadline_seconds=0.0)
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    statuses = rec.result["family_status"]
    assert {fs["code"] for fs in statuses.values()} == {"timed_out"}        # 每個類型都存了逾時
    assert all(fs["label"] == "計算逾時" for fs in statuses.values())
    entry = _entry(client)
    assert entry["family_status"]["code"] == "timed_out"
    assert entry["family_status"]["label"] != "沒有合格策略"
    assert entry["valid_completion"] is False                                # 不算有效完成
