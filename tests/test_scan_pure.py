"""V3.1-T8（#425）：手動全量掃描的純函式——順序、凍結、完成指標（防灌水）、橫幅、恢復前檢查。

不打上游、不碰資料庫：狀態機的規則在這裡，用假時鐘與假資料測。
"""
from __future__ import annotations

from datetime import datetime, timezone

from api_app import scan
from api_app.scan import Candidate

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


def _c(sym, **kw):
    return Candidate(symbol=sym, **kw)


# ---------- 順序（只是順序，不是上限） ----------

def test_order_is_watch_without_data_then_recommended_then_other_watch_then_personal():
    cands = [_c("P1", personal=True), _c("W2", watched=True, has_data=True),
             _c("R1", recommended=True), _c("W1", watched=True, has_data=False),
             _c("R2", recommended=True)]
    assert [c.symbol for c in scan.order(cands)] == ["W1", "R1", "R2", "W2", "P1"]


def test_within_a_tier_the_cheaper_estimate_goes_first_so_one_big_stock_cannot_eat_the_budget():
    cands = [_c("AMD", recommended=True, est_cost=55.0), _c("DUK", recommended=True, est_cost=1.2),
             _c("BAC", recommended=True, est_cost=1.6)]
    assert [c.symbol for c in scan.order(cands)] == ["DUK", "BAC", "AMD"]


def test_overlapping_sources_are_merged_into_one_item():
    cands = [_c("AAA", recommended=True), _c("AAA", watched=True, has_data=True),
             _c("AAA", personal=True)]
    [only] = scan.order(cands)
    assert (only.recommended, only.watched, only.personal) == (True, True, True)
    assert only.origin == scan.ORIGIN_WATCHED
    assert scan.tier(only) == 1                           # 推薦（有資料的關注不再排最前）


def test_no_cap_every_candidate_is_kept():
    cands = [_c(f"S{i:03d}", recommended=True) for i in range(500)]
    assert len(scan.order(cands)) == 500


def test_the_frozen_entry_carries_origin_and_the_analysis_conditions():
    c = _c("AAA", recommended=True, watched=True)
    e = scan.frozen_entry(c, mean=120.0, month="2027-09", enabled=["single-leg"])
    assert e["symbol"] == "AAA" and e["recommended"] and e["watched"] and not e["personal"]
    assert (e["mean"], e["target_month"], e["enabled"]) == (120.0, "2027-09", ["single-leg"])


# ---------- 完成指標：防灌水 ----------

def _items(valid=0, **states):
    rows = [{"recommended": True, "status": scan.DONE, "result_state": "done"}
            for _ in range(valid)]
    for state, n in states.items():
        status = {"failed": scan.FAILED}.get(state, scan.DONE if state not in
                                            ("pending", "queued") else scan.PENDING)
        rows += [{"recommended": True, "status": status, "result_state": state}
                 for _ in range(n)]
    return rows


def test_the_denominator_never_shrinks_80_valid_of_100():
    """推薦母體 100 檔：80 檔有效完成、10 檔報價不足、5 檔逾時、3 檔失敗、2 檔待計算
    → 選擇權有效分析完成率 80%、分母 100。"""
    items = _items(valid=80, quote_insufficient=10, timed_out=5, failed=3, pending=2)
    m = scan.compute_metrics(analyst_total=500, analyst_done=500, analyst_failed=0,
                             items=items, scope="all")
    assert m["options"]["population"] == 100 and m["options"]["valid"] == 80
    assert m["options"]["rate"] == 0.8
    assert m["options"]["pending"] == 2
    assert m["analyst"]["rate"] == 1.0 and m["analyst_incomplete"] is False


def test_every_clear_result_counts_as_a_valid_completion():
    items = _items(valid=1, no_candidates=1, expiry_insufficient=1, no_profitable_strategy=1,
                   direction_unclear=1)
    m = scan.compute_metrics(analyst_total=1, analyst_done=1, analyst_failed=0, items=items,
                             scope="all")
    assert m["options"]["valid"] == 5 and m["options"]["rate"] == 1.0


def test_nothing_that_is_not_a_clear_result_counts():
    for state in ("quote_insufficient", "timed_out", "failed", "pending", "queued", "unavailable"):
        items = _items(**{state: 4})
        m = scan.compute_metrics(analyst_total=1, analyst_done=1, analyst_failed=0,
                                 items=items, scope="all")
        assert m["options"]["valid"] == 0 and m["options"]["population"] == 4, state


