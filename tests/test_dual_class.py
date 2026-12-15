"""FINAL-B3（#461，Owner 採認 R2）：白名單內雙股別合併共識。

要證明的事：
- 白名單只有「逐組確認過」的配對（經濟權益＋目標價適用性＋官方文件網址）；白名單以外的股票結果與行為不變；
- 同一家券商同一事件只計一次；各股別用自己的現價、分割、Yahoo 共識人數；
- 另一股別抓取失敗＝整檔失敗（含限流），不會悄悄退回一半的資料；
- 合併標記會存進快照、出現在 API 項目裡（畫面據此標示「共識依據 GOOGL＋GOOG」）。
"""
from __future__ import annotations

import dataclasses
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from api_app import consensus_cache, dual_class
from api_app.analyst_source import ProviderResult, YahooAnalystSource
from api_app.consensus_cache import RefreshPolicy
from api_app.storage.memory import MemoryStorage
from option_chaser.consensus import ConsensusRules, compute_snapshot
from option_chaser.data.yahoo_analyst import (QuoteSummary, RawQuote, RawSplit, RawTarget, YahooError,
                                              YahooSymbolData)

TODAY = date(2026, 12, 15)
QUOTE_AT = datetime(2026, 12, 15, 21, 0, tzinfo=timezone.utc)


def _t(firm, price, day, prior=None):
    return RawTarget(firm=firm, target_price=Decimal(str(price)), published_on=date.fromisoformat(day),
                     action="Raises", prior_target=None if prior is None else Decimal(str(prior)))


def _data(targets, price, *, count=None, splits=()):
    return YahooSymbolData(
        summary=QuoteSummary(tuple(targets), Decimal("100"), count, len(targets)),
        splits=tuple(splits), weekly_closes=(), quote=RawQuote(Decimal(str(price)), QUOTE_AT))


class FakeClient:
    def __init__(self, data):
        self.data, self.calls = data, []

    def fetch(self, symbol):
        self.calls.append(symbol)
        d = self.data[symbol]
        if isinstance(d, Exception):
            raise d
        return d


def _source(data):
    src = YahooAnalystSource(sibling_spacing_seconds=0, sleep=lambda _s: None)
    src.client = FakeClient(data)
    return src


# ---------- 白名單 ----------

def test_the_whitelist_has_exactly_the_three_confirmed_pairs_and_symbols_outside_it_have_no_siblings():
    assert {frozenset(g.members) for g in dual_class.GROUPS} == {
        frozenset({"GOOGL", "GOOG"}), frozenset({"FOXA", "FOX"}), frozenset({"NWSA", "NWS"})}
    assert dual_class.siblings("GOOG") == ("GOOGL",) and dual_class.siblings("googl") == ("GOOG",)
    assert dual_class.siblings("FOX") == ("FOXA",) and dual_class.siblings("NWS") == ("NWSA",)
    for outside in ("AAPL", "BRK.B", "BF.B", "LEN", "XYZ"):
        assert dual_class.siblings(outside) == () and dual_class.group_of(outside) is None


@pytest.mark.parametrize("group", dual_class.GROUPS, ids=lambda g: "/".join(g.members))
def test_every_group_carries_its_confirmation_evidence(group):
    """新增配對必須先補官方文件依據、經濟權益與目標價適用性，沒有就過不了這個守門。"""
    assert len(group.members) == 2 and len(set(group.members)) == 2
    assert group.economics.strip() and group.target_basis.strip() and group.confirmed_on >= "2026-12-16"
    assert group.evidence and all(u.startswith("https://") for u in group.evidence)
    assert any("sec.gov" in u or "abc.xyz" in u or "foxcorporation.com" in u for u in group.evidence)


# ---------- 合併 ----------

GOOG_TARGETS = [_t("Alpha", 300, "2026-11-01"), _t("Beta", 310, "2026-10-01"), _t("Gamma", 320, "2026-09-01")]
GOOGL_TARGETS = [_t("Alpha", 300, "2026-11-01"),                  # 與 GOOG 的同一份報告（同日同價）
                 _t("Beta", 330, "2026-11-20", prior=310),        # 同一家券商較新的目標價
                 _t("Delta", 340, "2026-11-05"), _t("Epsilon", 350, "2026-11-06")]


def _goog_googl():
    return _source({"GOOG": _data(GOOG_TARGETS, "263.04", count=15),
                    "GOOGL": _data(GOOGL_TARGETS, "266.59", count=55)})


def test_pooling_counts_each_firm_once_and_uses_the_newest_target_per_firm():
    src = _goog_googl()
    result = src.fetch("GOOG", TODAY)
    assert result.error is None and result.pooled_from == ("GOOG", "GOOGL")
    assert src.client.calls == ["GOOG", "GOOGL"]
    assert {r.symbol for r in result.records} == {"GOOG"}                     # 引擎一次只算一檔
    alone = compute_snapshot(_goog_alone().records, [], TODAY, ConsensusRules(h_min=1), symbol="GOOG")
    pooled = compute_snapshot(result.records, result.splits, TODAY, ConsensusRules(h_min=1), symbol="GOOG")
    assert alone.n_analysts == 3
    assert pooled.n_analysts == 5                                              # Alpha、Beta、Gamma、Delta、Epsilon——不是 7
    assert pooled.high == Decimal("350") and pooled.low == Decimal("300")
    # Beta 取較新的 330（不是舊的 310）：(300+330+320+340+350)/5
    assert pooled.mean == Decimal("328")


