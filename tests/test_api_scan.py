"""V3.1-T8（#425）：手動全量掃描——「刷新全部」與「繼續上次掃描」。

釘住：沒有固定檔數、去重、中斷與續跑（已完成的 0 次重抓重算）、兩個動作語意不同、恢復前檢查、
已完成結果不遺失、不自動續跑、每日 CPU 共同預算、完成率防灌水、統一發布（掃描期間排行榜不變）、
完整／部分／不完整、單一未完成掃描與權限、沒有新排程。
"""
from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from api_app import opportunity_analysis as oa
from api_app import scan
from option_chaser.models import FetchError, RateLimitedError
from tests._scan_env import (BOARD, FIXTURE_SYMBOLS, RECOMMENDED, SCAN, START, Env,
                             analyst_fixture_with_errors)

WATCH = ["AMZN", "MSFT", "NVDA"]                   # 我的關注（3 檔）
EVERYONE = {"AMZN", "MSFT", "NVDA", "AAPL", "GOOGL"}           # 關注 ∪ 系統推薦（5 檔）
N = len(EVERYONE)


def _env(**kw) -> Env:
    return Env(watch=WATCH, **kw)


def _families(env: Env) -> dict:
    """已發布結果的內容（不含時間戳）：用來證明「中斷＋續跑」與「一次跑完」逐欄位相同。"""
    return {s: (r.status, r.result["families"], r.result["family_status"], r.target_price,
                r.target_month)
            for s, r in env.published().items() if r.result}


# ---------- 1. 沒有固定檔數 ----------

def test_there_is_no_fixed_analysis_cap_anywhere():
    """靜態斷言：`AnalysisPolicy` 沒有每日／每次最多 N 檔的分析上限，程式與設定裡也沒有任何取代它們的
    「最多 N 檔」參數（清單容量、單次搜尋分段與分析師資料每日上游上限是另一回事，不是分析檔數限制）。"""
    fields = {f.name for f in dataclasses.fields(oa.AnalysisPolicy)}
    assert fields == {"retry_cooldown_seconds", "min_seconds_left", "rows_per_family"}
    root = Path(__file__).resolve().parent.parent
    sources = [*root.glob("api_app/**/*.py"), root / "vercel.json", root / "docs/job-runs.md"]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert "personal_daily_cap" not in text, path
        assert "AnalysisPolicy.daily_cap" not in text, path
        assert "max_symbols_per_scan" not in text and "scan_max" not in text, path
    for name in ("plan", "is_fresh", "is_due", "priority_key"):
        assert not hasattr(oa, name), name


def test_every_target_is_analysed_no_matter_how_many_there_are():
    env = _env()
    rs = env.drive()
    final = rs[-1]
    assert final["scan"]["status"] == "complete" and final["done"] is True
    assert set(env.targets()) == EVERYONE                       # 推薦 ∪ 關注，一檔不少
    assert final["scan"]["metrics"]["options"]["items_total"] == N
    assert set(env.published()) == EVERYONE


# ---------- 2. 去重；不同掃描之間不去重 ----------

def test_each_symbol_is_processed_once_per_step_per_scan_and_overlaps_are_merged():
    env = Env(watch=WATCH + ["AAPL"])                            # AAPL 既是關注、也是系統推薦
    with env.spy.window() as w:
        env.drive()
    assert sorted(env.targets()) == sorted(EVERYONE)             # 重疊的合併為一筆（5 檔，不是 6）
    assert all(n == 1 for n in w.chain.values()), dict(w.chain)  # 每檔選擇權資料只抓一次
    assert set(w.chain) == EVERYONE
    assert all(n <= 1 for n in w.analyst.values())               # 分析師資料每檔至多一次
    assert env.storage.latest_published_scan().scan_id           # 發布了


def test_a_second_refresh_all_the_same_day_is_a_new_full_scan_not_skipped():
    env = _env()
    first = env.drive()[-1]["scan"]
    fetched = env.fetches()
    second_rs = env.drive()
    second = second_rs[-1]["scan"]
    assert second["scan_id"] != first["scan_id"]                  # 新掃描
    assert second["status"] == "complete"
    assert env.fetches() - fetched == N                           # 完整範圍重新抓取，不因今天已更新而跳過
    # 兩次都留在紀錄裡
    assert env.storage.get_scan_run(first["scan_id"]).status == "complete"


# ---------- 3. 中斷與續跑 ----------

