"""V3.1-T2（#423）：狀態目錄——哪些狀態算「有效完成」（#425 完成率用）。

算：已完成、真正無合格策略、到期日不足、無正報酬、方向不明確——都是用**有效報價**得到的明確結果。
不算：待計算、計算中、計算逾時、報價不足、計算失敗、無法計算（以及輸入已變的待重新分析）。
"""
from __future__ import annotations

import pytest

from api_app import opportunity_analysis as oa
from api_app import status_catalogue as sc
from api_app.opportunity_search import FAMILY_STATUSES


@pytest.mark.parametrize("code", ["done", "no_candidates", "expiry_insufficient",
                                  "no_profitable_strategy", "direction_unclear"])
def test_clear_results_obtained_with_valid_quotes_count(code):
    assert sc.valid_completion(code) is True


@pytest.mark.parametrize("code", ["pending", "queued", "timed_out", "quote_insufficient",
                                  "failed", "unavailable", "needs_reanalysis"])
def test_everything_else_does_not_count(code):
    assert sc.valid_completion(code) is False


def test_an_unknown_status_is_an_error_not_a_silent_yes_or_no():
    with pytest.raises(KeyError):
        sc.valid_completion("something_new")


def test_every_display_status_and_family_status_is_in_the_catalogue():
    for name in dir(oa):
        if name.startswith("STATUS_"):
            assert getattr(oa, name) in sc.CATALOGUE, name
    for code in FAMILY_STATUSES:
        assert code in sc.CATALOGUE, code


def test_the_two_lists_partition_the_catalogue():
    assert set(sc.VALID_COMPLETION) | set(sc.NOT_VALID_COMPLETION) == set(sc.CATALOGUE)
    assert not set(sc.VALID_COMPLETION) & set(sc.NOT_VALID_COMPLETION)
