"""V3.1-T2（#423）：報價有效性（`quote_quality.assess`）與上游行情時間（`quote_time`）。

- 報價有效性：全部買價為 0 → 報價不足；盤前與盤中各一份 DUK 形狀的 fixture 校準門檻；
- 時間：股票現價時間、選擇權報價時間、抓取時間互不冒充——上游沒給可靠的選擇權報價時間就是
  None，**不**拿股票現價時間、最後成交時間或抓取時間填入。
"""
from __future__ import annotations

import copy
import dataclasses
import json
from datetime import datetime, timezone

import pytest

from api_app import quote_quality as qq
from option_chaser.data import cboe
from option_chaser.data.quote_time import reliable_time
from option_chaser.data.yahoo_options import YahooOptionsClient
from tests._yahoo_pages import DAY, SyntheticYahoo
from tests.test_data_cboe import PAYLOAD
from tests.test_yahoo_options import FIXTURES, OptionsReplayTransport, RECORDED_AT

NOW = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)
FETCHED = "2026-09-28T15:00:00+00:00"


def _chain(*, strikes_each_side: int = 8):
    """合成 DUK 形狀的鏈（精簡抓取：5 個選中到期日＋第一頁附帶的那一個）。"""
    from option_chaser.timeframe import TargetMonth, calendar_anchor
    anchor = calendar_anchor(TargetMonth.from_key("2027-09"))
    return YahooOptionsClient(
        SyntheticYahoo(strikes_each_side=strikes_each_side), min_interval=0
    ).fetch_chain("DUK", now=lambda: NOW, anchors=[anchor])


def _with_bids(snap, keep_every: int | None, *, only_expiries=None):
    """決定性地把買價歸零：每 `keep_every` 張只留一張有買價（None＝全部歸零）。"""
    out = []
    for i, c in enumerate(snap.contracts):
        in_scope = only_expiries is None or c.expiry in only_expiries
        keep = keep_every is not None and i % keep_every == 0
        out.append(dataclasses.replace(c, bid=c.bid if (keep or not in_scope) else 0.0))
    return dataclasses.replace(snap, contracts=tuple(out))


# ---------- 報價有效性 ----------

def test_a_chain_with_every_bid_at_zero_is_insufficient():
    a = qq.assess(_with_bids(_chain(), None), "2027-09")
    assert (a.valid, a.sufficient) == (0, False)
    assert a.total > 0 and a.ratio == 0.0


def test_pre_market_and_intraday_duk_shapes_calibrate_the_threshold():
    """盤中（研究 DUK：選中到期日 138 張、25 張沒有買價＝有買價 82%）→ 足夠；
    盤前（幾乎全部歸零，只剩零星幾張有買價）→ 報價不足。"""
    base = _chain()
    pre_market = qq.assess(_with_bids(base, 16), "2027-09")      # 約 6% 有買價
    intraday = qq.assess(_with_bids_ratio(base, zero_share=0.18), "2027-09")
    assert pre_market.sufficient is False and pre_market.ratio < 0.1
    assert intraday.sufficient is True and 0.78 <= intraday.ratio <= 0.86


def _with_bids_ratio(snap, *, zero_share: float):
    n = len(snap.contracts)
    zero = {int(i * 1 / zero_share) for i in range(int(n * zero_share))}
    return dataclasses.replace(snap, contracts=tuple(
        dataclasses.replace(c, bid=0.0) if i in zero else c
        for i, c in enumerate(snap.contracts)))


def test_the_research_intraday_range_is_never_flagged():
    """研究盤中樣本選中到期日有買價的比例 65%–94%——全部要放行（門檻 0.5 離最低的 65% 有餘裕）。"""
    base = _chain()
    for share in (0.06, 0.18, 0.35):
        a = qq.assess(_with_bids_ratio(base, zero_share=share), "2027-09")
        assert a.sufficient, share