def test_only_recommended_symbols_make_up_the_population_for_a_full_scan():
    items = _items(valid=3) + [{"recommended": False, "status": scan.FAILED,
                                "result_state": "failed"}] * 7
    m = scan.compute_metrics(analyst_total=1, analyst_done=1, analyst_failed=0, items=items,
                             scope="all")
    assert (m["options"]["population"], m["options"]["valid"], m["options"]["rate"]) == (3, 3, 1.0)
    assert m["options"]["items_total"] == 10
    # 關注清單掃描沒有推薦母體：分母是這次範圍的全部
    w = scan.compute_metrics(analyst_total=1, analyst_done=1, analyst_failed=0, items=items,
                             scope="watch")
    assert w["options"]["population"] == 10 and w["options"]["rate"] == 0.3


def test_failing_analyst_updates_make_the_whole_scan_incomplete_never_complete():
    items = _items(valid=100)
    m = scan.compute_metrics(analyst_total=500, analyst_done=490, analyst_failed=10,
                             items=items, scope="all")
    assert m["analyst"]["rate"] == 0.98 and m["analyst_incomplete"] is True
    assert m["options"]["provisional"] is True                 # 暫以現有資料計算
    assert scan.finished_status(m, items) == scan.PARTIAL      # 不得是 complete
    b = scan.banner(scan.PARTIAL, m, updated=100, reused=0)
    assert b["kind"] == "incomplete"
    assert b["label"] == "不完整：分析師資料未全部更新，推薦母體未確定"


def test_complete_needs_a_full_analyst_update_and_every_item_valid():
    items = _items(valid=10)
    m = scan.compute_metrics(analyst_total=5, analyst_done=5, analyst_failed=0, items=items,
                             scope="all")
    assert scan.finished_status(m, items) == scan.COMPLETE
    assert scan.banner(scan.COMPLETE, m, updated=10, reused=0) == {
        "kind": "complete", "label": "完整結果"}
    # 3 檔失敗：走完範圍但有失敗 → partial，數字正確
    items = _items(valid=7, failed=3)
    m = scan.compute_metrics(analyst_total=5, analyst_done=5, analyst_failed=0, items=items,
                             scope="all")
    assert scan.finished_status(m, items) == scan.PARTIAL
    assert scan.banner(scan.PARTIAL, m, updated=7, reused=3) == {
        "kind": "partial", "label": "部分結果：7 檔已更新、3 檔沿用上次結果"}


def test_the_three_kinds_of_result_are_distinguishable():
    kinds = {scan.banner(scan.COMPLETE, {"analyst_incomplete": False}, updated=1, reused=0)["kind"],
             scan.banner(scan.PARTIAL, {"analyst_incomplete": False}, updated=1, reused=1)["kind"],
             scan.banner(scan.PARTIAL, {"analyst_incomplete": True}, updated=1, reused=1)["kind"]}
    assert kinds == {"complete", "partial", "incomplete"}


# ---------- 恢復前檢查的輔助 ----------

def test_cooling_items_are_skipped_and_the_earliest_retry_time_is_shown():
    now_iso = "2026-12-04T15:00:00Z"
    items = [{"symbol": "A", "status": scan.PENDING, "next_try_at": None},
             {"symbol": "B", "status": scan.COOLDOWN, "next_try_at": "2026-12-04T15:20:00Z"},
             {"symbol": "C", "status": scan.COOLDOWN, "next_try_at": "2026-12-04T15:10:00Z"},
             {"symbol": "D", "status": scan.COOLDOWN, "next_try_at": "2026-12-04T14:50:00Z"},
             {"symbol": "E", "status": scan.DONE, "next_try_at": None}]
    assert [i["symbol"] for i in scan.ready_items(items, now_iso)] == ["A", "D"]
    cooling = scan.cooling_items(items, now_iso)
    assert [i["symbol"] for i in cooling] == ["B", "C"]
    assert scan.earliest(i["next_try_at"] for i in cooling) == "2026-12-04T15:10:00Z"
    assert scan.earliest([None, None]) is None


def test_a_running_scan_with_no_recent_progress_is_treated_as_a_closed_page():
    assert scan.stale_running("2026-12-04T14:59:00Z", NOW) is False
    assert scan.stale_running("2026-12-04T14:57:00Z", NOW) is True       # > 120 秒
    assert scan.stale_running("garbage", NOW) is False


def test_the_cost_estimate_uses_the_last_measurement_or_a_conservative_default():
    assert scan.estimate_cost(1.4) == 1.4
    assert scan.estimate_cost(None) == scan.DEFAULT_ITEM_COST
    assert scan.estimate_cost(-3) == 0.0
