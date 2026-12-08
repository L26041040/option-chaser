"""V3.2（#443）：逐檔增量發布與掃描流程重構。

分析師資料與選擇權策略各自**逐檔發布**（各一個資料庫交易），沒有「全母體完成才進下一階段」的屏障；
兩種工作每批交替做。釘住 Owner 的驗收條件與四項補充裁決：

1. 分析師資料逐檔發布——第一批做完，那幾檔的共識就已經發布；
2. 入選股票不等整個母體做完就分析選擇權，策略完成即發布；
3. 額度耗盡、分析師上游上限：保留已取得的成果；一種工作被擋，另一種繼續；
4. 中斷續跑不重複已完成的工作；
5. 新共識與舊策略不錯配（舊策略照常顯示但不排名）；依舊共識算的策略不蓋依新共識完成的；V3.1 的
   結果指紋保留；
6. 既有（V3.1 形狀）的未完成掃描安全轉換，已取得的資料不重抓；
7. 回滾相容：V3.2 的未完成掃描用獨立的狀態值，V3.1 程式的「未完成掃描」查詢看不到、碰不到它。

只用小型可控資料（記憶體後端；少數幾檔股票、`batch_size` 調小才看得到逐批交替），不打真實行情。
儲存層的契約（指標只往較新移動、V3.2／V3.1 未完成掃描各自唯一）記憶體假體與真的 Postgres 都要過。
"""
from __future__ import annotations

import dataclasses
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from api_app import consensus_cache, scan
from api_app.storage import ScanItem, ScanRun
from api_app.storage.memory import MemoryStorage
from tests._scan_env import (BASE_ANALYST_FIXTURE, BOARD, FIXTURE_SYMBOLS, RENAME, SCAN, START, Env,
                             _DIR)
from tests.test_consensus_versions_contract import TEST_DB_URL, _postgres, _snap

WATCH = ["AMZN", "MSFT", "NVDA", "AAPL", "GOOGL"]
FAMILY = "vertical-spread"


def _policy(batch: int = 2, cap: int = 10_000):
    return consensus_cache.RefreshPolicy(call_spacing_seconds=0, batch_size=batch,
                                         daily_upstream_cap=cap)


def _extra_target_fixture(name: str, price: str) -> str:
    """分析師資料 fixture 的副本：每檔多一位新券商（較新的目標價）——共識（平均目標價）因此變成新版本。"""
    doc = json.loads(Path(BASE_ANALYST_FIXTURE).read_text(encoding="utf-8"))
    symbols = {RENAME[k]: v for k, v in doc["symbols"].items() if k in RENAME}
    for v in symbols.values():
        v["records"] = v["records"] + [{
            "analyst_key": "Fixture Zeta", "firm": "Fixture Zeta", "target_price": price,
            "published_on": "2026-09-26", "action": "raise"}]
    path = _DIR / name
    path.write_text(json.dumps({**doc, "symbols": symbols}), encoding="utf-8")
    return str(path)


def _v31_visible(storage) -> list[str]:
    """V3.1 程式碼認得的「未完成掃描」條件（字面）：`status IN ('running', 'interrupted')`。回滾後的 V3.1
    程式只用這個條件找未完成的掃描，V3.2 的未完成掃描（`running_v2`／`interrupted_v2`）不在裡面。"""
    return [r.scan_id for r in storage.open_scan_runs() if r.status in ("running", "interrupted")]


def _entries(env: Env, section: str = "watch") -> dict:
    board = env.client.get(f"{BOARD}?families={FAMILY}").json()
    return {e["symbol"]: e for e in board[section]["boards"][FAMILY]["entries"]}


# ---------- 1–2. 逐檔發布：不等整個母體 ----------