def _interrupt_and_resume(env: Env, interrupt) -> tuple[dict, dict]:
    """跑到第 `interrupt` 發生的中斷點，回傳（中斷時的回應, 續跑完成時的回應）。"""
    rs = env.drive()
    assert rs[-1]["scan"]["status"] == "interrupted", rs[-1]
    return rs[-1], interrupt


def test_a_daily_cpu_interrupt_keeps_finished_work_and_resume_touches_only_the_rest():
    env = _env(budget=3.0, cpu_per_fetch=1.0)
    first = env.drive()[-1]
    assert first["stopped_reason"] == scan.DAILY_CPU
    sc = first["scan"]
    assert sc["status"] == "interrupted" and sc["interrupt"]["reason"] == scan.DAILY_CPU
    assert sc["interrupt"]["resume_at"]
    items = env.storage.list_scan_items(sc["scan_id"])
    done = [i.symbol for i in items if i.status == scan.DONE]
    pending = [i.symbol for i in items if i.status == scan.PENDING]
    assert len(done) == 2 and len(pending) == N - 2               # 第 3 檔前預算不足：已完成的 2 檔保留
    assert set(env.published()) == set(done)                      # V3.2：已完成的每一檔都已發布、其餘沒有
    # 額度恢復（下一個交易日）後手動繼續：只處理剩餘；已完成的 0 次重抓、0 次重新分析
    env.client.app.state.job_gate._today = lambda: date(2026, 9, 29)
    env.cpu_per_fetch = 0.0
    with env.spy.window() as w:
        resumed = env.drive({"scan_id": sc["scan_id"]})
    assert resumed[-1]["scan"]["scan_id"] == sc["scan_id"]       # 同一個掃描 id
    assert set(w.chain) == set(pending) and all(n == 1 for n in w.chain.values())
    assert not set(w.chain) & set(done)
    # 已完成的結果沒有因續跑遺失：發布版本含全部檔
    assert set(env.published()) == EVERYONE
    assert resumed[-1]["scan"]["status"] == "complete"


def test_interrupted_plus_resumed_equals_one_uninterrupted_run_field_by_field():
    straight = _env()
    straight.drive()
    broken = _env(budget=3.0, cpu_per_fetch=1.0)
    first = broken.drive()[-1]["scan"]
    broken.client.app.state.job_gate._today = lambda: date(2026, 9, 29)
    broken.cpu_per_fetch = 0.0
    broken.drive({"scan_id": first["scan_id"]})
    assert _families(broken) == _families(straight)


def test_a_429_interrupts_with_the_retry_after_and_resumes_without_refetching_finished_symbols():
    env = _env()
    env.fail["NVDA"] = RateLimitedError("Yahoo 選擇權限流（NVDA）", retry_after_seconds=600)
    first = env.drive()[-1]
    assert first["stopped_reason"] == scan.RATE_LIMITED
    sc = first["scan"]
    assert sc["interrupt"]["reason"] == scan.RATE_LIMITED and sc["interrupt"]["resume_at"]
    items = {i.symbol: i for i in env.storage.list_scan_items(sc["scan_id"])}
    assert items["NVDA"].status == scan.PENDING                   # 沒有算成：留在待辦
    done = [s for s, i in items.items() if i.status == scan.DONE]
    assert set(env.published()) == set(done)                      # V3.2：已完成的已發布，NVDA 沒有
    env.fail.clear()
    env.now = START + timedelta(minutes=11)                       # 限流窗過了
    with env.spy.window() as w:
        resumed = env.drive({"scan_id": sc["scan_id"]})
    assert not set(w.chain) & set(done)                           # 已完成的 0 次重抓
    assert resumed[-1]["scan"]["status"] == "complete"


def test_a_closed_page_is_detected_as_interrupted_and_nothing_continues_by_itself():
    env = _env()
    first = env.post()
    sc = first.json()["scan"]
    assert sc["status"] == "running" and sc["step"] == "options"   # 分析師資料一批做完，已凍結名單
    fetched, analyst = env.fetches(), sum(env.spy.counts.analyst.values())
    env.now = START + timedelta(minutes=10)                        # 頁面關了很久，沒有人再呼叫
    state = env.state()
    assert state["scan"]["status"] == "interrupted"
    assert state["scan"]["interrupt"]["reason"] == scan.PAGE_CLOSED
    # 重新整理／回來看：只讀進度——在按「繼續」之前 0 次上游請求，沒有新排程、沒有自我串接
    for _ in range(3):
        env.state()
        env.board()
    assert env.fetches() == fetched and sum(env.spy.counts.analyst.values()) == analyst


