"""V3.1-T13（#434）：逾時與失敗不覆蓋舊有效結果（修 #169 重現的 B2）。

單一規則 `opportunity_analysis.settle_attempt`：一次嘗試只要不是全部策略類型都完整算完——
有上一份完整結果就沿用它（含原始時間）、另記這次嘗試；沒有才存「部分完成」（可看、不排名、
不算有效完成）。單筆／補齊、掃描發布、劇本庫刷新同一個語意。
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest

from api_app import opportunity_analysis as oa
from api_app.storage import OpportunityAnalysisRecord
from option_chaser import service
from api_app.consensus_cache import RefreshPolicy
from tests.test_api_opportunity_selection import Chain, _analyse, _app, _board, _rescan

_NO_CAP = dict(consensus_refresh_policy=RefreshPolicy(
    call_spacing_seconds=0, batch_size=600, daily_upstream_cap=10_000))

NOW = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
TD = "2026-09-28"


def _rec(status=oa.DONE, families=None, family_status=None, computed_at="2026-09-01T15:00:00Z"):
    return OpportunityAnalysisRecord(
        symbol="AAA", status=status, attempted_day=TD, attempted_at=computed_at,
        computed_at=computed_at, trading_day=TD, target_price=120.0, target_month="2027-09",
        chain_as_of=computed_at,
        result={"families": families or {"single-leg": {"rows": [{"k": "old-single"}]},
                                         "vertical-spread": {"rows": [{"k": "old-spread"}]}},
                "family_status": family_status or {}, "selection_rule": oa.SELECTION_RULE})


TIMED_OUT_SPREAD = {"vertical-spread": {"code": "timed_out", "label": "計算逾時", "message": "x"}}


# ---------- 單一規則 ----------

def test_a_complete_attempt_is_returned_unchanged():
    new = _rec(computed_at="2026-09-28T15:00:00Z")
    assert oa.settle_attempt(_rec(), new, trading_day=TD, now=NOW) is new


def test_partial_timeout_keeps_the_whole_previous_result_and_never_mixes_families():
    prev = _rec()
    new = _rec(families={"single-leg": {"rows": [{"k": "new-single"}]}},
               family_status=TIMED_OUT_SPREAD, computed_at="2026-09-28T15:00:00Z")
    got = oa.settle_attempt(prev, new, trading_day=TD, now=NOW)
    assert got.status == oa.TIMED_OUT
    assert got.result == prev.result                         # 不是「新單腿＋舊價差」
    assert got.computed_at == prev.computed_at and got.chain_as_of == prev.chain_as_of
    assert got.attempted_at == "2026-09-28T15:00:00Z"
    assert "Vertical Spread" in got.error and "沿用上一份完整結果" in got.error


def test_full_timeout_keeps_the_previous_result_too():
    prev = _rec()
    new = _rec(families={}, family_status={
        "single-leg": {"code": "timed_out"}, "vertical-spread": {"code": "timed_out"}},
        computed_at="2026-09-28T15:00:00Z")
    got = oa.settle_attempt(prev, new, trading_day=TD, now=NOW)
    assert got.status == oa.TIMED_OUT and got.result == prev.result
    assert "Single-leg" in got.error and "Vertical Spread" in got.error


def test_without_a_complete_previous_result_the_partial_is_kept_and_marked():
    new = _rec(families={"single-leg": {"rows": [{"k": "new-single"}]}},
               family_status=TIMED_OUT_SPREAD, computed_at="2026-09-28T15:00:00Z")
    for prev in (None, _rec(status=oa.PARTIAL, family_status=TIMED_OUT_SPREAD)):
        got = oa.settle_attempt(prev, new, trading_day=TD, now=NOW)
        assert got.status == oa.PARTIAL
        assert got.result == new.result and "部分完成" in got.error
    assert oa.display_status(got, 120.0, TD, "x", month="2027-09") == oa.STATUS_PARTIAL


def test_a_failure_that_keeps_a_partial_still_shows_partial_not_done():
    partial = _rec(status=oa.PARTIAL, family_status=TIMED_OUT_SPREAD)
    kept = oa.failure_record(partial, symbol="AAA", trading_day=TD, now=NOW, error="HTTP 500")
    assert oa.display_status(kept, 120.0, TD, "x", month="2027-09") == oa.STATUS_PARTIAL


# ---------- 整合：掃描發布、補齊、劇本庫 ----------

def _spread_times_out(monkeypatch):
    real = service._spread_result

    def timed_out(p, snap, today):
        res = real(p, snap, today)
        return dataclasses.replace(res, status="timed_out", candidates=(), expiry_best=(),
                                   expiry_top10=(), ranked_spreads=None,
                                   message="分析耗時超過安全上限（測試）")
    monkeypatch.setattr(service, "_spread_result", timed_out)


def test_scan_publish_with_a_timeout_keeps_the_published_result_b2(monkeypatch):
    """#169 的 B2：原本逾時的重新分析會直接蓋掉上一份有效結果、讓這檔從排行榜消失。"""
    client, storage = _app(Chain(), **_NO_CAP)
    _analyse(client)
    before = storage.opportunity_analyses()["AAA"]
    assert before.status == oa.DONE and before.result["families"].get("vertical-spread")
    _spread_times_out(monkeypatch)
    _rescan(client)
    after = storage.opportunity_analyses()["AAA"]
    assert after.status == oa.TIMED_OUT
    assert after.result == before.result and after.computed_at == before.computed_at
    board = _board(client)
    spread = next(e for e in board["picks"]["boards"]["vertical-spread"]["entries"]
                  if e["symbol"] == "AAA")
    assert spread["best"] is not None                          # 沒有從排行榜消失
    assert spread["last_attempt"]["status"] == "timed_out"


def test_a_first_analysis_that_partially_times_out_is_shown_but_not_ranked(monkeypatch):
    _spread_times_out(monkeypatch)
    client, storage = _app(Chain())
    _analyse(client)
    rec = storage.opportunity_analyses()["AAA"]
    assert rec.status == oa.PARTIAL
    board = _board(client)
    single = next(e for e in board["picks"]["boards"]["single-leg"]["entries"]
                  if e["symbol"] == "AAA")
    assert single["best"] is None and single["partial_best"] is not None
    assert single["result_state"] == "partial" and single["valid_completion"] is False


def test_scenario_refresh_timeout_keeps_the_previous_complete_result(monkeypatch):
    client, storage = _app(Chain())
    created = client.post("/api/scenarios", json={
        "symbol": "AAA", "target_price": 120.0, "target_month": "2027-09",
        "strategies": ["single-leg", "vertical-spread"]}).json()
    ok = client.post(f"/api/scenarios/{created['id']}/refresh")
    assert ok.status_code == 200, ok.text
    first = ok.json()["representative_candidate"]
    _spread_times_out(monkeypatch)
    r = client.post(f"/api/scenarios/{created['id']}/refresh")
    assert r.status_code == 503 and r.json()["detail"]["stage"] == "timed_out"
    card = next(c for c in client.get("/api/scenarios").json() if c["id"] == created["id"])
    assert card["representative_candidate"] == first           # 上一份完整結果沒被覆蓋