def test_the_first_analyst_batch_already_published_each_stocks_consensus():
    env = Env(consensus_refresh_policy=_policy(2), watch=FIXTURE_SYMBOLS)
    sc = env.post().json()["scan"]
    assert sc["status"] == "running" and sc["v2"] is True and sc["published_at"] is None
    assert sc["published"] == {"consensus": 2, "strategies": 0}
    analyst = sc["work"]["analyst"]
    assert analyst["finished"] is False and analyst["remaining"] > 400   # 母體 503 檔，才做了 2 檔
    pointers = env.storage.published_consensus(None)
    assert len(pointers) == 2 and "AAPL" in pointers                   # 已發布的共識指標，逐檔
    aapl = _entries(env)["AAPL"]                                       # 排行榜已經讀得到，標明尚未分析
    assert aapl["state"] == "not_analyzed" and aapl["best"] is None
    assert aapl["consensus"]["mean"] is not None and not aapl["consensus"]["unpublished_as_of"]
    with env.spy.window() as w:                                       # 看進度與排行榜只讀資料庫
        env.state()
        env.board()
    assert w.total == 0


def test_a_selected_stock_gets_its_strategy_published_while_the_population_is_still_running():
    env = Env(consensus_refresh_policy=_policy(2), watch=FIXTURE_SYMBOLS)
    scan_id = env.post().json()["scan"]["scan_id"]
    with env.spy.window() as w:
        second = env.post({"scan_id": scan_id}).json()
    sc = second["scan"]
    assert sc["status"] == "running" and sc["published_at"] is None    # 整個掃描還沒結束
    assert sc["published"]["strategies"] == 1
    assert sc["work"]["analyst"]["remaining"] > 400                    # 全母體沒做完，選擇權先做
    assert set(w.chain) == {"AAPL"} and not w.analyst                  # 只對入選的那檔抓鏈；這批沒有分析師請求
    aapl = _entries(env)["AAPL"]
    assert aapl["state"] == "consistent" and aapl["best"] and aapl["rank_eligible"] is True
    assert set(env.published()) == {"AAPL"}


# ---------- 3–4. 額度耗盡／上限：保留已取得的成果；續跑不重複 ----------

def test_daily_cpu_exhaustion_keeps_every_published_stock_and_resume_repeats_nothing():
    env = Env(watch=WATCH, budget=3.0, cpu_per_fetch=1.0)
    rs = env.drive({"scope": "watch"})
    first = rs[-1]
    assert first["stopped_reason"] == scan.DAILY_CPU
    sc = first["scan"]
    assert sc["status"] == "interrupted" and sc["interrupt"]["reason"] == scan.DAILY_CPU
    assert sc["published"] == {"consensus": 5, "strategies": 2}
    # 已取得的成果沒有因中斷而不見：兩檔策略已經在排行榜上（V3.1 是中斷就一檔都不發布）
    assert set(env.published()) == {"AAPL", "AMZN"}
    assert all(_entries(env)[s]["rank_eligible"] is True for s in ("AAPL", "AMZN"))
    assert env.storage.open_scan_run().status == scan.INTERRUPTED_V2
    assert _v31_visible(env.storage) == []                              # V3.1 程式的查詢看不到它（回滾相容）
    # 額度恢復後手動繼續：只處理剩下的；已完成的 0 次重抓、分析師資料 0 次重抓
    env.client.app.state.job_gate._today = lambda: date(2026, 9, 29)
    env.cpu_per_fetch = 0.0
    with env.spy.window() as w:
        resumed = env.drive({"scan_id": sc["scan_id"]})
    assert resumed[-1]["scan"]["status"] == "complete"
    assert resumed[-1]["scan"]["scan_id"] == sc["scan_id"]
    assert set(w.chain) == {"GOOGL", "MSFT", "NVDA"} and all(n == 1 for n in w.chain.values())
    assert not w.analyst
    assert set(env.published()) == set(WATCH)