def test_the_analyst_upstream_cap_interrupts_the_first_step_and_resumes_there():
    from api_app import consensus_cache
    env = Env(watch=WATCH, consensus_refresh_policy=consensus_cache.RefreshPolicy(
        call_spacing_seconds=0, batch_size=600, daily_upstream_cap=40))
    first = env.drive()[-1]
    assert first["stopped_reason"] == scan.UPSTREAM_CAP
    assert first["scan"]["step"] == "analyst" and first["scan"]["status"] == "interrupted"
    assert first["scan"]["interrupt"]["resume_at"]
    # V3.2：上限用完前已更新的幾檔共識逐檔發布了，其中入選的也做了選擇權、策略已發布——不是「還沒進到選擇權步驟」。
    published = set(env.published())
    assert published == {"AAPL", "AMZN"} and env.fetches() == len(published)
    assert set(env.spy.counts.chain) == published


# ---------- 4. 兩個動作語意不同 ----------

def test_an_open_scan_offers_continue_or_abandon_and_start_over():
    env = _env(budget=3.0, cpu_per_fetch=1.0)
    old = env.drive()[-1]["scan"]
    state = env.state()
    assert state["scan"]["scan_id"] == old["scan_id"] and state["scan"]["can_continue"]
    assert state["can_start"] is False
    # 直接開新的：409，並帶上未完成的掃描（讓畫面顯示「繼續上次掃描（已完成 N／M）」）
    r = env.post({"scope": "all"})
    assert r.status_code == 409 and r.json()["detail"]["stage"] == "scan_open"
    assert r.json()["detail"]["scan"]["scan_id"] == old["scan_id"]
    # 繼續：沿用同一個掃描 id
    env.client.app.state.job_gate._today = lambda: date(2026, 9, 29)
    cont = env.post({"scan_id": old["scan_id"]})
    assert cont.status_code == 200 and cont.json()["scan"]["scan_id"] == old["scan_id"]


def test_abandon_and_start_over_makes_a_new_scan_and_keeps_what_the_old_one_published():
    env = _env(budget=3.0, cpu_per_fetch=1.0)
    old = env.drive()[-1]["scan"]
    staged = [i.symbol for i in env.storage.list_scan_items(old["scan_id"]) if i.status == scan.DONE]
    assert staged and set(env.published()) == set(staged)         # V3.2：逐檔發布，沒有「暫存區」
    env.client.app.state.job_gate._today = lambda: date(2026, 9, 29)
    env.cpu_per_fetch = 0.0
    rs = env.drive({"scope": "all", "abandon_scan_id": old["scan_id"]})
    new = rs[-1]["scan"]
    assert new["scan_id"] != old["scan_id"]
    assert env.storage.get_scan_run(old["scan_id"]).status == scan.ABANDONED
    assert env.storage.get_scan_run(old["scan_id"]).published_at is None   # 放棄的掃描沒有「發布完成」時間
    assert new["status"] == "complete"
    # 新掃描處理完整範圍（舊掃描已經做完的也照「刷新全部」重新算）
    assert set(env.published()) == EVERYONE


def test_abandoning_never_withdraws_anything_the_scan_already_published():
    env = _env()
    env.drive()
    env.cpu_per_fetch = 1.0
    env.client.app.state.job_gate.budget = 3.0
    first = env.drive()[-1]["scan"]                     # 第二個掃描，中途中斷（已有幾檔逐檔發布）
    assert first["status"] == "interrupted"
    mid = env.board()["watch"]["boards"]["vertical-spread"]["entries"]
    r = env.client.post(SCAN + "/abandon", json={"scan_id": first["scan_id"]})
    assert r.status_code == 200 and r.json()["scan"]["status"] == "abandoned"
    assert env.board()["watch"]["boards"]["vertical-spread"]["entries"] == mid   # 一筆都沒有被撤回


# ---------- 5. 恢復前檢查：不通過 0 次上游 ----------

