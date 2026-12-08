"""V3.1 最終收尾（#435／#439）：共識版本發布邊界。記憶體假體與真的 Postgres 都要過。

涵蓋收尾令二、三：
2.1 沒有已發布指標（首次使用、V3 資料剛遷移、掃描期間新增、有共識但沒有分析結果、指標缺失或指向不存在的
    版本）→ 排行榜標「尚未發布」，**不**退回讀最新版冒充已發布；
2.2 掃描凍結整個範圍的共識版本——沒被分析的股票發布時用凍結的那一版，不重讀發布當下的最新版；
2.3 發布分支：較舊的失敗／逾時紀錄不覆蓋較新的有效結果；掃描期間別的操作已發布更新的版本就不倒退；
3.  共識版本不再被自動清理——所有版本（已發布、凍結、劇本引用、已歸檔劇本引用、新寫入）都還在。
"""
from __future__ import annotations

import dataclasses
import os
from datetime import datetime, timedelta, timezone

import pytest

from api_app.storage import OpportunityAnalysisRecord
from api_app.storage.memory import MemoryStorage
from option_chaser.models import FetchError, RateLimitedError
from tests._scan_env import FIXTURE_SYMBOLS, RECOMMENDED, Env
from tests.test_consensus_versions_contract import _postgres


@pytest.fixture(params=["memory", "postgres"])
def st(request):
    return MemoryStorage() if request.param == "memory" else _postgres()


def _env(st, **kw):
    """掃描範圍縮成 60 檔（預設 50 檔大型股＋自訂清單）：每次完整掃描快一個數量級，語意不變。"""
    return Env(storage=st, consensus_refresh_symbol_cap=60, **kw)


def _update_all(env):
    r = env.client.post("/api/opportunity/consensus/update", json={})
    assert r.status_code == 200, r.text
    return r.json()


def _entries(env, section="watch"):
    out = {}
    for b in env.board()[section]["boards"].values():
        for e in b["entries"]:
            out.setdefault(e["symbol"], e)
    return out


def _all_versions(st, symbols):
    """這個後端目前存著的每一個共識版本 id（含非最新）。"""
    ids = set()
    for s in symbols:
        rec = st.latest_consensus_snapshots([s], source="fixture").get(s)
        if rec is not None:
            ids.add(rec.snapshot_id)
    return ids


# ---------- 2.1 沒有已發布指標：照實標「尚未發布」 ----------

def test_data_without_any_published_pointer_is_unpublished_not_latest(st):
    """首次使用 V3.1：分析師資料更新過（有最新版），但從沒發布過——排行榜不能拿最新版冒充已發布。"""
    env = _env(st, watch=["AAPL", "MSFT"])
    _update_all(env)
    latest = st.latest_consensus_snapshots(["AAPL", "MSFT"], source="fixture")
    assert set(latest) == {"AAPL", "MSFT"}
    assert st.published_consensus(None) == {}
    watch = _entries(env)
    for symbol in ("AAPL", "MSFT"):
        c = watch[symbol]["consensus"]
        assert c["snapshot_id"] is None, "不能把未發布的最新版當成已發布"
        assert c["unpublished_as_of"] == latest[symbol].as_of
        assert c["mean"] is None and c["percentile"] is None      # 不顯示未發布共識的數字
    assert env.board()["picks"]["symbols"] == []                   # 推薦名單也不能提前出現
    # 第一次掃描發布交易之後才有已發布版本。
    assert env.drive()[-1]["done"]
    watch = _entries(env)
    assert all(watch[s]["consensus"]["snapshot_id"] for s in ("AAPL", "MSFT"))
    assert all(watch[s]["consensus"]["unpublished_as_of"] is None for s in ("AAPL", "MSFT"))
    assert st.published_consensus(["AAPL"])["AAPL"] == watch["AAPL"]["consensus"]["snapshot_id"]


