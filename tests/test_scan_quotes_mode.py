"""V3.5-PERF-02（#481）：「刷新行情」（quotes）與「分析師資料更新」（analyst）兩種掃描模式。

釘住 Owner 裁決 D5／D6／D8 與驗收條件：
- 「刷新行情」對已有共識的標的，分析師上游請求為 **0**；只補**完全沒有共識**的標的（初始化例外，只補一次）；
- 選擇權行情只抓入選與關注的標的；
- 「分析師資料更新」只更新共識與入選，**不抓任何選擇權行情**（D5）；
- 不帶 `mode` 的舊呼叫行為與 V3.4 完全相同（向下相容）。

小型可控資料（記憶體後端、6 檔 fixture 股票），不打真實行情。
"""
from __future__ import annotations

from datetime import timedelta

from tests._scan_env import FIXTURE_SYMBOLS, RECOMMENDED, Env

CAP = 50                      # 更新母體上限（優先樣本 50 檔，含六檔 fixture）：與 503 檔同一條程式路徑，測試快 10 倍
QUOTES = {"scope": "all", "mode": "quotes"}
ANALYST = {"scope": "all", "mode": "analyst"}


def _last(out):
    return out[-1]


def test_quotes_on_an_empty_database_initializes_each_missing_consensus_exactly_once():
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    with env.spy.window() as w:
        out = env.drive(QUOTES)
    last = _last(out)
    assert last["status_code"] == 200 and last["done"] is True
    assert last["scan"]["mode"] == "quotes" and last["scan"]["status"] == "complete"
    # 初始化例外：更新範圍（更新母體上限 50 檔，取代 503 檔以縮短測試）都還沒有共識 → 每檔補一次分析師資料，不多不少
    assert len(w.analyst) == CAP and set(FIXTURE_SYMBOLS) <= set(w.analyst)
    assert all(n == 1 for n in w.analyst.values())
    # 選擇權行情只抓入選（系統推薦）與關注的標的
    assert set(w.chain) == set(RECOMMENDED) | {"MSFT"}


def test_quotes_with_existing_consensus_makes_zero_analyst_requests_and_only_selected_chains():
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    env.drive(QUOTES)                                  # 先把共識建起來（初始化）
    with env.spy.window() as w:
        out = env.drive(QUOTES)                        # 這才是日常的「刷新行情」
    last = _last(out)
    assert last["done"] is True and last["scan"]["status"] == "complete"
    assert sum(w.analyst.values()) == 0                # 已有共識的標的：分析師上游請求為 0
    assert set(w.chain) == set(RECOMMENDED) | {"MSFT"}  # 範圍外與未通過門檻的標的不抓行情
    assert all(n == 1 for n in w.chain.values())       # 每檔只抓一次（Call/Put 與 Spread 共用同一份行情）
    # 分析師資料完成率的分母是「需要打上游的標的數」＝0，不會被誤判成「分析師資料不完整」
    metrics = last["scan"]["metrics"]
    assert metrics["analyst"]["total"] == 0 and metrics["analyst_incomplete"] is False


def test_the_legacy_full_scan_still_refetches_every_analyst_record():
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    env.drive(QUOTES)
    env.now += timedelta(minutes=5)                    # 測試時鐘是凍結的：新一輪必須晚於上一輪的嘗試時間
    with env.spy.window() as w:
        out = env.drive({"scope": "all"})              # 沒帶 mode＝舊行為（向下相容）
    assert _last(out)["scan"]["mode"] == "full"
    assert len(w.analyst) == CAP and set(FIXTURE_SYMBOLS) <= set(w.analyst)


def test_the_analyst_update_never_fetches_option_chains_and_leaves_no_pending_options():
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    env.drive(QUOTES)
    env.now += timedelta(minutes=5)
    with env.spy.window() as w:
        out = env.drive(ANALYST)
    last = _last(out)
    assert last["done"] is True and last["scan"]["mode"] == "analyst"
    assert len(w.analyst) == CAP and set(FIXTURE_SYMBOLS) <= set(w.analyst)    # 分析師資料全部更新
    assert not w.chain and not w.engine                    # D5：不啟動任何選擇權行情抓取與計算
    assert last["scan"]["metrics"]["options"]["pending"] == 0
    assert last["scan"]["status"] == "complete"


def test_an_initialization_that_failed_enters_cooldown_instead_of_retrying_every_refresh():
    from tests._scan_env import analyst_fixture_with_errors
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP,
              analyst_path=analyst_fixture_with_errors(["COST"]))
    with env.spy.window() as first:
        env.drive(QUOTES)
    assert first.analyst["COST"] == 1                  # 沒有共識的標的：補一次，失敗
    with env.spy.window() as second:
        env.drive(QUOTES)                              # 同一個冷卻期內再按「刷新行情」
    assert second.analyst.get("COST", 0) == 0          # 失敗進冷卻：不重打上游
    assert sum(second.analyst.values()) == 0           # 其餘已有共識的標的：分析師請求仍為 0