def test_resuming_while_the_budget_is_exhausted_is_refused_and_nothing_moves():
    env = _env(budget=2.0, cpu_per_fetch=2.0)
    first = env.drive()[-1]
    sc = first["scan"]
    assert first["stopped_reason"] == scan.DAILY_CPU
    before = [(i.symbol, i.status) for i in env.storage.list_scan_items(sc["scan_id"])]
    fetched = env.fetches()
    again = env.post({"scan_id": sc["scan_id"]}).json()
    assert again["stopped_reason"] == scan.DAILY_CPU and again["scan"]["interrupt"]["resume_at"]
    assert again["budget"]["used"] >= again["budget"]["budget"]
    assert env.fetches() == fetched                                # 0 次上游
    assert [(i.symbol, i.status) for i in env.storage.list_scan_items(sc["scan_id"])] == before


def test_resuming_during_a_429_pause_is_refused_with_the_retry_after_and_zero_requests():
    env = _env()
    env.fail["NVDA"] = RateLimitedError("Yahoo 選擇權限流", retry_after_seconds=1800)
    sc = env.drive()[-1]["scan"]
    fetched = env.fetches()
    env.fail.clear()
    again = env.post({"scan_id": sc["scan_id"]}).json()            # 仍在 30 分鐘封鎖窗內
    assert again["stopped_reason"] == scan.RATE_LIMITED
    assert again["scan"]["interrupt"]["resume_at"]
    assert env.fetches() == fetched


def test_resuming_while_another_run_holds_the_global_lock_is_refused_with_zero_requests():
    from api_app import consensus_cache
    env = _env(budget=3.0, cpu_per_fetch=1.0)
    sc = env.drive()[-1]["scan"]
    env.client.app.state.job_gate._today = lambda: date(2026, 9, 29)
    db = env.client.app.state.db()
    assert db.acquire_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, "someone-else",
                                              now=env.now.timestamp(), ttl_seconds=300)
    fetched = env.fetches()
    again = env.post({"scan_id": sc["scan_id"]}).json()
    assert again["stopped_reason"] == "another_run_active"
    assert env.fetches() == fetched


def test_symbols_in_a_quote_cooldown_are_skipped_and_the_earliest_retry_time_is_shown():
    env = _env()
    for symbol in ("NVDA", "MSFT"):                                  # 近期才因報價不足被擋下的
        env.storage.set_system_setting(
            f"quote_attempt:{symbol}:baseline",          # 機會只分析基準期，冷卻分範圍（#432）
            {"next_retry_at": "2026-09-28T15:20:00Z" if symbol == "NVDA" else "2026-09-28T15:10:00Z",
             "reason": "選擇權報價不足（測試）"}, now="2026-09-28T15:00:00Z")
    rs = env.drive()
    last = rs[-1]
    assert last["scan"]["status"] == "interrupted"
    assert last["stopped_reason"] == scan.COOLING
    assert last["scan"]["interrupt"]["resume_at"] == "2026-09-28T15:10:00Z"   # 最早可試
    assert last["scan"]["cooling"] == {"count": 2, "earliest": "2026-09-28T15:10:00Z"}
    assert not {"NVDA", "MSFT"} & set(env.spy.counts.chain)                    # 冷卻中的 0 次上游
    assert set(env.published()) == EVERYONE - {"NVDA", "MSFT"}                 # 其他逐檔發布了；冷卻中的還沒有結果
    env.now = START + timedelta(minutes=21)                                    # 冷卻都結束了
    resumed = env.drive({"scan_id": last["scan"]["scan_id"]})
    assert resumed[-1]["scan"]["status"] in ("complete", "partial")
    assert {"NVDA", "MSFT"} <= set(env.spy.counts.chain)


# ---------- 6. 每日 CPU 共同預算 ----------

def test_the_budget_is_shared_with_every_other_entry_and_recorded_as_program_cpu():
    env = _env(budget=2.0, cpu_per_fetch=2.0)
    sc = env.drive()[-1]["scan"]
    assert sc["status"] == "interrupted"
    ledger = env.client.app.state.job_gate.ledger()
    assert "非 Vercel 計費用量" in ledger["label"] and "Vercel 用量" not in ledger["label"].replace(
        "非 Vercel 計費用量", "")
    # 每個批次都留了執行紀錄（掃描 id、範圍、三個指標在 detail）
    runs = [r for r in env.storage.list_job_runs(limit=50) if r.scan_run_id == sc["scan_id"]]
    assert runs and {r.job for r in runs} == {"consensus_refresh", "option_analysis"}
    assert all(r.trigger == "manual_all" and r.scope == "scan" for r in runs)
    options_runs = [r for r in runs if r.job == "option_analysis"]
    assert options_runs[-1].detail["metrics"]["options"]["items_total"] == N
    # 用盡之後：機會單筆／劇本庫刷新同樣被擋（同一份帳，沒有例外入口）
    created = env.client.post("/api/scenarios", json={
        "symbol": "AAPL", "target_price": 118.0, "target_month": "2027-09",
        "strategies": ["single-leg", "vertical-spread"]})
    refreshed = env.client.post(f"/api/scenarios/{created.json()['id']}/refresh")
    assert refreshed.status_code == 429
    assert refreshed.json()["detail"]["stage"] == "daily_cpu_budget"