def test_the_analyst_upstream_cap_blocks_only_the_analyst_work_the_selected_stock_still_finishes():
    env = Env(watch=WATCH, consensus_refresh_policy=_policy(batch=1, cap=3))
    rs = env.drive({"scope": "all"})
    final = rs[-1]
    assert final["stopped_reason"] == scan.UPSTREAM_CAP                 # 整個掃描只在「沒有任何工作能做」時中斷
    sc = final["scan"]
    assert sc["status"] == "interrupted"
    work = sc["work"]
    assert work["analyst"]["block"]["reason"] == scan.UPSTREAM_CAP and work["analyst"]["block"]["resume_at"]
    assert work["analyst"]["finished"] is False
    assert work["options"]["block"] is None                             # 選擇權沒有被擋
    selected = work["options"]["selected"]
    assert selected >= 1 and work["options"]["done"] == selected        # 已入選的都做完了，才中斷
    assert sc["published"]["strategies"] == selected
    assert set(env.spy.counts.chain) == set(env.published())


def test_pressing_continue_while_still_blocked_costs_zero_requests_and_moves_nothing():
    """預算還沒恢復就按「繼續」：被擋住的工作重新嘗試時再記下封鎖，0 次上游請求、進度與已發布成果不動。"""
    env = Env(watch=WATCH, budget=3.0, cpu_per_fetch=1.0)
    sc = env.drive({"scope": "watch"})[-1]["scan"]
    done_chain = dict(env.spy.counts.chain)
    done_analyst = dict(env.spy.counts.analyst)
    # 預算仍然不足就按「繼續」：被擋住的工作會再記下封鎖，0 次上游請求、進度不動
    again = env.post({"scan_id": sc["scan_id"]}).json()
    assert again["stopped_reason"] == scan.DAILY_CPU
    assert dict(env.spy.counts.chain) == done_chain and dict(env.spy.counts.analyst) == done_analyst
    assert again["scan"]["published"] == sc["published"]


# ---------- 5. 新共識與舊策略不錯配；舊共識算的不蓋新共識算的 ----------

def test_a_new_consensus_with_an_old_strategy_is_listed_but_never_ranked_or_mismatched():
    env1 = Env(watch=WATCH[:3])
    env1.drive({"scope": "watch"})
    old = _entries(env1)["AMZN"]
    assert old["state"] == "consistent" and old["rank_eligible"] is True
    old_mean = old["consensus"]["mean"]

    # 之後共識更新了（同一份儲存、較晚的時間、多一位券商）：只做完分析師資料這一批
    env2 = Env(watch=WATCH[:3], storage=env1.storage,
               analyst_path=_extra_target_fixture("extra-160.json", "160.00"))
    env2.now = START + timedelta(hours=1)
    batch = env2.post({"scope": "watch"}).json()
    assert batch["scan"]["published"] == {"consensus": 3, "strategies": 0}
    mid = _entries(env2)["AMZN"]
    assert mid["consensus"]["mean"] != old_mean                         # 排行榜的共識已經是新的
    assert mid["state"] == "stale_strategy" and mid["rank_eligible"] is False   # 策略還是舊的：不排名
    assert mid["best"] is not None                                      # 但照常列出，不是消失
    assert mid["strategy_target_price"] == old_mean                     # 並寫明它依據的是原目標價
    assert mid["published_snapshot_id"] != mid["strategy_snapshot_id"]
    # 單檔明細也同一個說法（主列與明細同一個版本識別）
    detail = env2.client.get(f"{BOARD}/AMZN?family={FAMILY}").json()
    assert detail["state"] == "stale_strategy" and detail["strategy_target_price"] == old_mean

    # 選擇權跟上來：新共識算的策略取代它，版本一致、重新排名
    env2.drive({"scan_id": batch["scan"]["scan_id"]})
    done = _entries(env2)["AMZN"]
    assert done["state"] == "consistent" and done["rank_eligible"] is True
    assert done["strategy_target_price"] == done["consensus"]["mean"] != old_mean
    assert done["published_snapshot_id"] == done["strategy_snapshot_id"]


