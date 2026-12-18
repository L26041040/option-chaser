"""V3.1-FINAL-B4（#462）：無分析師覆蓋（ERIE 型）≠ 失敗。

Yahoo 對沒有覆蓋的股票回「沒有 `upgradeDowngradeHistory`、`targetMeanPrice`／`numberOfAnalystOpinions` 皆空」。
舊行為把它當成「回應格式可能已改變」的失敗 → 進同交易日重試與冷卻、佔每日上游額度。
五類狀態要分得開：無覆蓋（成功）／資料不足（成功、有事件但有效券商 < n_min）／上游失敗／回應格式異常／限流。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from api_app import consensus_cache
from api_app.analyst_source import ProviderResult, YahooAnalystSource
from api_app.consensus_cache import RefreshPolicy
from api_app.storage.memory import MemoryStorage
from option_chaser.consensus import ConsensusRules
from option_chaser.data.yahoo_analyst import HttpResponse, YahooError, parse_quote_summary

TODAY = date(2026, 12, 15)


def body(**entry) -> str:
    return json.dumps({"quoteSummary": {"result": [entry], "error": None}})


# 真實 ERIE 回應的形狀（2026-12-13）：financialData 在、共識欄位是空物件、沒有 upgradeDowngradeHistory
ERIE_SHAPE = {"financialData": {"maxAge": 86400, "currentPrice": {"raw": 267.88, "fmt": "267.88"},
                                "targetHighPrice": {}, "targetLowPrice": {}, "targetMeanPrice": {},
                                "targetMedianPrice": {}, "recommendationMean": {}, "recommendationKey": "none",
                                "numberOfAnalystOpinions": {}}}


def test_an_erie_shaped_response_is_no_coverage_not_a_format_error():
    s = parse_quote_summary(body(**ERIE_SHAPE))
    assert s.no_coverage is True and s.targets == () and s.analyst_count is None and s.history_rows == 0
    # 模組存在但沒有 history 鍵（空模組）同樣是無覆蓋
    s2 = parse_quote_summary(body(upgradeDowngradeHistory={"maxAge": 86400}, **ERIE_SHAPE))
    assert s2.no_coverage is True


@pytest.mark.parametrize("entry", [
    # 共識欄位還在、模組卻不見 → 真的可能是格式改變：仍是失敗
    {"financialData": {"targetMeanPrice": {"raw": 120.5}, "numberOfAnalystOpinions": {"raw": 12}}},
    {"financialData": {"numberOfAnalystOpinions": {"raw": 3}}},
    # 整個 financialData 都沒回 → Yahoo 沒認得這檔／回應壞掉：失敗，不能當無覆蓋
    {},
    {"financialData": {}},
])
def test_a_missing_module_with_consensus_or_without_financial_data_is_still_a_format_failure(entry):
    with pytest.raises(YahooError, match="格式可能已改變"):
        parse_quote_summary(body(**entry))


def test_a_normal_history_response_is_unchanged():
    row = {"firm": "Alpha", "epochGradeDate": 1_764_000_000, "currentPriceTarget": 150, "priorPriceTarget": 140,
           "priceTargetAction": "Raises", "action": "main"}
    s = parse_quote_summary(body(upgradeDowngradeHistory={"history": [row]},
                                 financialData={"targetMeanPrice": {"raw": 150}, "numberOfAnalystOpinions": {"raw": 20}}))
    assert s.no_coverage is False and len(s.targets) == 1 and s.analyst_count == 20


class _Transport:
    def __init__(self, summary_body, status=200):
        self.summary_body, self.status = summary_body, status

    def get(self, url):
        if "fc.yahoo.com" in url:
            return HttpResponse(404, "")
        if "getcrumb" in url:
            return HttpResponse(200, "crumb")
        if "quoteSummary" in url:
            return HttpResponse(self.status, self.summary_body)
        return HttpResponse(200, json.dumps({"chart": {"result": [{"meta": {}, "timestamp": [], "indicators": {
            "adjclose": [{"adjclose": []}], "quote": [{}]}, "events": {}}], "error": None}}))


def _source(summary_body, status=200):
    return YahooAnalystSource(_Transport(summary_body, status))


def _refresh(storage, source, policy=RefreshPolicy(), day=TODAY):
    now = datetime(day.year, day.month, day.day, 15, tzinfo=timezone.utc).timestamp()
    return consensus_cache._refresh_one(storage, source, "ERIE", day, ConsensusRules(), now, None, policy)


def test_no_coverage_is_a_success_one_attempt_no_retry_and_the_item_says_so():
    st = MemoryStorage(); src = _source(body(**ERIE_SHAPE))
    result, cooldown = _refresh(st, src)
    assert result == "ok" and cooldown is None
    state = st.get_consensus_refresh_state("ERIE")
    assert state.error is None and state.attempts == 1 and state.next_retry_at is None
    snap = st.latest_consensus_snapshots(["ERIE"], source=src.name)["ERIE"].snapshot
    assert snap["status"] == "no_data" and snap["no_coverage"] is True
    items = consensus_cache._items(st, src, ["ERIE"], TODAY, Decimal("0.2"), Decimal("0.1"), "calendar")
    assert items[0]["no_coverage"] is True and items[0]["status"] == "no_data"


def test_a_real_format_failure_and_other_failures_still_retry():
    st = MemoryStorage()
    res, _ = _refresh(st, _source(body(financialData={"numberOfAnalystOpinions": {"raw": 9}})))
    state = st.get_consensus_refresh_state("ERIE")
    assert res == "failed" and "格式可能已改變" in (state.error or "") and state.next_retry_at is not None
    st2 = MemoryStorage()
    res2, cooldown = _refresh(st2, _source("{}", status=429))
    assert res2 == "rate_limited" and cooldown                                    # 限流：照舊冷卻
    st3 = MemoryStorage()
    res3, _ = _refresh(st3, _source("oops", status=500))
    assert res3 == "failed" and st3.get_consensus_refresh_state("ERIE").next_retry_at is not None


def test_insufficient_analysts_is_a_different_state_from_no_coverage():
    rows = [{"firm": f"F{i}", "epochGradeDate": 1_764_000_000, "currentPriceTarget": 100 + i, "priceTargetAction": "Raises"}
            for i in range(2)]                                                    # 只有 2 位 < n_min=5
    st = MemoryStorage(); src = _source(body(upgradeDowngradeHistory={"history": rows},
                                             financialData={"targetMeanPrice": {"raw": 101}, "numberOfAnalystOpinions": {"raw": 2}}))
    assert _refresh(st, src)[0] == "ok"
    snap = st.latest_consensus_snapshots(["ERIE"], source=src.name)["ERIE"].snapshot
    assert snap["status"] == "insufficient_analysts" and "no_coverage" not in snap