def test_the_threshold_is_configurable_and_boundary_inclusive():
    snap = _with_bids_ratio(_chain(), zero_share=0.5)
    ratio = qq.assess(snap, "2027-09").ratio
    assert qq.assess(snap, "2027-09", min_ratio=ratio).sufficient is True       # 等於門檻＝足夠
    assert qq.assess(snap, "2027-09", min_ratio=ratio + 0.01).sufficient is False


def test_only_the_selected_window_is_judged():
    """窗外到期日沒有買價不影響判斷（引擎只用選中的到期日）。"""
    snap = _chain()
    window = set(qq.assess(snap, "2027-09").expiries)
    other = {c.expiry for c in snap.contracts} - window
    zeroed = _with_bids(snap, None, only_expiries=other)
    a = qq.assess(zeroed, "2027-09")
    assert a.sufficient and a.ratio == 1.0


def test_nothing_tradable_is_not_a_quote_problem():
    """沒有可交易的到期日：沒有東西可判斷，交給引擎既有的空結果分支（不誤報成報價不足）。"""
    snap = _chain()
    expired = dataclasses.replace(snap, contracts=tuple(
        dataclasses.replace(c, expiry="2026-09-25") for c in snap.contracts))
    a = qq.assess(expired, "2027-09")
    assert a.sufficient is True and a.total == 0 and a.ratio is None


def test_missing_bids_count_the_same_as_zero_bids():
    snap = _chain()
    none_bids = dataclasses.replace(snap, contracts=tuple(
        dataclasses.replace(c, bid=None) for c in snap.contracts))
    assert qq.assess(none_bids, "2027-09").sufficient is False


# ---------- 時間的可靠性 ----------

@pytest.mark.parametrize("raw,expected", [
    ("2026-09-28T14:55:00+00:00", "2026-09-28T14:55:00+00:00"),       # 帶時區
    ("2026-09-28T10:55:00-04:00", "2026-09-28T14:55:00+00:00"),       # 換成 UTC
    ("2026-09-28T14:55:00Z", "2026-09-28T14:55:00+00:00"),
    (1790607300, "2026-09-28T14:55:00+00:00"),                         # epoch 秒
    ("2026-09-28 10:55:00", None),            # 無時區＝格式不明，不猜
    ("2026-09-28T10:55:00", None),
    ("2026-09-28T15:30:00+00:00", None),      # 在未來（超過容許）
    ("2026-09-20T15:00:00+00:00", None),      # 與抓取時間差距不合理（> 5 天）
    ("", None), (None, None), ("garbage", None), (True, None), (0, None), (-5, None),
    (float("nan"), None),
])
def test_reliable_time_rules(raw, expected):
    assert reliable_time(raw, FETCHED) == expected


def test_a_two_minute_clock_skew_into_the_future_is_tolerated():
    assert reliable_time("2026-09-28T15:01:30+00:00", FETCHED) == "2026-09-28T15:01:30+00:00"


# ---------- 五種時間互不冒充：上游 adapter ----------

def test_yahoo_gives_a_spot_time_but_never_an_option_quote_time():
    """真實 Yahoo fixture（AAPL，美東週五收盤後）：`quote.regularMarketTime` 是股票現價時間；
    選擇權列的 `lastTradeDate` 是最後成交時間——不是報價時間、也不被拿去填。"""
    transport = OptionsReplayTransport()
    snap = YahooOptionsClient(transport, min_interval=0).fetch_chain(
        "AAPL", now=lambda: RECORDED_AT)
    raw = json.loads((FIXTURES / "AAPL.options.json").read_text(encoding="utf-8"))
    entry = raw["optionChain"]["result"][0]
    market_time = entry["quote"]["regularMarketTime"]
    last_trades = {r["lastTradeDate"] for blk in entry["options"]
                   for side in ("calls", "puts") for r in blk[side] if "lastTradeDate" in r}
    assert last_trades, "fixture 的選擇權列要真的帶 lastTradeDate，這個測試才有意義"
    expected_spot = datetime.fromtimestamp(market_time, tz=timezone.utc).isoformat(
        timespec="seconds")
    assert snap.spot_as_of == expected_spot
    assert snap.option_quote_time is None                      # 沒有可靠的選擇權報價時間
    assert snap.fetched_at == "2026-11-23T05:00:00+00:00"
    # 互不冒充：股票現價時間與抓取時間各自有值且不同；選擇權報價時間沒有被最後成交時間填入
    assert len({snap.spot_as_of, snap.fetched_at}) == 2
    last_trade_isos = {datetime.fromtimestamp(t, tz=timezone.utc).isoformat(timespec="seconds")
                       for t in last_trades}
    assert snap.option_quote_time not in last_trade_isos