def test_v3_migrated_data_is_shown_unpublished_until_the_first_scan(st):
    """V3 的結果與共識剛遷移進來：沒有發布指標、舊結果沒有共識版本 id——標「尚未發布」，第一次完整
    掃描發布後才有版本；V3 留下的策略結果照原樣還在（不刪、不改）。"""
    env = _env(st, watch=["AAPL"])
    _update_all(env)
    old = OpportunityAnalysisRecord(
        symbol="AAPL", status="done", attempted_day="2026-09-25",
        attempted_at="2026-09-25T15:00:00Z", computed_at="2026-09-25T15:00:00Z",
        trading_day="2026-09-25", target_price=123.0, target_month="2027-09",
        result={"families": {}}, consensus_snapshot_id=None)
    st.save_opportunity_analysis(old)
    entry = _entries(env)["AAPL"]
    assert entry["consensus"]["snapshot_id"] is None
    assert entry["consensus"]["unpublished_as_of"] is not None
    assert st.opportunity_analyses()["AAPL"] == old                # 讀取不改資料
    assert st.published_consensus(None) == {}
    assert env.drive()[-1]["done"]
    assert st.published_consensus(["AAPL"])["AAPL"]


def test_a_dangling_or_missing_pointer_is_unpublished_not_a_crash(st):
    env = _env(st, watch=["AAPL", "MSFT"])
    assert env.drive()[-1]["done"]
    good = st.published_consensus(["AAPL", "MSFT"])
    st.publish_consensus({"AAPL": "ghost-version"}, published_at="2026-09-28T16:00:00Z")
    watch = _entries(env)
    assert watch["AAPL"]["consensus"]["snapshot_id"] is None       # 指向不存在的版本＝尚未發布
    assert watch["AAPL"]["consensus"]["unpublished_as_of"] is not None
    assert watch["MSFT"]["consensus"]["snapshot_id"] == good["MSFT"]  # 別檔不受影響
    assert "AAPL" not in env.board()["picks"]["symbols"]


def test_a_stock_added_during_a_scan_is_not_published_by_it(st):
    """掃描期間新增的關注股票：它的共識沒有被這次掃描凍結，發布後仍是「尚未發布」。"""
    env = _env(st, watch=["AAPL"])
    env.fail["AAPL"] = RateLimitedError("Yahoo 429（測試）", retry_after_seconds=60)
    last = env.drive()[-1]
    assert not last["done"]
    run = st.open_scan_run()
    assert "ZZZZ" not in (run.frozen_consensus or {})
    # 掃描期間：另一個操作為一檔不在掃描範圍內的新代號寫了共識版本（例如單檔更新），但沒有發布。
    base = st.latest_consensus_snapshots(["MSFT"], source="fixture")["MSFT"]
    st.save_consensus_snapshot(dataclasses.replace(
        base, symbol="ZZZZ", snapshot_id="zzzz-new", snapshot={**base.snapshot, "symbol": "ZZZZ"}))
    env.fail.clear()
    env.now += timedelta(hours=2)                                   # 限流恢復時間之後才能繼續
    assert env.drive({"scan_id": run.scan_id})[-1]["done"]
    assert "ZZZZ" not in st.published_consensus(None)               # 沒被這次掃描凍結＝不發布


# ---------- 2.2 未入選股票的版本凍結 ----------

def _passing_copy(st, symbol):
    """一份「會通過系統預設門檻」的新版本（複製入選股票的快照內容）。"""
    good = st.latest_consensus_snapshots([RECOMMENDED[0]], source="fixture")[RECOMMENDED[0]]
    base = st.latest_consensus_snapshots([symbol], source="fixture")[symbol]
    at = (base.computed_at[:-6] if base.computed_at.endswith("+00:00") else base.computed_at)
    return dataclasses.replace(
        base, snapshot_id=f"{symbol.lower()}-passing-new", computed_at=at + "Z",
        snapshot={**good.snapshot, "symbol": symbol})


def _bound(st, scan_id) -> dict[str, str]:
    """V3.2：掃描裡每一檔在「共識逐檔發布」當下綁定的版本（symbol → snapshot_id，含未入選的 filtered）。"""
    return {i.symbol: (i.entry or {}).get("snapshot_id") for i in st.list_scan_items(scan_id)}


def _selected(st, scan_id) -> set[str]:
    return {i.symbol for i in st.list_scan_items(scan_id) if i.status != "filtered"}


