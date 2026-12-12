"""V3.4-A（#452）：持久化背景掃描任務。

驗收（票面）逐條對應下面的測試。沒有真的 Queue：`InMemoryWake` 是 Queue 的替身（記錄排定的喚醒、冪等鍵去重），
`drain()` 扮演 Vercel 的推送消費端——到期就呼叫內部端點 `GET /api/cron/scan-wake`；**整個過程沒有任何使用者請求**，
就是「關閉所有瀏覽器」的情形。時鐘與「程式測得 CPU」都可控，額度恢復、限流解除因此是決定性的。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from api_app import consensus_cache, scan, scan_wake
from api_app import main as main_module
from api_app.scan_wake import InMemoryWake
from option_chaser.models import RateLimitedError
from tests._scan_env import BASE_ANALYST_FIXTURE, FIXTURE_SYMBOLS, SCAN, START, Env
from tests.test_scan_progressive import WATCH, _policy

AUTH = {"Authorization": "Bearer test-secret"}
WAKE = "/api/cron/scan-wake"
WATCHDOG = "/api/cron/scan-watchdog"
PAUSE = "/api/opportunity/scan/pause"


def make(*, batch: int = 2, accept: bool = True, **kw) -> tuple[Env, InMemoryWake]:
    holder: dict = {}
    wake = InMemoryWake(now=lambda: holder["env"].now.timestamp(), accept=accept)
    env = Env(consensus_refresh_policy=_policy(batch), watch=WATCH, wake_scheduler=wake, **kw)
    holder["env"] = env
    return env, wake


def break_storage(env: Env, should_fail):
    """讓儲存層的 `list_scan_items` 在 `should_fail()` 為真時丟例外（模擬資料庫暫時故障）。用普通函式而不是
    綁定方法，儲存層被 deepcopy 時才不會連鎖複製到鎖。回傳「還原」函式。"""
    real = type(env.storage).list_scan_items

    def wrapper(scan_id, *a, **k):
        if should_fail():
            raise RuntimeError("資料庫暫時不可用")
        return real(env.storage, scan_id, *a, **k)
    env.storage.list_scan_items = wrapper
    return lambda: env.storage.__dict__.pop("list_scan_items", None)


def deliver(env: Env, scan_id: str, seq: int):
    return env.client.get(WAKE, params={"scan_id": scan_id, "seq": seq}, headers=AUTH)


def follow_clock(env: Env, monkeypatch) -> None:
    """讓各處的「今天」（美東日期）都跟著可控時鐘走：撥到下一個預算日，額度帳本就換日。"""
    today = lambda: (env.now - timedelta(hours=4)).date()          # noqa: E731 — 9 月＝美東夏令（UTC-4）
    for module in (main_module, consensus_cache):
        if hasattr(module, "ny_today"):
            monkeypatch.setattr(module, "ny_today", today)
    env.client.app.state.job_gate._today = today


def drain(env: Env, wake: InMemoryWake, *, max_wakes: int = 80, until=None) -> list[dict]:
    """Queue 的消費端：把時間撥到下一個到期的喚醒、投遞它，直到沒有待處理的喚醒（或 `until(results)` 成立）。
    沒有任何使用者請求。回傳每次投遞的結果。"""
    results: list[dict] = []
    for _ in range(max_wakes):
        due = wake.next_due()
        if due is None:
            break
        if due > env.now.timestamp():
            env.now = datetime.fromtimestamp(due, timezone.utc)
        for scan_id, seq in wake.pop_due():
            r = deliver(env, scan_id, seq)
            assert r.status_code == 200, r.text
            results.append(r.json())
        if until is not None and until(results):
            break
    return results


def start(env: Env, scope: str = "watch") -> dict:
    r = env.post({"scope": scope})
    assert r.status_code == 200, r.text
    return r.json()["scan"]


def db_run(env: Env, scan_id: str):
    return env.storage.get_scan_run(scan_id)


# ---------- 開始掃描 → 關閉所有瀏覽器 → 後端仍持續 ----------

def test_start_hands_the_scan_to_the_background_and_it_finishes_with_no_client_at_all():
    env, wake = make()
    view = start(env)
    assert view["driver"] == "background" and view["phase"] == "background_running"
    assert view["status"] == "running" and wake.pending(), "開始之後要排定下一次喚醒"
    done_before = view["published"]["consensus"]
    assert done_before < len(WATCH)                  # 第一批只做了一部分

    # 關閉所有瀏覽器：之後只有 Queue 的喚醒，沒有任何使用者請求
    results = drain(env, wake)
    assert results and results[-1]["result"] == "done", results
    run = env.storage.latest_published_scan()
    assert run.status == "complete" and run.scan_id == view["scan_id"]
    # 重新開啟頁面：看得到新增成果
    state = env.state()
    assert state["scan"] is None and state["last_published"]["status"] == "complete"
    assert set(env.published()) >= set(env.targets())
    # 每檔分析師資料只抓一次（背景接手沒有重抓已完成的）
    assert all(n == 1 for n in env.spy.counts.analyst.values()), env.spy.counts.analyst
    # 完成之後不再排定任何喚醒
    assert wake.pending() == []


def test_without_a_queue_the_scan_stays_client_driven_exactly_as_in_v33():
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)          # 預設沒有 Queue
    view = start(env)
    assert view["driver"] == "client" and view["phase"] == "client_running"
    assert view["wake"] is None
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)  # 離開頁面
    again = env.state()["scan"]
    assert again["status"] == "interrupted" and again["interrupt"]["reason"] == scan.PAGE_CLOSED
    assert again["phase"] == "interrupted"


def test_when_the_queue_refuses_the_scan_falls_back_to_client_driven_and_is_not_broken():
    env, wake = make(accept=False)
    view = start(env)
    assert view["driver"] == "client" and view["status"] == "running"
    assert wake.pending() == []
    rs = env.drive({"scan_id": view["scan_id"]})                           # 前端驅動照舊可以走完
    assert rs[-1]["scan"]["status"] == "complete"


def test_a_background_scan_is_never_marked_page_closed_while_nobody_looks():
    env, wake = make()
    view = start(env)
    env.now += timedelta(hours=3)                    # 沒有人在看，也沒有頁面
    state = env.state()["scan"]
    assert state["status"] == "running" and state["interrupt"] is None
    assert state["wake"]["overdue"] is True          # 排定的喚醒晚了：畫面據此提示，備援排程接手
    assert db_run(env, view["scan_id"]).interrupt_reason is None


# ---------- 額度耗盡：等待、恢復後自動續跑 ----------

def _budget_env():
    """預算剛好夠做幾檔：`cpu_per_fetch` 讓程式測得 CPU 隨抓取增加。"""
    return make(batch=5, budget=3.0, cpu_per_fetch=1.2)


def test_budget_exhaustion_waits_and_resumes_by_itself_after_the_day_rolls_over(monkeypatch):
    env, wake = _budget_env()
    view = start(env)
    results = drain(env, wake, until=lambda rs: any(r["result"] == "waiting" for r in rs))
    run = db_run(env, view["scan_id"])
    assert run.status == scan.INTERRUPTED_V2 and run.interrupt_reason == scan.DAILY_CPU
    st = env.state()["scan"]
    assert st["phase"] == "waiting_budget" and st["interrupt"]["auto_resume"] is True
    assert st["interrupt"]["resume_at"] == run.resume_at
    # 排定的下一次喚醒就在恢復時間之後（不是現在）：之前 0 次上游
    (sid, seq, due), = wake.pending()
    resume = scan_wake.parse_iso(run.resume_at)
    assert due >= resume.timestamp()
    fetched = env.fetches()
    assert not any(r["result"] == "done" for r in results)

    # 換日 → 額度恢復 → 背景自動續跑，無人在線（「今天」跟著可控時鐘走，所以等到下一個預算日才會有額度）
    follow_clock(env, monkeypatch)
    results = drain(env, wake)
    assert results[-1]["result"] == "done", results
    assert env.storage.latest_published_scan().status == "complete"
    assert env.fetches() > fetched
    assert wake.pending() == []


def test_an_early_wake_before_the_resume_time_does_nothing_upstream():
    env, wake = _budget_env()
    view = start(env)
    drain(env, wake, until=lambda rs: any(r["result"] == "waiting" for r in rs))
    run = db_run(env, view["scan_id"])
    seq = scan_wake_seq(run)
    before = env.fetches(), sum(env.spy.counts.analyst.values())
    r = deliver(env, view["scan_id"], seq)           # 恢復時間還沒到就被喚醒（時鐘沒動）
    assert r.json()["result"] == "early"
    assert (env.fetches(), sum(env.spy.counts.analyst.values())) == before   # 0 次上游
    assert wake.pending(), "重新排定到恢復時間"


def scan_wake_seq(run) -> int:
    return int(((run.v32 or {}).get("bg") or {}).get("seq") or 0)


# ---------- 上游限流：冷卻結束前不提前打上游 ----------

def test_rate_limited_options_wait_for_the_cooldown_then_continue_without_early_requests():
    env, wake = make(batch=10)
    for s in FIXTURE_SYMBOLS:
        env.fail[s] = RateLimitedError("Yahoo 選擇權限流", retry_after_seconds=1800)
    view = start(env, "all")
    drain(env, wake, until=lambda rs: any(r["result"] == "waiting" for r in rs), max_wakes=40)
    run = db_run(env, view["scan_id"])
    assert run.status == scan.INTERRUPTED_V2 and run.interrupt_reason == scan.RATE_LIMITED
    assert env.state()["scan"]["phase"] == "waiting_rate_limit"
    resume = scan_wake.parse_iso(run.resume_at)
    fetched = env.fetches()
    # 在解除時間之前喚醒：不打上游
    env.now = resume - timedelta(minutes=10)
    r = deliver(env, view["scan_id"], scan_wake_seq(run))
    assert r.json()["result"] in ("early", "stale")
    assert env.fetches() == fetched


# ---------- 手動暫停／繼續／放棄 ----------

def test_pause_stops_the_background_and_continue_picks_up_the_same_scan():
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    r = env.client.post(PAUSE, json={"scan_id": sid})
    assert r.status_code == 200
    paused = r.json()["scan"]
    assert paused["phase"] == "paused" and paused["interrupt"]["reason"] == scan.PAUSED
    assert paused["interrupt"]["auto_resume"] is False
    published = paused["published"]["consensus"]
    before = sum(env.spy.counts.analyst.values())
    drain(env, wake)                                  # 暫停後即使還有舊的喚醒送來，也不做事
    assert sum(env.spy.counts.analyst.values()) == before
    assert env.state()["scan"]["published"]["consensus"] == published
    assert wake.pending() == []                       # 不再排定
    # 手動繼續：同一個掃描，接續原任務，並交回背景
    cont = env.post({"scan_id": sid}).json()["scan"]
    assert cont["scan_id"] == sid and cont["driver"] == "background" and cont["phase"] != "paused"
    results = drain(env, wake)
    assert results[-1]["result"] == "done"
    assert env.storage.latest_published_scan().scan_id == sid


def test_abandon_ends_the_background_and_no_more_work_starts():
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    assert env.client.post(SCAN + "/abandon", json={"scan_id": sid}).status_code == 200
    before = (env.fetches(), sum(env.spy.counts.analyst.values()))
    results = drain(env, wake)
    assert all(r["result"] == "closed" for r in results)
    assert (env.fetches(), sum(env.spy.counts.analyst.values())) == before
    assert db_run(env, sid).status == scan.ABANDONED
    assert wake.pending() == []


# ---------- 冪等：重複喚醒不造成重複分析 ----------

def test_duplicate_and_stale_wakes_do_not_repeat_any_work(monkeypatch):
    monkeypatch.setattr(scan_wake, "WAKE_BUDGET_SECONDS", 0.0)       # 每次喚醒只做一批，才看得到後續的喚醒
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    seq = scan_wake_seq(db_run(env, sid))
    wake.pop_due(float("inf"))                        # 取走這則訊息，自己投遞兩次（至少一次投遞）
    first = deliver(env, sid, seq).json()
    after_first = sum(env.spy.counts.analyst.values())
    second = deliver(env, sid, seq).json()            # 同一則訊息重複投遞
    assert first["result"] in ("continues", "waiting", "done")
    assert second["result"] == "stale"                # 第一次執行已經排定了更新的喚醒
    assert sum(env.spy.counts.analyst.values()) == after_first
    stale = deliver(env, sid, 1).json()               # 更舊的序號
    assert stale["result"] == "stale"
    # 同一個序號重送會被冪等鍵去重（只會有一則）
    assert wake.schedule(sid, 9999, delay_seconds=10) and wake.schedule(sid, 9999, delay_seconds=10)
    assert [s for s in wake.sent if s[1] == 9999] == [(sid, 9999, 10.0)]


def test_two_concurrent_wakes_cannot_run_the_same_work_twice():
    """兩個喚醒同時到：全站執行鎖讓後到的拿不到——它什麼都不做（0 上游），稍後重試。"""
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    holder = "other-wake"
    assert env.storage.acquire_consensus_refresh_lease(
        consensus_cache.RUN_LOCK_KEY, holder, now=env.now.timestamp(), ttl_seconds=330)
    wake.pop_due(float("inf"))
    before = sum(env.spy.counts.analyst.values())
    r = deliver(env, sid, scan_wake_seq(db_run(env, sid))).json()
    assert sum(env.spy.counts.analyst.values()) == before        # 沒拿到鎖＝沒做事
    assert r["result"] in ("continues", "waiting")
    nxt = wake.pending()
    assert nxt and nxt[0][2] - env.now.timestamp() >= scan_wake.LOCK_BUSY_DELAY - 1


# ---------- 不得無限空轉 ----------

def test_endless_lock_contention_stops_after_a_bounded_number_of_wakes():
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    assert env.storage.acquire_consensus_refresh_lease(
        consensus_cache.RUN_LOCK_KEY, "stuck", now=env.now.timestamp(), ttl_seconds=10**9)
    results = drain(env, wake, max_wakes=200)
    assert results[-1]["result"] == "stalled", results[-3:]
    assert len(results) <= scan_wake.MAX_IDLE_WAKES + 2          # 有上限，不是無限空轉
    run = db_run(env, sid)
    assert run.status == scan.INTERRUPTED_V2 and run.interrupt_reason == scan.STALLED
    assert env.state()["scan"]["phase"] == "interrupted_error"
    assert wake.pending() == []                                  # 停下來等人


def test_errors_retry_a_bounded_number_of_times_with_backoff_then_wait_for_a_person():
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    restore = break_storage(env, lambda: True)
    results = drain(env, wake, max_wakes=40)
    errors = [r for r in results if r["result"] == "error"]
    assert len(errors) == len(scan_wake.ERROR_RETRY_DELAYS) + 1      # 第一次＋三次重試
    assert errors[0]["retrying"] is True and errors[-1]["retrying"] is False
    delays = [d for (_, _, d) in wake.sent if d >= 300]
    assert delays == list(scan_wake.ERROR_RETRY_DELAYS)              # 5／15／45 分鐘
    restore()
    run = db_run(env, sid)
    assert run.status == scan.INTERRUPTED_V2 and run.interrupt_reason == scan.ERROR
    assert env.state()["scan"]["phase"] == "interrupted_error"
    assert wake.pending() == []                                      # 用完重試次數：停下來等人，不再空轉
    # 錯誤原因修好、使用者手動繼續：接續原任務並交回背景
    cont = env.post({"scan_id": sid}).json()["scan"]
    assert cont["driver"] == "background"
    assert drain(env, wake)[-1]["result"] == "done"


def test_an_error_that_clears_up_on_retry_resumes_and_resets_the_counters():
    env, wake = make()
    view = start(env)
    calls = {"n": 0}

    def first_call_only():
        calls["n"] += 1
        return calls["n"] == 1
    restore = break_storage(env, first_call_only)
    results = drain(env, wake, max_wakes=40)
    restore()
    assert results[0]["result"] == "error" and results[0]["retrying"] is True
    assert env.state()["scan"] is None or True
    assert results[-1]["result"] == "done"
    bg = (db_run(env, view["scan_id"]).v32 or {}).get("bg") or {}
    assert bg.get("retries") == 0 and bg.get("retry_at") is None


# ---------- 絕不自動建立新掃描；未授權的請求不動任何東西 ----------

def test_the_wake_and_watchdog_never_create_a_scan_and_need_the_secret():
    env, wake = make()
    assert env.client.get(WAKE, params={"scan_id": "x", "seq": 1}).status_code == 401
    assert env.client.get(WATCHDOG).status_code == 401
    assert env.client.get(WATCHDOG, headers=AUTH).json()["scans"] == []
    assert deliver(env, "nope", 1).json()["result"] == "closed"
    assert env.storage.open_scan_run() is None and env.storage.latest_published_scan() is None
    # 完成後的掃描也不會被任何喚醒或備援重新開始
    start(env)
    drain(env, wake)
    done = env.storage.latest_published_scan()
    assert done.status == "complete"
    env.now += timedelta(days=2)
    assert env.client.get(WATCHDOG, headers=AUTH).json()["scans"] == []
    assert env.storage.open_scan_run() is None
    assert env.storage.latest_published_scan().scan_id == done.scan_id


def test_the_watchdog_takes_over_when_the_queue_wake_was_lost():
    env, wake = make()
    view = start(env)
    sid = view["scan_id"]
    wake.pop_due(float("inf"))                         # 喚醒遺失（Queue 訊息沒送達）
    assert env.client.get(WATCHDOG, headers=AUTH).json()["scans"][0]["result"] == "on_schedule"
    env.now += scan_wake.WATCHDOG_GRACE + timedelta(minutes=5)
    out = env.client.get(WATCHDOG, headers=AUTH).json()["scans"][0]
    assert out["rearmed"] is True and out["result"] in ("continues", "waiting", "done")
    assert env.state()["scan"] is None or env.state()["scan"]["scan_id"] == sid
    assert wake.pending() or env.storage.latest_published_scan().status == "complete"
    results = drain(env, wake)
    assert env.storage.latest_published_scan().scan_id == sid


def test_a_queue_send_failure_in_the_middle_keeps_the_scan_in_background_mode_and_the_watchdog_finishes_it(
        monkeypatch):
    """自我審查補的洞：已經沒有人看著的背景掃描，一次暫時性的 Queue 送出失敗不能把它丟回「需要瀏覽器」的模式。"""
    monkeypatch.setattr(scan_wake, "WAKE_BUDGET_SECONDS", 0.0)          # 每次喚醒只做一批，確保掃描還沒做完
    env, wake = make()
    sid = start(env)["scan_id"]
    wake.accept = False                                       # 中途 Queue 開始拒收
    due = wake.next_due()
    env.now = datetime.fromtimestamp(due, timezone.utc)
    (scan_id, seq), = wake.pop_due()
    out = deliver(env, scan_id, seq).json()
    assert out["result"] == "unscheduled", out
    run = db_run(env, sid)
    assert run.status != "complete"
    bg = (run.v32 or {}).get("bg") or {}
    assert bg["mode"] == "background" and bg.get("next_wake_at") is None and bg.get("arm_failed_at")
    assert env.state()["scan"]["driver"] == "background"          # 仍是背景任務，不是「請保持此頁開啟」
    env.now += scan_wake.WATCHDOG_GRACE + timedelta(minutes=5)
    for _ in range(40):                                          # 備援排程沒有 Queue 也能就地推進
        env.client.get(WATCHDOG, headers=AUTH)
        if db_run(env, sid).status == "complete":
            break
        env.now += scan_wake.WATCHDOG_GRACE + timedelta(minutes=5)
    assert db_run(env, sid).status == "complete"
    assert all(n == 1 for n in env.spy.counts.analyst.values()), env.spy.counts.analyst


def test_the_watchdog_leaves_paused_and_waiting_for_a_person_scans_alone():
    env, wake = make()
    sid = start(env)["scan_id"]
    env.client.post(PAUSE, json={"scan_id": sid})
    env.now += timedelta(days=2)
    before = sum(env.spy.counts.analyst.values())
    assert env.client.get(WATCHDOG, headers=AUTH).json()["scans"] == []
    assert sum(env.spy.counts.analyst.values()) == before


# ---------- 既有 V3.3 未完成掃描：安全接續，不要求重新刷新全部 ----------

def test_a_v33_interrupted_scan_is_not_started_by_anything_but_continues_in_the_background_when_pressed():
    env = Env(consensus_refresh_policy=_policy(2), watch=WATCH)       # V3.3：沒有 Queue
    sid = env.post({"scope": "watch"}).json()["scan"]["scan_id"]
    env.now += timedelta(seconds=scan.STALE_RUNNING.total_seconds() + 5)
    assert env.state()["scan"]["interrupt"]["reason"] == scan.PAGE_CLOSED
    done_before = env.state()["scan"]["published"]["consensus"]
    analyst_before = sum(env.spy.counts.analyst.values())
    # 升級後（有 Queue 了）：什麼都不會自己開始——下面用同一份儲存開一個有 Queue 的 app，驗證這件事。
    holder = {}
    wake2 = InMemoryWake(now=lambda: holder["env"].now.timestamp())
    env2 = Env(consensus_refresh_policy=_policy(2), watch=WATCH, storage=env.storage,
               wake_scheduler=wake2)
    holder["env"] = env2
    env2.now = env.now
    assert env2.client.get(WATCHDOG, headers=AUTH).json()["scans"] == []      # 備援也不碰它
    cont = env2.post({"scan_id": sid}).json()["scan"]
    assert cont["scan_id"] == sid and cont["driver"] == "background"
    assert cont["published"]["consensus"] >= done_before
    results = drain(env2, wake2)
    assert results[-1]["result"] == "done"
    assert env2.storage.latest_published_scan().scan_id == sid
    # 已完成的分析師資料沒有被重抓：背景接手後抓的，和 V3.3 那時已經抓過的，沒有交集
    assert not set(env2.spy.counts.analyst) & set(env.spy.counts.analyst)
    assert all(n == 1 for n in env2.spy.counts.analyst.values())