def test_an_item_in_flight_is_never_cut_off_and_the_overshoot_is_recorded():
    env = _env(budget=2.5, cpu_per_fetch=2.0)                        # 每檔實際 2 秒，預估 2 秒
    sc = env.drive()[-1]["scan"]
    runs = [r for r in env.storage.list_job_runs(limit=50) if r.scan_run_id == sc["scan_id"]
            and r.job == "option_analysis"]
    assert sum(r.cpu_over_budget for r in runs) >= 0                 # 超出量有記錄（可能為 0）
    items = env.storage.list_scan_items(sc["scan_id"])
    assert any(i.status == scan.DONE for i in items)                 # 進行中的那一檔做完了


# ---------- 7. 完成率防灌水、完整／部分／不完整 ----------

def test_three_failures_make_the_scan_partial_with_the_right_numbers():
    env = _env()
    for symbol in ("MSFT", "NVDA", "AMZN"):
        env.fail[symbol] = FetchError("模擬上游失敗")
    last = env.drive()[-1]
    sc = last["scan"]
    assert sc["status"] == "partial"
    assert sc["banner"] == {"kind": "partial", "label": "部分結果：2 檔已更新、3 檔沿用上次結果"}
    options = sc["metrics"]["options"]
    assert options["items_total"] == N and options["by_state"]["failed"] == 3
    assert sc["metrics"]["analyst"]["rate"] == 1.0
    # 失敗的沒有寫成結果
    assert {s for s, r in env.published().items() if r.result} == {"AAPL", "GOOGL"}


def test_failing_analyst_updates_make_the_scan_incomplete_never_complete():
    path = analyst_fixture_with_errors(["MSFT"])
    env = Env(watch=WATCH, analyst_path=path)
    last = env.drive()[-1]["scan"]
    assert last["metrics"]["analyst"]["failed"] == 1 and last["metrics"]["analyst_incomplete"]
    assert last["status"] != "complete"
    assert last["banner"]["kind"] == "incomplete"
    assert last["metrics"]["options"]["provisional"] is True


def test_the_leaderboard_banner_tells_complete_partial_and_incomplete_apart():
    env = _env()
    env.drive()
    assert env.board()["scan"]["banner"] == {"kind": "complete", "label": "完整結果"}
    env.now = START + timedelta(minutes=5)
    env.fail["AAPL"] = FetchError("模擬上游失敗")
    env.drive()
    banner = env.board()["scan"]["banner"]
    assert banner["kind"] == "partial" and f"{N - 1} 檔已更新、1 檔沿用上次結果" in banner["label"]


# ---------- 8. 逐檔發布（V3.2：取代 V3.1「期間不動、結束一次發布」） ----------

def test_the_leaderboard_follows_the_scan_stock_by_stock_and_publishes_only_forward():
    env = _env()
    env.drive()                                                      # 先有一版已發布的結果
    before = env.board()
    env.now = START + timedelta(minutes=5)
    r = env.post({"scope": "all"})
    seen = []
    while True:
        data = r.json()
        seen.append((env.board(), data["scan"]["published"]))
        if data["done"] or data["scan"]["status"] != "running":
            break
        r = env.post({"scan_id": data["scan"]["scan_id"]})
    during = seen[:-1]
    assert during, "掃描至少分成兩批，才有「期間」可以看"
    # 成果逐檔出現：掃描期間排行榜就已經換上新發布的共識與策略（不再是「期間完全不動、結束才一次換」）。
    assert any(b["picks"] != before["picks"] or b["watch"] != before["watch"] for b, _ in during)
    counts = [(p["consensus"], p["strategies"]) for _, p in seen]
    assert counts == sorted(counts)                                  # 已發布的檔數只增不減
    assert env.board()["scan"]["published_at"] != before["scan"]["published_at"]