def test_a_strategy_from_an_older_consensus_never_overwrites_one_from_a_newer_consensus():
    """V3.1 形狀的暫存結果（依較舊的共識算的）轉換發布時，不得蓋過已依新共識完成並發布的策略。"""
    env1 = Env(watch=WATCH[:3])
    env1.drive({"scope": "watch"})
    r_old = env1.published()["AMZN"]                                    # 依舊共識算的（暫存結果的樣子）
    env2 = Env(watch=WATCH[:3], storage=env1.storage,
               analyst_path=_extra_target_fixture("extra-170.json", "170.00"))
    env2.now = START + timedelta(hours=1)
    env2.drive({"scope": "watch"})
    r_new = env2.published()["AMZN"]
    assert r_new.consensus_snapshot_id != r_old.consensus_snapshot_id
    assert r_new.target_price != r_old.target_price

    # 一個 V3.1 形狀、中斷的未完成掃描：AMZN 的暫存結果是依舊共識算的
    template = env2.storage.latest_published_scan()
    legacy = dataclasses.replace(
        template, scan_id="legacy-old", status="interrupted", step="options", v32=None,
        published_at=None, finished_at=None, interrupt_reason="page_closed", resume_at=None,
        frozen_scope=[], frozen_consensus={})
    assert env2.storage.create_scan_run(legacy)
    env2.storage.put_scan_items("legacy-old", [ScanItem(
        scan_id="legacy-old", symbol="AMZN", status="done", origin="watched", step="options",
        position=0, result_state="done", attempts=1, record=dataclasses.asdict(r_old),
        updated_at="2026-09-28T16:00:00Z")])
    env2.drive({"scan_id": "legacy-old"})                               # 轉換＋發布暫存結果
    kept = env2.published()["AMZN"]
    assert kept.consensus_snapshot_id == r_new.consensus_snapshot_id    # 沒有被較舊共識算的蓋回去
    assert kept.target_price == r_new.target_price


# ---------- 6. V3.1 形狀的未完成掃描：安全轉換、已取得的資料不重抓 ----------

def test_a_v31_open_scan_is_converted_without_refetching_what_it_already_has():
    env = Env(watch=WATCH[:3])
    env.drive({"scope": "watch"})
    template = env.storage.latest_published_scan()
    published = env.published()
    items = {i.symbol: i for i in env.storage.list_scan_items(template.scan_id)}
    # 把它改成「V3.1 的中斷掃描」：AMZN、MSFT 已完成（暫存結果）、NVDA 還在待辦（凍結的名單）。
    frozen = [dict(items[s].entry or {}, symbol=s) for s in ("AMZN", "MSFT", "NVDA")]
    legacy = dataclasses.replace(
        template, scan_id="legacy-open", status="interrupted", step="options", v32=None,
        published_at=None, finished_at=None, interrupt_reason="page_closed", resume_at=None,
        frozen_scope=frozen, frozen_consensus={})
    assert env.storage.create_scan_run(legacy)
    env.storage.put_scan_items("legacy-open", [
        ScanItem(scan_id="legacy-open", symbol=s, status="done", origin="watched", step="options",
                 position=n, result_state="done", attempts=1,
                 record=dataclasses.asdict(published[s]), updated_at="2026-09-28T16:00:00Z")
        for n, s in enumerate(("AMZN", "MSFT"))
    ] + [ScanItem(scan_id="legacy-open", symbol="NVDA", status="pending", origin="watched",
                  step="options", position=2, updated_at="2026-09-28T16:00:00Z")])
    # 回報給畫面的是 V3.1 形狀；按「繼續」時才一次轉換（0 上游），之後用 V3.2 規則續做。
    state = env.state()["scan"]
    assert state["scan_id"] == "legacy-open" and state["legacy"] is True and state["v2"] is False
    with env.spy.window() as w:
        resumed = env.drive({"scan_id": "legacy-open"})
    final = resumed[-1]["scan"]
    assert final["status"] == "complete"
    converted = env.storage.get_scan_run("legacy-open").v32
    assert converted["converted_from"] == "v3.1"
    assert converted["converted"] == {"published": 2, "pending": 1, "filtered": 0}
    assert set(w.chain) == {"NVDA"} and not w.analyst                   # 只處理還在待辦的；已有的 0 重抓
    stored = {i.symbol: i for i in env.storage.list_scan_items("legacy-open")}
    assert all(i.record is None for i in stored.values())               # 暫存結果已發布、暫存清掉
    assert set(env.published()) == {"AMZN", "MSFT", "NVDA"}


