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


# ---------- 現價取自選擇權頁面（同批一致）與股票分割（D6） ----------

import dataclasses
from datetime import date

from option_chaser.consensus import SplitEvent
from tests._scan_env import BOARD

FAMILY = "vertical-spread"


def _board_entry(env: Env, symbol: str) -> dict:
    board = env.client.get(f"{BOARD}?families={FAMILY}").json()
    for section in ("watch", "picks"):
        for e in board[section]["boards"][FAMILY]["entries"]:
            if e["symbol"] == symbol:
                return e
    raise AssertionError(f"{symbol} not on the board")


def _with_spot(env: Env, price: float, at: str) -> None:
    env.chain = dataclasses.replace(env.chain, spot=price, spot_as_of=at)


def test_the_displayed_price_comes_from_the_same_option_page_as_the_strategy_result():
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    env.drive(QUOTES)                                  # 初始化共識（分析師資料帶的股價：2026-09-25 收盤 100.00）
    env.now += timedelta(days=3)                       # 週四；共識沒有再更新
    _with_spot(env, 104.0, "2026-10-01T14:30:00+00:00")
    env.drive(QUOTES)
    entry = _board_entry(env, "AAPL")
    quote = env.published()["AAPL"].result["quote"]
    assert quote["price"] == "104.0" and quote["date"] == "2026-10-01"
    consensus = entry["consensus"]
    assert consensus["price"] == 104.0 and consensus["price_date"] == "2026-10-01"
    assert consensus["target_upside_reason"] is None        # 現價夠新、沒有分割：照常算目標漲跌幅
    assert consensus["target_upside_pct"] is not None


def test_a_split_after_the_consensus_date_schedules_one_analyst_refresh_and_never_computes_a_mismatched_return():
    checked: list[str] = []

    def split_check(symbol):
        checked.append(symbol)
        # 只有 AAPL 在共識日（2026-09-28）之後、報價日（2026-10-08）之前分割
        return [SplitEvent(symbol=symbol, effective_on=date(2026, 10, 5), ratio=2)] if symbol == "AAPL" else []

    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP, split_check=split_check)
    env.drive(QUOTES)
    before = env.published()["AAPL"]
    env.now += timedelta(days=10)
    _with_spot(env, 250.0, "2026-10-08T14:30:00+00:00")     # 相對共識時 100.00 的股價跳動 2.5 倍＝疑似分割
    with env.spy.window() as w:
        out = env.drive(QUOTES)
    last = out[-1]
    # 補更新：只有 AAPL，剛好一次；其餘已有共識的標的 0 次
    assert dict(w.analyst) == {"AAPL": 1}
    assert last["scan"]["status"] in ("complete", "partial")
    # 不計算基準不一致的報酬：沿用上一份有效結果與它的原始時間
    after = env.published()["AAPL"]
    assert after.result == before.result and after.computed_at == before.computed_at
    assert "分割基準不一致" in (after.error or "")
    # 沒有分割的標的照常用新現價算；「疑似但查無分割」不擋（GOOGL 價格 440 相對 250 也算疑似，分割日曆回空）
    assert env.published()["GOOGL"].result["quote"]["price"] == "250.0"
    assert sorted(set(checked)) == sorted({"AAPL", "GOOGL", "MSFT"} & set(checked))
    assert checked.count("AAPL") == 1                       # 同一檔不重複確認


def test_an_analyst_update_does_not_replace_the_last_market_refresh_banner():
    """分析師資料更新不發布任何策略：排行榜頂部與掃描面板的「上一次結果」仍是上一次行情刷新的那一次。"""
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    first = _last(env.drive(QUOTES))["scan"]
    env.now += timedelta(minutes=5)
    assert _last(env.drive(ANALYST))["scan"]["mode"] == "analyst"
    state = env.state()
    assert state["last_published"]["scan_id"] == first["scan_id"]
    assert env.board()["scan"]["scan_id"] == first["scan_id"]


def test_a_first_ever_analyst_update_leaves_no_published_banner():
    env = Env(watch=["MSFT"], consensus_refresh_symbol_cap=CAP)
    env.drive(ANALYST)
    assert env.state()["last_published"] is None and env.board()["scan"] is None