def test_scan_binds_every_symbol_at_publish_time_and_never_mixes_in_the_latest_unfiltered_version(st):
    """V3.2：共識逐檔發布時，每一檔（包含沒通過篩選的）就綁定了當時的版本；掃描期間別的操作寫入的新版本
    （沒經過這次篩選）不會被這次掃描發布、也不會被混進推薦名單。"""
    env = _env(st, watch=["AAPL"])
    env.fail["AAPL"] = RateLimitedError("Yahoo 429（測試）", retry_after_seconds=60)
    assert not env.drive()[-1]["done"]
    run = st.open_scan_run()
    skipped = [s for s in FIXTURE_SYMBOLS if s not in _selected(st, run.scan_id)]
    assert skipped, "要有沒被分析的股票才測得到這一條"
    target = skipped[0]
    frozen_id = st.latest_consensus_snapshots([target], source="fixture")[target].snapshot_id
    assert st.published_consensus([target])[target] == frozen_id    # 逐檔發布：中斷時就已經發布了
    # 掃描期間別的操作為這一檔寫了「會通過門檻」的新版本：如果續跑時重讀最新版，它就會被混進推薦名單。
    newer = _passing_copy(st, target)
    st.save_consensus_snapshot(newer)
    env.fail.clear()
    env.now += timedelta(hours=2)
    assert env.drive({"scan_id": run.scan_id})[-1]["done"]
    assert st.published_consensus([target])[target] == frozen_id    # 仍是綁定的那一版
    assert target not in env.board()["picks"]["symbols"]            # 沒有被未經篩選的新版本推上推薦
    assert st.latest_consensus_snapshots([target], source="fixture")[target].snapshot_id \
        == newer.snapshot_id                                        # 新版本照樣保存著（只是還沒發布）
    # 範圍內每一檔都有綁定的版本，且與已發布的指標一致（V3.2 沒有「結束時才凍結」的對照表）。
    bound = _bound(st, run.scan_id)
    assert set(FIXTURE_SYMBOLS) <= set(bound) and bound[target] == frozen_id
    assert st.published_consensus(list(bound)) == {s: sid for s, sid in bound.items() if sid}


def test_a_newer_pointer_published_during_the_scan_is_not_rolled_back(st):
    env = _env(st, watch=["AAPL"])
    env.fail["AAPL"] = RateLimitedError("Yahoo 429（測試）", retry_after_seconds=60)
    assert not env.drive()[-1]["done"]
    run = st.open_scan_run()
    target = next(s for s in FIXTURE_SYMBOLS if s not in _selected(st, run.scan_id))
    newer = _passing_copy(st, target)
    st.save_consensus_snapshot(newer)
    # 單筆刷新在掃描期間發布了更新的版本（`_analyze_one` 的行為）。
    st.publish_consensus({target: newer.snapshot_id}, published_at="2026-09-28T15:30:00Z")
    env.fail.clear()
    env.now += timedelta(hours=2)
    assert env.drive({"scan_id": run.scan_id})[-1]["done"]
    assert st.published_consensus([target])[target] == newer.snapshot_id   # 不倒退到綁定的舊版


def test_a_stock_with_consensus_but_no_analysis_result_is_published_with_its_bound_version(st):
    env = _env(st, watch=["AAPL"])
    assert env.drive()[-1]["done"]
    run = st.latest_published_scan()
    bound = _bound(st, run.scan_id)
    analysed = _selected(st, run.scan_id)
    for s in FIXTURE_SYMBOLS:
        if s not in analysed:
            assert s not in st.opportunity_analyses()               # 沒有分析結果
            assert st.published_consensus([s])[s] == bound[s]       # 但共識已經用綁定的版本發布


# ---------- 2.3 同一版本可追溯 ----------

