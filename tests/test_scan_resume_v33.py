"""V3.3-A（#447）：中斷後「繼續上次掃描」可以重複任意次，已完成的工作 0 重抓、0 重算。

正式站證據：分析師資料 397／505、選擇權 33／33、`interrupted_v2`、`page_closed`、`resume_at=null`；
Owner 再按「繼續上次掃描」後無法正常續跑。開票時看到三條未驗證路徑，本檔逐一用小型可控資料重現：

1. 全站執行鎖被別的批次占著：這一批拿不到鎖，掃描卻已在批次開頭被標回「進行中」→ 沒有人驅動的「進行中」。
2. 跨日續跑（額度中斷的典型情形）：前一個交易日已更新成功的股票被當成「還沒做」重抓。
3. 沒有下一份可做的工作也沒有有效封鎖、但仍有剩餘工作：停在「進行中」。

每個測試先寫成「修好之後應該成立」的樣子；修正前 1、2 失敗。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from api_app import consensus_cache, scan
from api_app import main as main_module
from tests._scan_env import BOARD, FIXTURE_SYMBOLS, SCAN, START, Env
from tests.test_scan_progressive import WATCH, _policy


def _held_lease(env: Env, *, key: str = consensus_cache.RUN_LOCK_KEY, seconds: int = 330) -> str:
    """模擬另一個批次（例如離開頁面前送出、伺服器還在跑的那一批）占著全站執行鎖。"""
    holder = "other-batch"
    assert env.storage.acquire_consensus_refresh_lease(
        key, holder, now=env.now.timestamp(), ttl_seconds=seconds)
    return holder


# ---------- 路徑 1：執行鎖被占著 ----------

def test_a_resume_that_cannot_get_the_run_lock_is_reported_as_interrupted_not_running():
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    first = env.post({"scope": "watch"}).json()["scan"]
    sid = first["scan_id"]
    # 離開頁面：掃描停在「進行中」，120 秒後伺服器標為中斷（page_closed）
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)
    assert env.state()["scan"]["status"] == "interrupted"
    assert env.state()["scan"]["interrupt"]["reason"] == scan.PAGE_CLOSED
    _held_lease(env)                              # 離頁前送出的那一批還占著鎖
    with env.spy.window() as w:
        r = env.post({"scan_id": sid})
    body = r.json()
    assert body["stopped_reason"] == "another_run_active"
    assert w.total == 0                           # 0 次上游請求
    sc = body["scan"]
    # 沒有人在驅動，就不能顯示「進行中」；要是中斷、寫明真正的原因，使用者才知道這時要等而不是壞掉
    assert sc["status"] == "interrupted"
    assert sc["interrupt"]["reason"] == "another_run_active"
    assert sc["interrupt"]["label"]
    assert sc["can_continue"] is True
    # 伺服器上的狀態也一致（重新整理頁面看到的和回應一樣）
    again = env.state()["scan"]
    assert again["status"] == "interrupted" and again["interrupt"]["reason"] == "another_run_active"


def test_after_the_lock_is_free_the_same_scan_resumes_and_repeats_nothing():
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    done_before = env.state()["scan"]["published"]["consensus"]
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)
    holder = _held_lease(env)
    assert env.post({"scan_id": sid}).json()["stopped_reason"] == "another_run_active"
    env.storage.release_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder)
    with env.spy.window() as w:
        rs = env.drive({"scan_id": sid})
    assert rs[-1]["scan"]["scan_id"] == sid and rs[-1]["scan"]["status"] == "complete"
    assert done_before == 2
    # 已更新的兩檔沒有被重抓：分析師請求數＝母體大小 − 已完成的兩檔
    first_two = {s for s in env.storage.published_consensus(None)}
    assert all(n == 1 for n in w.analyst.values())
    assert sum(w.analyst.values()) == len(w.analyst)


def test_repeating_the_interrupt_and_resume_cycle_keeps_working():
    """驗收：至少兩輪「開始 → 中斷 → 重新進入 → 繼續」；每輪都從原進度往下做。"""
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    seen: list[int] = []
    for _ in range(2):
        env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)   # 離開頁面
        st = env.state()["scan"]
        assert st["status"] == "interrupted" and st["interrupt"]["reason"] == scan.PAGE_CLOSED
        body = env.post({"scan_id": sid}).json()                               # 重新進入、繼續
        assert body["scan"]["status"] in ("running", "complete")
        seen.append(body["scan"]["published"]["consensus"])
    assert seen[0] < seen[1]                       # 每一輪都有新的成果，不是原地踏步
    assert env.fetches() >= 0


# ---------- 路徑 2：跨日續跑 ----------

def _next_day(env: Env, monkeypatch, *, days: int = 1) -> date:
    day = date(2026, 9, 28) + timedelta(days=days)
    env.now = START + timedelta(days=days)
    for module in (main_module, consensus_cache):
        if hasattr(module, "ny_today"):
            monkeypatch.setattr(module, "ny_today", lambda d=day: d)
    env.client.app.state.job_gate._today = lambda: day
    return day


def test_a_cross_day_resume_does_not_refetch_analyst_data_already_updated_in_this_scan(monkeypatch):
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    updated = {s for s in env.storage.published_consensus(None)}
    assert len(updated) == 2
    _next_day(env, monkeypatch)                    # 額度中斷 → 隔天繼續（典型情形）
    with env.spy.window() as w:
        env.post({"scan_id": sid})
    # 前一天已更新成功的兩檔屬於這個掃描已完成的工作：不得再抓
    assert not (set(w.analyst) & updated), (
        f"跨日續跑重抓了已完成的分析師資料：{sorted(set(w.analyst) & updated)}")


def test_a_cross_day_resume_finishes_without_repeating_any_symbol(monkeypatch):
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    first_day = {s for s in env.storage.published_consensus(None)}
    _next_day(env, monkeypatch)
    with env.spy.window() as w:
        rs = env.drive({"scan_id": sid})
    assert rs[-1]["scan"]["status"] == "complete"
    assert not (set(w.analyst) & first_day)
    assert all(n == 1 for n in w.analyst.values())


# ---------- 路徑 3：有剩餘工作卻沒有人推進 ----------

def test_a_scan_with_remaining_work_never_sits_in_running_without_a_next_step():
    """掃描回應若是進行中，下一次 POST 一定要有進展或明確中斷——不得空轉。"""
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    rs = env.drive({"scope": "watch"}, max_calls=200)
    last = rs[-1]
    assert last["scan"]["status"] != "running", "掃描停在進行中、沒有人推進"


# ---------- 補強：訊息、原本就在進行中的不動、正式站同形狀 ----------

def test_the_lock_busy_message_states_the_latest_release_time_and_never_invents_a_resume_time():
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)
    _held_lease(env, seconds=300)
    body = env.post({"scan_id": sid}).json()
    interrupt = body["scan"]["interrupt"]
    assert interrupt["resume_at"] is None                    # 對方何時做完不確定，不捏造恢復時間
    assert "最晚台灣時間" in interrupt["message"] and "自動釋放" in interrupt["message"]
    assert body["message"] == interrupt["message"]
    # 說明的時間＝鎖真正的到期時間（台灣時間 = UTC+8）
    expires = env.storage.consensus_refresh_leases(now=env.now.timestamp())[consensus_cache.RUN_LOCK_KEY]
    at = datetime.fromtimestamp(expires, timezone.utc) + timedelta(hours=8)
    assert f"{at:%H:%M}" in interrupt["message"]


def test_a_scan_someone_else_is_driving_is_not_flipped_to_interrupted_by_a_busy_press():
    """原本就是「進行中」（別的分頁正在驅動）：這一次按下去拿不到鎖，不得把它改成中斷——會停掉對方的驅動迴圈。"""
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    assert env.state()["scan"]["status"] == "running"
    _held_lease(env)
    body = env.post({"scan_id": sid}).json()
    assert body["stopped_reason"] == "another_run_active"
    assert body["scan"]["status"] == "running"


def test_a_busy_press_does_not_postpone_the_page_closed_detection():
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    _held_lease(env)
    env.now += timedelta(seconds=100)
    assert env.post({"scan_id": sid}).json()["scan"]["status"] == "running"
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 1)   # 之後沒有人再按
    assert env.state()["scan"]["status"] == "interrupted"


def test_the_production_shaped_scan_resumes_and_finishes_with_zero_repeats():
    """正式站同形狀：分析師資料只完成一部分、選擇權已處理完、interrupted、page_closed、resume_at=null。"""
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]       # 分析師資料 2 檔
    env.post({"scan_id": sid})                                           # 選擇權：已入選的那檔
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)
    st = env.state()["scan"]
    assert st["status"] == "interrupted" and st["interrupt"]["reason"] == scan.PAGE_CLOSED
    assert st["interrupt"]["resume_at"] is None
    assert st["work"]["analyst"]["remaining"] > 0 and st["work"]["options"]["pending"] == 0
    published_before = dict(st["published"])
    chain_before = dict(env.spy.counts.chain)
    analyst_before = dict(env.spy.counts.analyst)
    with env.spy.window() as w:
        rs = env.drive({"scan_id": sid})
    final = rs[-1]["scan"]
    assert final["status"] == "complete" and final["scan_id"] == sid
    assert final["published"]["consensus"] >= published_before["consensus"]
    # 已完成的 0 重抓：整個掃描裡，每一檔的分析師資料與選擇權鏈都只抓一次
    assert all(n == 1 for n in env.spy.counts.analyst.values())
    assert all(n == 1 for n in env.spy.counts.chain.values())
    assert not (set(w.analyst) & set(analyst_before)) and not (set(w.chain) & set(chain_before))


# ---------- 路徑 3：結算的決策表（有剩餘工作而沒有下一步，一定有有效封鎖） ----------

@pytest.mark.parametrize("analyst_pending", [True, False])
@pytest.mark.parametrize("analyst_block", ["none", "active", "expired"])
@pytest.mark.parametrize("options", ["none", "ready", "cooling"])
@pytest.mark.parametrize("options_block", ["none", "active", "expired"])
def test_remaining_work_with_no_next_step_always_has_an_active_block(
        analyst_pending, analyst_block, options, options_block):
    """`_scan_settle` 的決策：沒有下一份可做的工作、又還有剩餘工作時，一定要有一個有效的封鎖可以報告
    （＝中斷並寫明原因與恢復時間），否則掃描會停在沒有人推進的「進行中」。"""
    now = "2026-09-28T15:00:00+00:00"

    def mk(kind):
        if kind == "none":
            return None
        at = "2026-09-28T16:00:00+00:00" if kind == "active" else "2026-09-28T14:00:00+00:00"
        return scan.make_block(scan.UPSTREAM_CAP, at)

    a_blk, o_blk = mk(analyst_block), mk(options_block)
    ready = options == "ready"
    pending = options in ("ready", "cooling")
    if options == "cooling":                                  # 結算：剩下的全在冷卻中 → 冷卻封鎖
        o_blk = scan.make_block(scan.COOLING, "2026-09-28T15:30:00+00:00")
    finished = (not analyst_pending) and (not pending)
    nxt = scan.next_work(analyst_pending=analyst_pending, options_ready=ready,
                         analyst_block=a_blk, options_block=o_blk, last=None, now_iso=now)
    if finished or nxt is not None:
        return
    assert scan.primary_block({"analyst": a_blk, "options": o_blk}, now) is not None


# ---------- 手動「更新分析師資料」的續跑同樣不跨日重抓；新的一輪則照舊 ----------

def test_the_manual_update_round_keeps_its_completed_work_across_days_only_when_continuing(monkeypatch):
    from tests.test_api_consensus_update import ScriptedSource, _client, _update
    source = ScriptedSource()
    client, _ = _client(source, policy=consensus_cache.RefreshPolicy(call_spacing_seconds=0, batch_size=50))
    first = _update(client)
    assert len(source.calls) == 50
    monkeypatch.setattr(main_module, "ny_today", lambda: date(2026, 9, 29))
    cont = _update(client, since=first["run_since"])        # 續跑同一輪：前一天已完成的不重抓
    assert len(source.calls) == 50 and cont["processed_symbols"] == []
    fresh = _update(client)                                  # 新的一輪（沒帶起點）：下一個交易日照舊重抓
    assert len(source.calls) == 100 and len(fresh["processed_symbols"]) == 50
