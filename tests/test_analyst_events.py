"""V3.1-T15／#436（FINAL-B1）：分析師原始事件保存——**合成資料**驗證（沒有任何真實 Yahoo 資料入庫）。

驗收（票內）：保存的事件等於窗口 → 結果逐欄位相同；窗口推移後舊事件仍在、序列舊月份不消失；同鍵內容改變 → 保留前一版、
標修訂、計算用新版；原始值不被改寫；更新流程的上游請求數不變；缺口照實；旗標預設關閉。
"""
from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from api_app import analyst_events as ae
from api_app import consensus_cache
from api_app.analyst_source import ProviderResult
from api_app.consensus_cache import RefreshPolicy, snapshot_to_dict
from api_app.storage.memory import MemoryStorage
from option_chaser import consensus
from option_chaser.consensus import AnalystTargetRecord, ConsensusRules, SplitEvent

FIRMS = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel"]
AT = "2026-12-01T00:00:00+00:00"
TODAY = date(2026, 12, 1)


def rec(firm, day, target, *, action="Raises", prior=None, split_through=None, symbol="TST"):
    return AnalystTargetRecord(symbol=symbol, analyst_key=firm, firm=firm, target_price=Decimal(str(target)),
                               published_on=day, source="syn", action=action,
                               prior_target=None if prior is None else Decimal(str(prior)),
                               split_adjusted_through=split_through)


def history(months=64, firms=FIRMS):
    """每家券商每個月一筆事件（價格隨月份與券商緩慢變動），共 months 個月。"""
    out = []
    for m in range(months):
        y, mo = divmod(2026 * 12 + 11 - m, 12)           # 往回數：2026-12、2026-11 …
        for i, f in enumerate(firms):
            out.append(rec(f, date(y, mo + 1, 5 + i), 100 + (months - m) * 0.8 + i * 3))
    return sorted(out, key=lambda r: (r.published_on, r.firm))


def snap(records, splits=()):
    return snapshot_to_dict(consensus.compute_snapshot(records, splits, TODAY, ConsensusRules(), symbol="TST",
                                                       coverage="complete", source="syn"))


# ---------- 純邏輯：去重、修訂、保留 ----------

def test_the_flag_is_off_unless_explicitly_enabled():
    assert ae.archive_enabled({}) is False
    assert ae.archive_enabled({"ANALYST_EVENT_ARCHIVE": ""}) is False
    assert ae.archive_enabled({"ANALYST_EVENT_ARCHIVE": "0"}) is False
    assert ae.archive_enabled({"ANALYST_EVENT_ARCHIVE": "off"}) is False
    for v in ("1", "true", "On", "YES"):
        assert ae.archive_enabled({"ANALYST_EVENT_ARCHIVE": v}) is True
    assert RefreshPolicy().archive_events is False
    assert RefreshPolicy.from_env({}).archive_events is False
    assert RefreshPolicy.from_env({"ANALYST_EVENT_ARCHIVE": "1"}).archive_events is True


def test_the_same_window_twice_is_idempotent_and_only_moves_last_seen():
    window = history(6)
    first = ae.merge_window([], window, seen_at=AT, aliases={})
    assert first.stats["new"] == len(window) and first.stats["seen"] == 0
    second = ae.merge_window(first.after, window, seen_at="2026-12-02T00:00:00+00:00", aliases={})
    assert second.stats["new"] == 0 and second.stats["seen"] == len(window) and second.stats["revised"] == 0
    assert len(second.after) == len(first.after)
    assert {r.last_seen_at for r in second.after} == {"2026-12-02T00:00:00+00:00"}
    assert {r.first_seen_at for r in second.after} == {AT}                       # 首次看到的時間不動


def test_stored_equal_to_window_gives_the_window_itself_and_identical_results():
    window = tuple(history(64))
    merged = ae.merge_window([], window, seen_at=AT, aliases={})
    union = ae.union_records(window, merged.after)
    assert union == window                                                       # 同物件、同順序
    assert snap(union) == snap(window)                                           # 逐欄位相同