def test_abandoning_a_v31_open_scan_still_salvages_the_finished_results():
    env = Env(watch=WATCH[:3])
    env.drive({"scope": "watch"})
    template = env.storage.latest_published_scan()
    published = env.published()
    legacy = dataclasses.replace(
        template, scan_id="legacy-drop", status="interrupted", step="options", v32=None,
        published_at=None, finished_at=None, interrupt_reason="page_closed", resume_at=None,
        frozen_scope=[], frozen_consensus={})
    assert env.storage.create_scan_run(legacy)
    env.storage.put_scan_items("legacy-drop", [ScanItem(
        scan_id="legacy-drop", symbol="AMZN", status="done", origin="watched", step="options",
        position=0, result_state="done", attempts=1, record=dataclasses.asdict(published["AMZN"]),
        updated_at="2026-09-28T16:00:00Z")])
    r = env.client.post(SCAN + "/abandon", json={"scan_id": "legacy-drop"})
    assert r.status_code == 200 and r.json()["scan"]["status"] == "abandoned"
    assert env.published()["AMZN"].consensus_snapshot_id == published["AMZN"].consensus_snapshot_id


# ---------- 放棄：只停止剩餘工作，已發布的保留 ----------

def test_abandon_stops_the_remaining_work_but_keeps_everything_already_published():
    env = Env(watch=WATCH, budget=3.0, cpu_per_fetch=1.0)
    sc = env.drive({"scope": "watch"})[-1]["scan"]
    kept = {s: r.computed_at for s, r in env.published().items()}
    assert len(kept) == 2
    r = env.client.post(SCAN + "/abandon", json={"scan_id": sc["scan_id"]})
    assert r.status_code == 200 and r.json()["scan"]["status"] == "abandoned"
    assert {s: x.computed_at for s, x in env.published().items()} == kept     # 一筆都沒有被撤回
    assert all(_entries(env)[s]["best"] for s in kept)
    assert env.state()["can_start"] is True                                   # 可以重新刷新全部


# ---------- 7. 回滾相容與儲存層契約（記憶體假體與真的 Postgres 都要過） ----------

@pytest.fixture(params=["memory", "postgres"])
def storage(request):
    return MemoryStorage() if request.param == "memory" else _postgres()


def _run(scan_id: str, status: str) -> ScanRun:
    return ScanRun(scan_id=scan_id, scope="all", owner_id="solo", owner_role="superuser",
                   started_at="2026-09-28T15:00:00Z", updated_at="2026-09-28T15:00:00Z",
                   step="analyst", status=status, analyst_since="2026-09-28T15:00:00Z",
                   budget_day="2026-09-28")