def test_yahoo_without_a_market_time_leaves_the_spot_time_empty():
    page = json.dumps({"optionChain": {"result": [{
        "underlyingSymbol": "XYZ", "expirationDates": [1797552000],
        "quote": {"regularMarketPrice": 100.0},
        "options": [{"expirationDate": 1797552000, "calls": [{
            "contractSymbol": "XYZ261218C00100000", "strike": 100.0, "bid": 1.0, "ask": 1.1,
            "lastPrice": 1.05, "volume": 1, "openInterest": 1, "impliedVolatility": 0.3,
            "lastTradeDate": 1795206737}], "puts": []}]}], "error": None}})

    class T:
        def get(self, url):
            from option_chaser.data.yahoo_analyst import HttpResponse
            if "getcrumb" in url:
                return HttpResponse(200, "c", {})
            if "fc.yahoo.com" in url:
                return HttpResponse(404, "", {})
            return HttpResponse(200, page, {})

    snap = YahooOptionsClient(T(), min_interval=0).fetch_chain("XYZ", now=lambda: RECORDED_AT)
    assert snap.spot_as_of is None and snap.option_quote_time is None


def test_cboe_timestamp_without_a_timezone_is_not_an_option_quote_time():
    """真實 Cboe 回應的 `timestamp` 是不帶時區的本地時間字串——格式不明，選擇權報價時間未知；
    每筆選擇權的 `last_trade_time`（最後成交時間）也不被使用。"""
    snap = cboe.map_payload("TLT", PAYLOAD, fetched_at="2026-08-02T14:30:00+00:00")
    assert snap.option_quote_time is None and snap.spot_as_of is None


def test_cboe_timestamp_with_an_explicit_timezone_is_the_option_quote_time():
    payload = copy.deepcopy(PAYLOAD)
    payload["timestamp"] = "2026-08-01T15:43:59-04:00"
    payload["data"]["last_trade_time"] = "2026-08-01T16:00:00-04:00"
    snap = cboe.map_payload("TLT", payload, fetched_at="2026-08-02T14:30:00+00:00")
    assert snap.option_quote_time == "2026-08-01T19:43:59+00:00"     # 等於上游值（UTC 表示）
    assert snap.spot_as_of == "2026-08-01T20:00:00+00:00"
    assert snap.fetched_at == "2026-08-02T14:30:00+00:00"
    # 五個值各自獨立：選擇權報價時間 ≠ 股票現價時間 ≠ 抓取時間
    assert len({snap.option_quote_time, snap.spot_as_of, snap.fetched_at}) == 3


def test_snapshots_saved_before_this_change_load_with_empty_times():
    from option_chaser.data.snapshot import snapshot_from_dict
    snap = cboe.map_payload("TLT", PAYLOAD, fetched_at="2026-08-02T14:30:00+00:00")
    data = dataclasses.asdict(snap)
    data.pop("spot_as_of"), data.pop("option_quote_time")
    loaded = snapshot_from_dict(data)
    assert loaded.spot_as_of is None and loaded.option_quote_time is None