def test_window_shift_keeps_old_events_and_old_months_do_not_disappear():
    full = history(64)
    old_part, new_part = full[:48], full[48:]                                    # 前 6 個月、後 58 個月
    # 第一次抓取：整份；第二次抓取：上游窗口被約 1,000 列上限擠掉最舊的 N 筆、多了新的 N 筆
    first = ae.merge_window([], full, seen_at=AT, aliases={})
    shifted = full[48:] + [rec(f, date(2027, 1, 5 + i), 200 + i) for i, f in enumerate(FIRMS)]
    second = ae.merge_window(first.after, shifted, seen_at="2027-01-10T00:00:00+00:00", aliases={})
    assert second.stats["retained"] > 0
    assert {(r.firm.casefold(), r.published_on.isoformat()) for r in old_part} <= {(r.firm_norm, r.event_date) for r in second.after}
    union = ae.union_records(shifted, second.after)
    series_union = snapshot_to_dict(consensus.compute_snapshot(union, (), date(2027, 1, 10), ConsensusRules(),
                                                              symbol="TST", coverage="complete", source="syn"))
    series_window = snapshot_to_dict(consensus.compute_snapshot(shifted, (), date(2027, 1, 10), ConsensusRules(),
                                                               symbol="TST", coverage="complete", source="syn"))
    # 窗口只用本次抓到的 → 最舊的月份不見；保存後 → 舊月份還在（序列有效月份數較多）
    assert series_union["history_points"] > series_window["history_points"]


def test_same_key_with_new_content_is_a_revision_previous_version_kept_new_one_used():
    d = date(2026, 11, 20)
    v1 = ae.merge_window([], [rec("Alpha", d, 150)], seen_at=AT, aliases={})
    v2 = ae.merge_window(v1.after, [rec("Alpha", d, 155)], seen_at="2026-12-02T00:00:00+00:00", aliases={})
    assert v2.stats["revised"] == 1 and v2.stats["new"] == 1
    old = next(r for r in v2.after if r.target_price == "150")
    new = next(r for r in v2.after if r.target_price == "155")
    assert old.superseded_at == "2026-12-02T00:00:00+00:00" and old.revision_of is None
    assert new.superseded_at is None and new.revision_of == old.content_hash
    union = ae.union_records([rec("Alpha", d, 155)], v2.after)
    assert [r.target_price for r in union] == [Decimal("155")]                   # 計算只用新版
    # 上游又改回舊版：舊版重新是目前版本
    v3 = ae.merge_window(v2.after, [rec("Alpha", d, 150)], seen_at="2026-12-03T00:00:00+00:00", aliases={})
    assert v3.stats["reverted"] == 1
    assert next(r for r in v3.after if r.target_price == "150").superseded_at is None


def test_an_event_that_drops_out_of_the_window_is_retained_not_treated_as_a_revision():
    d1, d2 = date(2026, 1, 5), date(2026, 11, 5)
    first = ae.merge_window([], [rec("Alpha", d1, 100), rec("Bravo", d2, 120)], seen_at=AT, aliases={})
    second = ae.merge_window(first.after, [rec("Bravo", d2, 120)], seen_at="2026-12-02T00:00:00+00:00", aliases={})
    kept = next(r for r in second.after if r.firm_raw == "Alpha")
    assert kept.superseded_at is None and kept.last_seen_at == AT and second.stats["retained"] == 1
    assert second.stats["revised"] == 0


def test_raw_values_are_stored_unadjusted_and_split_conversion_happens_only_at_compute_time():
    pre = rec("Alpha", date(2020, 8, 20), 470, split_through=None)               # 4:1 分割前的原始價
    post = rec("Bravo", date(2020, 8, 25), "121.25", split_through=date(2020, 8, 31))
    merged = ae.merge_window([], [pre, post], seen_at=AT, aliases={})
    by = {r.firm_raw: r for r in merged.after}
    assert by["Alpha"].target_price == "470" and by["Bravo"].target_price == "121.25"
    assert by["Bravo"].split_adjusted_through == "2020-08-31"
    back = ae.union_records([], merged.after)
    assert {r.target_price for r in back} == {Decimal("470"), Decimal("121.25")}
    assert back[0].split_adjusted_through in (None, date(2020, 8, 31))


def test_event_identity_ignores_the_alias_table_but_firm_key_follows_it():
    window = [rec("Cowen & Co.", date(2026, 11, 5), 100)]
    a = ae.merge_window([], window, seen_at=AT, aliases={})
    b = ae.merge_window(a.after, window, seen_at="2026-12-02T00:00:00+00:00", aliases={"Cowen & Co.": "TD Cowen"})
    assert len(b.after) == 1                                                     # 別名表改版：同一個事件，不是新事件
    assert a.after[0].firm_key == "cowen & co." and b.after[0].firm_key == "td cowen"
    assert a.after[0].alias_version != b.after[0].alias_version
    assert b.after[0].firm_raw == "Cowen & Co."                                  # 原始名稱不改寫