def _goog_alone():
    return _source({"GOOG": _data(GOOG_TARGETS, 263)}).to_provider_result(
        "GOOG", _data(GOOG_TARGETS, 263), fetched_on=TODAY)


def test_pooling_is_symmetric_and_each_class_keeps_its_own_quote_split_and_yahoo_count():
    split = RawSplit(date(2022, 7, 18), Decimal("20"))
    data = {"GOOG": _data(GOOG_TARGETS, "263.04", count=15, splits=[split]),
            "GOOGL": _data(GOOGL_TARGETS, "266.59", count=55, splits=[split])}
    goog = _source(data).fetch("GOOG", TODAY)
    googl = _source(data).fetch("GOOGL", TODAY)
    assert goog.quote.price == Decimal("263.04") and googl.quote.price == Decimal("266.59")   # 各自現價
    assert goog.cross_check is not None and googl.cross_check is not None
    assert goog.cross_check.n_from_source == 15 and googl.cross_check.n_from_source == 55   # Yahoo 自家人數各自
    assert {s.symbol for s in goog.splits} == {"GOOG"} and {s.symbol for s in googl.splits} == {"GOOGL"}
    # 兩邊算出同一個共識（同一份事件集合、同一家券商只算一次）
    snap = lambda r, s: compute_snapshot(r.records, r.splits, TODAY, ConsensusRules(h_min=1), symbol=s)
    a, b = snap(goog, "GOOG"), snap(googl, "GOOGL")
    assert (a.n_analysts, a.mean, a.stdev, a.high, a.low) == (b.n_analysts, b.mean, b.stdev, b.high, b.low)
    assert googl.pooled_from == ("GOOGL", "GOOG")


def test_a_symbol_outside_the_whitelist_is_fetched_once_and_is_field_for_field_unchanged():
    data = _data(GOOG_TARGETS, "190.12", count=30)
    src = _source({"AAPL": data})
    result = src.fetch("AAPL", TODAY)
    assert src.client.calls == ["AAPL"] and result.pooled_from == ()
    baseline = src.to_provider_result("AAPL", data, fetched_on=TODAY)
    blank = lambda p: dataclasses.replace(p, records=tuple(dataclasses.replace(r, retrieved_at=None) for r in p.records))
    assert blank(result) == blank(baseline)


def test_the_primary_failing_never_touches_the_sibling():
    src = _source({"GOOG": YahooError("boom"), "GOOGL": _data(GOOGL_TARGETS, 266)})
    result = src.fetch("GOOG", TODAY)
    assert result.error and "boom" in result.error and result.pooled_from == ()
    assert src.client.calls == ["GOOG"]


def test_a_failing_sibling_fails_the_whole_symbol_and_keeps_rate_limit_hints():
    src = _source({"GOOG": _data(GOOG_TARGETS, 263),
                   "GOOGL": YahooError("429", rate_limited=True, retry_after=120)})
    result = src.fetch("GOOG", TODAY)
    assert result.error and "同公司另一股別 GOOGL 抓取失敗" in result.error
    assert result.rate_limited is True and result.retry_after == 120 and result.records == ()


def test_a_sibling_without_events_changes_nothing_and_is_not_marked_as_pooled():
    empty = YahooSymbolData(QuoteSummary((), None, None, 0, no_coverage=True), (), (), None)
    own = _data([_t("Alpha", 60, "2026-11-01"), _t("Beta", 65, "2026-11-02")], "62.34")
    result = _source({"FOX": own, "FOXA": empty}).fetch("FOX", TODAY)
    assert result.pooled_from == () and len(result.records) == 2 and result.no_coverage is False


def test_an_own_no_coverage_class_borrows_the_sibling_events_and_is_no_longer_no_coverage():
    empty = YahooSymbolData(QuoteSummary((), None, None, 0, no_coverage=True), (), (), RawQuote(Decimal("29.2"), QUOTE_AT))
    sibling = _data([_t("Alpha", 36, "2026-11-01"), _t("Beta", 35, "2026-11-02")], "25.96", count=9)
    result = _source({"NWS": empty, "NWSA": sibling}).fetch("NWS", TODAY)
    assert result.pooled_from == ("NWS", "NWSA") and result.no_coverage is False
    assert result.quote.price == Decimal("29.2")                      # 現價仍是 NWS 自己的


# ---------- 快取與 API ----------

def test_the_marker_is_stored_with_the_snapshot_and_exposed_on_the_item():
    storage = MemoryStorage()
    src = _goog_googl()
    policy = RefreshPolicy(call_spacing_seconds=0, daily_upstream_cap=100)
    consensus_cache.refresh_symbols(storage, src, ["GOOG"], TODAY, budget_exhausted=lambda: False,
                                    policy=policy, clock=lambda: 1.79e9, sleep=lambda _s: None)
    items = consensus_cache._items(storage, src, ["GOOG"], TODAY, Decimal("0.2"), Decimal("0.1"), "calendar")
    goog = next(i for i in items if i["symbol"] == "GOOG")
    assert goog["dual_class"] == {"pooled_from": ["GOOG", "GOOGL"]}
    rec = storage.latest_consensus_snapshots(["GOOG"], source=src.name)["GOOG"]
    assert rec.snapshot["dual_class"] == {"pooled_from": ["GOOG", "GOOGL"]}