def test_v32_open_scans_are_invisible_to_the_v31_lookup_and_each_generation_is_unique(storage):
    v2 = _run("v2-open", scan.RUNNING_V2)
    assert storage.create_scan_run(v2)
    assert _v31_visible(storage) == []                           # V3.1 程式的查詢條件看不到它
    assert [r.scan_id for r in storage.open_scan_runs()] == ["v2-open"]
    assert storage.open_scan_run().scan_id == "v2-open"          # V3.2 程式的「目前未完成的掃描」
    assert not storage.create_scan_run(_run("v2-second", scan.INTERRUPTED_V2))   # V3.2 同時至多一個
    legacy = _run("v31-open", scan.RUNNING)                      # 回滾後的 V3.1 程式自己的掃描可以並存
    assert storage.create_scan_run(legacy)
    assert _v31_visible(storage) == ["v31-open"]
    assert {r.scan_id for r in storage.open_scan_runs()} == {"v2-open", "v31-open"}
    assert not storage.create_scan_run(_run("v31-second", scan.INTERRUPTED))     # V3.1 同時至多一個
    if not isinstance(storage, MemoryStorage):
        # 真的 Postgres：用 V3.1 程式碼的字面 SQL 去查（它不認識任何 V3.2 的狀態值）
        import psycopg
        with psycopg.connect(TEST_DB_URL) as conn:
            rows = conn.execute("SELECT scan_id FROM scan_runs "
                                "WHERE status IN ('running', 'interrupted')").fetchall()
        assert [r[0] for r in rows] == ["v31-open"]
    # 結束的掃描共用 complete／partial／abandoned：V3.1 程式也看得懂
    assert storage.update_scan_run("v2-open", {"status": scan.ABANDONED})
    assert [r.scan_id for r in storage.open_scan_runs()] == ["v31-open"]


def test_the_published_pointer_only_moves_forward(storage):
    old = _snap(sid="s-old", as_of="2026-09-26", at="2026-09-26T15:00:00+00:00", mean="100")
    mid = _snap(sid="s-mid", as_of="2026-09-28", at="2026-09-28T15:00:00+00:00", mean="110")
    new = _snap(sid="s-new", as_of="2026-09-28", at="2026-09-28T18:00:00+00:00", mean="120")
    for r in (old, mid, new):
        storage.save_consensus_snapshot(r)
    assert storage.publish_consensus_forward({"AAA": "s-mid"}, published_at="t1") == {"AAA": "s-mid"}
    assert storage.published_consensus(["AAA"]) == {"AAA": "s-mid"}
    assert storage.publish_consensus_forward({"AAA": "s-old"}, published_at="t2") == {}   # 較舊的拉不回去
    assert storage.published_consensus(["AAA"]) == {"AAA": "s-mid"}
    assert storage.publish_consensus_forward({"AAA": "s-mid"}, published_at="t3") == {}   # 同版本：不動
    assert storage.publish_consensus_forward({"AAA": "s-new"}, published_at="t4") == {"AAA": "s-new"}
    assert storage.published_consensus(["AAA"]) == {"AAA": "s-new"}                      # 同一天的較晚版本也算較新
    assert storage.publish_consensus_forward({"AAA": "no-such"}, published_at="t5") == {}  # 版本不存在不留空指標
    assert storage.published_consensus(["AAA"]) == {"AAA": "s-new"}


def test_publishing_a_pointer_and_the_scan_items_is_one_atomic_step(storage):
    storage.save_consensus_snapshot(_snap(sid="s-1"))
    assert storage.create_scan_run(_run("atomic", scan.RUNNING_V2))
    item = ScanItem(scan_id="atomic", symbol="AAA", status=scan.FILTERED, origin="filtered",
                    updated_at="2026-09-28T15:00:00Z", entry={"symbol": "AAA", "snapshot_id": "s-1"})
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.publish_consensus_forward({"AAA": "s-1"}, published_at="t")
            storage.put_scan_items("atomic", [item])
            raise RuntimeError("交易中途失敗")
    assert storage.published_consensus(["AAA"]) == {}               # 指標沒發布
    assert storage.list_scan_items("atomic") == []                  # 掃描項目也沒寫
    with storage.transaction():
        storage.publish_consensus_forward({"AAA": "s-1"}, published_at="t")
        storage.put_scan_items("atomic", [item])
    assert storage.published_consensus(["AAA"]) == {"AAA": "s-1"}
    assert [i.symbol for i in storage.list_scan_items("atomic")] == ["AAA"]
    assert storage.list_scan_items("atomic")[0].entry == {"symbol": "AAA", "snapshot_id": "s-1"}