def test_archive_summary_reports_the_earliest_event_and_how_many_months_history_covers():
    window = [rec("Alpha", date(2025, 6, 5), 100), rec("Alpha", date(2026, 11, 5), 120)]
    merged = ae.merge_window([], window, seen_at=AT, aliases={})
    s = ae.archive_summary(merged.after, TODAY, merged.stats)
    assert s["earliest"] == "2025-06-05" and s["history_months"] == 19 and s["current"] == 2
    assert ae.archive_summary([], TODAY)["history_months"] is None


# ---------- 儲存契約（記憶體；Postgres 版在 test_storage_contract.py） ----------

def test_memory_storage_round_trip_and_stats():
    st = MemoryStorage()
    merged = ae.merge_window([], history(3), seen_at=AT, aliases={})
    st.upsert_analyst_events(merged.rows_to_write)
    st.upsert_analyst_events(merged.rows_to_write)                               # 冪等
    got = st.list_analyst_events("TST")
    assert len(got) == len(merged.after) and got == sorted(got, key=lambda r: (r.event_date, r.firm_norm, r.content_hash))
    stats = st.analyst_event_stats()
    assert stats["rows"] == len(got) and stats["symbols"] == 1 and stats["superseded"] == 0
    assert st.list_analyst_events("OTHER") == []


# ---------- 更新流程整合：旗標、上游請求數、結果相同 ----------

class Spy:
    name = "syn"
    is_fixture = False

    def __init__(self, windows):
        self.windows = list(windows); self.calls = 0

    def fetch(self, symbol, today):
        self.calls += 1
        recs = self.windows[min(self.calls - 1, len(self.windows) - 1)]
        return ProviderResult(records=tuple(recs), coverage="complete")


def _refresh(storage, source, policy, today=TODAY):
    now = datetime(today.year, today.month, today.day, 15, tzinfo=timezone.utc).timestamp()
    return consensus_cache._refresh_one(storage, source, "TST", today, ConsensusRules(), now, None, policy)


def test_flag_off_writes_nothing_and_adds_no_archive_key():
    st = MemoryStorage(); src = Spy([history(30)])
    assert _refresh(st, src, RefreshPolicy())[0] == "ok"
    assert st.list_analyst_events("TST") == [] and st.analyst_event_stats()["rows"] == 0
    assert "archive" not in st.latest_consensus_snapshots(["TST"], source="syn")["TST"].snapshot


def test_flag_on_first_fetch_matches_flag_off_exactly_and_makes_no_extra_upstream_calls():
    off, on = MemoryStorage(), MemoryStorage()
    s_off, s_on = Spy([history(64)]), Spy([history(64)])
    _refresh(off, s_off, RefreshPolicy()); _refresh(on, s_on, RefreshPolicy(archive_events=True))
    assert s_off.calls == s_on.calls == 1                                        # 沒有新增上游請求
    a = dict(off.latest_consensus_snapshots(["TST"], source="syn")["TST"].snapshot)
    b = dict(on.latest_consensus_snapshots(["TST"], source="syn")["TST"].snapshot)
    arch = b.pop("archive")
    assert a == b                                                                # 除了 archive 摘要，逐欄位相同
    assert arch["events"] == 64 * len(FIRMS) and arch["history_months"] >= 60
    assert on.analyst_event_stats()["rows"] == arch["events"]


def test_flag_on_keeps_history_after_the_upstream_window_shrinks():
    st = MemoryStorage(); full = history(64)
    shrunk = full[len(FIRMS) * 12:]                                              # 上游窗口少了最舊的 12 個月
    src = Spy([full, shrunk])
    pol = RefreshPolicy(archive_events=True)
    _refresh(st, src, pol, today=TODAY)
    _refresh(st, src, pol, today=TODAY + timedelta(days=1))
    snap2 = st.latest_consensus_snapshots(["TST"], source="syn")["TST"].snapshot
    assert snap2["archive"]["events"] == 64 * len(FIRMS)                         # 舊事件沒有消失
    assert snap2["archive"]["merge"]["retained"] == 12 * len(FIRMS)
    plain = MemoryStorage()
    _refresh(plain, Spy([shrunk]), RefreshPolicy(), today=TODAY + timedelta(days=1))
    p = plain.latest_consensus_snapshots(["TST"], source="syn")["TST"].snapshot
    assert snap2["history_points"] >= p["history_points"]                        # 只用窗口會少月份；保存不會