def test_summary_picks_detail_and_yield_trace_to_one_published_version(st):
    """排行榜的共識摘要、推薦名單、展開明細（券商、PR、60 個月序列）與策略結果（收益率）出自同一個
    已發布版本：指標、結果列、摘要、明細四處的 snapshot_id 相同。"""
    env = _env(st, watch=["AAPL"])
    assert env.drive()[-1]["done"]
    pointer = st.published_consensus(["AAPL"])["AAPL"]
    record = st.opportunity_analyses()["AAPL"]
    assert record.consensus_snapshot_id == pointer
    board = env.board()
    assert "AAPL" in board["picks"]["symbols"]
    family, entry = next((f, e) for f, b in board["picks"]["boards"].items()
                         for e in b["entries"] if e["symbol"] == "AAPL" and e["best"] is not None)
    assert entry["consensus"]["snapshot_id"] == pointer
    assert entry["best"]["consensus"]["snapshot_id"] == pointer       # 收益率那一列自己帶的共識摘要
    detail = env.client.get("/api/opportunity/leaderboard/AAPL", params={"family": family}).json()
    assert detail["consensus_detail"]["item"]["snapshot_id"] == pointer
    assert detail["consensus_detail"]["detail_available"]
    # 掃描期間（共識又更新了一版）：排行榜與展開仍然同一個已發布版本。
    env.now += timedelta(hours=1)
    _update_all(env)
    assert st.latest_consensus_snapshots(["AAPL"], source="fixture")["AAPL"].snapshot_id != pointer
    board2 = env.board()
    e2 = next(e for b in board2["picks"]["boards"].values() for e in b["entries"]
              if e["symbol"] == "AAPL")
    d2 = env.client.get("/api/opportunity/leaderboard/AAPL", params={"family": family}).json()
    assert e2["consensus"]["snapshot_id"] == pointer
    assert d2["consensus_detail"]["item"]["snapshot_id"] == pointer


# ---------- 2.3 發布分支：較舊的失敗不蓋過較新的有效結果 ----------

