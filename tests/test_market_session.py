"""V3.1-T2（#423）：休市／時段判斷——凍結時鐘的案例。

只依時鐘與**選擇權報價時間**；不維護假日表（假日以平日近似，後果只是標示）。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from api_app import market_session as ms


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


# 2026-12-02 是週三、2026-12-05 週六、2026-12-06 週日、2026-12-07 週一；冬令（EST，UTC-5）。
# 2027-07-01 是週四，夏令（EDT，UTC-4）。


@pytest.mark.parametrize("now,expected", [
    ("2026-12-02T14:29:00", False),      # EST 09:29 開盤前一分
    ("2026-12-02T14:30:00", True),       # EST 09:30 開盤那一刻算開
    ("2026-12-02T15:00:00", True),       # EST 盤中
    ("2026-12-02T20:59:00", True),       # EST 15:59
    ("2026-12-02T21:00:00", False),      # EST 16:00 收盤那一刻算收
    ("2026-12-02T21:01:00", False),      # EST 16:01
    ("2027-07-01T13:29:00", False),      # EDT 09:29
    ("2027-07-01T13:30:00", True),       # EDT 09:30
    ("2027-07-01T19:59:00", True),       # EDT 15:59
    ("2027-07-01T20:00:00", False),      # EDT 16:00
    ("2026-12-05T15:00:00", False),      # 週六
    ("2026-12-06T15:00:00", False),      # 週日
])
def test_market_open_follows_the_new_york_clock(now, expected):
    assert ms.market_open(utc(now)) is expected


def test_a_saturday_shows_the_friday_result_as_the_last_valid_one_with_no_refresh():
    """週六：最近一個常規時段是週五那一場；週五盤中報價 → 上次有效結果（不是最新、不是較舊）。"""
    friday_quote = "2026-12-04T20:30:00+00:00"                   # 週五 15:30 EST
    assert ms.recency(friday_quote, utc("2026-12-05T17:00:00")) == {
        "kind": ms.LAST_VALID, "market_open": False}


def test_a_sunday_is_the_same_as_a_saturday():
    assert ms.recency("2026-12-04T20:30:00+00:00", utc("2026-12-06T03:00:00"))["kind"] \
        == ms.LAST_VALID


def test_a_holiday_is_approximated_as_a_weekday():
    """感恩節（2026-11-26，週四，NYSE 休市）：不維護假日表，當作平日。盤中時間、前一天的
    報價 → 標「較舊」（假日多標一次而已，後果只是標示、不觸發任何動作）。"""
    now = utc("2026-11-26T16:00:00")                             # 11:00 EST
    assert ms.market_open(now) is True                           # 近似：假日當平日
    assert ms.recency("2026-11-25T20:30:00+00:00", now)["kind"] == ms.OLDER


def test_est_and_edt_sessions_are_both_recognised():
    est_now = utc("2026-12-02T15:00:00")                         # 10:00 EST
    assert ms.recency("2026-12-02T14:50:00+00:00", est_now)["kind"] == ms.LATEST_SESSION
    edt_now = utc("2027-07-01T14:00:00")                         # 10:00 EDT
    assert ms.recency("2027-07-01T13:45:00+00:00", edt_now)["kind"] == ms.LATEST_SESSION
    # 同一個 UTC 時刻差一小時：EDT 的 13:45Z 是 09:45，EST 的 13:45Z 是 08:45（盤前）。
    assert ms.recency("2026-12-02T13:45:00+00:00", est_now)["kind"] == ms.OLDER


def test_between_midnight_and_the_open_the_previous_trading_day_is_the_last_valid_result():
    """美東 00:00 到開盤前：前一個交易日（週三）仍是最近一個時段——標「上次有效結果」，
    不是過期、也不是最新。跨日本身不改變任何標示以外的東西。"""
    quote = "2026-12-02T20:30:00+00:00"                          # 週三 15:30 EST
    for now in ("2026-12-03T05:00:00", "2026-12-03T05:30:00", "2026-12-03T14:29:00"):
        assert ms.recency(quote, utc(now)) == {"kind": ms.LAST_VALID, "market_open": False}


def test_monday_morning_before_the_open_still_points_at_friday():
    quote = "2026-12-04T20:30:00+00:00"
    pre_open = ms.recency(quote, utc("2026-12-07T13:00:00"))     # 週一 08:00 EST
    assert pre_open == {"kind": ms.LAST_VALID, "market_open": False}
    # 開盤後週五的報價就不屬於「最近一個時段」（週一這一場已開始）：較舊。
    assert ms.recency(quote, utc("2026-12-07T15:00:00"))["kind"] == ms.OLDER


def test_after_the_close_the_same_day_result_is_the_last_valid_one():
    now = utc("2026-12-02T22:00:00")                             # 17:00 EST
    assert ms.recency("2026-12-02T20:59:00+00:00", now)["kind"] == ms.LAST_VALID
    assert ms.recency("2026-12-01T20:59:00+00:00", now)["kind"] == ms.OLDER


def test_an_unknown_option_quote_time_never_claims_to_be_latest_or_recent():
    """報價時間未知（目前多半如此）：任何時刻都不宣稱最新、也不宣稱屬於最近時段。"""
    for now in ("2026-12-02T15:00:00", "2026-12-02T22:00:00", "2026-12-05T15:00:00"):
        assert ms.recency(None, utc(now))["kind"] == ms.UNKNOWN
        assert ms.recency("", utc(now))["kind"] == ms.UNKNOWN
    assert ms.recency("2026-12-02 10:00:00", utc("2026-12-02T15:00:00"))["kind"] == ms.UNKNOWN
    assert ms.recency("not a time", utc("2026-12-02T15:00:00"))["kind"] == ms.UNKNOWN


def test_session_bounds_follow_daylight_saving():
    start, end = ms.session_bounds(datetime(2026, 12, 2).date())
    assert (start.hour, end.hour) == (14, 21)                    # EST：UTC-5
    start, end = ms.session_bounds(datetime(2027, 7, 1).date())
    assert (start.hour, end.hour) == (13, 20)                    # EDT：UTC-4
