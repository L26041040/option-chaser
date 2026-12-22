"""V3.5-PERF-02（#481，D3）：分析師資料自動更新的設定解析與到期判斷（純函式；接線行為見
`test_analyst_auto_update_wiring.py`）。"""
from datetime import datetime, timedelta, timezone

from api_app import analyst_auto_update as au

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def test_it_is_not_enabled_unless_the_environment_says_so():
    assert au.enabled({}) is False
    for value in ("on", "1", "true", "YES", " On "):
        assert au.enabled({"ANALYST_AUTO_UPDATE": value}) is True
    for value in ("", "off", "0", "false", "monthly", "every-minute"):
        assert au.enabled({"ANALYST_AUTO_UPDATE": value}) is False


def test_the_frequency_defaults_to_monthly_and_unreadable_values_turn_it_off():
    assert au.DEFAULT == "monthly" and au.frequency_of(None) == "monthly"
    assert au.frequency_of({"frequency": "weekly"}) == "weekly"
    assert au.frequency_of({"frequency": " Monthly "}) == "monthly"
    assert au.frequency_of({"frequency": "off"}) == "off"
    for bad in ({}, {"frequency": "daily"}, {"frequency": None}, {"frequency": 1}):
        assert au.frequency_of(bad) == "off"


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


def test_an_update_counts_only_when_at_least_nine_tenths_of_the_scope_succeeded():
    assert au.succeeded(503, 503) and au.succeeded(503, 453) and au.succeeded(10, 9)
    assert not au.succeeded(503, 452) and not au.succeeded(10, 8)
    assert not au.succeeded(0, 0) and not au.succeeded(503, 0)