@pytest.mark.parametrize("failure", ["failed", "timed_out"])
def test_an_older_scan_failure_never_overwrites_a_newer_successful_result(st, monkeypatch, failure):
    env = _env(st, watch=["AAPL", "MSFT"])
    env.now = datetime.now(timezone.utc)           # 結果列的時間用牆上時鐘：讓掃描時鐘與它一致
    assert env.drive()[-1]["done"]
    good = st.opportunity_analyses()["AAPL"]
    env.now += timedelta(minutes=5)
    scan_at = env.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if failure == "failed":
        env.fail["AAPL"] = FetchError("上游壞掉（測試）")          # 掃描裡 AAPL 的嘗試失敗
    else:
        # 掃描裡 AAPL 的嘗試逾時：把它的暫存項目標成「逾時」終局（算了一半的結果）。
        half = {**dataclasses.asdict(dataclasses.replace(
            good, attempted_at=scan_at, computed_at=scan_at,
            result={**good.result, "family_status": {"single-leg": {"code": "timed_out"}}})),
            "_seen": [good.attempted_at, good.computed_at]}     # 掃描處理它時看到的已發布結果的指紋
        real_items = st.list_scan_items

        def items(scan_id):
            return [dataclasses.replace(i, status="done", result_state="timed_out", record=half)
                    if i.symbol == "AAPL" else i for i in real_items(scan_id)]
        monkeypatch.setattr(st, "list_scan_items", items)
    # 發布之前，另一個操作（單筆刷新）成功寫入了更新的結果。
    newer_at = (env.now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    newer = dataclasses.replace(good, status="done", attempted_at=newer_at, computed_at=newer_at,
                                attempts=good.attempts + 7, error=None)
    real = st.opportunity_analyses_for_update

    def inject(symbols):
        st.save_opportunity_analysis(newer)
        return real(symbols)
    monkeypatch.setattr(st, "opportunity_analyses_for_update", inject)
    assert env.drive()[-1]["done"]
    after = st.opportunity_analyses()["AAPL"]
    assert after == newer, "較早開始的失敗／逾時不能把較新的成功結果改掉"
    assert after.status == "done"


def test_a_scan_failure_still_records_when_it_is_the_newest_attempt(st):
    """對照組：沒有更新的寫入時，失敗的嘗試照舊沿用上一份結果並記錄這次嘗試（#434 行為不變）。"""
    env = _env(st, watch=["AAPL", "MSFT"])
    env.now = datetime.now(timezone.utc)
    assert env.drive()[-1]["done"]
    good = st.opportunity_analyses()["AAPL"]
    env.now += timedelta(minutes=5)
    env.fail["AAPL"] = FetchError("上游壞掉（測試）")
    assert env.drive()[-1]["done"]
    after = st.opportunity_analyses()["AAPL"]
    assert after.computed_at == good.computed_at and after.result == good.result   # 舊結果與時間保留
    assert after.status != "done" and after.error                                  # 另記這次失敗


# ---------- 3. 不再自動清理：沒有任何版本被刪 ----------

def test_no_consensus_version_is_ever_deleted_by_normal_operation(st):
    """已發布、凍結（含跨日續跑）、劇本引用（含已歸檔）與新寫入的版本，在發布、單筆寫入、存成劇本、
    歸檔、再次掃描之後全部都還在。"""
    env = _env(st, watch=["AAPL", "MSFT"])
    seen: set[str] = set()

    def remember():
        for s in FIXTURE_SYMBOLS:
            for rec in st.latest_consensus_snapshots([s], source="fixture").values():
                seen.add(rec.snapshot_id)
        seen.update(st.published_consensus(None).values())
        run = st.open_scan_run()
        if run is not None:
            seen.update((run.frozen_consensus or {}).values())
        seen.update(st.scenario_origin_snapshot_ids())

    assert env.drive()[-1]["done"]
    remember()
    first_pub = dict(st.published_consensus(None))
    # 存成劇本（引用已發布版本），然後歸檔——已歸檔劇本的引用仍然算數。
    row = next(e["best"] for e in _entries(env, "watch").values() if e["best"] is not None)
    family = next(f for f, b in env.board()["watch"]["boards"].items()
                  if any(e["best"] is row or e["best"] == row for e in b["entries"]))
    saved = env.client.post("/api/opportunity/save-as-scenario", json={
        "symbol": row["symbol"], "family": family, "candidate_key": row["candidate_key"]})
    assert saved.status_code == 201, saved.text
    sid = saved.json()["id"]
    assert env.client.post(f"/api/scenarios/{sid}/archive").status_code in (200, 204)
    assert saved.json()["origin"]["consensus_snapshot_id"] in st.scenario_origin_snapshot_ids()
    # 第二、第三次掃描：每次都有新版本；第三次中途被限流中斷（凍結版本不能丟），隔天續跑。
    env.now += timedelta(days=1)
    env.client.app.state.job_gate._today = lambda: env.now.date()
    assert env.drive()[-1]["done"]
    remember()
    env.now += timedelta(minutes=5)
    env.fail["MSFT"] = RateLimitedError("Yahoo 429（測試）", retry_after_seconds=60)
    stopped = env.drive()[-1]
    assert not stopped["done"]
    remember()
    env.fail.clear()
    env.now += timedelta(days=1)
    env.client.app.state.job_gate._today = lambda: env.now.date()
    assert env.drive({"scan_id": stopped["scan"]["scan_id"]})[-1]["done"]
    remember()
    assert seen, "測試沒有蒐集到任何版本"
    present = set(st.consensus_snapshots_by_id(sorted(seen)))
    assert present == seen, f"版本不見了：{sorted(seen - present)}"
    assert set(first_pub.values()) <= present                        # 第一次發布的版本也還在


def test_the_prune_race_is_real_so_nothing_prunes_automatically(st):
    """為什麼不再自動清理：收集「被引用的版本」與刪除之間沒有鎖——收集之後才新增的引用（單筆刷新發布、
    從機會存成劇本、新掃描凍結）指向的版本，會被用舊的 keep 清單刪掉，留下懸空的指標。這個測試把
    危險釘住（`prune_consensus_versions` 仍可離線使用，但不能被正常流程自動呼叫）。"""
    from tests.test_consensus_versions_contract import _detail, _snap
    for sid, at in (("old", "2026-09-28T13:00:00+00:00"), ("new", "2026-09-28T16:00:00+00:00")):
        st.save_consensus_snapshot(_snap(sid=sid, at=at))
        st.save_consensus_detail(_detail(sid=sid, at=at))
    keep: set[str] = set()                         # 收集的當下沒有人引用 "old"
    st.publish_consensus({"AAA": "old"}, published_at="t1")   # 收集之後，別的操作發布了它
    st.prune_consensus_versions(keep)
    assert st.published_consensus(["AAA"]) == {"AAA": "old"}
    assert "old" not in st.consensus_snapshots_by_id(["old"]), "（危險）已發布的版本被刪掉了"


def test_no_normal_flow_calls_the_prune_automatically():
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent.parent / "api_app"
    for path in root.rglob("*.py"):
        if path.parent.name == "storage":
            continue                               # 儲存層自己定義它
        assert not re.search(r"\.prune_consensus_versions\(", path.read_text()), path
