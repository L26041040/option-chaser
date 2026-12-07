"""V3.1-T16（#437）：PR 門檻線＝把「分歧度歷史排序 ≤ 門檻」換算成分歧率值，**用同一個 midrank 函式**
（`consensus.dispersion_percentile`），處理同值、離散門檻與有效月份不足。前端只畫這條線。"""
from __future__ import annotations

import random
from decimal import Decimal

import pytest

from option_chaser.consensus import dispersion_percentile, percentile_threshold


def _passes(history, d, p_max) -> bool:
    return dispersion_percentile(history, d) <= Decimal(str(p_max)) + Decimal("1e-9")


def _agrees(history, p_max):
    thr = percentile_threshold(history, Decimal(str(p_max)))
    values = sorted({Decimal(str(h)) for h in history})
    probes = [values[0] - 1, values[-1] + 1, *values]
    probes += [(a + b) / 2 for a, b in zip(values, values[1:])]
    for d in probes:
        expected = _passes(history, d, p_max)
        if thr["all_pass"]:
            got = True
        else:
            t = Decimal(str(thr["dispersion"]))
            got = d <= t if thr["inclusive"] else d < t
        assert got == expected, (history, p_max, d, thr)
    return thr


@pytest.mark.parametrize("p_max", [0, 0.1, 0.2, 0.25, 0.5, 0.8, 1])
def test_threshold_matches_the_midrank_gate_on_random_histories(p_max):
    rng = random.Random(437)
    for _ in range(200):
        n = rng.randint(1, 60)
        history = [Decimal(rng.choice(range(1, 30))) / 100 for _ in range(n)]   # 很多同值
        _agrees(history, p_max)


def test_ties_put_the_line_on_the_tied_value_only_when_midrank_allows():
    # 10 個月都 8%：今天 8% → midrank 50%；門檻 20% → 只有「低於 8%」才通過（不含 8%）。
    thr = _agrees([Decimal("0.08")] * 10, 0.2)
    assert thr == {"dispersion": 0.08, "inclusive": False, "all_pass": False}
    # 門檻 50%：8% 本身（midrank 50%）通過、含等號。
    assert _agrees([Decimal("0.08")] * 10, 0.5)["inclusive"] is True


def test_discrete_threshold_between_two_months():
    # 5 個月 2%,4%,6%,8%,10%；門檻 20%：低於 2% → 0%；等於 2% → 10%；(2%,4%) → 20% 通過；
    # 等於 4% → 30% 不過 → 線在 4%、不含等號。
    thr = _agrees([Decimal(x) / 100 for x in (2, 4, 6, 8, 10)], 0.2)
    assert thr == {"dispersion": 0.04, "inclusive": False, "all_pass": False}


def test_everything_passes_at_100_and_no_history_means_no_line():
    assert _agrees([Decimal("0.05"), Decimal("0.07")], 1)["all_pass"] is True
    assert percentile_threshold([], Decimal("0.2")) is None
