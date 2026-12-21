"""V3.5-PERF-02（#481，D3）：分析師資料自動更新的排程判斷——純函式，沒有接任何排程。"""
from datetime import datetime, timedelta, timezone

from api_app import analyst_auto_update as au

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def test_the_default_is_off_and_unreadable_values_never_turn_it_on():
    assert au.DEFAULT == "off" and au.from_env({}) == "off"
    for bad in (None, "", "daily", "WEEKLY ", "1", True):
        assert au.normalize(bad) in ("off", "weekly")   # 「WEEKLY 」去空白大小寫後是合法值
    assert au.normalize("daily") == "off" and au.normalize("1") == "off" and au.normalize(True) == "off"
    assert au.from_env({"ANALYST_AUTO_UPDATE": "monthly"}) == "monthly"
    assert au.from_env({"ANALYST_AUTO_UPDATE": "every-minute"}) == "off"


def test_off_is_never_due_even_when_nothing_has_ever_been_updated():
    assert au.due("off", None, T0) is False and au.due("off", T0 - timedelta(days=400), T0) is False
    assert au.next_due_at("off", T0) is None


def test_weekly_and_monthly_boundaries_use_the_last_success_not_the_last_attempt():
    assert au.due("weekly", T0, T0 + timedelta(days=7) - timedelta(seconds=1)) is False
    assert au.due("weekly", T0, T0 + timedelta(days=7)) is True
    assert au.due("monthly", T0, T0 + timedelta(days=29, hours=23)) is False
    assert au.due("monthly", T0, T0 + timedelta(days=30)) is True
    assert au.next_due_at("monthly", T0) == T0 + timedelta(days=30)


def test_never_updated_is_due_for_any_enabled_frequency_and_naive_times_are_treated_as_utc():
    assert au.due("weekly", None, T0) is True and au.due("monthly", None, T0) is True
    assert au.due("weekly", datetime(2026, 12, 1, 12, 0), T0 + timedelta(days=8)) is True