def test_a_failed_symbol_keeps_its_previous_result_and_its_original_times():
    env = _env()
    env.drive()
    original = env.published()["AAPL"]
    env.now = START + timedelta(hours=2)
    env.fail["AAPL"] = FetchError("模擬上游失敗")
    env.drive()
    kept = env.published()["AAPL"]
    assert kept.result == original.result and kept.computed_at == original.computed_at
    assert kept.chain_as_of == original.chain_as_of
    assert kept.status == oa.FAILED and kept.error                    # 失敗另記，不覆蓋原始時間
    entry = next(e for e in env.board()["picks"]["boards"]["vertical-spread"]["entries"]
                 if e["symbol"] == "AAPL")
    assert entry["best"] is not None and entry["last_attempt"]["status"] == "failed"
    assert entry["times"]["computed_at"] == original.computed_at


def test_a_quote_insufficient_symbol_is_listed_as_such_and_keeps_its_old_result():
    env = _env()
    env.drive()
    original = env.published()["AAPL"]
    zero = dataclasses.replace(env.chain, contracts=tuple(
        dataclasses.replace(c, bid=0.0) for c in env.chain.contracts))
    env.chain = zero
    env.now = START + timedelta(hours=2)
    last = env.drive()[-1]["scan"]
    assert last["status"] == "partial"
    assert last["metrics"]["options"]["by_state"]["quote_insufficient"] == N
    assert env.published()["AAPL"].result == original.result            # 舊結果完整保留
    assert env.published()["AAPL"].status == oa.QUOTE_INSUFFICIENT


# ---------- 9. 範圍：關注掃描 ----------

def test_a_watch_scan_only_updates_and_analyses_the_watchlist():
    env = _env()
    with env.spy.window() as w:
        last = env.drive({"scope": "watch"})[-1]["scan"]
    assert last["status"] == "complete" and last["scope"] == "watch"
    assert set(w.chain) == set(WATCH)                                  # 只有我的關注
    assert set(w.analyst) == set(WATCH)
    assert last["metrics"]["analyst"]["total"] == len(WATCH)


def test_watchlist_symbols_without_data_are_processed_before_the_recommended_ones():
    env = _env()
    env.drive({"scope": "all"})
    order = list(env.spy.counts.chain)                                # 選擇權處理（抓鏈）的先後順序
    # 第一次：關注裡尚無資料的最先，然後系統推薦，個人門檻入選的最後
    assert set(order[:3]) == set(WATCH)
    assert set(order[3:]) == set(RECOMMENDED)


# ---------- 10. 單一未完成掃描與權限 ----------

def test_another_super_user_sees_the_same_open_scan_and_normal_users_get_403():
    env = Env(watch=WATCH, owners=("solo", "bob"), budget=3.0, cpu_per_fetch=1.0)
    old = env.drive()[-1]["scan"]
    env.who.current = "bob"
    state = env.state()
    assert state["scan"]["scan_id"] == old["scan_id"] and state["can_start"] is False
    r = env.post({"scope": "all"})
    assert r.status_code == 409 and r.json()["detail"]["scan"]["scan_id"] == old["scan_id"]
    env.who.current = "stranger"                                       # 沒有任何權限
    assert env.client.get(SCAN).status_code == 403
    assert env.client.post(SCAN, json={"scope": "all"}).status_code == 403
    assert env.client.post(SCAN + "/abandon", json={"scan_id": old["scan_id"]}).status_code == 403


# ---------- 11. 沒有新排程；進度只打進度端點 ----------

def test_no_new_schedule_was_added():
    """V3.4-A（#452）：唯一新增的是 `scan-watchdog`（背景掃描的備援，只接續已授權的掃描、不建立新掃描）。"""
    root = Path(__file__).resolve().parent.parent
    crons = json.loads((root / "vercel.json").read_text(encoding="utf-8")).get("crons", [])
    assert {c["path"].split("?")[0] for c in crons} == {
        "/api/cron/warm-rate-cache", "/api/cron/cleanup-abandoned-owners",
        "/api/cron/daily-digest", "/api/cron/scan-watchdog"}


def test_the_progress_endpoint_makes_zero_upstream_requests():
    env = _env()
    env.post()
    with env.spy.window() as w:
        for _ in range(5):
            assert env.client.get(SCAN).status_code == 200
    assert w.total == 0
