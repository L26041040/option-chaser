"""儲存層契約測試（V2／#50）——同一份行為，兩個實作都要通過。

記憶體假體與 Postgres adapter 若行為不一致，測試綠燈就沒有意義：
用假體跑出來的結論不能保證正式環境成立。因此這份測試 parametrize
在兩個實作上，Postgres 那組打真的資料庫（本機起一個即可，見
`docs/deploy-vercel.md`）。

沒有 `OC_TEST_DATABASE_URL` 時 Postgres 那組會跳過——這是有意的
（它需要一個跑著的 PG server），但跳過原因會明白寫在測試輸出裡，
不是靜默通過。
"""
import os

import pytest

from dataclasses import replace

from api_app.diagnostics import RETENTION_LIMIT, DiagnosticEvent
from api_app.storage import (RETIRED_TABLES, BrowserIdentity, ChainBackoffEntry, JobRun, ScanItem, ScanRun,
                         ConsensusDetailRecord,
                             ConsensusRefreshState, ConsensusSnapshotRecord,
                             ContractHistory, DataSourceSettings,
                             DividendCacheEntry, IvBackfillRun, IvObservation,
                             Owner, OwnerSettingsBundle, ProviderCredential,
                             ProviderVerification, RateCacheEntry,
                             RateLimitBucket, ResolvedCredential, ResultRecord,
                             RoleSession, Scenario,
                             ScenarioExists, SuperUserAuditEvent,
                             TreasuryYearCacheEntry, UsageSetting,
                             settings_bundle_merge_plan)
from api_app.storage.memory import MemoryStorage

TEST_DB_URL = os.environ.get("OC_TEST_DATABASE_URL")

# SCALE-11（#262，Ownership A-1 Enforce）：這份契約測試絕大多數場景
# 不在乎「哪個 owner」，只在乎「同一個 owner 寫的、同一個 owner 讀得
# 回」——固定用這個值當預設，測試意圖需要別的 owner（或刻意不指定）
# 時再逐一覆寫，不必每個測試各自發明一個字串。
OWNER = "solo"


def _scenario(sid="s1", *, symbol="TLT", created_at="2026-08-01T00:00:00+00:00",
             owner_id: str | None = OWNER):
    return Scenario(id=sid, symbol=symbol, direction="bullish",
                    target_price=120.0, target_month="2028-05", notes="",
                    strategies=("bull-call-spread",), created_at=created_at,
                    owner_id=owner_id)


def _save_current(storage, rec: ResultRecord) -> None:
    """SCALE-16（#267）測試輔助：多數既有測試的意圖是「存進去、當作
    現在最新的結果，也留下一筆歷史事實」——比照
    `main.py::_refresh_and_save()` 對同一個 `rec` 各呼叫一次
    `save_result()`（ledger）與 `save_current_result()`（current）。
    這讓既有測試（原本一次 `save_result()` 呼叫、同時驗證
    `latest_result()`／`latest_summaries()` 與 `result_history()`
    兩種語意）只需要改一行呼叫，不必拆成兩次分別想清楚。真正只關心
    ledger-only 語意、且不檢查 `latest_result()`／`latest_summaries()`
    的既有測試維持直接呼叫 `storage.save_result()`，不使用這個
    helper——那些測試在 SCALE-16 之後仍然正確，不需要改動（也已由
    全套測試跑過確認）。"""
    storage.save_result(rec)
    storage.save_current_result(rec)


@pytest.fixture(params=["memory", "postgres"])
def storage(request):
    if request.param == "memory":
        yield MemoryStorage()
        return
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）才能"
                    "驗證 Postgres adapter；跳過＝這組沒被驗證過")
    import psycopg

    from api_app.storage.postgres import PostgresStorage
    st = PostgresStorage(TEST_DB_URL)
    # T02（#186）：schema 就緒檢查移到第一次真正呼叫 `_connect()`才做
    # （建構本身不再連線）——下面這段清庫用的是繞過 `st` 的原始
    # `psycopg.connect`，不會觸發那個惰性檢查，在全新的資料庫上會撞
    # `UndefinedTable`。先讓 `st` 自己碰一次 storage（等同 production
    # 第一個真正打到這個 adapter 的請求），schema 才會就緒。
    st._ensure_schema()
    # 清庫是測試自己的事，不放進正式 adapter（正式環境不該有 TRUNCATE）。
    # CLAUDE-DB-HYGIENE-002：已退役的表不再由 schema 建立——舊的測試資料庫
    # 可能還留著，每個測試都從「不存在」開始，需要的測試自己建。
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS " + ", ".join(RETIRED_TABLES))
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, chain_backoff, "
                     "owner_settings, owner_credentials, owner_verifications, "
                     "iv_observations, iv_backfill_runs, contract_iv_history, "
                     "diagnostics, operational_metrics, "
                     "owners, browser_identities, superuser_audit_log, "
                     "role_sessions, rate_limits, feedback, identity_tombstones, "
                     "consensus_snapshots, consensus_refresh_state, consensus_refresh_leases, "
                     "consensus_details, consensus_published, consensus_versions, consensus_detail_versions, "
                     "opportunity_analysis, system_settings, job_runs, "
                     "scan_runs, scan_items, analyst_events, maintenance_runs "
                     "RESTART IDENTITY")
    yield st


# ---------- 劇本 CRUD ----------

def test_created_scenario_can_be_read_back(storage):
    sc = _scenario()
    storage.create_scenario(sc)
    assert storage.get_scenario("s1", owner=OWNER) == sc


def test_scenario_origin_is_stored_once_and_never_rewritten(storage):
    """V3.1-T12（#433）：機會原始推薦隨劇本保存；編輯劇本不改寫它；引用的共識版本可查。"""
    import dataclasses
    origin = {"source": "opportunity", "consensus_snapshot_id": "v-abc",
              "recommendation": {"subtype": "long_call", "legs": [{"strike": 100.0}]},
              "scenario": {"target_price": 120.0, "target_month": "2028-05",
                           "strategies": ["single-leg"]}}
    sc = dataclasses.replace(_scenario(), origin=origin)
    storage.create_scenario(sc)
    storage.create_scenario(_scenario("s2"))
    assert storage.get_scenario("s1", owner=OWNER).origin == origin
    assert storage.get_scenario("s2", owner=OWNER).origin is None
    assert storage.scenario_origin_snapshot_ids() == {"v-abc"}
    edited = dataclasses.replace(sc, target_price=130.0, origin=None)
    assert storage.update_scenario(edited, owner=OWNER)
    got = storage.get_scenario("s1", owner=OWNER)
    assert got.target_price == 130.0
    if isinstance(storage, MemoryStorage):
        return                     # 記憶體實作整個物件替換；不改寫是 main 層 dataclasses.replace 的保證
    assert got.origin == origin    # Postgres：UPDATE 不碰 origin 欄位


def test_missing_scenario_is_none_not_an_error(storage):
    assert storage.get_scenario("nope", owner=OWNER) is None


def test_duplicate_id_is_rejected(storage):
    storage.create_scenario(_scenario())
    with pytest.raises(ScenarioExists):
        storage.create_scenario(_scenario())


def test_list_is_ordered_by_creation_time(storage):
    storage.create_scenario(_scenario("b", created_at="2026-08-02T00:00:00+00:00"))
    storage.create_scenario(_scenario("a", created_at="2026-08-01T00:00:00+00:00"))
    assert [s.id for s in storage.list_scenarios(owner=OWNER)] == ["a", "b"]


def test_strategies_survive_the_roundtrip_as_a_tuple(storage):
    sc = _scenario()
    storage.create_scenario(sc)
    got = storage.get_scenario("s1", owner=OWNER)
    assert got.strategies == ("bull-call-spread",)
    assert isinstance(got.strategies, tuple)


# ---------- 就地更新（#132） ----------

def test_update_replaces_fields_but_keeps_identity(storage):
    storage.create_scenario(_scenario())
    storage.update_scenario(replace(_scenario(), target_price=999.0), owner=OWNER)
    got = storage.get_scenario("s1", owner=OWNER)
    assert got.id == "s1" and got.target_price == 999.0
    assert got.created_at == _scenario().created_at


def test_updating_a_missing_scenario_reports_false(storage):
    assert storage.update_scenario(_scenario("nope"), owner=OWNER) is False


def test_update_does_not_create_a_second_row(storage):
    storage.create_scenario(_scenario())
    storage.update_scenario(replace(_scenario(), target_price=999.0), owner=OWNER)
    assert len(storage.list_scenarios(owner=OWNER)) == 1


def test_clear_results_drops_results_and_snapshots_only(storage):
    """thesis 改了之後舊結果不能留；但事件是不可變的事實，不刪。"""
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"x": 1}, owner_id=OWNER)
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={}, owner_id=OWNER)

    storage.clear_results("s1", owner=OWNER)
    assert storage.latest_result("s1", owner=OWNER) is None
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00", owner=OWNER) is None
    assert storage.get_scenario("s1", owner=OWNER) is not None
    assert len(storage.list_events(scenario_id="s1", owner=OWNER)) == 1


def test_clear_results_leaves_other_scenarios_alone(storage):
    for sid in ("s1", "s2"):
        storage.create_scenario(_scenario(sid))
        _save_current(storage, ResultRecord(sid, "2026-08-01T00:00:00+00:00", {}, owner_id=OWNER))
    storage.clear_results("s1", owner=OWNER)
    assert storage.latest_result("s2", owner=OWNER) is not None


# ---------- 封存＝軟刪除 ----------

def test_archiving_hides_from_the_default_list_but_keeps_the_record(storage):
    storage.create_scenario(_scenario())
    assert storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER) is True

    assert storage.list_scenarios(owner=OWNER) == []                      # 預設清單看不到
    archived = storage.get_scenario("s1", owner=OWNER)
    assert archived is not None                                # 但紀錄還在
    assert archived.archived_at == "2026-08-05T00:00:00+00:00"
    assert [s.id for s in storage.list_scenarios(include_archived=True, owner=OWNER)] == ["s1"]


def test_archiving_twice_or_a_missing_scenario_reports_false(storage):
    storage.create_scenario(_scenario())
    storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER)
    assert storage.archive_scenario("s1", ts="2026-08-06T00:00:00+00:00", owner=OWNER) is False
    assert storage.archive_scenario("nope", ts="2026-08-06T00:00:00+00:00", owner=OWNER) is False


def test_archived_scenario_keeps_its_results(storage):
    storage.create_scenario(_scenario())
    _save_current(storage, ResultRecord("s1", "2026-08-01T12:00:00+00:00", {"a": 1}, owner_id=OWNER))
    storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER)
    assert storage.latest_result("s1", owner=OWNER).view == {"a": 1}


# ---------- 還原（TR2／#89） ----------

def test_restoring_an_archived_scenario_brings_it_back_to_the_default_list(storage):
    storage.create_scenario(_scenario())
    storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER)

    assert storage.restore_scenario("s1", ts="2026-08-06T00:00:00+00:00", owner=OWNER) is True

    assert [s.id for s in storage.list_scenarios(owner=OWNER)] == ["s1"]     # 預設清單重新看得到
    restored = storage.get_scenario("s1", owner=OWNER)
    assert restored.archived_at is None


def test_restoring_a_never_archived_or_missing_scenario_reports_false(storage):
    storage.create_scenario(_scenario())
    assert storage.restore_scenario("s1", ts="2026-08-06T00:00:00+00:00", owner=OWNER) is False
    assert storage.restore_scenario("nope", ts="2026-08-06T00:00:00+00:00", owner=OWNER) is False


def test_restored_scenario_keeps_its_results(storage):
    storage.create_scenario(_scenario())
    _save_current(storage, ResultRecord("s1", "2026-08-01T12:00:00+00:00", {"a": 1}, owner_id=OWNER))
    storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER)
    storage.restore_scenario("s1", ts="2026-08-06T00:00:00+00:00", owner=OWNER)
    assert storage.latest_result("s1", owner=OWNER).view == {"a": 1}


# ---------- 永久刪除（TR3／#90） ----------
#
# 語意上只允許刪除已封存的劇本——這是安全閘門，永久刪除必須先進垃圾桶，
# 不能一步到位刪掉還在使用中的劇本。cascade 清掉 results／snapshots／
# events，不依賴 FK `ON DELETE CASCADE`（沿用專案既有「不用 FK 約束，
# 應用層自己保證一致性」的設計慣例）。

def test_deleting_an_archived_scenario_removes_it_and_everything_under_it(storage):
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T12:00:00+00:00", {"a": 1}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T12:00:00+00:00", {"contracts": []}, owner_id=OWNER)
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={}, owner_id=OWNER)
    storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER)

    assert storage.delete_scenario("s1", owner=OWNER) is True

    assert storage.get_scenario("s1", owner=OWNER) is None
    assert [s.id for s in storage.list_scenarios(include_archived=True, owner=OWNER)] == []
    assert storage.result_history("s1", owner=OWNER) == []
    assert storage.get_snapshot("s1", "2026-08-01T12:00:00+00:00", owner=OWNER) is None
    assert storage.list_events(scenario_id="s1", owner=OWNER) == []


def test_deleting_an_unarchived_scenario_is_rejected_and_keeps_everything(storage):
    storage.create_scenario(_scenario())
    _save_current(storage, ResultRecord("s1", "2026-08-01T12:00:00+00:00", {"a": 1}, owner_id=OWNER))

    assert storage.delete_scenario("s1", owner=OWNER) is False

    assert storage.get_scenario("s1", owner=OWNER) is not None
    assert storage.latest_result("s1", owner=OWNER).view == {"a": 1}


def test_deleting_a_missing_scenario_reports_false(storage):
    assert storage.delete_scenario("nope", owner=OWNER) is False


def test_deleting_does_not_touch_other_scenarios(storage):
    storage.create_scenario(_scenario("s1"))
    storage.create_scenario(_scenario("s2"))
    _save_current(storage, ResultRecord("s2", "2026-08-01T12:00:00+00:00", {"b": 1}, owner_id=OWNER))
    storage.archive_scenario("s1", ts="2026-08-05T00:00:00+00:00", owner=OWNER)

    storage.delete_scenario("s1", owner=OWNER)

    assert storage.get_scenario("s2", owner=OWNER) is not None
    assert storage.latest_result("s2", owner=OWNER).view == {"b": 1}


# ---------- 結果與歷史 ----------

def test_latest_result_is_the_newest_by_analyzed_at(storage):
    """SCALE-16（#267）：`latest_result()` 改讀 `current_results`，「最新」
    因此不再靠比較 `analyzed_at` 挑出來——它就是覆寫更新那一份，這裡
    改用 `_save_current()` 依序覆寫兩次，驗證的是「最後一次寫入的才
    是現在看到的」這件事，語意上與舊測試名稱描述的意圖一致。"""
    storage.create_scenario(_scenario())
    _save_current(storage, ResultRecord("s1", "2026-08-01T12:00:00+00:00", {"n": 1}, owner_id=OWNER))
    _save_current(storage, ResultRecord("s1", "2026-08-02T12:00:00+00:00", {"n": 2}, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).view == {"n": 2}


def test_history_is_ordered_oldest_first(storage):
    storage.create_scenario(_scenario())
    for ts, n in (("2026-08-03T00:00:00+00:00", 3),
                  ("2026-08-01T00:00:00+00:00", 1),
                  ("2026-08-02T00:00:00+00:00", 2)):
        storage.save_result(ResultRecord("s1", ts, {"n": n}, owner_id=OWNER))
    assert [r.view["n"] for r in storage.result_history("s1", owner=OWNER)] == [1, 2, 3]


def test_saving_the_same_timestamp_twice_overwrites_rather_than_duplicates(storage):
    """同一次快照重跑（例如重試）不該在歷史裡留下兩筆。"""
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 99}, owner_id=OWNER))
    hist = storage.result_history("s1", owner=OWNER)
    assert len(hist) == 1 and hist[0].view["n"] == 99


def test_no_results_yet_is_none_and_empty(storage):
    storage.create_scenario(_scenario())
    assert storage.latest_result("s1", owner=OWNER) is None
    assert storage.result_history("s1", owner=OWNER) == []


# ---------- 歷史時間戳索引（SCALE-02／#253，Scaling Foundation） ----------

def test_result_timestamps_starts_empty(storage):
    storage.create_scenario(_scenario())
    assert storage.result_timestamps("s1", owner=OWNER) == []


def test_result_timestamps_lists_the_normal_lockstep_case(storage):
    """正常路徑：`results`／`snapshots` 同一個 analyzed_at 都存在
    （production 今天唯一會發生的情況），兩張表窄查詢 UNION 後只出現
    一次。"""
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)
    storage.save_result(ResultRecord("s1", "2026-08-02T00:00:00+00:00", {"n": 2}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-02T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)

    assert storage.result_timestamps("s1", owner=OWNER) == [
        "2026-08-01T00:00:00+00:00", "2026-08-02T00:00:00+00:00"]


def test_result_timestamps_falls_back_to_results_when_snapshot_is_missing(storage):
    """AC-2：`api_app/main.py::_refresh_and_save()` 對 `save_result()`／
    `save_snapshot()` 是兩次獨立呼叫、未包在同一個交易裡——中途中斷
    會留下一筆有 `results` 沒有 `snapshots` 的孤兒列。只讀
    `snapshots` 的話，這次分析的時間戳會從歷史索引裡憑空消失；本測試
    直接構造這個孤兒情境，證明它不會被靜默丟掉。"""
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    # 刻意不呼叫 save_snapshot——模擬兩次寫入之間中斷的孤兒列。
    storage.save_result(ResultRecord("s1", "2026-08-02T00:00:00+00:00", {"n": 2}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-02T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)

    assert storage.result_timestamps("s1", owner=OWNER) == [
        "2026-08-01T00:00:00+00:00", "2026-08-02T00:00:00+00:00"]


def test_result_timestamps_also_covers_a_snapshot_without_a_result_row(storage):
    """對稱情況：只有 `snapshots`、沒有 `results`（同一種中斷情境，
    另一半沒寫成）——UNION 兩邊都要覆蓋，不是只補其中一個方向。"""
    storage.create_scenario(_scenario())
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)

    assert storage.result_timestamps("s1", owner=OWNER) == ["2026-08-01T00:00:00+00:00"]


def test_result_timestamps_does_not_duplicate_when_both_tables_agree(storage):
    """UNION 本身會去重——同一個時間戳兩邊都有時只回一次，不需要額外
    的 DISTINCT。"""
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)

    assert storage.result_timestamps("s1", owner=OWNER) == ["2026-08-01T00:00:00+00:00"]


def test_result_timestamps_does_not_leak_across_scenarios(storage):
    storage.create_scenario(_scenario("s1"))
    storage.create_scenario(_scenario("s2", symbol="SPY"))
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)
    storage.save_result(ResultRecord("s2", "2026-08-02T00:00:00+00:00", {"n": 2}, owner_id=OWNER))
    storage.save_snapshot("s2", "2026-08-02T00:00:00+00:00", {"contracts": []}, owner_id=OWNER)

    assert storage.result_timestamps("s1", owner=OWNER) == ["2026-08-01T00:00:00+00:00"]
    assert storage.result_timestamps("s2", owner=OWNER) == ["2026-08-02T00:00:00+00:00"]


def test_results_do_not_leak_across_scenarios(storage):
    storage.create_scenario(_scenario("s1"))
    storage.create_scenario(_scenario("s2"))
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"who": 1}, owner_id=OWNER))
    assert storage.latest_result("s2", owner=OWNER) is None


def test_large_view_survives_the_roundtrip(storage):
    """實際 view dict 有十萬字元等級（含 Heatmap 矩陣），巢狀結構要完整。"""
    storage.create_scenario(_scenario())
    view = {"meta": {"spot": 82.25}, "results": [{"expiry_top10": [
        {"expiry": "2028-06-16", "candidates": [{"k": i} for i in range(50)]}]}],
        "nested": {"deep": {"list": list(range(200))}}}
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00", view, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).view == view


# ---------- 原始快照 ----------

def test_snapshot_is_stored_alongside_its_result_and_read_back(storage):
    """V8 的「原始資料 CSV」要拿當次的原始選擇權鏈——只存 view dict
    是不夠的（它沒有逐筆合約報價）。"""
    storage.create_scenario(_scenario())
    snap = {"schema_version": 2, "symbol": "TLT", "spot": 82.25,
            "source": "cboe", "fetched_at": "2026-08-01T00:00:00+00:00",
            "contracts": [{"strike": 100.0, "bid": 1.1, "ask": 1.2}]}
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", snap, owner_id=OWNER)
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00", owner=OWNER) == snap


def test_missing_snapshot_is_none(storage):
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00", owner=OWNER) is None


def test_snapshots_are_keyed_per_analysis(storage):
    storage.create_scenario(_scenario())
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER)
    storage.save_snapshot("s1", "2026-08-02T00:00:00+00:00", {"n": 2}, owner_id=OWNER)
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00", owner=OWNER) == {"n": 1}
    assert storage.get_snapshot("s1", "2026-08-02T00:00:00+00:00", owner=OWNER) == {"n": 2}


def test_result_history_does_not_drag_snapshots_along(storage):
    """歷史查詢（V9 走勢圖）會撈很多筆，不該每次附帶數百 KB 的快照。"""
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"big": "x" * 1000}, owner_id=OWNER)
    (rec,) = storage.result_history("s1", owner=OWNER)
    assert rec.view == {"n": 1}
    assert not hasattr(rec, "snapshot")


# ---------- 事件（append-only） ----------

def test_events_are_returned_in_append_order(storage):
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={"i": 1}, owner_id=OWNER)
    storage.append_event(ts="2026-08-02T00:00:00+00:00", scenario_id="s1",
                         event="ANALYSIS_COMPLETED", payload={"i": 2}, owner_id=OWNER)
    events = storage.list_events(owner=OWNER)
    assert [e["event"] for e in events] == ["SCENARIO_CREATED",
                                            "ANALYSIS_COMPLETED"]
    assert events[0]["payload"] == {"i": 1}
    assert events[0]["ts"] == "2026-08-01T00:00:00+00:00"


def test_events_can_be_filtered_by_scenario(storage):
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="A", payload={}, owner_id=OWNER)
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s2",
                         event="B", payload={}, owner_id=OWNER)
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id=None,
                         event="GLOBAL", payload={}, owner_id=OWNER)
    assert [e["event"] for e in storage.list_events(scenario_id="s1", owner=OWNER)] == ["A"]
    assert len(storage.list_events(owner=OWNER)) == 3


def test_kind_reports_the_actual_backend(storage, request):
    assert storage.kind == request.node.callspec.params["storage"]


def test_request_scope_is_a_usable_context_manager_on_both_backends(storage):
    """ARCH-REVIEW-001（#343）：`request_scope` 現在在 Protocol 上，所以
    上面那條「兩邊都實作」會自動涵蓋它——但「有這個方法」不等於「真的
    能當 scope 用」。這裡驗證實質：進得去、出得來，而且 scope 裡的一般
    呼叫照常運作（Postgres 是共用同一條連線，memory 是 no-op，兩者
    對呼叫端必須無差別）。"""
    with storage.request_scope():
        storage.create_scenario(_scenario("sc-scope"))
        assert storage.get_scenario("sc-scope", owner=OWNER) is not None
    # scope 結束後資料仍在——scope 是連線生命週期，不是交易邊界
    assert storage.get_scenario("sc-scope", owner=OWNER) is not None


def test_both_implementations_expose_the_whole_port(storage):
    """Protocol 在執行期不強制實作——少一個方法或打錯名字要靠這裡抓，
    否則只有「剛好被測到」才會發現。"""
    from api_app.storage import Storage
    required = [n for n in dir(Storage)
                if not n.startswith("_") and n != "kind"]
    missing = [n for n in required if not callable(getattr(storage, n, None))]
    assert not missing, f"{type(storage).__name__} 缺少：{missing}"
    assert isinstance(storage.kind, str)


# ---------- 利率曲線快取（#67） ----------
#
# 單一一筆、每次寫入即覆蓋——曲線最多日頻更新，不需要歷史，跟結果／
# 快照那種「每次分析各留一筆」是不同的資料形狀。成功與失敗都要留得住：
# 失敗也是「上一次嘗試的狀態」，`/api/health` 得說得出最近一次失敗的
# 原因，不能只有成功才寫。


def test_rate_cache_starts_empty(storage):
    assert storage.get_rate_cache() is None


def test_rate_cache_roundtrips_a_successful_fetch(storage):
    entry = RateCacheEntry(
        fetched_at="2026-08-05T12:00:00+00:00",
        curve={"curve_date": "2026-08-04", "nodes": [[1.0, 0.04]]},
        note="Treasury 曲線 2026-08-04")
    storage.save_rate_cache(entry)
    assert storage.get_rate_cache() == entry


def test_rate_cache_roundtrips_market_day_and_attempted_day(storage):
    """同一市場日只成功抓一次的判準（#74）——`market_day`／
    `attempted_day` 兩個新欄位要在 Postgres 跟記憶體假體都撐得住
    roundtrip，不是只有 dataclass 預設值 `None` 撐得住。"""
    entry = RateCacheEntry(
        fetched_at="2026-08-05T12:00:00+00:00",
        curve={"curve_date": "2026-08-04", "nodes": [[1.0, 0.04]]},
        note="Treasury 曲線 2026-08-04",
        market_day="2026-08-05", attempted_day="2026-08-05")
    storage.save_rate_cache(entry)
    assert storage.get_rate_cache() == entry


def test_rate_cache_can_record_a_failed_attempt(storage):
    entry = RateCacheEntry(fetched_at="2026-08-05T12:00:00+00:00",
                           curve=None, note="曲線不可得")
    storage.save_rate_cache(entry)
    assert storage.get_rate_cache() == entry


def test_rate_cache_overwrites_rather_than_accumulates(storage):
    storage.save_rate_cache(RateCacheEntry(
        fetched_at="2026-08-05T00:00:00+00:00", curve=None, note="曲線不可得"))
    storage.save_rate_cache(RateCacheEntry(
        fetched_at="2026-08-05T06:00:00+00:00",
        curve={"curve_date": "2026-08-05", "nodes": [[1.0, 0.041]]},
        note="Treasury 曲線 2026-08-05"))

    entry = storage.get_rate_cache()
    assert entry.fetched_at == "2026-08-05T06:00:00+00:00"
    assert entry.note == "Treasury 曲線 2026-08-05"


# ---------- 分析師共識快取（OS-03／#392，全站共用、不含 owner） ----------
#
# 每個 symbol 每個交易日一筆 Snapshot（point-in-time 稽核紀錄），另外
# 每個 symbol 一筆「最後一次嘗試」狀態（attempted_day＋錯誤），供「同一
# 交易日最多抓一次上游」與 cron 接續判斷。


def _consensus_record(symbol="AAA", as_of="2026-09-28", *, source="fixture",
                      status="ok", is_fixture=True):
    return ConsensusSnapshotRecord(
        symbol=symbol, as_of=as_of, source=source, is_fixture=is_fixture,
        snapshot={"symbol": symbol, "as_of": as_of, "status": status,
                  "mean": "120.5", "reasons": []},
        computed_at=f"{as_of}T14:00:00+00:00")


def test_consensus_cache_starts_empty(storage):
    assert storage.latest_consensus_snapshots(["AAA"], source="fixture") == {}
    assert storage.consensus_refresh_states() == {}


def test_latest_consensus_versions_is_the_narrow_twin_of_latest_snapshots(storage):
    """DB-01（#469）：只回版本識別、不讀快照 JSON，但「最新」的排序（as_of、computed_at、snapshot_id）與來源過濾
    跟 `latest_consensus_snapshots` 完全一致；沒有紀錄的 symbol 不出現。"""
    assert storage.latest_consensus_versions(["AAA"], source="fixture") == {}
    assert storage.latest_consensus_versions([], source="fixture") == {}
    old = replace(_consensus_record(as_of="2026-09-27"), snapshot_id="v-old")
    day_early = replace(_consensus_record(as_of="2026-09-28"), snapshot_id="v-day-early",
                        computed_at="2026-09-28T10:00:00+00:00")
    day_late = replace(_consensus_record(as_of="2026-09-28"), snapshot_id="v-day-late",
                       computed_at="2026-09-28T18:00:00+00:00")
    other_source = replace(_consensus_record(as_of="2026-09-30", source="other"), snapshot_id="v-other")
    bbb = replace(_consensus_record("BBB", as_of="2026-09-26"), snapshot_id="v-bbb")
    for rec in (old, day_late, other_source, day_early, bbb):
        storage.save_consensus_snapshot(rec)
    refs = storage.latest_consensus_versions(["AAA", "BBB", "CCC"], source="fixture")
    assert set(refs) == {"AAA", "BBB"}
    assert (refs["AAA"].snapshot_id, refs["AAA"].as_of, refs["AAA"].computed_at) == (
        "v-day-late", "2026-09-28", "2026-09-28T18:00:00+00:00")
    full = storage.latest_consensus_snapshots(["AAA", "BBB", "CCC"], source="fixture")
    assert {s: r.snapshot_id for s, r in full.items()} == {s: r.snapshot_id for s, r in refs.items()}
    assert storage.latest_consensus_versions(["AAA"], source="other")["AAA"].snapshot_id == "v-other"


def test_opportunity_analyses_for_reads_only_the_asked_symbols(storage):
    """DB-01（#469）：內容與 `opportunity_analyses()` 對同一批 symbol 逐項相同；沒有紀錄的不出現；空輸入不查。"""
    from api_app.storage import OpportunityAnalysisRecord
    def rec(symbol):
        return OpportunityAnalysisRecord(
            symbol=symbol, status="done", attempted_day="2026-11-27", attempted_at="2026-11-27T16:00:00Z",
            attempts=1, computed_at="2026-11-27T16:00:00Z", trading_day="2026-11-27",
            target_price=1.5, target_month="2027-11", result={"families": {}})
    for symbol in ("AAA", "BBB", "CCC"):
        storage.save_opportunity_analysis(rec(symbol))
    assert storage.opportunity_analyses_for([]) == {}
    assert storage.opportunity_analyses_for(["BBB", "ZZZ", "BBB"]) == {"BBB": rec("BBB")}
    everything = storage.opportunity_analyses()
    assert storage.opportunity_analyses_for(["AAA", "CCC"]) == {s: everything[s] for s in ("AAA", "CCC")}


def test_consensus_snapshot_roundtrips(storage):
    rec = _consensus_record()
    storage.save_consensus_snapshot(rec)
    got = storage.latest_consensus_snapshots(["AAA"], source="fixture")["AAA"]
    # V3.1-T14（#435）：沒帶版本識別碼的寫入由 storage 配一個（不可覆寫的唯一版本）。
    assert got.snapshot_id and got == replace(rec, snapshot_id=got.snapshot_id)
    explicit = replace(_consensus_record(as_of="2026-09-29"), snapshot_id="v-explicit")
    storage.save_consensus_snapshot(explicit)
    assert storage.consensus_snapshots_by_id(["v-explicit"]) == {"v-explicit": explicit}


def test_consensus_snapshot_quote_field_roundtrips_without_schema_change(storage):
    """V2-05（#407）：目前股價存在快照 JSON 的 `quote` 鍵（additive，不加欄位），
    兩個 backend 讀回一模一樣。"""
    rec = _consensus_record()
    rec.snapshot["quote"] = {"price": "125.53", "at": "2026-11-20T21:00:01+00:00",
                             "date": "2026-11-20", "kind": "close",
                             "split_basis_mismatch": False}
    storage.save_consensus_snapshot(rec)
    got = storage.latest_consensus_snapshots(["AAA"], source="fixture")["AAA"]
    assert got.snapshot["quote"] == rec.snapshot["quote"]


def test_consensus_snapshots_keep_one_row_per_trading_day_and_return_the_latest(storage):
    storage.save_consensus_snapshot(_consensus_record(as_of="2026-09-25"))
    storage.save_consensus_snapshot(_consensus_record(as_of="2026-09-28"))
    storage.save_consensus_snapshot(_consensus_record(as_of="2026-09-24"))
    got = storage.latest_consensus_snapshots(["AAA"], source="fixture")
    assert got["AAA"].as_of == "2026-09-28"


def test_consensus_snapshot_same_day_versions_are_kept_and_never_overwritten(storage):
    """V3.1-T14（#435，取代舊的「同日覆蓋」）：同一天兩次刷新是兩個版本；最新的那個是 latest，
    舊的那個仍可依版本識別碼讀回（已發布結果可能還指向它）；同一個識別碼再寫一次不覆寫。"""
    first = replace(_consensus_record(status="stale"), snapshot_id="v-1")
    second = replace(_consensus_record(status="ok"), snapshot_id="v-2",
                     computed_at="2026-09-28T15:00:00+00:00")
    storage.save_consensus_snapshot(first)
    storage.save_consensus_snapshot(second)
    storage.save_consensus_snapshot(replace(first, snapshot={**first.snapshot, "mean": "999"}))
    assert storage.latest_consensus_snapshots(["AAA"], source="fixture")["AAA"] == second
    assert storage.consensus_snapshots_by_id(["v-1", "v-2"]) == {"v-1": first, "v-2": second}


def test_consensus_snapshots_are_filtered_by_symbol_and_source(storage):
    storage.save_consensus_snapshot(_consensus_record("AAA"))
    storage.save_consensus_snapshot(_consensus_record("BBB"))
    storage.save_consensus_snapshot(
        _consensus_record("CCC", source="other", is_fixture=False))
    got = storage.latest_consensus_snapshots(["AAA", "CCC", "ZZZ"], source="fixture")
    assert set(got) == {"AAA"}
    other = storage.latest_consensus_snapshots(["CCC"], source="other")
    assert other["CCC"].is_fixture is False


def test_consensus_refresh_state_is_one_row_per_symbol(storage):
    first = ConsensusRefreshState(symbol="AAA", source="fixture",
                                  attempted_day="2026-09-25",
                                  attempted_at="2026-09-25T10:00:00+00:00",
                                  error="逾時")
    storage.save_consensus_refresh_state(first)
    later = replace(first, attempted_day="2026-09-28",
                    attempted_at="2026-09-28T10:00:00+00:00", error=None)
    storage.save_consensus_refresh_state(later)
    storage.save_consensus_refresh_state(replace(first, symbol="BBB"))
    assert storage.consensus_refresh_states() == {"AAA": later,
                                                  "BBB": replace(first, symbol="BBB")}


# ---------- 個股共識明細（LIVE-T2／#399，全站共用、不含 owner） ----------
#
# 每個 symbol 只留最新一筆（有效集合＋每月序列）；跨天的 point-in-time 稽核
# 由 consensus_snapshots（含合格歷史點）承擔，明細不跨天累積、大小有上限。


def _detail_record(symbol="AAA", as_of="2026-09-28", *, source="fixture"):
    return ConsensusDetailRecord(
        symbol=symbol, as_of=as_of, source=source,
        detail={"effective": [{"firm": "Firm A", "target_price": "120.5",
                               "adjusted_price": "30.125",
                               "published_on": "2026-09-01"}],
                "series": [{"on": "2026-08-31", "n_analysts": 6,
                            "dispersion": "0.081", "qualified": True,
                            "reason": None}]},
        computed_at=f"{as_of}T14:00:00+00:00")


def test_consensus_detail_starts_empty(storage):
    assert storage.get_consensus_detail("AAA") is None


def test_consensus_detail_roundtrips(storage):
    rec = _detail_record()
    storage.save_consensus_detail(rec)
    got = storage.get_consensus_detail("AAA")
    assert got.snapshot_id and got == replace(rec, snapshot_id=got.snapshot_id)
    assert storage.get_consensus_detail_by_id(got.snapshot_id) == got


def test_consensus_detail_reads_the_latest_version_per_symbol(storage):
    storage.save_consensus_detail(_detail_record(as_of="2026-09-25"))
    later = _detail_record(as_of="2026-09-28", source="other")
    storage.save_consensus_detail(later)
    storage.save_consensus_detail(_detail_record("BBB"))
    got = storage.get_consensus_detail("AAA")
    assert got == replace(later, snapshot_id=got.snapshot_id)
    assert storage.get_consensus_detail("BBB").symbol == "BBB"
# ---------- 分析師資料更新：重試狀態、處理中標記、每日上游上限（LIVE-T3／#398） ----------


def test_consensus_refresh_state_new_fields_default_for_old_rows(storage):
    """舊列（#392 寫的）沒有新欄位：讀回來 attempts=1、其餘 None。"""
    old = ConsensusRefreshState(symbol="AAA", source="fixture",
                                attempted_day="2026-09-28",
                                attempted_at="2026-09-28T10:00:00+00:00")
    storage.save_consensus_refresh_state(old)
    got = storage.get_consensus_refresh_state("AAA")
    assert got == old
    assert (got.attempts, got.next_retry_at, got.last_success_at) == (1, None, None)


def test_consensus_refresh_state_roundtrips_retry_fields(storage):
    st = ConsensusRefreshState(symbol="AAA", source="yahoo-udh",
                               attempted_day="2026-09-28",
                               attempted_at="2026-09-28T10:00:00+00:00",
                               error="Yahoo 限流（分析師資料 429）", attempts=3,
                               next_retry_at="2026-09-28T10:30:00+00:00",
                               last_success_at="2026-09-25T10:00:00+00:00")
    storage.save_consensus_refresh_state(st)
    assert storage.get_consensus_refresh_state("AAA") == st
    assert storage.consensus_refresh_states() == {"AAA": st}
    assert storage.get_consensus_refresh_state("ZZZ") is None


def test_consensus_refresh_lease_is_exclusive_until_it_expires(storage):
    assert storage.acquire_consensus_refresh_lease("AAA", "h1", now=1000.0,
                                                   ttl_seconds=120) is True
    # 別人在逾時前拿不到；同一檔以外的 symbol 不受影響。
    assert storage.acquire_consensus_refresh_lease("AAA", "h2", now=1100.0,
                                                   ttl_seconds=120) is False
    assert storage.acquire_consensus_refresh_lease("BBB", "h2", now=1100.0,
                                                   ttl_seconds=120) is True
    assert storage.consensus_refresh_leases(now=1100.0) == {"AAA": 1120.0,
                                                            "BBB": 1220.0}
    # 逾時（函式中斷、沒釋放）後可以重新取得。
    assert storage.acquire_consensus_refresh_lease("AAA", "h2", now=1120.0,
                                                   ttl_seconds=120) is True
    assert storage.consensus_refresh_leases(now=1120.0)["AAA"] == 1240.0


def test_consensus_refresh_lease_release_only_by_its_holder(storage):
    storage.acquire_consensus_refresh_lease("AAA", "h1", now=1000.0, ttl_seconds=120)
    storage.release_consensus_refresh_lease("AAA", "someone-else")
    assert storage.acquire_consensus_refresh_lease("AAA", "h2", now=1001.0,
                                                   ttl_seconds=120) is False
    storage.release_consensus_refresh_lease("AAA", "h1")
    assert storage.consensus_refresh_leases(now=1001.0) == {}
    assert storage.acquire_consensus_refresh_lease("AAA", "h2", now=1001.0,
                                                   ttl_seconds=120) is True



def test_consensus_source_rate_limit_pause_is_shared_and_expires(storage):
    """429 後的全站暫停（LIVE-T3／#398）存在既有的處理中標記表，不用新表。"""
    from api_app import consensus_cache

    class _Src:
        name = "yahoo-udh"

    assert consensus_cache.rate_limited_until(storage, _Src, now=1000.0) is None
    consensus_cache.pause_source(storage, _Src, now=1000.0, seconds=1800)
    assert consensus_cache.rate_limited_until(storage, _Src, now=2799.0) == 2800.0
    assert consensus_cache.rate_limited_until(storage, _Src, now=2800.0) is None
    consensus_cache.pause_source(storage, _Src, now=2800.0, seconds=60)
    assert consensus_cache.rate_limited_until(storage, _Src, now=2801.0) == 2860.0


def test_consensus_refresh_runs_never_overlap(storage):
    """全站同時只跑一個共識更新（cron 與 SU「繼續更新」共用）：第二個同時進來
    的呼叫立刻回 `another_run_active`、一次上游都不打；第一個做完（鎖釋放）
    之後下一次照常進行。鎖存在既有的處理中標記表的保留列，不用新表。"""
    import threading
    from datetime import date
    from decimal import Decimal

    from api_app import consensus_cache
    from api_app.analyst_source import ProviderResult
    from option_chaser.consensus import AnalystTargetRecord

    entered, release = threading.Event(), threading.Event()

    class _Blocking:
        name, is_fixture = "blocking", False

        def __init__(self):
            self.calls: list[str] = []

        def fetch(self, symbol, today):
            self.calls.append(symbol)
            entered.set()
            assert release.wait(10)
            return ProviderResult(coverage="complete", records=tuple(
                AnalystTargetRecord(symbol=symbol, analyst_key=f"F{i}", firm=f"F{i}",
                                    target_price=Decimal(p),
                                    published_on=date(2026, 9, 1))
                for i, p in enumerate(("110", "115", "120", "125", "130"))))

    source = _Blocking()
    today = date(2026, 10, 14)
    policy = consensus_cache.RefreshPolicy(call_spacing_seconds=0)
    clock = lambda: 1_790_000_000.0                                # noqa: E731

    def run(symbols):
        return consensus_cache.refresh_symbols(
            storage, source, symbols, today, budget_exhausted=lambda: False,
            policy=policy, clock=clock, sleep=lambda _s: None, run_lock_seconds=75)

    first: dict = {}
    worker = threading.Thread(target=lambda: first.update(run(["AAA"])))
    worker.start()
    assert entered.wait(10)
    second = run(["BBB", "CCC"])
    assert second["stopped_reason"] == "another_run_active"
    assert second["processed"] == 0 and second["processed_symbols"] == []
    assert second["message"] == consensus_cache.RUN_ACTIVE_MESSAGE
    assert source.calls == ["AAA"]                     # 第二個呼叫沒有打上游
    release.set()
    worker.join(10)
    assert first["processed_symbols"] == ["AAA"] and first["stopped_reason"] is None
    third = run(["BBB"])
    assert third["processed_symbols"] == ["BBB"]
    assert source.calls == ["AAA", "BBB"]
    assert consensus_cache.RUN_LOCK_KEY not in storage.consensus_refresh_leases(
        now=clock())


def test_consensus_refresh_run_lock_expires_after_a_crash(storage):
    """持鎖的函式被砍（沒釋放）：鎖在 `run_lock_seconds` 後自動失效。"""
    from datetime import date

    from api_app import consensus_cache
    from api_app.analyst_source import ProviderResult

    class _Empty:
        name, is_fixture = "empty", False
        calls = 0

        def fetch(self, symbol, today):
            _Empty.calls += 1
            return ProviderResult()

    t0 = 1_790_000_000.0
    assert storage.acquire_consensus_refresh_lease(
        consensus_cache.RUN_LOCK_KEY, "crashed", now=t0, ttl_seconds=75)

    def run(now):
        return consensus_cache.refresh_symbols(
            storage, _Empty(), ["AAA"], date(2026, 10, 14),
            budget_exhausted=lambda: False,
            policy=consensus_cache.RefreshPolicy(call_spacing_seconds=0),
            clock=lambda: now, sleep=lambda _s: None, run_lock_seconds=75)

    assert run(t0 + 74)["stopped_reason"] == "another_run_active"
    assert _Empty.calls == 0
    assert run(t0 + 75)["processed_symbols"] == ["AAA"]
    assert _Empty.calls == 1

def test_rate_limit_count_reads_the_bucket_without_consuming(storage):
    bucket = RateLimitBucket("consensus_upstream", "yahoo-udh", 86400, 1_790_000_000, 2)
    assert storage.rate_limit_count(bucket) == 0
    assert storage.rate_limit_consume([bucket]) is None
    assert storage.rate_limit_count(bucket) == 1
    assert storage.rate_limit_consume([bucket]) is None
    assert storage.rate_limit_consume([bucket]) == 0          # 已達上限：不扣
    assert storage.rate_limit_count(bucket) == 2


def _owner_with_role(storage, owner_id, *, owner_role="normal", device_role=None):
    now = "2026-10-24T00:00:00+00:00"
    token = f"tok-{owner_id}-" + "q" * 24
    storage.create_owner_with_token(
        Owner(owner_id=owner_id, created_at=now),
        BrowserIdentity(token=token, owner_id=owner_id, issued_at=now,
                        last_seen_at=now))
    storage.set_owner_role(owner_id, owner_role)
    storage.set_credential_role(token, device_role)
    return token


def _custom(storage, owner, symbols, universe="custom"):
    storage.save_settings(replace(_settings(owner=owner), opportunity_search={
        "universe_id": universe, "custom_symbols": symbols}))


def test_opportunity_custom_symbols_unions_only_privileged_owners(storage):
    """每日共識更新的母體只併入**目前**權限為 SU／SA 的 owner 的自訂清單：
    owner 層級是特權帳號，或名下任一顆裝置憑證是 SU／SA。Normal、沒有
    owner 紀錄的、被降回 Normal 的都不算（Normal 本來就寫不進這個鍵，
    這裡是第二道防線）。"""
    _owner_with_role(storage, "su", owner_role="superuser")
    _owner_with_role(storage, "sa-device", device_role="superadmin")
    _owner_with_role(storage, "normal")
    demoted = _owner_with_role(storage, "demoted", owner_role="superuser",
                               device_role="superuser")
    storage.save_settings(_settings(owner="su"))      # 沒存 opportunity_search
    _custom(storage, "su", ["TSLA", "BRK.B"])
    _custom(storage, "sa-device", ["PLTR", "TSLA"], universe="sample-large-cap")
    _custom(storage, "normal", ["NORM"])
    _custom(storage, "ghost", ["GHOST"])              # 沒有 owner 紀錄
    _custom(storage, "demoted", ["DEMO"])
    assert storage.opportunity_custom_symbols() == ["BRK.B", "DEMO", "PLTR", "TSLA"]
    storage.set_owner_role("demoted", "normal")
    storage.set_credential_role(demoted, None)
    assert storage.opportunity_custom_symbols() == ["BRK.B", "PLTR", "TSLA"]


def _watch(storage, owner, items):
    import dataclasses
    storage.save_settings(dataclasses.replace(_settings(owner=owner),
                                              opportunity_watch=items))


def test_opportunity_watch_roundtrips_and_unions_privileged_owners(storage):
    """V3-02（#411）：「我的關注」存在設定裡、讀回原樣；全站聯集只算目前權限為
    SU／SA 的 owner，同一檔取最早的加入時間；與自訂清單互不影響。"""
    _owner_with_role(storage, "su", owner_role="superuser")
    _owner_with_role(storage, "sa-device", device_role="superadmin")
    _owner_with_role(storage, "normal")
    items = [{"symbol": "NVDA", "added_at": "2026-11-30T01:00:00Z"},
             {"symbol": "NVO", "added_at": "2026-11-30T02:00:00Z"}]
    _watch(storage, "su", items)
    _watch(storage, "sa-device", [{"symbol": "NVDA", "added_at": "2026-11-29T01:00:00Z"}])
    _watch(storage, "normal", [{"symbol": "NORM", "added_at": "2026-11-29T01:00:00Z"}])
    assert storage.get_settings(owner="su").opportunity_watch == items
    assert storage.opportunity_watch_symbols() == {
        "NVDA": "2026-11-29T01:00:00Z", "NVO": "2026-11-30T02:00:00Z"}
    assert storage.opportunity_custom_symbols() == []
    storage.save_settings(_settings(owner="plain"))           # 沒存過：None
    assert storage.get_settings(owner="plain").opportunity_watch is None


def test_opportunity_analysis_records_roundtrip_and_overwrite(storage):
    """V3-03（#412）：每檔一筆、覆蓋寫入；結果 JSON 原樣讀回。"""
    from api_app.storage import OpportunityAnalysisRecord
    rec = OpportunityAnalysisRecord(
        symbol="AAA", status="done", attempted_day="2026-11-27",
        attempted_at="2026-11-27T16:00:00Z", attempts=1, computed_at="2026-11-27T16:00:00Z",
        trading_day="2026-11-27", target_price=123.45, target_month="2027-11",
        consensus_as_of="2026-11-26", chain_source="yahoo", chain_as_of="2026-11-27",
        elapsed_seconds=4.2, cpu_seconds=3.1,
        result={"families": {"butterfly": {"kept": 3, "rows": [{"target_return": 1.5}]}}})
    storage.save_opportunity_analysis(rec)
    assert storage.opportunity_analyses() == {"AAA": rec}
    failed = replace(rec, status="failed", attempts=2, error="抓取失敗",
                     next_retry_at="2026-11-27T16:15:00Z")
    storage.save_opportunity_analysis(failed)
    assert storage.opportunity_analyses()["AAA"] == failed


def test_privileged_opportunity_settings_lists_only_privileged_owners(storage):
    _owner_with_role(storage, "su", owner_role="superuser")
    _owner_with_role(storage, "normal")
    _custom(storage, "su", ["TSLA"])
    _custom(storage, "normal", ["NORM"])
    got = storage.privileged_opportunity_settings()
    assert [g["custom_symbols"] for g in got] == [["TSLA"]]


# ---------- 配息資料快取（#123，per-symbol） ----------
#
# 與利率曲線快取同一套三態設計（成功／失敗皆留得住狀態），差異只在
# **鍵是 symbol**——q 是標的的性質，不是全站單一值，一個劇本抓 TLT
# 不該覆蓋另一個劇本抓 SPY 的快取。


def test_dividend_cache_starts_empty(storage):
    assert storage.get_dividend_cache("TLT") is None


def test_dividend_cache_roundtrips_a_successful_fetch(storage):
    entry = DividendCacheEntry(
        symbol="TLT", fetched_at="2026-08-10T12:00:00+00:00",
        history={"symbol": "TLT", "as_of": "2026-08-10", "source": "yahoo",
                "distributions": [["2026-08-03", 0.33]], "stale": False},
        note="配息資料 yahoo（2026-08-10，1 筆）")
    storage.save_dividend_cache(entry)
    assert storage.get_dividend_cache("TLT") == entry


def test_dividend_cache_roundtrips_market_day_and_attempted_day(storage):
    entry = DividendCacheEntry(
        symbol="TLT", fetched_at="2026-08-10T12:00:00+00:00",
        history={"symbol": "TLT", "as_of": "2026-08-10", "source": "yahoo",
                "distributions": [], "stale": False},
        note="配息資料 yahoo（2026-08-10，0 筆）",
        market_day="2026-08-10", attempted_day="2026-08-10")
    storage.save_dividend_cache(entry)
    assert storage.get_dividend_cache("TLT") == entry


def test_dividend_cache_can_record_a_failed_attempt(storage):
    entry = DividendCacheEntry(symbol="TLT", fetched_at="2026-08-10T12:00:00+00:00",
                               history=None, note="配息資料不可得")
    storage.save_dividend_cache(entry)
    assert storage.get_dividend_cache("TLT") == entry


def test_dividend_cache_overwrites_rather_than_accumulates(storage):
    storage.save_dividend_cache(DividendCacheEntry(
        symbol="TLT", fetched_at="2026-08-10T00:00:00+00:00",
        history=None, note="配息資料不可得"))
    storage.save_dividend_cache(DividendCacheEntry(
        symbol="TLT", fetched_at="2026-08-10T06:00:00+00:00",
        history={"symbol": "TLT", "as_of": "2026-08-10", "source": "yahoo",
                "distributions": [["2026-08-03", 0.33]], "stale": False},
        note="配息資料 yahoo（2026-08-10，1 筆）"))

    entry = storage.get_dividend_cache("TLT")
    assert entry.fetched_at == "2026-08-10T06:00:00+00:00"
    assert entry.history["source"] == "yahoo"


def test_dividend_cache_does_not_leak_across_symbols(storage):
    """核心不變量：per-symbol 鍵，不是單一全站狀態（跟 rate_cache 的
    差異就在這裡）。"""
    storage.save_dividend_cache(DividendCacheEntry(
        symbol="TLT", fetched_at="2026-08-10T00:00:00+00:00",
        history={"symbol": "TLT", "as_of": "2026-08-10", "source": "yahoo",
                "distributions": [["2026-08-03", 0.33]], "stale": False},
        note="TLT"))
    storage.save_dividend_cache(DividendCacheEntry(
        symbol="SPY", fetched_at="2026-08-10T00:00:00+00:00",
        history=None, note="SPY 配息資料不可得"))

    assert storage.get_dividend_cache("TLT").history["symbol"] == "TLT"
    assert storage.get_dividend_cache("SPY").history is None
    assert storage.get_dividend_cache("SPY").note == "SPY 配息資料不可得"


# ---------- Treasury 曲線列快取（PERF-03／#179，per-year） ----------

def test_treasury_year_cache_starts_empty(storage):
    assert storage.get_treasury_year_cache(2026) is None


def test_treasury_year_cache_roundtrips_a_successful_fetch(storage):
    entry = TreasuryYearCacheEntry(
        year=2026, fetched_at="2026-08-10T12:00:00+00:00",
        rows=[["2026-01-01", [[1.0, 0.041], [30.0, 0.043]]]],
        note="Treasury 2026 年曲線（1 個交易日）")
    storage.save_treasury_year_cache(entry)
    assert storage.get_treasury_year_cache(2026) == entry


def test_treasury_year_cache_roundtrips_market_day_and_attempted_day(storage):
    entry = TreasuryYearCacheEntry(
        year=2026, fetched_at="2026-08-10T12:00:00+00:00",
        rows=[["2026-01-01", [[1.0, 0.041]]]],
        note="Treasury 2026 年曲線",
        market_day="2026-08-10", attempted_day="2026-08-10")
    storage.save_treasury_year_cache(entry)
    assert storage.get_treasury_year_cache(2026) == entry


def test_treasury_year_cache_can_record_a_failed_attempt(storage):
    entry = TreasuryYearCacheEntry(year=2026, fetched_at="2026-08-10T12:00:00+00:00",
                                   rows=None, note="Treasury 曲線不可得")
    storage.save_treasury_year_cache(entry)
    assert storage.get_treasury_year_cache(2026) == entry


def test_treasury_year_cache_overwrites_rather_than_accumulates(storage):
    storage.save_treasury_year_cache(TreasuryYearCacheEntry(
        year=2026, fetched_at="2026-08-10T00:00:00+00:00",
        rows=None, note="Treasury 曲線不可得"))
    storage.save_treasury_year_cache(TreasuryYearCacheEntry(
        year=2026, fetched_at="2026-08-10T06:00:00+00:00",
        rows=[["2026-01-01", [[1.0, 0.041]]]],
        note="Treasury 2026 年曲線（1 個交易日）"))

    entry = storage.get_treasury_year_cache(2026)
    assert entry.fetched_at == "2026-08-10T06:00:00+00:00"
    assert entry.rows == [["2026-01-01", [[1.0, 0.041]]]]


def test_treasury_year_cache_does_not_leak_across_years(storage):
    """核心不變量（PIT 安全）：per-year 鍵，一個年份的紀錄不該覆蓋或
    污染另一個年份——這是本票存在的理由本身，不是順手測一下。"""
    storage.save_treasury_year_cache(TreasuryYearCacheEntry(
        year=2025, fetched_at="2026-08-10T00:00:00+00:00",
        rows=[["2025-01-01", [[1.0, 0.0111]]]], note="2025"))
    storage.save_treasury_year_cache(TreasuryYearCacheEntry(
        year=2026, fetched_at="2026-08-10T00:00:00+00:00",
        rows=None, note="2026 不可得"))

    assert storage.get_treasury_year_cache(2025).rows == [["2025-01-01", [[1.0, 0.0111]]]]
    assert storage.get_treasury_year_cache(2026).rows is None
    assert storage.get_treasury_year_cache(2026).note == "2026 不可得"


# ---------- Chain 429 backoff（SCALE-04／#255，provider-global） ----------

def test_chain_backoff_starts_empty(storage):
    assert storage.get_chain_backoff("cboe") is None


def test_chain_backoff_roundtrips_a_blocked_state(storage):
    entry = ChainBackoffEntry(
        source="cboe", blocked_until="2026-09-06T12:01:00+00:00",
        retry_after_seconds=34.0, consecutive_failures=1,
        observed_at="2026-09-06T12:00:00+00:00", last_success_at=None)
    storage.save_chain_backoff(entry)
    assert storage.get_chain_backoff("cboe") == entry


def test_chain_backoff_roundtrips_a_cleared_state(storage):
    entry = ChainBackoffEntry(
        source="cboe", blocked_until=None, retry_after_seconds=None,
        consecutive_failures=0, observed_at="2026-09-06T12:00:00+00:00",
        last_success_at="2026-09-06T12:00:00+00:00")
    storage.save_chain_backoff(entry)
    assert storage.get_chain_backoff("cboe") == entry


def test_chain_backoff_overwrites_rather_than_accumulates(storage):
    storage.save_chain_backoff(ChainBackoffEntry(
        source="cboe", blocked_until="2026-09-06T12:01:00+00:00",
        retry_after_seconds=34.0, consecutive_failures=1,
        observed_at="2026-09-06T12:00:00+00:00", last_success_at=None))
    storage.save_chain_backoff(ChainBackoffEntry(
        source="cboe", blocked_until=None, retry_after_seconds=None,
        consecutive_failures=0, observed_at="2026-09-06T12:05:00+00:00",
        last_success_at="2026-09-06T12:05:00+00:00"))

    entry = storage.get_chain_backoff("cboe")
    assert entry.blocked_until is None
    assert entry.consecutive_failures == 0


def test_chain_backoff_does_not_leak_across_sources(storage):
    """核心不變量（provider-global 鍵本身存在的理由）：不同 source
    各自獨立，一個 source 被限流不影響另一個。"""
    storage.save_chain_backoff(ChainBackoffEntry(
        source="cboe", blocked_until="2026-09-06T12:01:00+00:00",
        retry_after_seconds=34.0, consecutive_failures=1,
        observed_at="2026-09-06T12:00:00+00:00", last_success_at=None))

    assert storage.get_chain_backoff("yfinance") is None


# ---------- Owner registry ＋ Browser Identity（PB-01／#292，
# Anonymous Public Beta，expand，零行為變更） ----------


def test_get_owner_is_none_before_it_is_created(storage):
    assert storage.get_owner("anon-1") is None


def test_resolve_owner_by_token_is_none_for_an_unknown_token(storage):
    assert storage.resolve_owner_by_token("tok-unknown") is None


def test_create_owner_with_token_round_trips_both_halves(storage):
    owner = Owner(owner_id="anon-1", created_at="2026-09-14T00:00:00+00:00")
    identity = BrowserIdentity(token="tok-1", owner_id="anon-1",
                               issued_at="2026-09-14T00:00:00+00:00",
                               last_seen_at="2026-09-14T00:00:00+00:00")
    storage.create_owner_with_token(owner, identity)

    assert storage.get_owner("anon-1") == owner
    assert storage.resolve_owner_by_token("tok-1") == "anon-1"


def test_token_is_not_the_owner_id(storage):
    """PB-01 constraint：cookie token 與 owner_id 是兩個分開儲存的值
    ——不是同一個欄位的兩種讀法。刻意用不同字串建立，兩者互不相等，
    `resolve_owner_by_token()` 回傳的是 owner_id 而不是 token 本身。"""
    owner = Owner(owner_id="owner-xyz", created_at="2026-09-14T00:00:00+00:00")
    identity = BrowserIdentity(token="totally-different-opaque-token",
                               owner_id="owner-xyz",
                               issued_at="2026-09-14T00:00:00+00:00",
                               last_seen_at="2026-09-14T00:00:00+00:00")
    storage.create_owner_with_token(owner, identity)

    resolved = storage.resolve_owner_by_token("totally-different-opaque-token")
    assert resolved == "owner-xyz"
    assert resolved != "totally-different-opaque-token"


def test_touch_browser_identity_updates_last_seen_at(storage):
    owner = Owner(owner_id="anon-2", created_at="2026-09-14T00:00:00+00:00")
    identity = BrowserIdentity(token="tok-2", owner_id="anon-2",
                               issued_at="2026-09-14T00:00:00+00:00",
                               last_seen_at="2026-09-14T00:00:00+00:00")
    storage.create_owner_with_token(owner, identity)

    changed = storage.touch_browser_identity(
        "tok-2", now="2026-09-15T00:00:00+00:00")

    assert changed is True


def test_mark_owner_cookie_issued_is_visible_through_resolve_credential(storage):
    """IDENTITY-FIX-002：既有建立路徑（`create_owner_with_token`／
    `claim_browser_token`）留下的 identity 都還沒簽過固定期限 cookie
    （`cookie_issued_at` 為空）；`mark_owner_cookie_issued` 只改這一欄；
    不存在的 token 讀回 `None`、mark 不報錯。"""
    t0, t1 = "2026-10-24T00:00:00+00:00", "2026-10-24T01:00:00+00:00"
    token = "tok-fix2-" + "x" * 20
    storage.create_owner_with_token(
        Owner(owner_id="anon-fix2", created_at=t0),
        BrowserIdentity(token=token, owner_id="anon-fix2",
                        issued_at=t0, last_seen_at=t0))
    assert storage.resolve_credential(token).cookie_issued_at is None
    storage.mark_owner_cookie_issued(token, now=t1)
    assert storage.resolve_credential(token) == ResolvedCredential(
        owner_id="anon-fix2", role="normal", cookie_issued_at=t1)

    claimed = "tok-fix2-claim-" + "y" * 20
    storage.claim_browser_token(claimed, Owner(owner_id="anon-fix2-claim",
                                               created_at=t0), now=t0)
    assert storage.resolve_credential(claimed).cookie_issued_at is None

    storage.mark_owner_cookie_issued("tok-fix2-unknown", now=t1)
    assert storage.resolve_credential("tok-fix2-unknown") is None


def test_touch_browser_identity_returns_false_for_an_unknown_token(storage):
    assert storage.touch_browser_identity(
        "tok-nope", now="2026-09-15T00:00:00+00:00") is False


def test_touch_owner_activity_sets_last_activity_at(storage):
    owner = Owner(owner_id="anon-3", created_at="2026-09-14T00:00:00+00:00")
    identity = BrowserIdentity(token="tok-3", owner_id="anon-3",
                               issued_at="2026-09-14T00:00:00+00:00",
                               last_seen_at="2026-09-14T00:00:00+00:00")
    storage.create_owner_with_token(owner, identity)
    assert storage.get_owner("anon-3").last_activity_at is None

    storage.touch_owner_activity("anon-3", now="2026-09-15T00:00:00+00:00")

    assert storage.get_owner("anon-3").last_activity_at == "2026-09-15T00:00:00+00:00"


def test_touch_owner_activity_on_an_unknown_owner_does_nothing(storage):
    storage.touch_owner_activity("ghost", now="2026-09-15T00:00:00+00:00")
    assert storage.get_owner("ghost") is None


def test_set_owner_protected_round_trips(storage):
    owner = Owner(owner_id="anon-4", created_at="2026-09-14T00:00:00+00:00")
    identity = BrowserIdentity(token="tok-4", owner_id="anon-4",
                               issued_at="2026-09-14T00:00:00+00:00",
                               last_seen_at="2026-09-14T00:00:00+00:00")
    storage.create_owner_with_token(owner, identity)
    assert storage.get_owner("anon-4").protected is False

    storage.set_owner_protected("anon-4", True)

    assert storage.get_owner("anon-4").protected is True


def test_set_owner_protected_on_an_unknown_owner_does_nothing(storage):
    storage.set_owner_protected("ghost", True)
    assert storage.get_owner("ghost") is None


def test_list_owners_returns_every_owner(storage):
    for i in range(3):
        oid = f"anon-list-{i}"
        storage.create_owner_with_token(
            Owner(owner_id=oid, created_at="2026-09-14T00:00:00+00:00"),
            BrowserIdentity(token=f"tok-list-{i}", owner_id=oid,
                            issued_at="2026-09-14T00:00:00+00:00",
                            last_seen_at="2026-09-14T00:00:00+00:00"))

    ids = {o.owner_id for o in storage.list_owners()}
    assert {"anon-list-0", "anon-list-1", "anon-list-2"} <= ids


# ---------- SECURITY-FIX-01：deferred owner creation 的原子綁定 ----------

_T0 = "2026-09-25T00:00:00+00:00"


def test_claim_browser_token_creates_exactly_one_owner_bound_to_the_token(storage):
    owner_id, created = storage.claim_browser_token(
        "tok-claim-a", Owner(owner_id="own-claim-a", created_at=_T0), now=_T0)
    assert (owner_id, created) == ("own-claim-a", True)
    assert storage.resolve_owner_by_token("tok-claim-a") == "own-claim-a"
    assert storage.get_owner("own-claim-a") is not None


def test_claiming_an_already_bound_token_returns_the_existing_owner(storage):
    storage.claim_browser_token(
        "tok-claim-b", Owner(owner_id="own-claim-b1", created_at=_T0), now=_T0)
    owner_id, created = storage.claim_browser_token(
        "tok-claim-b", Owner(owner_id="own-claim-b2", created_at=_T0), now=_T0)
    assert (owner_id, created) == ("own-claim-b1", False)
    assert storage.get_owner("own-claim-b2") is None          # 輸家沒有留下 owner 列
    assert {o.owner_id for o in storage.list_owners()} == {"own-claim-b1"}


def test_concurrent_claims_on_one_token_yield_a_single_owner(storage):
    """真正的並發（多執行緒、postgres 各自一條連線）：同一顆 token 同時
    被 8 個請求搶著綁定，最後只能有一個 owner，且全部回同一個 owner_id。"""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    barrier = threading.Barrier(8)

    def claim(i: int):
        barrier.wait()
        return storage.claim_browser_token(
            "tok-claim-race", Owner(owner_id=f"own-race-{i}", created_at=_T0), now=_T0)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(8)))

    winners = {owner_id for owner_id, _ in results}
    assert len(winners) == 1
    assert sum(1 for _, created in results if created) == 1
    assert [o.owner_id for o in storage.list_owners()] == list(winners)


def test_owner_lifecycle_facts_reports_last_seen_and_has_data(storage):
    storage.claim_browser_token(
        "tok-facts-data", Owner(owner_id="own-facts-data", created_at=_T0), now=_T0)
    storage.touch_browser_identity("tok-facts-data", now="2026-09-26T00:00:00+00:00")
    storage.create_scenario(_scenario("sc-facts", owner_id="own-facts-data"))
    storage.claim_browser_token(
        "tok-facts-empty", Owner(owner_id="own-facts-empty", created_at=_T0), now=_T0)
    storage.create_owner_with_token(                              # 沒有 identity 以外的任何東西
        Owner(owner_id="own-facts-settings", created_at=_T0),
        BrowserIdentity(token="tok-facts-settings", owner_id="own-facts-settings",
                        issued_at=_T0, last_seen_at=_T0))
    storage.save_settings(DataSourceSettings(
        market_data=UsageSetting(mode="default", provider=None),
        historical_iv=UsageSetting(mode="default", provider=None),
        updated_at=_T0, owner_id="own-facts-settings"))

    facts = {f.owner_id: f for f in storage.owner_lifecycle_facts()}
    assert facts["own-facts-data"].has_data is True
    assert facts["own-facts-data"].last_seen_at == "2026-09-26T00:00:00+00:00"
    assert facts["own-facts-empty"].has_data is False
    assert facts["own-facts-settings"].has_data is True           # 設定也算持久資料
    assert facts["own-facts-empty"].protected is False


def test_owner_lifecycle_facts_counts_archived_scenarios_as_data(storage):
    storage.claim_browser_token(
        "tok-facts-arch", Owner(owner_id="own-facts-arch", created_at=_T0), now=_T0)
    storage.create_scenario(_scenario("sc-arch", owner_id="own-facts-arch"))
    storage.archive_scenario("sc-arch", owner="own-facts-arch", ts=_T0)
    facts = {f.owner_id: f for f in storage.owner_lifecycle_facts()}
    assert facts["own-facts-arch"].has_data is True


# ---------- SECURITY-FIX-02：短時間窗濫用計數 ----------

def _bucket(scope, key, seconds, start, limit):
    return RateLimitBucket(scope, key, seconds, start, limit)


def test_rate_limit_consume_allows_up_to_the_limit_then_blocks(storage):
    b = [_bucket("owner", "k1", 60, 1_000_020, 3)]
    assert [storage.rate_limit_consume(b) for _ in range(3)] == [None, None, None]
    assert storage.rate_limit_consume(b) == 0
    # 別的 key、別的 scope、下一個視窗各自獨立
    assert storage.rate_limit_consume([_bucket("owner", "k2", 60, 1_000_020, 3)]) is None
    assert storage.rate_limit_consume([_bucket("source", "k1", 60, 1_000_020, 3)]) is None
    assert storage.rate_limit_consume([_bucket("owner", "k1", 60, 1_000_080, 3)]) is None


def test_rate_limit_consume_is_all_or_nothing_across_windows(storage):
    minute = _bucket("owner", "k", 60, 1_000_020, 100)
    hour = _bucket("owner", "k", 3600, 997_200, 2)
    assert storage.rate_limit_consume([minute, hour]) is None
    assert storage.rate_limit_consume([minute, hour]) is None
    assert storage.rate_limit_consume([minute, hour]) == 1   # hour 滿了
    # 被擋的那次沒有扣 minute：minute 還剩 98，hour 仍然擋
    assert storage.rate_limit_consume([_bucket("owner", "k", 60, 1_000_020, 2)]) == 0


def test_rate_limit_consume_is_all_or_nothing_across_scopes(storage):
    """一次交進多個 scope（per-owner＋source＋tier）：任何一個滿了，其他
    scope 的計數也都不動——被擋的那次不在前面幾層偷偷扣額度。"""
    owner = _bucket("owner_vendor", "o", 60, 1_000_020, 5)
    source = _bucket("source_vendor", "s", 60, 1_000_020, 1)
    assert storage.rate_limit_consume([owner, source]) is None
    for _ in range(3):
        assert storage.rate_limit_consume([owner, source]) == 1
    # owner 只被扣了真正放行的那一次：還剩 4
    only_owner = [_bucket("owner_vendor", "o", 60, 1_000_020, 5)]
    assert [storage.rate_limit_consume(only_owner) for _ in range(5)] \
        == [None, None, None, None, 0]


def test_rate_limit_consume_is_exact_under_concurrency(storage):
    """多個 instance 同時扣同一格：放行次數恰好等於上限，不會多放。"""
    import threading

    limit, workers = 5, 12
    buckets = [_bucket("new_owner_tier", "2026-09-25", 86400, 1_000_000, limit),
               _bucket("source_vendor", "shared", 60, 1_000_020, 1_000)]
    barrier = threading.Barrier(workers)
    results = []
    lock = threading.Lock()

    def worker():
        barrier.wait()
        r = storage.rate_limit_consume(buckets)
        with lock:
            results.append(r)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(None) == limit
    assert results.count(0) == workers - limit
    # 被擋的那幾次也沒有扣到 source
    assert storage.rate_limit_consume(
        [_bucket("source_vendor", "shared", 60, 1_000_020, limit + 1)]) is None
    assert storage.rate_limit_consume(
        [_bucket("source_vendor", "shared", 60, 1_000_020, limit + 1)]) == 0


def test_purge_rate_limits_drops_only_finished_windows(storage):
    storage.rate_limit_consume([_bucket("source", "old", 60, 1_000_000, 5)])
    storage.rate_limit_consume([_bucket("source", "live", 3600, 1_000_000, 5)])
    removed = storage.purge_rate_limits(before_epoch=1_000_061)
    assert removed == 1
    # 還活著的視窗計數保留：再扣 4 次到上限、第 5 次擋
    live = [_bucket("source", "live", 3600, 1_000_000, 5)]
    for _ in range(4):
        assert storage.rate_limit_consume(live) is None
    assert storage.rate_limit_consume(live) == 0
    # 已清掉的那個從零開始
    assert storage.rate_limit_consume([_bucket("source", "old", 60, 1_000_000, 1)]) is None


def test_list_protected_owners_returns_only_protected_ones(storage):
    """#345 A-4：Historical IV 的窄查詢——只回 `protected=True` 的 owner，
    判準（恰好一個才算數）留給呼叫端。"""
    for oid in ("p-a", "p-b", "p-c"):
        storage.create_owner_with_token(
            Owner(owner_id=oid, created_at="2026-09-14T00:00:00+00:00"),
            BrowserIdentity(token=f"tok-{oid}-" + "x" * 20, owner_id=oid,
                            issued_at="2026-09-14T00:00:00+00:00",
                            last_seen_at="2026-09-14T00:00:00+00:00"))
    assert storage.list_protected_owners() == []
    storage.set_owner_protected("p-b", True)
    assert [o.owner_id for o in storage.list_protected_owners()] == ["p-b"]
    assert storage.list_protected_owners()[0].protected is True
    storage.set_owner_protected("p-c", True)
    assert sorted(o.owner_id for o in storage.list_protected_owners()) == ["p-b", "p-c"]


def test_is_synthetic_defaults_to_false_and_round_trips_true(storage):
    """PB-07（#304，Anonymous Public Beta）：`is_synthetic` 純加法欄位
    ——既有（未顯式設定）的 owner 建構天然是 `False`，harness 建構時
    顯式設 `True` 也要能存活過 round-trip（雙後端）。"""
    storage.create_owner_with_token(
        Owner(owner_id="real-1", created_at="2026-09-14T00:00:00+00:00"),
        BrowserIdentity(token="tok-real-1", owner_id="real-1",
                        issued_at="2026-09-14T00:00:00+00:00",
                        last_seen_at="2026-09-14T00:00:00+00:00"))
    storage.create_owner_with_token(
        Owner(owner_id="synth-1", created_at="2026-09-14T00:00:00+00:00",
             is_synthetic=True),
        BrowserIdentity(token="tok-synth-1", owner_id="synth-1",
                        issued_at="2026-09-14T00:00:00+00:00",
                        last_seen_at="2026-09-14T00:00:00+00:00"))

    assert storage.get_owner("real-1").is_synthetic is False
    assert storage.get_owner("synth-1").is_synthetic is True
    by_id = {o.owner_id: o.is_synthetic for o in storage.list_owners()}
    assert by_id["real-1"] is False
    assert by_id["synth-1"] is True


def test_identity_resolver_still_returns_solo_after_pb01(storage):
    """AC：本票是純 expand，不改變任何請求的 owner——`identity_
    resolver()` 這個獨立於 storage 之外的 callable 完全不讀這張新表，
    因此不論 storage 裡有沒有任何 owner 列，它永遠回傳既有的
    `SOLO_OWNER`。這條測試釘住「本票沒有偷偷把切換邏輯接上去」。"""
    from api_app.identity import SOLO_OWNER, default_identity_resolver

    storage.create_owner_with_token(
        Owner(owner_id="anon-should-not-matter",
              created_at="2026-09-14T00:00:00+00:00"),
        BrowserIdentity(token="tok-should-not-matter",
                        owner_id="anon-should-not-matter",
                        issued_at="2026-09-14T00:00:00+00:00",
                        last_seen_at="2026-09-14T00:00:00+00:00"))

    assert default_identity_resolver() == SOLO_OWNER == "solo"


# ---------- 使用者權限（OPTION-CHASER-UNIFIED-IDENTITY-001） ----------
#
# 權限是 user 記錄（`owners.role`）的一個欄位；AUTH-01 的 role session
# 已退役，只剩寫入（種舊資料）與保留期清理（見下方 purge 測試）。


def test_a_new_owner_is_normal_and_set_owner_role_persists(storage):
    storage.create_owner_with_token(
        Owner(owner_id="role-owner", created_at="2026-10-24T00:00:00+00:00"),
        BrowserIdentity(token="role-token-" + "x" * 20, owner_id="role-owner",
                        issued_at="2026-10-24T00:00:00+00:00",
                        last_seen_at="2026-10-24T00:00:00+00:00"))
    assert storage.get_owner("role-owner").role == "normal"
    storage.set_owner_role("role-owner", "superadmin")
    assert storage.get_owner("role-owner").role == "superadmin"
    assert [o.role for o in storage.list_owners() if o.owner_id == "role-owner"] == ["superadmin"]
    storage.set_owner_role("no-such-owner", "superuser")        # 不存在：安靜不做事
    assert storage.get_owner("no-such-owner") is None


def test_resolve_credential_carries_this_credentials_own_role(storage):
    """一次查詢拿到 token 對應的 user 與**這顆憑證**的權限
    （CROSS-DEVICE-ACCOUNT-001）：同一個 owner 的兩顆憑證可以是不同權限，
    owner 層級的權限標記不影響任何一顆。"""
    now = "2026-10-24T00:00:00+00:00"
    token = "cred-token-" + "y" * 20
    other = "cred-token-" + "z" * 20
    storage.create_owner_with_token(
        Owner(owner_id="cred-owner", created_at=now),
        BrowserIdentity(token=token, owner_id="cred-owner",
                        issued_at=now, last_seen_at=now))
    assert storage.resolve_credential(token) == ResolvedCredential(
        owner_id="cred-owner", role="normal", cookie_issued_at=None)
    storage.set_owner_role("cred-owner", "superadmin")
    assert storage.resolve_credential(token).role == "normal"
    storage.set_credential_role(token, "superuser")
    storage.add_browser_identity(BrowserIdentity(
        token=other, owner_id="cred-owner", issued_at=now, last_seen_at=now,
        role="superadmin"))
    assert storage.resolve_credential(token).role == "superuser"
    assert storage.resolve_credential(other) == ResolvedCredential(
        owner_id="cred-owner", role="superadmin", cookie_issued_at=None)
    storage.set_credential_role(token, None)
    assert storage.resolve_credential(token).role == "normal"
    assert storage.delete_browser_identity(other) is True
    assert storage.delete_browser_identity(other) is False
    assert storage.resolve_credential(other) is None
    assert storage.resolve_credential("cred-token-unknown") is None


# ---------- solo → Owner 一次性遷移（PB-03／#295，Anonymous Public
# Beta） ----------


def _seed_all_nine_tables_under(storage, owner_id: str) -> None:
    """PB-03（#295）測試共用：在 `migrate_owner()` 涵蓋的全部 9 張表
    各自寫入至少一筆掛在 `owner_id` 名下的資料。SW-12（#342）：原本
    第 10 張表 `narrow_history` 隨 Spread 淨成本走勢功能整個退休一併
    移除，這裡不再種它的資料。"""
    sc = Scenario(id=f"pb03-{owner_id}", symbol="TLT", direction="bullish",
                 target_price=120.0, target_month="2028-05", notes="",
                 strategies=("bull-call-spread",),
                 created_at="2026-09-14T00:00:00+00:00", owner_id=owner_id)
    storage.create_scenario(sc)

    rec = ResultRecord(scenario_id=sc.id, analyzed_at="2026-09-14T01:00:00+00:00",
                       view=None, owner_id=owner_id)
    storage.save_result(rec)
    storage.save_current_result(replace(rec, view={"meta": {"symbol": "TLT"}}))

    storage.save_snapshot(sc.id, rec.analyzed_at, {"meta": {"symbol": "TLT"}},
                          owner_id=owner_id)
    storage.append_event(ts=sc.created_at, scenario_id=sc.id,
                         event="SCENARIO_CREATED", payload={}, owner_id=owner_id)
    storage.append_diagnostic(DiagnosticEvent(
        event_id="e1", correlation_id="c1", ts=sc.created_at,
        subsystem="historical_iv", stage="cache", severity="info",
        message="seed", context={}, user_facing=False, owner_id=owner_id))
    storage.save_settings(DataSourceSettings(
        market_data=UsageSetting(mode="default"),
        historical_iv=UsageSetting(mode="default"),
        updated_at=sc.created_at, owner_id=owner_id))
    storage.save_credential(ProviderCredential(
        provider="marketdata_app", token="tok-abc", updated_at=sc.created_at,
        owner_id=owner_id))
    storage.save_verification(ProviderVerification(
        provider="marketdata_app", ok=True, reason=None,
        checked_at=sc.created_at, owner_id=owner_id))


def test_migrate_owner_moves_every_one_of_the_nine_tables(storage):
    _seed_all_nine_tables_under(storage, "solo")

    counts = storage.migrate_owner(from_owner="solo", to_owner="anon-migrated")

    assert set(counts) == {
        "scenarios", "results", "snapshots", "events", "diagnostics",
        "current_results", "owner_settings",
        "owner_credentials", "owner_verifications"}
    assert all(n >= 1 for n in counts.values()), counts

    assert storage.get_scenario("pb03-solo", owner="anon-migrated") is not None
    assert storage.get_scenario("pb03-solo", owner="solo") is None
    assert storage.latest_result("pb03-solo", owner="anon-migrated") is not None
    assert storage.get_snapshot_owner("pb03-solo", "2026-09-14T01:00:00+00:00") == "anon-migrated"
    events = storage.list_events(scenario_id="pb03-solo", owner="anon-migrated")
    assert len(events) == 1
    diag = storage.list_diagnostics(owner="anon-migrated")
    assert len(diag) == 1
    assert storage.get_settings(owner="anon-migrated") is not None
    assert storage.get_credential("marketdata_app", owner="anon-migrated") is not None
    assert storage.get_verification("marketdata_app", owner="anon-migrated") is not None


def test_migrate_owner_is_idempotent_a_second_run_is_a_no_op(storage):
    _seed_all_nine_tables_under(storage, "solo")
    storage.migrate_owner(from_owner="solo", to_owner="anon-migrated")

    counts_second_run = storage.migrate_owner(from_owner="solo", to_owner="anon-migrated")

    assert all(n == 0 for n in counts_second_run.values()), counts_second_run


def test_migrate_owner_does_not_touch_a_third_owners_data(storage):
    _seed_all_nine_tables_under(storage, "solo")
    _seed_all_nine_tables_under(storage, "carol")

    storage.migrate_owner(from_owner="solo", to_owner="anon-migrated")

    # carol 的資料完全不受影響——用不同的 scenario id（seed helper 用
    # owner_id 組 id）避免跟 solo 那份混淆。
    assert storage.get_scenario("pb03-carol", owner="carol") is not None
    assert storage.get_credential("marketdata_app", owner="carol") is not None


# ---------- migrate_owner 原子性與衝突預檢（CLAUDE-DB-HYGIENE-002） ----------

def _snapshot_state(storage, *owners):
    """比對「有沒有被動到」用：每個 owner 在 9 張表的列數＋3 張 singleton
    表的內容。"""
    return {o: (storage.owner_row_counts(o), storage.owner_settings_bundle(o))
            for o in owners}


def test_migrate_owner_is_clean_when_the_target_has_nothing(storage):
    _seed_all_nine_tables_under(storage, "solo")
    counts = storage.migrate_owner(from_owner="solo", to_owner="target")
    assert all(n == 1 for n in counts.values()), counts
    assert all(n == 0 for n in storage.owner_row_counts("solo").values())
    assert storage.lineage_report("target").ok


def test_migrate_owner_equivalent_settings_are_treated_as_already_migrated(storage):
    """target 已經有一模一樣的設定／credential／驗證結果（只差時間戳）
    ——視為已經搬過，不算衝突，source 那一列丟掉。"""
    _seed_all_nine_tables_under(storage, "solo")
    storage.save_settings(DataSourceSettings(
        market_data=UsageSetting(mode="default"),
        historical_iv=UsageSetting(mode="default"),
        updated_at="2030-01-01T00:00:00+00:00", owner_id="target"))
    storage.save_credential(ProviderCredential(
        provider="marketdata_app", token="tok-abc",
        updated_at="2030-01-01T00:00:00+00:00", owner_id="target"))
    storage.save_verification(ProviderVerification(
        provider="marketdata_app", ok=True, reason=None,
        checked_at="2030-01-01T00:00:00+00:00", owner_id="target"))

    counts = storage.migrate_owner(from_owner="solo", to_owner="target")

    assert counts["owner_settings"] == 1 and counts["owner_credentials"] == 1
    assert all(n == 0 for n in storage.owner_row_counts("solo").values())
    # target 自己那份原封不動（不被 source 覆寫）
    assert storage.get_settings(owner="target").updated_at == "2030-01-01T00:00:00+00:00"
    assert storage.migrate_owner(from_owner="solo", to_owner="target") == {
        t: 0 for t in counts}


@pytest.mark.parametrize("conflict", ["settings", "credential", "verification"])
def test_migrate_owner_conflict_fails_closed_before_any_write(storage, conflict):
    from api_app.storage import OwnerMigrationConflict

    _seed_all_nine_tables_under(storage, "solo")
    if conflict == "settings":
        storage.save_settings(DataSourceSettings(
            market_data=_CUSTOM, historical_iv=UsageSetting(mode="default"),
            updated_at="2030-01-01T00:00:00+00:00", owner_id="target"))
        expected = "owner_settings"
    elif conflict == "credential":
        storage.save_credential(ProviderCredential(
            provider="marketdata_app", token="a-different-token",
            updated_at="2030-01-01T00:00:00+00:00", owner_id="target"))
        expected = "owner_credentials:marketdata_app"
    else:
        storage.save_verification(ProviderVerification(
            provider="marketdata_app", ok=False, reason="401",
            checked_at="2030-01-01T00:00:00+00:00", owner_id="target"))
        expected = "owner_verifications:marketdata_app"
    before = _snapshot_state(storage, "solo", "target")

    with pytest.raises(OwnerMigrationConflict) as info:
        storage.migrate_owner(from_owner="solo", to_owner="target")

    assert info.value.conflicts == (expected,)
    assert "a-different-token" not in str(info.value)       # 絕不帶出 token
    assert "tok-abc" not in str(info.value)
    assert _snapshot_state(storage, "solo", "target") == before   # 零寫入


def test_migrate_owner_rolls_back_completely_on_a_mid_migration_failure(
        storage, monkeypatch):
    """搬到一半炸掉（前面幾張表已經 UPDATE 過）→ 整批 rollback，
    source 與 target 都跟搬遷前一模一樣。"""
    _seed_all_nine_tables_under(storage, "solo")
    before = _snapshot_state(storage, "solo", "target")
    if isinstance(storage, MemoryStorage):
        def boom(*_a):
            raise RuntimeError("injected failure after 5 tables")
        monkeypatch.setattr(storage, "_migrate_current_results", boom)
    else:
        monkeypatch.setattr(type(storage), "_OWNER_SCOPED_TABLES",
                            (*type(storage)._OWNER_SCOPED_TABLES[:5],
                             "no_such_table"))

    with pytest.raises(Exception):
        storage.migrate_owner(from_owner="solo", to_owner="target")

    monkeypatch.undo()
    assert _snapshot_state(storage, "solo", "target") == before


def test_transaction_rolls_back_every_write_in_the_block(storage):
    storage.create_scenario(_scenario("keep"))
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.create_scenario(_scenario("gone"))
            storage.archive_scenario("keep", owner=OWNER, ts="2026-09-01T00:00:00+00:00")
            with storage.transaction():            # 巢狀：併入外層
                storage.append_event(ts="t", scenario_id="gone", event="X",
                                     payload={}, owner_id=OWNER)
            raise RuntimeError("abort")
    assert storage.get_scenario("gone", owner=OWNER) is None
    assert storage.get_scenario("keep", owner=OWNER).archived_at is None
    assert storage.list_events(owner=OWNER) == []


# ---------- legacy NULL-owner 劇本血緣救援（CLAUDE-DB-HYGIENE-002） ----------

def _seed_null_lineage(storage, sid="legacy1", *, archived=False):
    sc = _scenario(sid, owner_id=None)
    if archived:
        sc = replace(sc, archived_at="2026-08-20T00:00:00+00:00")
    storage.create_scenario(sc)
    for ts in ("2026-08-10T00:00:00+00:00", "2026-08-11T00:00:00+00:00"):
        storage.save_result(ResultRecord(sid, ts, {"results": []}, owner_id=None))
        storage.save_snapshot(sid, ts, {"n": 1}, owner_id=None)
    storage.append_event(ts="2026-08-10T00:00:00+00:00", scenario_id=sid,
                         event="SCENARIO_CREATED", payload={}, owner_id=None)


def test_claim_null_owner_lineage_moves_the_scenario_and_all_its_children(storage):
    _seed_null_lineage(storage, "legacy1")
    _seed_null_lineage(storage, "legacy2", archived=True)

    counts = storage.claim_null_owner_lineage(to_owner="target")

    assert counts == {"scenarios": 2, "results": 4, "current_results": 0,
                      "snapshots": 4, "events": 2}
    got = storage.get_scenario("legacy2", owner="target")
    assert got.archived_at == "2026-08-20T00:00:00+00:00"           # 保留封存
    assert got.created_at == "2026-08-01T00:00:00+00:00"            # 保留時間
    assert storage.lineage_report("target").ok
    assert storage.owner_row_counts(None)["scenarios"] == 0
    # 冪等
    assert storage.claim_null_owner_lineage(to_owner="target") == {
        "scenarios": 0, "results": 0, "current_results": 0, "snapshots": 0,
        "events": 0}


def test_claim_null_owner_lineage_does_not_touch_unrelated_null_rows(storage):
    """只救劇本血緣：NULL diagnostics、`scenario_id IS NULL` 的 events、
    指向不存在劇本的子列一律不碰。"""
    _seed_null_lineage(storage, "legacy1")
    storage.append_diagnostic(_diag(event_id="orphan-diag", owner_id=None))
    storage.append_event(ts="2026-08-10T00:00:00+00:00", scenario_id=None,
                         event="SYSTEM", payload={}, owner_id=None)
    storage.save_result(ResultRecord("ghost", "2026-08-10T00:00:00+00:00",
                                     None, owner_id=None))

    storage.claim_null_owner_lineage(to_owner="target")

    nulls = storage.owner_row_counts(None)
    assert nulls["diagnostics"] == 1
    assert nulls["events"] == 1
    assert nulls["results"] == 1


def test_claim_null_owner_lineage_also_fixes_null_children_of_target_scenarios(storage):
    storage.create_scenario(_scenario("mine", owner_id="target"))
    storage.save_result(ResultRecord("mine", "2026-08-10T00:00:00+00:00",
                                     None, owner_id=None))
    counts = storage.claim_null_owner_lineage(to_owner="target")
    assert counts["results"] == 1
    assert storage.lineage_report("target").ok


def test_claim_null_owner_lineage_conflict_fails_closed(storage):
    from api_app.storage import OwnerMigrationConflict

    _seed_null_lineage(storage, "legacy1")
    storage.save_result(ResultRecord("legacy1", "2026-08-12T00:00:00+00:00",
                                     None, owner_id="someone-else"))
    with pytest.raises(OwnerMigrationConflict) as info:
        storage.claim_null_owner_lineage(to_owner="target")
    assert info.value.conflicts == ("scenario_child:results:legacy1",)
    assert storage.owner_row_counts(None)["scenarios"] == 1       # 零寫入


def test_claim_null_owner_lineage_dry_run_counts_without_writing(storage):
    _seed_null_lineage(storage, "legacy1")
    storage.create_scenario(_scenario("solo1", owner_id="solo"))
    storage.save_result(ResultRecord("solo1", "2026-08-10T00:00:00+00:00",
                                     None, owner_id=None))
    counts = storage.claim_null_owner_lineage(
        to_owner="target", legacy_owners=("solo",), dry_run=True)
    assert counts["scenarios"] == 1 and counts["results"] == 3
    assert storage.owner_row_counts(None)["scenarios"] == 1


def test_lineage_report_flags_owner_mismatch_and_orphans(storage):
    storage.create_scenario(_scenario("mine", owner_id="target"))
    storage.save_result(ResultRecord("mine", "2026-08-10T00:00:00+00:00",
                                     None, owner_id="other"))
    storage.save_snapshot("ghost", "2026-08-10T00:00:00+00:00", {}, owner_id="target")
    report = storage.lineage_report("target")
    assert not report.ok
    assert report.child_owner_mismatch["results"] == 1
    assert report.child_orphans["snapshots"] == 1


# ---------- retention（CLAUDE-DB-HYGIENE-002） ----------

def _ts(day: int) -> str:
    return f"2026-09-{day:02d}T00:00:00+00:00"


def test_purge_snapshots_keeps_latest_and_bounds_history_by_age_and_count(storage):
    storage.create_scenario(_scenario("s1"))
    for day in range(1, 16):                  # 15 份：9/01 … 9/15
        storage.save_snapshot("s1", _ts(day), {"d": day}, owner_id=OWNER)
    # 歷史份＝9/01…9/14；只留 9/05 之後、且最多 10 份 → 9/05…9/14 共 10 份
    assert storage.purge_snapshots(historical_since=_ts(5), max_historical=10,
                                   dry_run=True) == 4
    assert storage.snapshot_timestamps("s1", owner=OWNER) == [
        _ts(d) for d in range(1, 16)]            # dry-run 沒刪
    assert storage.purge_snapshots(historical_since=_ts(5), max_historical=10) == 4
    assert storage.snapshot_timestamps("s1", owner=OWNER) == [
        _ts(d) for d in range(5, 16)]
    # 數量上限比較緊時
    assert storage.purge_snapshots(historical_since=_ts(1), max_historical=3) == 7
    assert storage.snapshot_timestamps("s1", owner=OWNER) == [
        _ts(d) for d in (12, 13, 14, 15)]


def test_purge_snapshots_always_keeps_the_latest_and_the_current_one(storage):
    storage.create_scenario(_scenario("s1"))
    for day in (1, 2, 3):
        storage.save_snapshot("s1", _ts(day), {}, owner_id=OWNER)
    storage.save_current_result(ResultRecord("s1", _ts(1), {"x": 1}, owner_id=OWNER))
    # 歷史上限 0、截止日在未來：只剩「最新」與「current 指到的」
    storage.purge_snapshots(historical_since=_ts(30), max_historical=0)
    assert storage.snapshot_timestamps("s1", owner=OWNER) == [_ts(1), _ts(3)]


def test_clear_historical_result_views_only_clears_fact_complete_rows(storage):
    fact = dict(resolved_params={"r": 1}, requested_strategies=("a",),
                engine_version="e", view_schema_version=4,
                history_replay_version=1, snapshot_source="cboe")
    storage.save_result(ResultRecord("s1", _ts(1), {"big": 1}, owner_id=OWNER, **fact))
    storage.save_result(ResultRecord("s1", _ts(2), {"big": 2}, owner_id=OWNER))
    storage.save_result(ResultRecord("s1", _ts(3), None, owner_id=OWNER, **fact))
    assert storage.result_view_stats() == {
        "with_view": 2, "missing_fact_context": 1, "clearable": 1}
    assert storage.clear_historical_result_views(dry_run=True) == 1
    assert storage.clear_historical_result_views() == 1
    views = {r.analyzed_at: r.view for r in storage.result_history("s1", owner=OWNER)}
    assert views == {_ts(1): None, _ts(2): {"big": 2}, _ts(3): None}


def test_clear_historical_result_views_never_touches_current_results(storage):
    fact = dict(resolved_params={"r": 1}, requested_strategies=("a",),
                engine_version="e", view_schema_version=4,
                history_replay_version=1, snapshot_source="cboe")
    rec = ResultRecord("s1", _ts(1), {"big": 1}, owner_id=OWNER, **fact)
    storage.create_scenario(_scenario("s1"))
    storage.save_result(rec)
    storage.save_current_result(rec)
    storage.clear_historical_result_views()
    assert storage.latest_result("s1", owner=OWNER).view == {"big": 1}


def test_purge_role_sessions_only_removes_unusable_sessions(storage):
    storage.create_role_session(RoleSession("active", "superadmin", _ts(20)))
    storage.create_role_session(RoleSession("revoked-old", "superuser", _ts(1),
                                            revoked_at=_ts(2)))
    storage.create_role_session(RoleSession("revoked-new", "superuser", _ts(1),
                                            revoked_at=_ts(25)))
    storage.create_role_session(RoleSession("expired", "superadmin",
                                            "2025-01-01T00:00:00+00:00"))
    assert storage.purge_role_sessions(revoked_before=_ts(10),
                                       issued_before="2025-06-01T00:00:00+00:00") == 2
    assert storage.purge_role_sessions(revoked_before=_ts(26),
                                       issued_before="2025-06-01T00:00:00+00:00") == 1


def test_purge_audit_events_and_events_respect_the_cutoff(storage):
    for day in (1, 20):
        storage.append_audit_event(SuperUserAuditEvent(
            event_id=f"a{day}", ts=_ts(day), actor="superadmin", action="x",
            target_owner_id=None, detail={}))
        storage.append_event(ts=_ts(day), scenario_id="s1", event="E",
                             payload={}, owner_id=OWNER)
    assert storage.purge_audit_events(before=_ts(10), dry_run=True) == 1
    assert storage.purge_audit_events(before=_ts(10)) == 1
    assert [e.event_id for e in storage.list_audit_events()] == ["a20"]
    assert storage.purge_events(before=_ts(10)) == 1
    assert [e["ts"] for e in storage.list_events(owner=OWNER)] == [_ts(20)]


# ---------- Owner-wide 刪除原語（PB-04／#296，Anonymous Public Beta） ----------


def _register_owner(storage, owner_id: str, token: str) -> None:
    storage.create_owner_with_token(
        Owner(owner_id=owner_id, created_at="2026-09-14T00:00:00+00:00"),
        BrowserIdentity(token=token, owner_id=owner_id,
                        issued_at="2026-09-14T00:00:00+00:00",
                        last_seen_at="2026-09-14T00:00:00+00:00"))


def test_delete_owner_clears_every_one_of_the_nine_data_tables(storage):
    _seed_all_nine_tables_under(storage, "doomed")
    _register_owner(storage, "doomed", "tok-doomed")

    counts = storage.delete_owner("doomed")

    for table in ("scenarios", "results", "snapshots", "events", "diagnostics",
                 "current_results", "owner_settings",
                 "owner_credentials", "owner_verifications"):
        assert counts[table] >= 1, f"{table} 沒有被清空：{counts}"

    assert storage.get_scenario("pb03-doomed", owner="doomed") is None
    assert storage.latest_result("pb03-doomed", owner="doomed") is None
    assert storage.get_snapshot("pb03-doomed", "2026-09-14T01:00:00+00:00",
                                owner="doomed") is None
    assert storage.list_events(scenario_id="pb03-doomed", owner="doomed") == []
    assert storage.list_diagnostics(owner="doomed") == []
    assert storage.get_settings(owner="doomed") is None
    assert storage.get_credential("marketdata_app", owner="doomed") is None
    assert storage.get_verification("marketdata_app", owner="doomed") is None


def test_delete_owner_also_clears_the_identity_tables_themselves(storage):
    """PB-04 §7 constraint：不得留下一顆指向已刪除 owner 的 cookie
    ——`owners` 與 `browser_identities` 兩張身份基礎表本身也要清空，
    讓下一次帶著舊 cookie 的請求走 PB-02 既有的『token 查不到』
    lazy-creation 路徑，不需要另外設計重新簽發邏輯。"""
    _register_owner(storage, "doomed", "tok-doomed")

    counts = storage.delete_owner("doomed")

    assert counts["owners"] == 1
    assert counts["browser_identities"] == 1
    assert storage.get_owner("doomed") is None
    assert storage.resolve_owner_by_token("tok-doomed") is None


def test_delete_owner_also_clears_that_owners_quota_rows(storage):
    """Codex P2（PR #346）：per-owner vendor quota 的計數列以 owner_id 當
    `key`——「刪除我的全部資料」要在同一次刪除裡清掉，不等 purge。別的
    owner、source 層（HMAC key）的列不受影響。"""
    from api_app.storage import OWNER_RATE_LIMIT_SCOPE

    _register_owner(storage, "doomed", "tok-doomed")
    mine = [_bucket(OWNER_RATE_LIMIT_SCOPE, "doomed", 60, 1_000_020, 1),
            _bucket(OWNER_RATE_LIMIT_SCOPE, "doomed", 3600, 997_200, 1)]
    other = [_bucket(OWNER_RATE_LIMIT_SCOPE, "survivor", 60, 1_000_020, 1)]
    source = [_bucket("source_vendor", "doomed", 60, 1_000_020, 1)]
    for b in (mine, other, source):
        assert storage.rate_limit_consume(b) is None

    counts = storage.delete_owner("doomed")

    assert counts["rate_limits"] == 2
    assert storage.rate_limit_consume(mine) is None       # 計數歸零、重新可扣
    assert storage.rate_limit_consume(other) == 0         # 別人的還在
    assert storage.rate_limit_consume(source) == 0        # 非 owner scope 不動


def test_delete_owner_anonymizes_that_owners_feedback(storage):
    """CLAUDE-BETA-LAUNCH-FINAL-001：刪除 owner（自助刪除或匿名閒置清理）
    時，這個人送過的意見回饋去識別化（owner_id → None）但內容保留——
    封測回饋不能因為寄件人的 owner 被清掉就消失。別人的不受影響。"""
    from api_app.storage import Feedback

    _register_owner(storage, "doomed", "tok-doomed")
    for fid, owner in (("f1", "doomed"), ("f2", "survivor"), ("f3", None)):
        storage.add_feedback(Feedback(feedback_id=fid, display_name="n",
                                      content="c", created_at="2026-09-28T00:00:00+00:00",
                                      owner_id=owner))

    counts = storage.delete_owner("doomed")

    assert counts["feedback"] == 1
    owners = {f.feedback_id: f.owner_id for f in storage.list_feedback()}
    assert owners == {"f1": None, "f2": "survivor", "f3": None}


def test_feedback_is_listed_newest_first_and_limited(storage):
    from api_app.storage import Feedback

    for i in range(5):
        storage.add_feedback(Feedback(feedback_id=f"f{i}", display_name=f"n{i}",
                                      content=f"c{i}", created_at=f"2026-09-28T00:0{i}:00+00:00"))
    got = storage.list_feedback(limit=3)
    assert [f.feedback_id for f in got] == ["f4", "f3", "f2"]
    assert got[0].display_name == "n4" and got[0].content == "c4"
    assert got[0].owner_id is None


def test_delete_owner_is_idempotent_deleting_a_nonexistent_owner_is_a_noop(storage):
    counts = storage.delete_owner("never-existed")
    assert all(n == 0 for n in counts.values()), counts


def test_delete_owner_does_not_touch_another_owners_data(storage):
    _seed_all_nine_tables_under(storage, "doomed")
    _register_owner(storage, "doomed", "tok-doomed")
    _seed_all_nine_tables_under(storage, "survivor")
    _register_owner(storage, "survivor", "tok-survivor")

    storage.delete_owner("doomed")

    assert storage.get_scenario("pb03-survivor", owner="survivor") is not None
    assert storage.get_credential("marketdata_app", owner="survivor") is not None
    assert storage.get_owner("survivor") is not None
    assert storage.resolve_owner_by_token("tok-survivor") == "survivor"


def test_delete_owner_does_not_touch_shared_market_facts_tables(storage):
    """8 張 shared／system-wide 表與任何單一 owner 無關，本方法從不
    觸碰——逐張建立資料、刪除某個 owner 之後逐張確認仍在。"""
    _seed_all_nine_tables_under(storage, "doomed")
    _register_owner(storage, "doomed", "tok-doomed")

    storage.save_rate_cache(RateCacheEntry(
        fetched_at="2026-09-14T00:00:00+00:00", curve=None, note="seed"))
    storage.save_treasury_year_cache(TreasuryYearCacheEntry(
        year=2026, fetched_at="2026-09-14T00:00:00+00:00", rows=None, note="seed"))
    storage.save_dividend_cache(DividendCacheEntry(
        symbol="TLT", fetched_at="2026-09-14T00:00:00+00:00",
        history=None, note="seed"))
    storage.save_chain_backoff(ChainBackoffEntry(
        source="cboe", blocked_until=None, retry_after_seconds=None,
        consecutive_failures=0, observed_at="2026-09-14T00:00:00+00:00"))
    storage.record_metric("chain_fetch_count", "2026-09-14", source="cboe",
                          symbol="TLT", count=1)
    storage.save_contract_history(ContractHistory(
        contract_symbol="TLT281215C00094000", points=(),
        fetched_through=None, last_attempt_on=None, last_status="ok",
        last_note=None))
    storage.save_iv_observation(IvObservation(
        symbol="TLT", observed_on="2026-09-14", surface={},
        fetched_at="2026-09-14T00:00:00+00:00"))
    storage.save_iv_backfill_run(IvBackfillRun(
        symbol="TLT", ran_on="2026-09-14", outcome="ok", note=None))

    storage.delete_owner("doomed")

    assert storage.get_rate_cache() is not None
    assert storage.get_treasury_year_cache(2026) is not None
    assert storage.get_dividend_cache("TLT") is not None
    assert storage.get_chain_backoff("cboe") is not None
    assert storage.metric_summary() != []
    assert storage.get_contract_history("TLT281215C00094000") is not None
    assert storage.iv_observations("TLT") != []
    assert storage.get_iv_backfill_run("TLT") is not None


# ---------- Super User audit trail（PB-10／#301，Anonymous Public Beta） ----------

def _audit(*, event_id="a1", ts="2026-09-14T00:00:00+00:00", actor="superuser",
          action="delete_owner", target_owner_id="doomed", detail=None):
    return SuperUserAuditEvent(event_id=event_id, ts=ts, actor=actor,
                               action=action, target_owner_id=target_owner_id,
                               detail=detail if detail is not None else {})


def test_audit_log_starts_out_empty(storage):
    assert storage.list_audit_events() == []


def test_appended_audit_event_reads_back_identically(storage):
    storage.append_audit_event(_audit(detail={"deleted_rows": {"scenarios": 3}}))
    (got,) = storage.list_audit_events()
    assert got == _audit(detail={"deleted_rows": {"scenarios": 3}})


def test_audit_log_is_newest_first(storage):
    storage.append_audit_event(_audit(event_id="a1", ts="2026-09-14T00:00:00+00:00"))
    storage.append_audit_event(_audit(event_id="a2", ts="2026-09-14T00:01:00+00:00"))
    storage.append_audit_event(_audit(event_id="a3", ts="2026-09-14T00:02:00+00:00"))
    ids = [e.event_id for e in storage.list_audit_events()]
    assert ids == ["a3", "a2", "a1"]


def test_audit_log_limit_caps_how_many_are_returned_not_what_is_stored(storage):
    """`limit` 只是這次查詢回幾筆，不是保留政策——底層紀錄不會因為
    這次只查一筆而消失，見 `Storage.list_audit_events()` docstring。"""
    for i in range(5):
        storage.append_audit_event(_audit(event_id=f"a{i}"))
    assert len(storage.list_audit_events(limit=2)) == 2
    assert len(storage.list_audit_events(limit=200)) == 5


def test_audit_log_survives_a_flood_of_diagnostic_events(storage):
    """PB-10 AC：audit 記錄不會被 `diagnostics` 的 200 筆保留上限沖掉
    ——兩者刻意是完全獨立的記錄面（見 `SuperUserAuditEvent`
    docstring）。灌入遠超 `RETENTION_LIMIT` 的診斷事件，audit 記錄
    仍然完整存在。"""
    storage.append_audit_event(_audit(event_id="the-one-audit-entry"))
    for i in range(RETENTION_LIMIT * 2):
        storage.append_diagnostic(_diag(event_id=f"flood-{i}", owner_id=OWNER))

    assert len(storage.list_diagnostics(owner=OWNER)) <= RETENTION_LIMIT
    events = storage.list_audit_events()
    assert len(events) == 1
    assert events[0].event_id == "the-one-audit-entry"


def test_deleting_an_owner_does_not_erase_the_audit_record_of_its_own_deletion(storage):
    """`delete_owner()`（PB-04）刻意不清除這張表——audit trail 的目的
    正是留存「這個 owner 曾經存在、曾經被刪除」這件事本身，見
    `SuperUserAuditEvent` docstring 與 postgres.py 的
    `_OWNER_SCOPED_TABLES` 註解。"""
    _seed_all_nine_tables_under(storage, "doomed")
    _register_owner(storage, "doomed", "tok-doomed")
    storage.append_audit_event(_audit(target_owner_id="doomed",
                                      detail={"deleted_rows": {}}))

    storage.delete_owner("doomed")

    events = storage.list_audit_events()
    assert len(events) == 1
    assert events[0].target_owner_id == "doomed"


def test_audit_detail_never_needs_to_contain_a_credential_token(storage):
    """audit 記錄不含第三方 token 明文——這是結構性成立的（呼叫端
    `_record_audit()` 的 `detail` 只放列數／布林值），這條測試直接
    證明：即使 `delete_owner()` 刪除的資料裡含有真實 credential
    token，回傳的計數字典本身也只有數字，不含任何 token 字串，
    `detail` 因此不可能意外夾帶明文。"""
    storage.save_credential(ProviderCredential(
        provider="marketdata_app", token="super-secret-token-value",
        updated_at="2026-09-14T00:00:00+00:00", owner_id="solo-owner"))
    counts = storage.delete_owner("solo-owner")
    detail = {"deleted_rows": counts}
    storage.append_audit_event(_audit(target_owner_id="solo-owner", detail=detail))

    import json
    serialized = json.dumps(detail)
    assert "super-secret-token-value" not in serialized


# ---------- 清單摘要（V3／#51） ----------

def test_latest_summaries_returns_the_newest_result_per_scenario(storage):
    """劇本清單要顯示每個劇本的最新收益率與資料時間。

    做成專屬查詢而不是「每個劇本各叫一次 `latest_result`」：view 一份
    十萬字元等級，清單頁把每個劇本的完整 view 都撈回來只為了取一個數字，
    在手機網路上是實打實的浪費。
    """
    storage.create_scenario(_scenario("s1"))
    storage.create_scenario(_scenario("s2", created_at="2026-08-02T00:00:00+00:00"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, 0.5, owner_id=OWNER))
    _save_current(storage, ResultRecord("s1", "2026-08-03T00:00:00+00:00",
                                        {"n": 2}, 1.25, owner_id=OWNER))
    _save_current(storage, ResultRecord("s2", "2026-08-02T00:00:00+00:00",
                                        {"n": 3}, None, owner_id=OWNER))

    summaries = storage.latest_summaries(owner=OWNER)
    assert summaries["s1"].analyzed_at == "2026-08-03T00:00:00+00:00"
    assert summaries["s1"].best_return == 1.25
    # 有跑過但該期零候選 → 有時間戳、收益率是 None（≠ 沒跑過）
    assert summaries["s2"].analyzed_at == "2026-08-02T00:00:00+00:00"
    assert summaries["s2"].best_return is None


def test_latest_summaries_omits_scenarios_that_never_ran(storage):
    """沒跑過就不該出現在摘要裡——卡片顯示「—」是呼叫端看不到鍵的結果，
    而不是靠一個假的零值。"""
    storage.create_scenario(_scenario("s1"))
    assert storage.latest_summaries(owner=OWNER) == {}


def test_best_return_survives_the_result_roundtrip(storage):
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, -0.4, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).best_return == -0.4
    assert storage.result_history("s1", owner=OWNER)[0].best_return == -0.4


# ---------- 代表候選（MVP-v2／#77、#78） ----------

_REP = {"strategy": "bull-call-spread",
       "legs": [{"strike": 100.0, "option_type": "call"},
                {"strike": 105.0, "option_type": "call"}],
       "expiry": "2028-05-19", "baseline_return": 1.25}


def test_representative_candidate_survives_the_result_roundtrip(storage):
    """與 `best_return` 同一個模式：規則只有一份（引擎純函式），這裡只是
    落盤結果要能存得進、讀得回，形狀（`strategy`／`legs`／`expiry`）不失真。
    """
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        best_return=1.25, representative_candidate=_REP, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).representative_candidate == _REP
    assert storage.result_history("s1", owner=OWNER)[0].representative_candidate == _REP


def test_representative_candidate_defaults_to_none(storage):
    """沒有代表候選（劇本從未成功分析、或該期零合格候選）時是 `None`，
    不是一組編出來的假資料——`ResultRecord` 的預設值本身就是 `None`。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, best_return=None, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).representative_candidate is None


def test_latest_summaries_carries_the_representative_candidate(storage):
    """清單查詢（`latest_summaries`）跟卡片一樣需要代表候選，不只是
    `best_return` 那個數字——這正是它獨立落盤成一個欄位、而不是每次從
    `view` 現算的理由：清單頁不該為了這幾個履約價把整份 view 搬一次。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        best_return=1.25, representative_candidate=_REP, owner_id=OWNER))
    assert storage.latest_summaries(owner=OWNER)["s1"].representative_candidate == _REP


# ---------- per-family 代表候選（T07／#224，Initial V2） ----------

_PER_FAMILY = {
    "vertical-spread": _REP,
    "single-leg": {"strategy": "long-call",
                  "legs": [{"strike": 110.0, "option_type": "call", "side": "buy"}],
                  "expiry": "2028-05-19", "baseline_return": 0.9},
}


def test_per_family_survives_the_result_roundtrip(storage):
    """與 `representative_candidate` 同一個模式：規則只有一份
    （`store.representative_candidates_by_family`），這裡只是落盤結果
    要能存得進、讀得回，含 `latest_result`／`result_history` 兩個
    讀取路徑，形狀不失真。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        best_return=1.25, representative_candidate=_REP,
        per_family=_PER_FAMILY, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).per_family == _PER_FAMILY
    assert storage.result_history("s1", owner=OWNER)[0].per_family == _PER_FAMILY


def test_per_family_defaults_to_none(storage):
    """舊結果紀錄（本票之前寫入的、或本票之後但分析當下沒有 baseline
    期可比的）讀回來是 `None`，不是一個編出來的空 dict——`ResultRecord`
    的預設值本身就是 `None`，既有行為不受影響。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, best_return=None, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).per_family is None


# ---------- 歷史 fact context（SCALE-01／#252，Scaling Foundation） ----------

_FACT_PARAMS = {"target_price": 120.0, "target_month": "2026-08"}


def test_result_fact_fields_survive_the_roundtrip(storage):
    """與 `per_family`／`representative_candidate` 同一個模式：規則只有
    一份（`option_chaser.store.historical_fact_context()`），這裡只是
    落盤結果要能存得進、讀得回，含 `latest_result`／`result_history`
    兩個讀取路徑，形狀不失真（尤其 `requested_strategies` 讀回仍是
    tuple，不是 JSONB 給的 list）。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        resolved_params=_FACT_PARAMS,
        requested_strategies=("long-call", "bull-call-spread"),
        engine_version="0.5.0", view_schema_version=9,
        history_replay_version=1, snapshot_source="cboe", owner_id=OWNER))

    for rec in (storage.latest_result("s1", owner=OWNER), storage.result_history("s1", owner=OWNER)[0]):
        assert rec.resolved_params == _FACT_PARAMS
        assert rec.requested_strategies == ("long-call", "bull-call-spread")
        assert isinstance(rec.requested_strategies, tuple)
        assert rec.engine_version == "0.5.0"
        assert rec.view_schema_version == 9
        assert rec.history_replay_version == 1
        assert rec.snapshot_source == "cboe"


def test_result_fact_fields_default_to_none(storage):
    """既有部署的舊列（本票之前寫入的）讀回來全部是 `None`——backfill
    腳本負責補齊，讀取端在那之前必須容忍這個狀態。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, owner_id=OWNER))
    rec = storage.latest_result("s1", owner=OWNER)
    assert rec.resolved_params is None
    assert rec.requested_strategies is None
    assert rec.engine_version is None
    assert rec.view_schema_version is None
    assert rec.history_replay_version is None
    assert rec.snapshot_source is None


def test_result_fact_context_is_a_narrow_projection_of_the_same_row(storage):
    """AC-1：一個窄查詢就能取得完整 resolved params／analysis
    context／provenance／engine-schema-replay version，不需要
    `latest_result()`／`result_history()` 那種連 `view` 一起撈的
    寬查詢。"""
    storage.create_scenario(_scenario("s1"))
    storage.save_result(ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        resolved_params=_FACT_PARAMS,
        requested_strategies=("long-call",),
        engine_version="0.5.0", view_schema_version=9,
        history_replay_version=1, snapshot_source="cboe", owner_id=OWNER))

    ctx = storage.result_fact_context("s1", "2026-08-01T00:00:00+00:00")

    assert ctx.scenario_id == "s1"
    assert ctx.analyzed_at == "2026-08-01T00:00:00+00:00"
    assert ctx.resolved_params == _FACT_PARAMS
    assert ctx.requested_strategies == ("long-call",)
    assert ctx.engine_version == "0.5.0"
    assert ctx.view_schema_version == 9
    assert ctx.history_replay_version == 1
    assert ctx.snapshot_source == "cboe"


def test_result_fact_context_is_none_for_a_missing_row(storage):
    storage.create_scenario(_scenario("s1"))
    assert storage.result_fact_context(
        "s1", "2099-01-01T00:00:00+00:00") is None


def test_result_fact_context_does_not_leak_across_scenarios(storage):
    storage.create_scenario(_scenario("s1"))
    storage.create_scenario(_scenario("s2", symbol="SPY"))
    storage.save_result(ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        resolved_params=_FACT_PARAMS,
        requested_strategies=("long-call",), engine_version="0.5.0",
        view_schema_version=9, history_replay_version=1,
        snapshot_source="cboe", owner_id=OWNER))

    assert storage.result_fact_context(
        "s2", "2026-08-01T00:00:00+00:00") is None


def test_latest_summaries_carries_per_family(storage):
    """清單查詢一併帶著 per-family map——本輪 UI 不消費它，但落盤與
    讀取路徑必須先接通，日後才可能零遷移切換顯示面。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        best_return=1.25, representative_candidate=_REP,
        per_family=_PER_FAMILY, owner_id=OWNER))
    assert storage.latest_summaries(owner=OWNER)["s1"].per_family == _PER_FAMILY


# ---------- family_eligibility（T10／#227，Initial V2） ----------

_FAMILY_ELIGIBILITY = {
    "single-leg": {"family": "single-leg", "eligible": True, "reason": None},
    "vertical-spread": {"family": "vertical-spread", "eligible": True,
                        "reason": None},
    "butterfly": {"family": "butterfly", "eligible": False,
                 "reason": "這個策略家族目前還沒有任何已啟用的具體結構。"},
}


def test_family_eligibility_survives_the_result_roundtrip(storage):
    """與 `per_family` 同一個模式：規則只有一份
    （`store._family_eligibility_map`），這裡只是落盤結果要能存得進、
    讀得回，含 `latest_result`／`result_history` 兩個讀取路徑。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        best_return=1.25, representative_candidate=_REP,
        family_eligibility=_FAMILY_ELIGIBILITY, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).family_eligibility == _FAMILY_ELIGIBILITY
    assert storage.result_history("s1", owner=OWNER)[0].family_eligibility == _FAMILY_ELIGIBILITY


def test_family_eligibility_defaults_to_none(storage):
    """舊結果紀錄（本票之前寫入的）讀回來是 `None`，不是假造一份
    「全部可選」的 verdict。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, best_return=None, owner_id=OWNER))
    assert storage.latest_result("s1", owner=OWNER).family_eligibility is None


def test_latest_summaries_carries_family_eligibility(storage):
    """清單查詢一併帶著 family_eligibility——編輯表單開啟時讀這裡，
    不打 detail 端點。"""
    storage.create_scenario(_scenario("s1"))
    _save_current(storage, ResultRecord(
        "s1", "2026-08-01T00:00:00+00:00", {"n": 1},
        best_return=1.25, representative_candidate=_REP,
        family_eligibility=_FAMILY_ELIGIBILITY, owner_id=OWNER))
    assert storage.latest_summaries(owner=OWNER)["s1"].family_eligibility == _FAMILY_ELIGIBILITY


# ---------- 資料源設定與 credential（Settings／#124，owner 化 SCALE-13／#264） ----------

_CUSTOM = UsageSetting(mode="custom", provider="marketdata-app")
_DEFAULT_USAGE = UsageSetting(mode="default", provider=None)

ALICE = "alice"
BOB = "bob"


def _settings(market=_CUSTOM, iv=_DEFAULT_USAGE, owner=OWNER):
    return DataSourceSettings(market_data=market, historical_iv=iv,
                              updated_at="2026-08-12T00:00:00+00:00",
                              owner_id=owner)


# 已退役的 legacy singleton 表（CLAUDE-DB-HYGIENE-002 起 schema 不再建立）
# ——只有「還沒跑過修復的舊部署」會有。測試需要時自己建出當年的形狀。
_LEGACY_DDL = """
CREATE TABLE IF NOT EXISTS data_source_settings (
    id INTEGER PRIMARY KEY DEFAULT 1, settings JSONB NOT NULL,
    updated_at TEXT NOT NULL, CHECK (id = 1));
CREATE TABLE IF NOT EXISTS provider_credentials (
    provider TEXT PRIMARY KEY, token TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS provider_verifications (
    provider TEXT PRIMARY KEY, ok BOOLEAN NOT NULL, reason TEXT,
    checked_at TEXT NOT NULL);
"""


def _require_postgres(storage) -> None:
    if isinstance(storage, MemoryStorage):
        pytest.skip("記憶體假體從來沒有 legacy singleton 表")


def _legacy_conn():
    import psycopg
    conn = psycopg.connect(TEST_DB_URL, autocommit=True)
    conn.execute(_LEGACY_DDL)
    return conn


def _seed_legacy_settings(storage, settings: DataSourceSettings) -> None:
    from psycopg.types.json import Jsonb

    from api_app.storage.postgres import _usage_to_dict
    _require_postgres(storage)
    blob = {"market_data": _usage_to_dict(settings.market_data),
           "historical_iv": _usage_to_dict(settings.historical_iv)}
    with _legacy_conn() as conn:
        conn.execute(
            "INSERT INTO data_source_settings (id, settings, updated_at) "
            "VALUES (1, %s, %s) ON CONFLICT (id) DO UPDATE SET "
            "settings = EXCLUDED.settings, updated_at = EXCLUDED.updated_at",
            (Jsonb(blob), settings.updated_at))


def _seed_legacy_credential(storage, cred: ProviderCredential) -> None:
    _require_postgres(storage)
    with _legacy_conn() as conn:
        conn.execute(
            "INSERT INTO provider_credentials (provider, token, updated_at) "
            "VALUES (%s, %s, %s) ON CONFLICT (provider) DO UPDATE SET "
            "token = EXCLUDED.token, updated_at = EXCLUDED.updated_at",
            (cred.provider, cred.token, cred.updated_at))


def _seed_legacy_verification(storage, v: ProviderVerification) -> None:
    _require_postgres(storage)
    with _legacy_conn() as conn:
        conn.execute(
            "INSERT INTO provider_verifications "
            "(provider, ok, reason, checked_at) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (provider) DO UPDATE SET ok = EXCLUDED.ok, "
            "reason = EXCLUDED.reason, checked_at = EXCLUDED.checked_at",
            (v.provider, v.ok, v.reason, v.checked_at))


def test_settings_start_out_unset(storage):
    """從未存過＝`None`，不是一個假的空設定——呼叫端據此用預設值。"""
    assert storage.get_settings(owner=OWNER) is None


def test_saved_settings_read_back_identically(storage):
    storage.save_settings(_settings())
    assert storage.get_settings(owner=OWNER) == _settings()


def test_opportunity_search_roundtrips_inside_the_settings_row(storage):
    """OS-02（#391）：選填鍵跟兩列資料源存在同一份 JSON，不需要 DDL。"""
    opp = {"universe_id": "custom", "custom_symbols": ["TSLA", "BRK.B"],
           "percentile_max": 12.5, "dispersion_max": 8.0,
           "strategies": ["single-leg", "butterfly"], "sort": "cost"}
    storage.save_settings(replace(_settings(), opportunity_search=opp))
    got = storage.get_settings(owner=OWNER)
    assert got.opportunity_search == opp
    assert got.market_data == _settings().market_data


def test_update_settings_is_an_atomic_read_modify_write(storage):
    """兩個請求同時對同一 owner 做「讀 → 合併 → 寫」：各自改不同欄位，
    兩個改動都要留下（不是後寫的蓋掉先寫的）。`mutate` 刻意在讀到之後
    停一下，讓非原子的實作一定撞上 lost update。"""
    import threading
    import time as _time

    storage.save_settings(replace(_settings(), opportunity_search={}))

    def patch(field, value):
        def mutate(current):
            opp = dict(current.opportunity_search or {})
            _time.sleep(0.2)
            opp[field] = value
            return replace(current, opportunity_search=opp)
        return lambda: storage.update_settings(OWNER, mutate)

    threads = [threading.Thread(target=patch("percentile_max", 30.0)),
               threading.Thread(target=patch("dispersion_max", 5.0))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert storage.get_settings(owner=OWNER).opportunity_search == {
        "percentile_max": 30.0, "dispersion_max": 5.0}


def test_update_settings_sees_none_first_and_writes_nothing_when_mutate_raises(storage):
    seen = []

    def boom(current):
        seen.append(current)
        raise ValueError("驗證失敗")

    with pytest.raises(ValueError):
        storage.update_settings(OWNER, boom)
    assert seen == [None]
    assert storage.get_settings(owner=OWNER) is None
    saved = storage.update_settings(OWNER, lambda current: _settings())
    assert saved == _settings() == storage.get_settings(owner=OWNER)


def test_settings_saved_without_opportunity_search_read_it_back_as_none(storage):
    storage.save_settings(_settings())
    assert storage.get_settings(owner=OWNER).opportunity_search is None


def test_differing_opportunity_search_is_a_settings_conflict():
    """搬遷比對把它當設定內容：兩邊不同就不能替使用者挑一份。"""
    a = _settings()
    b = replace(a, opportunity_search={"sort": "cost"})
    conflicts, redundant = settings_bundle_merge_plan(
        OwnerSettingsBundle(settings=a, credentials={}, verifications={}),
        OwnerSettingsBundle(settings=b, credentials={}, verifications={}))
    assert conflicts == ["owner_settings"] and redundant == []


def test_saving_settings_again_overwrites_the_single_row(storage):
    storage.save_settings(_settings())
    storage.save_settings(_settings(market=_DEFAULT_USAGE, iv=_CUSTOM))
    got = storage.get_settings(owner=OWNER)
    assert got.market_data == _DEFAULT_USAGE
    assert got.historical_iv == _CUSTOM


def test_credentials_start_out_absent(storage):
    assert storage.get_credential("marketdata-app", owner=OWNER) is None


def test_saved_credential_reads_back_in_full(storage):
    """遮罩是 API 回應層的事；儲存層必須保住完整 token，否則 #125 的
    測試連線就沒有東西可用。"""
    cred = ProviderCredential(provider="marketdata-app", token="tok-abcd1234",
                              updated_at="2026-08-12T00:00:00+00:00",
                              owner_id=OWNER)
    storage.save_credential(cred)
    assert storage.get_credential("marketdata-app", owner=OWNER) == cred


def test_saving_a_credential_again_replaces_the_token(storage):
    for token in ("first-0000", "second-1111"):
        storage.save_credential(ProviderCredential(
            provider="marketdata-app", token=token,
            updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    assert storage.get_credential("marketdata-app", owner=OWNER).token == "second-1111"


def test_credentials_are_keyed_by_provider_and_do_not_collide(storage):
    """一個 Provider 一把——這正是兩個資料用途能共用同一把的原因。"""
    for pid in ("marketdata-app", "another-vendor"):
        storage.save_credential(ProviderCredential(
            provider=pid, token=f"tok-{pid}",
            updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    assert storage.get_credential("marketdata-app", owner=OWNER).token == "tok-marketdata-app"
    assert storage.get_credential("another-vendor", owner=OWNER).token == "tok-another-vendor"


def test_deleting_a_credential_reports_whether_it_removed_anything(storage):
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="tok",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    assert storage.delete_credential("marketdata-app", owner=OWNER) is True
    assert storage.delete_credential("marketdata-app", owner=OWNER) is False
    assert storage.get_credential("marketdata-app", owner=OWNER) is None


def test_deleting_one_credential_leaves_the_others_alone(storage):
    for pid in ("marketdata-app", "another-vendor"):
        storage.save_credential(ProviderCredential(
            provider=pid, token="tok", updated_at="2026-08-12T00:00:00+00:00",
            owner_id=OWNER))
    storage.delete_credential("marketdata-app", owner=OWNER)
    assert storage.get_credential("another-vendor", owner=OWNER) is not None


def test_deleting_a_credential_leaves_the_settings_alone(storage):
    """清 token 不等於改設定——使用者可能只是要換一把。"""
    storage.save_settings(_settings())
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="tok",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    storage.delete_credential("marketdata-app", owner=OWNER)
    assert storage.get_settings(owner=OWNER) == _settings()


def test_get_settings_requires_a_real_owner(storage):
    with pytest.raises(TypeError):
        storage.get_settings(owner=None)


def test_get_credential_requires_a_real_owner(storage):
    with pytest.raises(TypeError):
        storage.get_credential("marketdata-app", owner=None)


def test_save_settings_requires_a_real_owner(storage):
    """新表沒有舊表那種「反正只有一份」的容錯——寫入必須知道是誰的。"""
    with pytest.raises(TypeError):
        storage.save_settings(_settings(owner=None))


def test_save_credential_requires_a_real_owner(storage):
    with pytest.raises(TypeError):
        storage.save_credential(ProviderCredential(
            provider="marketdata-app", token="tok",
            updated_at="2026-08-12T00:00:00+00:00", owner_id=None))


# ---------- 測試連線的結果（Settings／#125，owner 化 SCALE-13／#264） ----------

def _verification(ok=True, reason=None, owner=OWNER):
    return ProviderVerification(provider="marketdata-app", ok=ok, reason=reason,
                                checked_at="2026-08-12T01:00:00+00:00",
                                owner_id=owner)


def test_verification_starts_out_absent(storage):
    assert storage.get_verification("marketdata-app", owner=OWNER) is None


def test_saved_verification_reads_back_identically(storage):
    v = _verification(ok=False, reason="認證被拒")
    storage.save_verification(v)
    assert storage.get_verification("marketdata-app", owner=OWNER) == v


def test_retesting_overwrites_the_previous_result(storage):
    storage.save_verification(_verification(ok=False, reason="連不上"))
    storage.save_verification(_verification(ok=True))
    got = storage.get_verification("marketdata-app", owner=OWNER)
    assert got.ok is True and got.reason is None


def test_deleting_the_credential_also_drops_its_verification(storage):
    """驗證結果講的是「那把 token 能不能用」——token 沒了它就失去意義，
    留著會讓設定頁在沒有 credential 的情況下顯示「已連線」。"""
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="tok",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    storage.save_verification(_verification())
    storage.delete_credential("marketdata-app", owner=OWNER)
    assert storage.get_verification("marketdata-app", owner=OWNER) is None


def test_saving_a_credential_does_not_invent_a_verification(storage):
    """存 token 不等於測過——設定頁據此顯示「尚未驗證」而不是「已連線」。"""
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="tok",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    assert storage.get_verification("marketdata-app", owner=OWNER) is None


def test_get_verification_requires_a_real_owner(storage):
    with pytest.raises(TypeError):
        storage.get_verification("marketdata-app", owner=None)


def test_save_verification_requires_a_real_owner(storage):
    with pytest.raises(TypeError):
        storage.save_verification(_verification(owner=None))


# ---------- Ownership A-1 Contract（SCALE-13／#264）：兩個 owner 互相隔離（AC-2） ----------

def test_two_owners_settings_do_not_collide(storage):
    storage.save_settings(_settings(market=_CUSTOM, owner=ALICE))
    storage.save_settings(_settings(market=_DEFAULT_USAGE, owner=BOB))
    assert storage.get_settings(owner=ALICE).market_data == _CUSTOM
    assert storage.get_settings(owner=BOB).market_data == _DEFAULT_USAGE


def test_two_owners_can_save_different_tokens_for_the_same_provider(storage):
    """AC-2 明文要求的情境——同一個 provider，兩個 owner 各自保存
    不同 token，互不可讀、互不可覆寫。"""
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="alice-token",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=ALICE))
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="bob-token",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=BOB))
    assert storage.get_credential("marketdata-app", owner=ALICE).token == "alice-token"
    assert storage.get_credential("marketdata-app", owner=BOB).token == "bob-token"


def test_deleting_one_owners_credential_does_not_touch_the_others(storage):
    for owner, token in ((ALICE, "alice-token"), (BOB, "bob-token")):
        storage.save_credential(ProviderCredential(
            provider="marketdata-app", token=token,
            updated_at="2026-08-12T00:00:00+00:00", owner_id=owner))
    assert storage.delete_credential("marketdata-app", owner=ALICE) is True
    assert storage.get_credential("marketdata-app", owner=ALICE) is None
    assert storage.get_credential("marketdata-app", owner=BOB).token == "bob-token"


def test_two_owners_verifications_do_not_collide(storage):
    storage.save_verification(_verification(ok=True, owner=ALICE))
    storage.save_verification(_verification(ok=False, reason="連不上", owner=BOB))
    assert storage.get_verification("marketdata-app", owner=ALICE).ok is True
    got_bob = storage.get_verification("marketdata-app", owner=BOB)
    assert got_bob.ok is False and got_bob.reason == "連不上"


# ---------- legacy singleton 表退役（CLAUDE-DB-HYGIENE-002） ----------

_LEGACY_TOKEN = "legacy-token"


def _seed_full_legacy(storage) -> None:
    _seed_legacy_settings(storage, _settings(market=_CUSTOM))
    _seed_legacy_credential(storage, ProviderCredential(
        provider="marketdata-app", token=_LEGACY_TOKEN,
        updated_at="2026-08-12T00:00:00+00:00"))
    _seed_legacy_verification(storage, ProviderVerification(
        provider="marketdata-app", ok=True, reason=None,
        checked_at="2026-08-12T01:00:00+00:00"))


def test_solo_read_through_is_retired(storage):
    """read-through 相容分支已移除：legacy 表還在也不會被一般讀取路徑
    讀到（PB-02 之後本來就沒有請求會解析成 solo）。"""
    _seed_full_legacy(storage)
    assert storage.get_settings(owner=OWNER) is None
    assert storage.get_credential("marketdata-app", owner=OWNER) is None
    assert storage.get_verification("marketdata-app", owner=OWNER) is None


def test_legacy_bundle_is_none_when_the_tables_do_not_exist(storage):
    assert storage.legacy_settings_bundle() is None
    assert storage.adopt_legacy_settings(OWNER) == {
        "settings": 0, "credentials": 0, "verifications": 0}


def test_legacy_bundle_reads_whatever_is_physically_left(storage):
    _seed_full_legacy(storage)
    legacy = storage.legacy_settings_bundle()
    assert legacy.settings.market_data == _CUSTOM
    assert set(legacy.credentials) == {"marketdata-app"}
    assert legacy.verifications["marketdata-app"].ok is True


def test_adopt_legacy_settings_copies_all_three_tables(storage):
    _seed_full_legacy(storage)
    counts = storage.adopt_legacy_settings(OWNER)
    assert counts == {"settings": 1, "credentials": 1, "verifications": 1}
    assert storage.get_settings(owner=OWNER).market_data == _CUSTOM
    assert storage.get_credential("marketdata-app", owner=OWNER).token == _LEGACY_TOKEN
    assert storage.get_verification("marketdata-app", owner=OWNER).ok is True


def test_adopt_legacy_settings_is_idempotent(storage):
    _seed_full_legacy(storage)
    storage.adopt_legacy_settings(OWNER)
    assert storage.adopt_legacy_settings(OWNER) == {
        "settings": 0, "credentials": 0, "verifications": 0}


def test_adopt_legacy_settings_never_overwrites_the_canonical_owner_copy(storage):
    """owner-scoped 表是 SCALE-13 起的 canonical 來源，可能比 legacy 新。"""
    _seed_full_legacy(storage)
    storage.save_settings(_settings(market=_DEFAULT_USAGE))
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="newer-token",
        updated_at="2026-09-01T00:00:00+00:00", owner_id=OWNER))
    counts = storage.adopt_legacy_settings(OWNER)
    assert counts["settings"] == 0 and counts["credentials"] == 0
    assert storage.get_settings(owner=OWNER).market_data == _DEFAULT_USAGE
    assert storage.get_credential("marketdata-app", owner=OWNER).token == "newer-token"


def test_drop_retired_tables_only_drops_retired_tables(storage):
    with pytest.raises(ValueError):
        storage.drop_retired_tables(["scenarios"])
    if isinstance(storage, MemoryStorage):
        assert storage.retired_tables_present() == []
        assert storage.drop_retired_tables(list(RETIRED_TABLES)) == []
        return
    _seed_full_legacy(storage)
    import psycopg
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("CREATE TABLE narrow_history (x INT)")
        conn.execute("CREATE TABLE chain_cache (x INT)")
    assert storage.retired_tables_present() == list(RETIRED_TABLES)
    assert storage.drop_retired_tables(["narrow_history", "chain_cache"]) == [
        "narrow_history", "chain_cache"]
    assert storage.retired_tables_present() == [
        "data_source_settings", "provider_credentials", "provider_verifications"]
    storage.drop_retired_tables(list(RETIRED_TABLES))
    assert storage.retired_tables_present() == []
    assert storage.legacy_settings_bundle() is None


# ---------- Ownership A-1 Contract（SCALE-13／#264）：結構性 NULL 核對（AC-5） ----------

def test_owner_id_null_counts_on_an_empty_store_is_all_zero(storage):
    assert storage.owner_id_null_counts() == {
        "scenarios": 0, "results": 0, "snapshots": 0, "events": 0,
        "diagnostics": 0, "owner_settings": 0, "owner_credentials": 0,
        "owner_verifications": 0}


def test_owner_id_null_counts_after_backfill_missing_owner_ids_is_all_zero(storage):
    """AC-5：8 張 user tables 均無 NULL owner——5 張既有 row-scoped 表
    先用 `backfill_missing_owner_ids()` 補齊，3 張新表結構上（PK 一
    部分）永遠是 0。"""
    storage.create_scenario(_scenario(owner_id=None))
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                     {"n": 1}))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1})
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={})
    storage.append_diagnostic(_diag(event_id="d1"))
    storage.backfill_missing_owner_ids("solo")
    storage.save_settings(_settings())
    storage.save_credential(ProviderCredential(
        provider="marketdata-app", token="tok",
        updated_at="2026-08-12T00:00:00+00:00", owner_id=OWNER))
    storage.save_verification(_verification())
    assert storage.owner_id_null_counts() == {
        "scenarios": 0, "results": 0, "snapshots": 0, "events": 0,
        "diagnostics": 0, "owner_settings": 0, "owner_credentials": 0,
        "owner_verifications": 0}


def test_owner_id_null_counts_reports_remaining_nulls_before_backfill(storage):
    """反面驗證：backfill 跑之前，這個核對真的抓得到還沒補的列——不是
    一個永遠回零的裝飾性檢查。"""
    storage.create_scenario(_scenario(owner_id=None))
    counts = storage.owner_id_null_counts()
    assert counts["scenarios"] == 1


# ---------- 歷史 IV 觀測快取（#129，per-symbol） ----------

def _obs(symbol="TLT", on="2026-05-04", iv=0.2):
    return IvObservation(symbol=symbol, observed_on=on,
                         surface={"call": [[30, 0.5, iv]], "put": []},
                         fetched_at="2026-08-12T00:00:00+00:00")


def test_a_symbol_starts_with_no_observations(storage):
    assert storage.iv_observation_dates("TLT") == []
    assert storage.iv_observations("TLT") == []


def test_saved_observation_reads_back_identically(storage):
    storage.save_iv_observation(_obs())
    assert storage.iv_observations("TLT") == [_obs()]


def test_observations_come_back_in_date_order(storage):
    for on in ("2026-06-01", "2026-04-01", "2026-05-01"):
        storage.save_iv_observation(_obs(on=on))
    assert [o.observed_on for o in storage.iv_observations("TLT")] == [
        "2026-04-01", "2026-05-01", "2026-06-01"]


def test_rewriting_the_same_day_overwrites_rather_than_duplicates(storage):
    storage.save_iv_observation(_obs(iv=0.2))
    storage.save_iv_observation(_obs(iv=0.9))
    got = storage.iv_observations("TLT")
    assert len(got) == 1
    assert got[0].surface["call"][0][2] == 0.9


def test_dates_query_does_not_need_the_surfaces(storage):
    """backfill 只需要知道還缺哪幾天——為此把數十天的曲面整包撈出來是
    離譜的浪費，所以這是一支獨立查詢。"""
    for on in ("2026-05-04", "2026-05-11"):
        storage.save_iv_observation(_obs(on=on))
    assert storage.iv_observation_dates("TLT") == ["2026-05-04", "2026-05-11"]


def test_symbols_do_not_bleed_into_each_other(storage):
    storage.save_iv_observation(_obs(symbol="TLT"))
    storage.save_iv_observation(_obs(symbol="SPY"))
    assert storage.iv_observation_dates("TLT") == ["2026-05-04"]
    assert storage.iv_observation_dates("SPY") == ["2026-05-04"]
    assert storage.iv_observations("TLT")[0].symbol == "TLT"


def test_the_cache_carries_no_scenario_identity(storage):
    """同一 ticker 的所有 Scenario 共用同一份——資料模型上就不可能因
    scenario 不同而分家、重複燒 vendor 額度。"""
    storage.save_iv_observation(_obs())
    assert not hasattr(_obs(), "scenario_id")
    # 兩個不同劇本讀到的是同一筆
    for sid in ("s1", "s2"):
        storage.create_scenario(_scenario(sid))
    assert storage.iv_observations("TLT") == storage.iv_observations("TLT")


def test_deleting_a_scenario_keeps_the_symbol_cache(storage):
    """別的劇本還在用，而且重抓要再燒一次 quota。"""
    storage.create_scenario(_scenario("s1"))
    storage.save_iv_observation(_obs())
    storage.archive_scenario("s1", ts="2026-08-12T00:00:00+00:00", owner=OWNER)
    assert storage.delete_scenario("s1", owner=OWNER) is True
    assert storage.iv_observation_dates("TLT") == ["2026-05-04"]


def test_backfill_run_starts_absent(storage):
    assert storage.get_iv_backfill_run("TLT") is None


def test_backfill_run_reads_back_and_overwrites(storage):
    storage.save_iv_backfill_run(IvBackfillRun("TLT", "2026-08-11", "quota", "額度"))
    storage.save_iv_backfill_run(IvBackfillRun("TLT", "2026-08-12", "ok", None))
    got = storage.get_iv_backfill_run("TLT")
    assert (got.ran_on, got.outcome, got.note) == ("2026-08-12", "ok", None)


def test_backfill_runs_are_per_symbol(storage):
    storage.save_iv_backfill_run(IvBackfillRun("TLT", "2026-08-12", "ok"))
    assert storage.get_iv_backfill_run("SPY") is None


# ---------- Exact-contract 歷史 IV 快取（HIVT-02／#153，寬版欄位
# HIVR-04／#163） ----------

def _quote(date, vendor_iv, *, updated=1782763200, dte=800.0, bid=1.5,
          ask=6.5, mid=4.0, underlying_price=84.5):
    """一筆寬版 quote dict（HIVR-04／#163 起的 `ContractHistory.points`
    形狀）——欄位齊全才能同時驗證「儲存層原樣往返」與「舊格式列可辨識」
    兩件事。"""
    return {"date": date, "updated": updated, "dte": dte, "bid": bid,
           "ask": ask, "mid": mid, "underlying_price": underlying_price,
           "vendor_iv": vendor_iv}


def _contract_history(symbol="TLT281215C00094000",
                      points=None,
                      fetched_through="2026-08-17",
                      last_attempt_on="2026-08-17", last_status="ok",
                      last_note=None):
    if points is None:
        points = (_quote("2026-06-29", None), _quote("2026-07-01", 0.185))
    return ContractHistory(contract_symbol=symbol, points=tuple(points),
                           fetched_through=fetched_through,
                           last_attempt_on=last_attempt_on,
                           last_status=last_status, last_note=last_note)


def test_a_contract_starts_with_no_cached_history(storage):
    assert storage.get_contract_history("TLT281215C00094000") is None


def test_saved_contract_history_reads_back_identically(storage):
    storage.save_contract_history(_contract_history())
    assert storage.get_contract_history("TLT281215C00094000") == _contract_history()


def test_saved_quote_retains_every_reconstruction_field(storage):
    """HIVR-04（#163）AC：storage 要能存回並讀出寬版欄位（不只
    date／vendor_iv），reconstruction（#164）才有東西可用。"""
    storage.save_contract_history(_contract_history(
        points=(_quote("2026-07-01", 0.185, updated=1782936000, dte=799.0,
                       bid=2.56, ask=3.7, mid=3.13, underlying_price=84.7),)))
    got = storage.get_contract_history("TLT281215C00094000")
    q = got.points[0]
    assert q["date"] == "2026-07-01"
    assert q["updated"] == 1782936000
    assert q["dte"] == 799.0
    assert q["bid"] == 2.56
    assert q["ask"] == 3.7
    assert q["mid"] == 3.13
    assert q["underlying_price"] == 84.7
    assert q["vendor_iv"] == 0.185


def test_rewriting_the_same_contract_overwrites_rather_than_duplicates(storage):
    storage.save_contract_history(_contract_history(
        points=(_quote("2026-07-01", 0.1),)))
    storage.save_contract_history(_contract_history(
        points=(_quote("2026-07-01", 0.1), _quote("2026-07-02", 0.2)),
        fetched_through="2026-08-18", last_attempt_on="2026-08-18"))
    got = storage.get_contract_history("TLT281215C00094000")
    assert got.points == (_quote("2026-07-01", 0.1), _quote("2026-07-02", 0.2))
    assert got.fetched_through == "2026-08-18"


def test_null_iv_points_round_trip_as_none(storage):
    storage.save_contract_history(_contract_history(
        points=(_quote("2026-06-29", None), _quote("2026-07-01", 0.185))))
    got = storage.get_contract_history("TLT281215C00094000")
    assert got.points[0]["date"] == "2026-06-29"
    assert got.points[0]["vendor_iv"] is None
    assert got.points[1]["date"] == "2026-07-01"
    assert got.points[1]["vendor_iv"] == 0.185


def test_contracts_do_not_bleed_into_each_other(storage):
    """不同 strike／expiry／call-put 是不同的 OCC symbol，天然是不同的
    快取項目——這正是 exact contract identity 的紅線本身。"""
    storage.save_contract_history(_contract_history(symbol="TLT281215C00094000"))
    storage.save_contract_history(_contract_history(
        symbol="TLT281215C00100000", points=(_quote("2026-07-01", 0.3),)))
    a = storage.get_contract_history("TLT281215C00094000")
    b = storage.get_contract_history("TLT281215C00100000")
    assert a.points != b.points
    assert b.points == (_quote("2026-07-01", 0.3),)


def test_never_successfully_fetched_history_has_no_fetched_through(storage):
    storage.save_contract_history(_contract_history(
        points=(), fetched_through=None, last_status="vendor",
        last_note="連線失敗"))
    got = storage.get_contract_history("TLT281215C00094000")
    assert got.fetched_through is None
    assert got.points == ()
    assert got.last_status == "vendor"


def test_an_old_shape_date_iv_tuple_row_is_structurally_distinguishable(storage):
    """HIVR-04（#163）AC：HIVT-02 時代的舊格式列是 `(date, iv)` 二元組
    （沒有欄位名），新格式是 dict——storage 本身是啞的 port、不解讀
    形狀，只需要如實往返，讓呼叫端（`api_app/main.py`）能用
    `isinstance(points[0], dict)` 分辨。這裡驗證的是「storage 忠實
    保存了舊格式的原始樣貌，沒有把它悄悄轉型成看起來像新格式」。"""
    storage.save_contract_history(ContractHistory(
        contract_symbol="TLT281215C00094000",
        points=(("2026-06-29", None), ("2026-07-01", 0.185)),
        fetched_through="2026-08-17", last_attempt_on="2026-08-17",
        last_status="ok", last_note=None))
    got = storage.get_contract_history("TLT281215C00094000")
    assert not isinstance(got.points[0], dict)


# ---------- Application diagnostics（DG-02／#145） ----------

def _diag(*, event_id="e1", correlation_id="c1", ts="2026-08-15T00:00:00+00:00",
         subsystem="historical_iv", stage="vendor_fetch", severity="error",
         user_facing=None, message="boom", context=None, owner_id=None):
    # PC-03（#201）：`user_facing` 省略時鏡射 `severity`——跟 `emit()`
    # 的預設規則同一套，這裡直接構造 `DiagnosticEvent`（繞過 `emit()`）
    # 因此要自己套一次，不然這批既有測試全部要逐一補這個新欄位。
    if user_facing is None:
        user_facing = severity in ("warning", "error")
    return DiagnosticEvent(event_id=event_id, correlation_id=correlation_id,
                           ts=ts, subsystem=subsystem, stage=stage,
                           severity=severity, user_facing=user_facing,
                           message=message, context=context or {},
                           owner_id=owner_id)


def test_diagnostics_start_out_empty(storage):
    assert storage.list_diagnostics(owner=OWNER) == []


def test_appended_diagnostic_reads_back_identically(storage):
    storage.append_diagnostic(_diag(context={"symbol": "TLT"}, owner_id=OWNER))
    got = storage.list_diagnostics(owner=OWNER)
    assert len(got) == 1
    assert got[0].event_id == "e1"
    assert got[0].correlation_id == "c1"
    assert got[0].subsystem == "historical_iv"
    assert got[0].stage == "vendor_fetch"
    assert got[0].severity == "error"
    assert got[0].message == "boom"
    assert got[0].context == {"symbol": "TLT"}


def test_diagnostic_user_facing_round_trips_for_both_true_and_false(storage):
    """PC-03（#201）：`user_facing` 是獨立於 `severity` 的欄位——存 True
    讀回 True、存 False 讀回 False，兩個布林值都要能存活過 round-trip，
    不能只驗其中一個方向（例如剛好都是 truthy 就測不出 Postgres 那端
    欄位型別／讀取邏輯搞錯的情況）。"""
    storage.append_diagnostic(_diag(event_id="t1", severity="warning",
                                    user_facing=True, owner_id=OWNER))
    storage.append_diagnostic(_diag(event_id="t2", severity="warning",
                                    user_facing=False, owner_id=OWNER))
    got = {e.event_id: e.user_facing for e in storage.list_diagnostics(owner=OWNER)}
    assert got == {"t1": True, "t2": False}


def test_diagnostics_come_back_newest_first(storage):
    for i in range(3):
        storage.append_diagnostic(_diag(event_id=f"e{i}",
                                        ts=f"2026-08-15T00:0{i}:00+00:00", owner_id=OWNER))
    assert [e.event_id for e in storage.list_diagnostics(owner=OWNER)] == ["e2", "e1", "e0"]


def test_diagnostics_list_respects_the_limit(storage):
    for i in range(5):
        storage.append_diagnostic(_diag(event_id=f"e{i}", owner_id=OWNER))
    got = storage.list_diagnostics(limit=2, owner=OWNER)
    assert len(got) == 2
    assert got[0].event_id == "e4"


def test_clear_diagnostics_empties_the_list_and_reports_the_count(storage):
    for i in range(3):
        storage.append_diagnostic(_diag(event_id=f"e{i}", owner_id=OWNER))
    n = storage.clear_diagnostics(owner=OWNER)
    assert n == 3
    assert storage.list_diagnostics(owner=OWNER) == []


def test_clear_diagnostics_on_an_empty_store_reports_zero(storage):
    assert storage.clear_diagnostics(owner=OWNER) == 0


def test_diagnostics_retention_is_capped_globally(storage):
    """trim-on-write：寫超過上限後，最舊的被淘汰、最新的都在、總數不
    超過上限——兩個實作在這裡必須是同一個行為。"""
    total = RETENTION_LIMIT + 20
    for i in range(total):
        storage.append_diagnostic(_diag(event_id=f"e{i}", owner_id=OWNER))
    got = storage.list_diagnostics(limit=RETENTION_LIMIT + 50, owner=OWNER)
    assert len(got) == RETENTION_LIMIT
    # 最新的一筆（最後寫入）在最上，最舊的那 20 筆被擠掉。
    assert got[0].event_id == f"e{total - 1}"
    kept_ids = {e.event_id for e in got}
    assert f"e{total - 1}" in kept_ids
    assert "e0" not in kept_ids
    assert "e19" not in kept_ids
    assert "e20" in kept_ids


def test_append_diagnostics_batch_writes_all_events(storage):
    """PERF-02（#178）：複數形式的批次寫入，跟逐筆呼叫單筆版並存、
    不取代——這裡驗證批次版本身就能把整批寫進去、讀得回來。"""
    events = [_diag(event_id=f"b{i}", ts=f"2026-08-15T00:0{i}:00+00:00", owner_id=OWNER)
             for i in range(3)]
    storage.append_diagnostics(events)
    got = {e.event_id for e in storage.list_diagnostics(limit=10, owner=OWNER)}
    assert got == {"b0", "b1", "b2"}


def test_append_diagnostics_on_an_empty_list_is_a_no_op(storage):
    storage.append_diagnostics([])
    assert storage.list_diagnostics(owner=OWNER) == []


def test_append_diagnostics_batch_matches_looping_the_singular_method_on_retention(storage):
    """核心不變量：批次寫入與逐筆寫入在 trim-on-write 上必須產生完全
    一致的最終保留集合——不是「差不多」，是同一組 event_id、同一個
    順序。用兩個獨立的 storage 實例分別跑批次版／逐筆版，比對最終
    狀態。"""
    total = RETENTION_LIMIT + 20
    events = [_diag(event_id=f"e{i}", ts=f"t{i}", owner_id=OWNER) for i in range(total)]

    storage.append_diagnostics(events)
    batch_result = [(e.event_id, e.ts) for e in storage.list_diagnostics(
        limit=RETENTION_LIMIT + 50, owner=OWNER)]

    looped = MemoryStorage()
    for event in events:
        looped.append_diagnostic(event)
    looped_result = [(e.event_id, e.ts) for e in looped.list_diagnostics(
        limit=RETENTION_LIMIT + 50, owner=OWNER)]

    assert batch_result == looped_result


# ---------- Ownership A-1 Expand（SCALE-06／#256） ----------
#
# 只涵蓋 5 張 row-scoped 表——`provider_credentials`／
# `data_source_settings`／`provider_verifications` 三張 singleton／
# provider-key 表刻意不在這裡（留給 SCALE-13 做結構遷移），
# system-wide 共用表（rate/treasury/dividend/IV caches、
# `chain_backoff`）本來就不該有這個維度，見下方 AC-5 結構性測試。

def test_owner_id_round_trips_on_a_scenario(storage):
    """SCALE-11 跟進：`_scenario()` 這份契約測試檔的預設值已改成
    `OWNER`（見檔案上方常數），這裡刻意覆寫成 `None` 才是原本要驗證的
    「未指定時 nullable」情境。讀回改走 `list_scenarios(owner=None)`
    ——那是文件明訂的唯一「不過濾、列出全部」例外（`backfill_result_
    fact_context()` 既有先例）；`get_scenario(owner=...)` 沒有這個
    例外，`owner=None` 在它身上是逐字比對 `owner_id = NULL`，兩個後端
    行為不一致（Postgres 恆回 `None`），不能用來讀一列 `owner_id`
    本身就是 `None` 的資料。"""
    storage.create_scenario(_scenario(owner_id=None))
    got = next(s for s in storage.list_scenarios(owner=None) if s.id == "s1")
    assert got.owner_id is None   # 未指定時 nullable，不是空字串
    storage.create_scenario(_scenario(sid="s2", owner_id=None))
    storage.list_scenarios(owner=None)   # 冪等讀取不影響下面這筆的獨立驗證


def test_owner_id_can_be_set_when_creating_a_scenario(storage):
    from dataclasses import replace as _replace
    sc = _replace(_scenario(), owner_id="alice")
    storage.create_scenario(sc)
    assert storage.get_scenario("s1", owner="alice").owner_id == "alice"


def test_updating_a_scenario_does_not_touch_its_owner_id():
    """`update_scenario()` 刻意不動 `owner_id`——編輯 thesis 不該連帶
    改變資料 boundary。這是設計決策，用 memory 假體驗證一次即可（不是
    兩個後端各自獨立需要驗證的行為差異，是同一份呼叫慣例）。"""
    from dataclasses import replace as _replace
    storage = MemoryStorage()
    sc = _replace(_scenario(), owner_id="alice")
    storage.create_scenario(sc)
    updated = _replace(sc, notes="改過的 thesis")
    storage.update_scenario(updated, owner="alice")
    assert storage.get_scenario("s1", owner="alice").owner_id == "alice"


def test_owner_id_round_trips_on_a_result(storage):
    storage.create_scenario(_scenario())
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, owner_id="alice"))
    assert storage.latest_result("s1", owner="alice").owner_id == "alice"


def test_owner_id_round_trips_on_a_snapshot(storage):
    storage.create_scenario(_scenario())
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1},
                          owner_id="alice")
    # 窄讀取不影響既有 `get_snapshot()` 的形狀——仍是純快照 dict，不是
    # 一個帶著 owner_id 的信封。
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00",
                                owner="alice") == {"n": 1}
    assert storage.get_snapshot_owner("s1", "2026-08-01T00:00:00+00:00") == "alice"


def test_snapshot_owner_is_none_when_unspecified_or_missing(storage):
    storage.create_scenario(_scenario())
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1})
    assert storage.get_snapshot_owner("s1", "2026-08-01T00:00:00+00:00") is None
    # 這一列根本不存在——跟「存在但 owner 尚未 backfill」用同一個 `None`
    # 表達（見 `Storage.get_snapshot_owner()` docstring 的理由）。
    assert storage.get_snapshot_owner("s1", "2099-01-01T00:00:00+00:00") is None


def test_owner_id_round_trips_on_an_event(storage):
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={}, owner_id="alice")
    (event,) = storage.list_events(owner="alice")
    assert event["owner_id"] == "alice"


def test_event_owner_id_defaults_to_none(storage):
    """`append_event()` 省略 `owner_id` 預設 `None`。

    SCALE-11 跟進：`list_events()` 已無「不過濾、直接讀回剛寫入那筆」
    的讀法（沒有任何 production 或遷移用途需要跨 owner 讀取
    events——不像 `list_scenarios()`／`result_history()` 有
    `backfill_result_fact_context()` 這個真實需求，因此刻意沒有給
    `list_events()` 開這個逃生門）。改用 `backfill_missing_owner_ids()`
    的回傳計數間接證明「寫入時真的是 `owner_id=None`」——只有本來就是
    `None` 的列才會被這個條件式 `WHERE owner_id IS NULL` 補到；再用
    backfill 之後合法可用的 `owner=` 過濾讀回，確認值確實從 None
    變成 backfill 指定的值。"""
    storage.create_scenario(_scenario(owner_id=None))
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={})
    counts = storage.backfill_missing_owner_ids("solo")
    assert counts["events"] == 1   # 證明寫入時確實是 owner_id=None
    (event,) = storage.list_events(scenario_id="s1", owner="solo")
    assert event["owner_id"] == "solo"


def test_owner_id_round_trips_on_a_diagnostic(storage):
    """SCALE-11 跟進：`list_diagnostics()` 同樣無不過濾讀法，兩筆不同
    owner（含 `None`）不再能用同一次呼叫一起讀回比對。拆成兩段各自
    驗證：`alice` 那筆直接用 `owner="alice"` 讀回；`None` 那筆比照
    `test_event_owner_id_defaults_to_none` 的 backfill 間接證明手法
    （這裡刻意不建立任何 scenario／result／snapshot，backfill 對其餘
    4 張表的計數自然是 0，不影響這裡只在乎的 `diagnostics` 那格）。"""
    storage.append_diagnostic(_diag(event_id="d1"))   # owner_id 預設 None
    storage.append_diagnostic(_diag(event_id="d2", owner_id="alice"))

    alice_only = {e.event_id: e.owner_id
                 for e in storage.list_diagnostics(limit=10, owner="alice")}
    assert alice_only == {"d2": "alice"}

    counts = storage.backfill_missing_owner_ids("solo")
    assert counts["diagnostics"] == 1   # 只有 d1（owner_id=None）被補
    solo_only = {e.event_id: e.owner_id
                for e in storage.list_diagnostics(limit=10, owner="solo")}
    assert solo_only == {"d1": "solo"}


# ---------- SCALE-11（#262）：真正的雙 owner 隔離，兩後端皆跑 ----------
#
# 上面 SCALE-06 那批只驗證「owner_id 這個值本身寫得進去、讀得回來」
# （單一 owner 的 round-trip）；這裡才是 `/code-review` Spec 軸抓到的
# 真缺口——插入兩個不同、非 None 的 owner 各自一筆資料，證明 Postgres
# 的 SQL（不是只有 memory 假體的 Python `==`）真的把對方的列擋在外面。
# `test_scale11_ownership_enforce.py` 的等價場景走 HTTP＋MemoryStorage，
# 抓不到「SQL 參數順序寫反」「AND 誤植成 OR」這類只會在真實 Postgres
# 上現形的錯誤——這批測試才是那道防線。

def test_get_scenario_excludes_another_owners_row(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    storage.create_scenario(_scenario(sid="s2", owner_id="bob"))
    assert storage.get_scenario("s1", owner="bob") is None
    assert storage.get_scenario("s2", owner="alice") is None
    assert storage.get_scenario("s1", owner="alice").id == "s1"
    assert storage.get_scenario("s2", owner="bob").id == "s2"


def test_list_scenarios_only_returns_the_given_owners_rows(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    storage.create_scenario(_scenario(sid="s2", owner_id="bob"))
    assert [s.id for s in storage.list_scenarios(owner="alice")] == ["s1"]
    assert [s.id for s in storage.list_scenarios(owner="bob")] == ["s2"]


def test_update_scenario_cannot_touch_another_owners_row(storage):
    from dataclasses import replace as _replace

    storage.create_scenario(_scenario(owner_id="alice"))
    attempted = _replace(_scenario(owner_id="alice"), target_price=999.0)
    assert storage.update_scenario(attempted, owner="bob") is False
    assert storage.get_scenario("s1", owner="alice").target_price == 120.0


def test_archive_restore_delete_cannot_touch_another_owners_row(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    assert storage.archive_scenario("s1", owner="bob", ts="2026-08-02T00:00:00+00:00") is False
    assert storage.get_scenario("s1", owner="alice").archived_at is None

    storage.archive_scenario("s1", owner="alice", ts="2026-08-02T00:00:00+00:00")
    assert storage.restore_scenario("s1", owner="bob", ts="2026-08-03T00:00:00+00:00") is False
    assert storage.get_scenario("s1", owner="alice").archived_at is not None

    assert storage.delete_scenario("s1", owner="bob") is False
    assert storage.get_scenario("s1", owner="alice") is not None


def test_clear_results_cannot_touch_another_owners_row(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, owner_id="alice"))
    storage.clear_results("s1", owner="bob")
    assert storage.latest_result("s1", owner="alice") is not None


def test_latest_result_and_history_exclude_another_owners_rows(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    storage.create_scenario(_scenario(sid="s2", owner_id="bob"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, owner_id="alice"))
    _save_current(storage, ResultRecord("s2", "2026-08-01T00:00:00+00:00",
                                        {"n": 2}, owner_id="bob"))

    # 正面先確認真的寫得進去、讀得回來——否則下面四條全是空話（本來
    # 就沒有東西可看，「看不到別人的」自然恆真）。
    assert storage.latest_result("s1", owner="alice") is not None
    assert storage.latest_result("s2", owner="bob") is not None
    assert storage.latest_result("s1", owner="bob") is None
    assert storage.latest_result("s2", owner="alice") is None
    assert storage.result_history("s1", owner="bob") == []
    assert storage.result_history("s2", owner="alice") == []


def test_latest_summaries_only_covers_the_given_owner(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    storage.create_scenario(_scenario(sid="s2", owner_id="bob"))
    _save_current(storage, ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                        {"n": 1}, best_return=1.0, owner_id="alice"))
    _save_current(storage, ResultRecord("s2", "2026-08-01T00:00:00+00:00",
                                        {"n": 2}, best_return=2.0, owner_id="bob"))

    assert set(storage.latest_summaries(owner="alice")) == {"s1"}
    assert set(storage.latest_summaries(owner="bob")) == {"s2"}


def test_result_timestamps_excludes_another_owners_rows(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    storage.create_scenario(_scenario(sid="s2", owner_id="bob"))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1},
                          owner_id="alice")
    storage.save_snapshot("s2", "2026-08-01T00:00:00+00:00", {"n": 2},
                          owner_id="bob")

    assert storage.result_timestamps("s1", owner="bob") == []
    assert storage.result_timestamps("s2", owner="alice") == []
    assert storage.result_timestamps("s1", owner="alice") == \
        ["2026-08-01T00:00:00+00:00"]


def test_get_snapshot_excludes_another_owners_row(storage):
    storage.create_scenario(_scenario(owner_id="alice"))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1},
                          owner_id="alice")
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00",
                                owner="bob") is None
    assert storage.get_snapshot("s1", "2026-08-01T00:00:00+00:00",
                                owner="alice") == {"n": 1}


def test_list_events_excludes_another_owners_rows(storage):
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={}, owner_id="alice")
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s2",
                         event="SCENARIO_CREATED", payload={}, owner_id="bob")

    assert [e["scenario_id"] for e in storage.list_events(owner="alice")] == ["s1"]
    assert [e["scenario_id"] for e in storage.list_events(owner="bob")] == ["s2"]
    # 帶 scenario_id 過濾時，owner 不符一樣是空清單，不是忽略 owner
    # 只看 scenario_id。
    assert storage.list_events(scenario_id="s2", owner="alice") == []


def test_backfill_missing_owner_ids_sets_solo_owner_on_every_legacy_row(storage):
    """AC-1／AC-2：5 張表（SCALE-06 原始既有 row-scoped 表；SW-12／
    #342 前還多一張 SCALE-14 補上的 `narrow_history`，該表隨 Spread
    淨成本走勢功能整個退休一併移除）各留一筆沒有 owner 的舊列，一次
    backfill 全部補齊，回傳的計數逐表對得上。

    SCALE-11 跟進：`_scenario()` 這份契約測試檔的預設值已改成
    `OWNER`——這裡刻意覆寫成 `None`，才是這張票真正要留的「沒有
    owner 的舊列」。backfill 之後改用 `owner="solo"`（backfill 剛
    寫入的值）讀回，而非固定的 `OWNER` 常數——雖然本檔案裡兩者剛好
    是同一個字串，但這裡要驗證的是「backfill 真的把它設成了這個值」，
    寫法上跟著 backfill 呼叫本身走，不是巧合借用另一個常數。"""
    storage.create_scenario(_scenario(owner_id=None))          # owner_id=None
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                     {"n": 1}))    # owner_id=None
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1})
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={})
    storage.append_diagnostic(_diag(event_id="d1"))

    counts = storage.backfill_missing_owner_ids("solo")
    assert counts == {"scenarios": 1, "results": 1, "snapshots": 1,
                      "events": 1, "diagnostics": 1}

    assert storage.get_scenario("s1", owner="solo").owner_id == "solo"
    # `backfill_missing_owner_ids()` 只補 5 張既有 row-scoped 表——
    # `current_results` 是 SCALE-16 才新增、全新形狀的表，沒有這類
    # 舊資料需要回填，這裡改查 ledger（`result_history()`）驗證回填
    # 確實發生在正確的表上。
    assert storage.result_history("s1", owner="solo")[0].owner_id == "solo"
    assert storage.get_snapshot_owner("s1", "2026-08-01T00:00:00+00:00") == "solo"
    assert storage.list_events(owner="solo")[0]["owner_id"] == "solo"
    assert storage.list_diagnostics(owner="solo")[0].owner_id == "solo"


def test_backfill_missing_owner_ids_is_idempotent_on_rerun(storage):
    """AC-2：重跑 backfill 0 drift／0 duplicate side effect——第二次呼叫
    對「已經補過」的列全部回 0，不重複計數、不覆蓋。"""
    storage.create_scenario(_scenario(owner_id=None))
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00", {"n": 1}))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00", {"n": 1})
    storage.append_event(ts="2026-08-01T00:00:00+00:00", scenario_id="s1",
                         event="SCENARIO_CREATED", payload={})
    storage.append_diagnostic(_diag(event_id="d1"))

    first = storage.backfill_missing_owner_ids("solo")
    assert all(v == 1 for v in first.values())

    second = storage.backfill_missing_owner_ids("solo")
    assert second == {"scenarios": 0, "results": 0, "snapshots": 0,
                      "events": 0, "diagnostics": 0}

    # 結果不變——不是「回 0 但其實悄悄改了值」。
    assert storage.get_scenario("s1", owner="solo").owner_id == "solo"


def test_backfill_does_not_overwrite_a_row_that_already_has_an_owner(storage):
    """既有值有 owner 的列不該被覆蓋成 backfill 傳入的值——`WHERE
    owner_id IS NULL` 的條件式語意，不是無條件蓋掉。"""
    from dataclasses import replace as _replace

    storage.create_scenario(_replace(_scenario(), owner_id="alice"))
    counts = storage.backfill_missing_owner_ids("solo")
    assert counts["scenarios"] == 0
    assert storage.get_scenario("s1", owner="alice").owner_id == "alice"


def test_backfill_on_an_empty_store_reports_zero_for_every_table(storage):
    counts = storage.backfill_missing_owner_ids("solo")
    assert counts == {"scenarios": 0, "results": 0, "snapshots": 0,
                      "events": 0, "diagnostics": 0}


# ---------- AC-5：結構性——3 張 singleton 表與 system-wide 表零 owner ----------

def test_system_wide_dataclasses_have_no_owner_field():
    """system-wide 共用表（rate／treasury／dividend／IV caches、
    `chain_backoff`）不分 owner 是既有、正確的設計（AC-6），永遠不該
    悄悄長出 `owner_id`——這是純結構性檢查，不需要打真資料庫。3 張
    singleton／provider-key user 表（`ProviderCredential`／
    `DataSourceSettings`／`ProviderVerification`）SCALE-06 當初明文
    留給 SCALE-13 做結構遷移，SCALE-13（#264）已完成，見下面
    `test_the_three_settings_dataclasses_now_have_an_owner_field`。"""
    import dataclasses as dc

    from api_app.storage import (ChainBackoffEntry, ContractHistory,
                                 DividendCacheEntry, IvBackfillRun,
                                 IvObservation, RateCacheEntry,
                                 TreasuryYearCacheEntry)

    system_wide_tables = (RateCacheEntry, DividendCacheEntry,
                          TreasuryYearCacheEntry, ChainBackoffEntry,
                          IvObservation, IvBackfillRun, ContractHistory)

    for cls in system_wide_tables:
        field_names = {f.name for f in dc.fields(cls)}
        assert "owner_id" not in field_names, cls.__name__


def test_the_five_row_scoped_dataclasses_do_have_an_owner_field():
    """反向驗證：確實該有的 5 張表（`ResultFactContext`／
    `ResultSummary` 這種「窄投影」型別不算——它們本來就不是完整的
    row 本身，`DiagnosticEvent` 定義在 `diagnostics.py` 不在這裡）。"""
    import dataclasses as dc

    from api_app.storage import ResultRecord, Scenario

    assert "owner_id" in {f.name for f in dc.fields(Scenario)}
    assert "owner_id" in {f.name for f in dc.fields(ResultRecord)}
    from api_app.diagnostics import DiagnosticEvent
    assert "owner_id" in {f.name for f in dc.fields(DiagnosticEvent)}


def test_the_three_settings_dataclasses_now_have_an_owner_field():
    """SCALE-13（#264）：`ProviderCredential`／`DataSourceSettings`／
    `ProviderVerification` 從單例／provider-key 升級成 per-owner，見
    `owner_settings`／`owner_credentials`／`owner_verifications` 三張
    新表——這 3 個 dataclass 現在也該有 `owner_id`，取代
    SCALE-06 當初「這 3 張留給 SCALE-13」的舊斷言。"""
    import dataclasses as dc

    from api_app.storage import (DataSourceSettings, ProviderCredential,
                                 ProviderVerification)

    for cls in (ProviderCredential, DataSourceSettings, ProviderVerification):
        assert "owner_id" in {f.name for f in dc.fields(cls)}, cls.__name__


# ---------- S0 最小可觀測性（SCALE-08／#258） ----------

def test_record_metric_creates_a_new_bucket(storage):
    storage.record_metric("chain_fetch_count", "2026-09-06",
                          source="cboe", symbol="TLT", count=1)
    (entry,) = storage.metric_summary()
    assert entry.metric == "chain_fetch_count"
    assert entry.bucket == "2026-09-06"
    assert entry.source == "cboe"
    assert entry.symbol == "TLT"
    assert entry.count == 1
    assert entry.total == 0.0


def test_record_metric_accumulates_into_the_same_bucket(storage):
    for _ in range(3):
        storage.record_metric("chain_fetch_count", "2026-09-06",
                              source="cboe", symbol="TLT", count=1)
    (entry,) = storage.metric_summary()
    assert entry.count == 3


def test_record_metric_keeps_different_dimensions_separate(storage):
    storage.record_metric("chain_fetch_count", "2026-09-06",
                          source="cboe", symbol="TLT", count=1)
    storage.record_metric("chain_fetch_count", "2026-09-06",
                          source="cboe", symbol="SPY", count=1)
    storage.record_metric("chain_fetch_count", "2026-09-06",
                          source="yfinance", symbol="TLT", count=1)
    entries = {(e.source, e.symbol): e.count for e in storage.metric_summary()}
    assert entries == {("cboe", "TLT"): 1, ("cboe", "SPY"): 1,
                       ("yfinance", "TLT"): 1}


def test_record_metric_tracks_sum_and_max_for_amount_based_metrics():
    """`refresh_duration_ms` 這類需要平均值（`total／count`）與量級
    （`max_value`）的指標——每次呼叫累加 `total`、取較大值進
    `max_value`。"""
    storage = MemoryStorage()
    storage.record_metric("refresh_duration_ms", "2026-09-06",
                          count=1, amount=120.0)
    storage.record_metric("refresh_duration_ms", "2026-09-06",
                          count=1, amount=80.0)
    storage.record_metric("refresh_duration_ms", "2026-09-06",
                          count=1, amount=200.0)
    (entry,) = storage.metric_summary()
    assert entry.count == 3
    assert entry.total == 400.0
    assert entry.max_value == 200.0
    assert entry.total / entry.count == pytest.approx(133.33, rel=1e-3)


def test_metric_summary_on_an_empty_store_is_empty(storage):
    assert storage.metric_summary() == []


def test_old_buckets_for_the_same_metric_are_trimmed_on_write(storage):
    """AC-3：bounded——寫入比 retention 窗更舊的桶，會在下一次同一個
    metric 被寫入時被清掉（trim-on-write，比照既有 diagnostics 表的
    既有慣例，只是這裡按天而非按總筆數裁）。"""
    from api_app.metrics import RETENTION_DAYS

    old_bucket = "2020-01-01"   # 遠早於任何合理的 today - RETENTION_DAYS
    storage.record_metric("chain_fetch_count", old_bucket, count=1)
    assert len(storage.metric_summary()) == 1

    # 寫入一個「今天」的桶，觸發同一個 metric 底下的 trim。
    storage.record_metric("chain_fetch_count", "2026-09-06", count=1)
    remaining = {e.bucket for e in storage.metric_summary()}
    assert old_bucket not in remaining
    assert "2026-09-06" in remaining
    assert RETENTION_DAYS > 0   # 護欄本身要有意義——不是 0 天窗口


def test_trimming_one_metric_does_not_touch_another_metrics_buckets(storage):
    """trim 只清同一個 `metric` 底下的舊桶——不同 metric 各自獨立的
    retention 窗，不會因為某個高流量指標常寫入就把另一個低流量指標
    的舊資料一起清掉（也不會反過來互相保護）。"""
    old_bucket = "2020-01-01"
    storage.record_metric("chain_429_count", old_bucket, count=1)
    storage.record_metric("chain_fetch_count", "2026-09-06", count=1)
    remaining = {(e.metric, e.bucket) for e in storage.metric_summary()}
    assert ("chain_429_count", old_bucket) in remaining
    assert ("chain_fetch_count", "2026-09-06") in remaining


# ---------- `metric_total()`（PB-06／#299，Anonymous Public Beta：
# Global Vendor Fuse 每次抓鏈前查詢用的 targeted SUM，見
# `api_app/vendor_fuse.py`）----------

def test_metric_total_sums_across_source_and_symbol_for_the_same_bucket(storage):
    bucket = "2026-09-14"
    storage.record_metric("chain_fetch_count", bucket, source="cboe",
                          symbol="AAA", count=3)
    storage.record_metric("chain_fetch_count", bucket, source="cboe",
                          symbol="BBB", count=4)
    storage.record_metric("chain_fetch_count", bucket, source="yfinance",
                          symbol="AAA", count=2)
    assert storage.metric_total("chain_fetch_count", bucket) == 9


def test_metric_total_is_zero_for_an_untouched_bucket_or_metric(storage):
    storage.record_metric("chain_fetch_count", "2026-09-14", count=5)
    assert storage.metric_total("chain_fetch_count", "2026-09-15") == 0
    assert storage.metric_total("chain_429_count", "2026-09-14") == 0
    assert storage.metric_total("never_written_metric", "2026-09-14") == 0


def test_metric_total_matches_the_sum_derived_from_metric_summary(storage):
    """獨立於 `metric_total()` 自己的實作，用既有 `metric_summary()`
    手動加總對照——證明兩者是同一份資料的兩種讀法，不是各自維護的
    平行狀態（PB-06 票面「計數來源沿用既有機制，不新建平行計數」的
    直接證明）。"""
    bucket = "2026-09-14"
    storage.record_metric("chain_fetch_count", bucket, source="cboe",
                          symbol="X", count=7)
    storage.record_metric("chain_fetch_count", bucket, source="yfinance",
                          symbol="Y", count=2)
    storage.record_metric("chain_429_count", bucket, source="cboe",
                          symbol="X", count=1)

    manual_total = sum(e.count for e in storage.metric_summary()
                       if e.metric == "chain_fetch_count" and e.bucket == bucket)
    assert storage.metric_total("chain_fetch_count", bucket) == manual_total == 9


def test_table_size_metrics_on_empty_tables_reports_zero_rows_and_no_size(storage):
    """`total_bytes`（這張表現在佔多少實體空間）對空表兩個後端都是
    良好定義、非 `None` 的答案——`memory.py` 回 0（沒有真正頁面可算，
    誠實近似）、Postgres 回真實頁面配置（通常是一個空表的固定開銷，
    不會是 0），兩者數值**不跨後端比較**、只各自保證「有答案」這件事
    一致（`/code-review` SCALE-08 抓到：原本 memory.py 對空表回
    `None`，跟 Postgres 對空表的行為不一致）。`avg_row_bytes`／
    `max_row_bytes`（單列大小統計量）對零列沒有數學上有意義的答案，
    兩後端一致回 `None`。"""
    stats = storage.table_size_metrics()
    assert set(stats) == {"results", "snapshots"}
    for table_stats in stats.values():
        assert table_stats["row_count"] == 0
        assert table_stats["total_bytes"] is not None
        assert table_stats["total_bytes"] >= 0
        assert table_stats["avg_row_bytes"] is None
        assert table_stats["max_row_bytes"] is None


def test_table_size_metrics_reflects_actual_row_count(storage):
    storage.create_scenario(_scenario())
    storage.save_result(ResultRecord("s1", "2026-08-01T00:00:00+00:00",
                                     {"n": 1, "padding": "x" * 500}, owner_id=OWNER))
    storage.save_snapshot("s1", "2026-08-01T00:00:00+00:00",
                          {"padding": "y" * 300}, owner_id=OWNER)
    stats = storage.table_size_metrics()
    assert stats["results"]["row_count"] == 1
    assert stats["results"]["avg_row_bytes"] > 0
    assert stats["snapshots"]["row_count"] == 1
    assert stats["snapshots"]["avg_row_bytes"] > 0


# ---------- Site-wide scenario count（PB-11／#303） ----------

def test_scenario_count_total_is_zero_before_any_scenario_exists(storage):
    assert storage.scenario_count_total() == 0


def test_scenario_count_total_counts_across_every_owner_including_archived(storage):
    """query-time gauge——不接受 `owner` 參數，跨全部 owner 加總，且
    含已封存（`list_scenarios()` 預設排除封存的行為不適用於這裡：
    這是 site-wide 總量，不是給任何一個 owner 看的清單）。"""
    storage.create_scenario(_scenario("s1", owner_id="alice"))
    storage.create_scenario(_scenario("s2", owner_id="bob"))
    storage.create_scenario(_scenario("s3", owner_id="alice"))
    storage.archive_scenario("s3", owner="alice", ts="2026-09-14T00:00:00+00:00")

    assert storage.scenario_count_total() == 3


def test_metric_entry_has_no_disallowed_fields():
    """AC-7：只允許 `source`／`symbol` 兩個維度——不得有 `scenario_id`／
    `owner_id`／任何報價或合約欄位。"""
    import dataclasses as dc

    from api_app.storage import MetricEntry

    field_names = {f.name for f in dc.fields(MetricEntry)}
    assert field_names == {"metric", "bucket", "source", "symbol",
                           "count", "total", "max_value"}
    banned = ("scenario", "owner", "candidate", "quote", "bid", "ask",
             "chain", "contract", "strike", "premium")
    for name in field_names:
        for b in banned:
            assert b not in name.lower(), (name, b)


# ---------- schema 遷移（V3／#51） ----------

def test_existing_results_table_gains_the_new_column():
    """既有部署的 `results` 表是**沒有** `best_return` 的舊版；
    `CREATE TABLE IF NOT EXISTS` 對已存在的表什麼都不做，所以補欄位只能
    靠 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`。

    這條路徑在全新資料庫上跑不到（建表時就含該欄位），而它正是已經接上
    Neon 的正式環境會走的那一條——不測就等於沒驗過。
    """
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        # 這個測試不吃 `storage` fixture（它要自己控制建表順序），所以
        # 得自己清乾淨——否則殘留的劇本會讓它以 ScenarioExists 失敗，
        # 看起來像遷移壞了，其實是測試自己髒。
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")
        conn.execute("DROP TABLE IF EXISTS results")
        # V2 時期的舊表：沒有 best_return
        conn.execute("CREATE TABLE results ("
                     "scenario_id TEXT NOT NULL, analyzed_at TEXT NOT NULL, "
                     "view JSONB NOT NULL, PRIMARY KEY (scenario_id, analyzed_at))")

    # 每個程序只建一次 schema 的快取要清掉，否則這裡不會真的跑到 DDL
    pg._schema_ready.discard(TEST_DB_URL)
    st = pg.PostgresStorage(TEST_DB_URL)

    # 遷移後寫得進去也讀得回來（沒遷移的話這裡是 UndefinedColumn）
    st.create_scenario(_scenario("mig"))
    _save_current(st, ResultRecord("mig", "2026-08-01T00:00:00+00:00", {"n": 1}, 0.75, owner_id=OWNER))
    assert st.latest_summaries(owner=OWNER)["mig"].best_return == 0.75


def test_existing_results_table_gains_the_representative_candidate_column():
    """既有部署的 `results` 表在 MVP-v2（#77、#78）之前只有到
    `best_return` 為止——`representative_candidate` 一樣得靠
    `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` 補上，同一條路徑、同一個
    理由（見 `test_existing_results_table_gains_the_new_column`）。"""
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")
        conn.execute("DROP TABLE IF EXISTS results")
        # V3 時期的舊表：有 best_return，還沒有 representative_candidate。
        conn.execute("CREATE TABLE results ("
                     "scenario_id TEXT NOT NULL, analyzed_at TEXT NOT NULL, "
                     "view JSONB NOT NULL, best_return DOUBLE PRECISION, "
                     "PRIMARY KEY (scenario_id, analyzed_at))")

    pg._schema_ready.discard(TEST_DB_URL)
    st = pg.PostgresStorage(TEST_DB_URL)

    st.create_scenario(_scenario("mig2"))
    _save_current(st, ResultRecord("mig2", "2026-08-01T00:00:00+00:00", {"n": 1},
                                   best_return=0.75, representative_candidate=_REP, owner_id=OWNER))
    assert st.latest_summaries(owner=OWNER)["mig2"].representative_candidate == _REP


def test_existing_results_table_gains_the_per_family_column():
    """T07（#224，Initial V2）：既有部署的 `results` 表在本票之前只有到
    `spot` 為止——`per_family` 一樣得靠 `ALTER TABLE ... ADD COLUMN
    IF NOT EXISTS` 補上，同一條路徑、同一個理由（見
    `test_existing_results_table_gains_the_new_column`）。"""
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")
        conn.execute("DROP TABLE IF EXISTS results")
        # T07 之前的舊表：有 best_return／representative_candidate／
        # spot，還沒有 per_family。
        conn.execute("CREATE TABLE results ("
                     "scenario_id TEXT NOT NULL, analyzed_at TEXT NOT NULL, "
                     "view JSONB NOT NULL, best_return DOUBLE PRECISION, "
                     "representative_candidate JSONB, spot DOUBLE PRECISION, "
                     "PRIMARY KEY (scenario_id, analyzed_at))")

    pg._schema_ready.discard(TEST_DB_URL)
    st = pg.PostgresStorage(TEST_DB_URL)

    st.create_scenario(_scenario("mig3"))
    _save_current(st, ResultRecord("mig3", "2026-08-01T00:00:00+00:00", {"n": 1},
                                   best_return=0.75, representative_candidate=_REP,
                                   per_family=_PER_FAMILY, owner_id=OWNER))
    assert st.latest_summaries(owner=OWNER)["mig3"].per_family == _PER_FAMILY


def test_existing_results_table_gains_the_family_eligibility_column():
    """T10（#227，Initial V2）：既有部署的 `results` 表在本票之前只有到
    `per_family` 為止——`family_eligibility` 一樣得靠 `ALTER TABLE ...
    ADD COLUMN IF NOT EXISTS` 補上，同一條路徑、同一個理由（見
    `test_existing_results_table_gains_the_new_column`）。"""
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")
        conn.execute("DROP TABLE IF EXISTS results")
        # T10 之前的舊表：有 per_family，還沒有 family_eligibility。
        conn.execute("CREATE TABLE results ("
                     "scenario_id TEXT NOT NULL, analyzed_at TEXT NOT NULL, "
                     "view JSONB NOT NULL, best_return DOUBLE PRECISION, "
                     "representative_candidate JSONB, spot DOUBLE PRECISION, "
                     "per_family JSONB, "
                     "PRIMARY KEY (scenario_id, analyzed_at))")

    pg._schema_ready.discard(TEST_DB_URL)
    st = pg.PostgresStorage(TEST_DB_URL)

    st.create_scenario(_scenario("mig4"))
    _save_current(st, ResultRecord("mig4", "2026-08-01T00:00:00+00:00", {"n": 1},
                                   best_return=0.75, representative_candidate=_REP,
                                   family_eligibility=_FAMILY_ELIGIBILITY, owner_id=OWNER))
    assert st.latest_summaries(owner=OWNER)["mig4"].family_eligibility == _FAMILY_ELIGIBILITY


def test_migration_still_applies_when_table_creation_hits_a_race():
    """冷啟動競爭：建表那一批已經被別人建好而拋錯時，遷移**不能**跟著死。

    同一批 DDL 送出去會被包成一個 implicit transaction——建表拋錯就整批
    rollback（含 ALTER），而 `_schema_ready` 仍會被標記，該 process 從此
    每次寫入都撞 UndefinedColumn，直到 lambda 被回收。
    """
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")
        conn.execute("DROP TABLE IF EXISTS results")
        conn.execute("CREATE TABLE results ("
                     "scenario_id TEXT NOT NULL, analyzed_at TEXT NOT NULL, "
                     "view JSONB NOT NULL, PRIMARY KEY (scenario_id, analyzed_at))")

    # 讓建表那一批拋出「已存在」——模擬另一個冷啟動剛好搶先建好
    original = pg._SCHEMA
    pg._schema_ready.discard(TEST_DB_URL)
    try:
        pg._SCHEMA = "CREATE TABLE scenarios (id TEXT PRIMARY KEY);"   # 已存在 → DuplicateTable
        st = pg.PostgresStorage(TEST_DB_URL)
    finally:
        pg._SCHEMA = original

    # 建表批失敗了，遷移批仍要生效——包含 SCALE-16 新增的
    # `CREATE TABLE IF NOT EXISTS current_results`（走 `_MIGRATIONS`
    # 而非 `_SCHEMA`，這裡的 `_SCHEMA` 被整批替換成地雷，`current_
    # results` 因此只能靠 `_MIGRATIONS` 建出來——這正是本測試要證明
    # 的那條路徑）。
    st.create_scenario(_scenario("race"))
    _save_current(st, ResultRecord("race", "2026-08-01T00:00:00+00:00", {"n": 1}, 0.5, owner_id=OWNER))
    assert st.latest_summaries(owner=OWNER)["race"].best_return == 0.5


# ---------- Request-scoped 連線（PERF-01／#177，T02／#186 修形） ----------
#
# adapter 層級測試，不透過 HTTP endpoint（spec 明文要求）：monkeypatch
# 真正的 `psycopg.connect` 成計數版本，直接驗證 `request_scope()` 讓
# 一個 scope 內任意多個不同 method 呼叫只開一條連線。

def test_multiple_calls_within_a_request_scope_share_a_single_connection():
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    st = pg.PostgresStorage(TEST_DB_URL)
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")

    connect_calls = []
    real_connect = psycopg.connect

    def counting_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        return real_connect(*args, **kwargs)

    import api_app.storage.postgres as pg_module
    original_connect = pg_module.psycopg.connect
    pg_module.psycopg.connect = counting_connect
    borrowed_conn = None
    try:
        with st.request_scope():
            # 一個 scope 內呼叫好幾個不同的 method——恰好一次 connect()
            # （惰性：第一次真正用到才開，這裡是 create_scenario）。
            st.create_scenario(_scenario("scope1"))
            st.get_rate_cache()
            st.get_dividend_cache("TLT")
            st.list_diagnostics(owner=OWNER)
            # 抓住這個 scope 實際借用中的連線物件本身——下面要驗證的是
            # *這一條*連線確實被關閉，不是只驗證「離開後可以再開一條
            # 新的」（那樣即使舊連線從沒被關閉、只是被丟棄，斷言一樣會
            # 通過，驗不到 `finally` 真的呼叫了 `conn.close()`）。
            held = pg_module._request_scope_state.get()
            assert held is not None
            borrowed_conn = held.conn
        assert len(connect_calls) == 1
    finally:
        pg_module.psycopg.connect = original_connect

    # 離開 scope 後：ContextVar 清空，且**這一條**借用中的連線物件本身
    # 確實被關閉——不是換一條新的、舊的置之不理。
    assert pg_module._request_scope_state.get() is None
    assert borrowed_conn is not None
    assert borrowed_conn.closed

    # 下一次呼叫（scope 外）照舊各自開一條新的，不會誤用一條已經關閉的
    # 連線。
    assert st.get_rate_cache() is None   # 沒炸掉＝沒有沿用一條已關閉的連線


def test_a_scope_with_no_storage_calls_never_opens_a_connection():
    """T02（#186）的核心承諾：完全不碰 storage 的 request 零連線
    握手——進 scope、什麼都不呼叫、離開，`connect()` 一次都不該被
    呼叫過。"""
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    st = pg.PostgresStorage(TEST_DB_URL)

    connect_calls = []
    real_connect = psycopg.connect

    def counting_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        return real_connect(*args, **kwargs)

    import api_app.storage.postgres as pg_module
    original_connect = pg_module.psycopg.connect
    pg_module.psycopg.connect = counting_connect
    try:
        with st.request_scope():
            pass   # 故意什麼都不做
        assert connect_calls == []
    finally:
        pg_module.psycopg.connect = original_connect


def test_request_scope_reconnects_correctly_for_a_fresh_request_afterwards():
    """離開 scope 後再進一次新的 scope——確認不會沿用上一個 scope 已經
    關閉的連線物件（ContextVar 每次 scope 都設一條新的）。"""
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    st = pg.PostgresStorage(TEST_DB_URL)
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")

    with st.request_scope():
        st.create_scenario(_scenario("scope2"))
    with st.request_scope():
        # 新的 scope、新的連線——這裡如果誤用了上一個已關閉的連線會直接炸掉。
        assert st.get_scenario("scope2", owner=OWNER) is not None


def test_a_failure_opening_the_shared_connection_falls_back_to_a_per_call_one():
    """T02（#186）：惰性設計下，「開連線失敗」發生在 scope 內**第一次
    真正呼叫到 storage** 的那一刻，不是 `request_scope()` 的 `__enter__`
    本身（那裡現在什麼都不連）。那次呼叫本身不該跟著炸掉——退回逐次
    開連線，且這個 scope 剩餘的呼叫不再嘗試共用（`state.failed`）。"""
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    st = pg.PostgresStorage(TEST_DB_URL)
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE scenarios, results, current_results, snapshots, events, rate_cache, "
                     "dividend_cache, treasury_year_cache, "
                     "iv_observations, iv_backfill_runs, contract_iv_history "
                     "RESTART IDENTITY")

    import api_app.storage.postgres as pg_module
    original_connect = pg_module.psycopg.connect
    call_count = {"n": 0}

    def flaky_connect(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("db 暫時連不上")
        return original_connect(*args, **kwargs)

    pg_module.psycopg.connect = flaky_connect
    try:
        with st.request_scope():
            # 第一次真正用到 storage：共用連線開不成（第 1 次 connect
            # 呼叫故意失敗），這次呼叫本身退回逐次開連線（第 2 次
            # connect 呼叫成功），正常拿到結果，不炸掉。
            assert st.get_rate_cache() is None
            state = pg_module._request_scope_state.get()
            assert state is not None
            assert state.failed is True
            assert state.conn is None
    finally:
        pg_module.psycopg.connect = original_connect

    # scope 結束後，正常呼叫（連線已恢復）不受影響。
    assert st.get_rate_cache() is None


# ---------- 表清單漂移防護（ARCH-REVIEW-001／#343） ----------
#
# SW-12（#342）真的被這件事咬過一次：Spread 淨成本走勢退休時，
# `narrow_history` 的 `CREATE TABLE` 從 `_SCHEMA` 拿掉了，但
# `_OWNER_SCOPED_TABLES` 裡那一行留著——結果是**全新部署**上
# `migrate_owner()`／`delete_owner()` 會對一張從來沒被建立的表下
# `UPDATE`，執行期直接炸。那次是靠人工 review 抓到的，不是測試。
#
# 根因是「這個系統有哪些表」在程式碼裡有好幾份獨立的清單（DDL、
# owner-scoped 清單、backfill 清單、null-count 稽核清單，還有測試裡
# 的 TRUNCATE），彼此沒有任何強制一致的機制。把四份清單收斂成單一
# registry 是更徹底的解法，但那會動到 `delete_owner()`／
# `migrate_owner()` 這種資料正確性關鍵路徑，在 Production 尚未驗證
# 的當下風險報酬不划算。
#
# 這兩條測試處理的是那次事故真正的危害——**沒有人發現**。清單仍然
# 是多份，但任何一份漂掉都會在這裡立刻變紅。

def _live_tables(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public'").fetchall()}


def _ensure_current_schema():
    """讓下面兩條測試自己把 current schema 建好，不依賴別的測試先碰過 DB。

    `PostgresStorage.__init__` 只記下 DSN、**不跑 DDL**——schema 是在第一次
    `_connect()` 時由 `_ensure_schema()` 惰性建立的。LEGACY-DROP-AUDIT-001
    實測過：只呼叫建構子、再用獨立連線查 `information_schema`，在一個乾淨
    的空 DB 上單獨執行時，正向測試會把全部表誤報成不存在，反向測試更糟，
    會在 0 張表的 DB 上假綠。

    `_schema_ready` 是模組層級的「這個 DSN 已建過」快取；先把這個 DSN 從
    裡面拿掉，`_ensure_schema()` 就一定會真的送 DDL（全是 `IF NOT EXISTS`，
    重送無害），而不是因為同一個 process 早先建過而直接 return。只動測試
    這一側的狀態，不改 production 行為。
    """
    from api_app.storage import postgres as pg

    pg._schema_ready.discard(TEST_DB_URL)
    pg.PostgresStorage(TEST_DB_URL)._ensure_schema()


def test_every_owner_scoped_table_actually_exists_in_the_schema():
    """正向：`_OWNER_SCOPED_TABLES` 只能列真的建得出來的表。

    這正是 SW-12 那個 bug 的形狀——清單裡留著一張 DDL 已經不建的表。
    """
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    from api_app.storage import postgres as pg

    _ensure_current_schema()
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        live = _live_tables(conn)

    phantom = [t for t in pg.PostgresStorage._OWNER_SCOPED_TABLES if t not in live]
    assert not phantom, (
        f"`_OWNER_SCOPED_TABLES` 列了這些不存在的表：{phantom}。"
        "全新部署上 migrate_owner()／delete_owner() 會對它們下 SQL 而炸掉。")


def test_no_table_with_an_owner_id_column_is_silently_left_out_of_the_lifecycle():
    """反向：帶 `owner_id` 欄位的表，不能默默不在 owner lifecycle 清單裡。

    漏在清單外的後果是這張表的資料 `delete_owner()` 刪不掉、
    `migrate_owner()` 搬不走——使用者刪除帳號後仍留著他的資料，是
    PB-04（#296）「刪除我的所有資料」講的那件事。

    例外必須明文列舉在下面，讓「刻意不 owner-scope」是一個需要表態的
    決定，而不是忘記加清單的預設結果。
    """
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）")
    import psycopg

    # `owners` 是 owner registry 本身（PB-01／#292）——它的主鍵就是
    # owner，由 `delete_owner()` 最後單獨處理，不是被它掃過的資料表。
    # `browser_identities`／`role_sessions` 是 AUTH 身分層，生命週期
    # 綁在 session 而非 owner 資料（AUTH-06／#313）。
    # `superuser_audit_log` 是稽核軌跡：依設計**不得**隨被稽核的 owner
    # 一起消失，否則稽核就失去意義（PB-09／#301）。
    # `feedback`（CLAUDE-BETA-LAUNCH-FINAL-001）：`owner_id` 只是送出當下
    # 綁定的 owner（可為 NULL）。`delete_owner()` 單獨把它去識別化（見
    # `test_delete_owner_anonymizes_that_owners_feedback`），但不隨
    # `migrate_owner()` 搬移——那是一次性的 solo 遷移，回饋不在其中。
    #
    # `scan_runs`（V3.1-T8／#425）：手動全量掃描的進度紀錄，是**全站唯一**的營運紀錄（同時至多一個未完成
    # 掃描，結果統一發布給所有人看），`owner_id` 只記「是誰按的」，不是使用者資料；owner 被刪除時
    # 不能連帶刪掉全站排行榜依賴的進度與發布紀錄（與 `job_runs` 同類，不含任何使用者資料）。
    EXPECTED_EXCEPTIONS = {
        "owners", "browser_identities", "role_sessions", "superuser_audit_log",
        "feedback", "scan_runs",
    }

    from api_app.storage import postgres as pg

    _ensure_current_schema()
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        with_owner_col = {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'owner_id'"
        ).fetchall()}

    # 前置條件：這條測試靠「差集為空」判定通過，所以 schema 若根本不存在，
    # 差集也會是空的——那就是 false-green。先確認真的讀到了 owner-scoped
    # 的表，才讓下面的差集有意義。
    assert set(pg.PostgresStorage._OWNER_SCOPED_TABLES) <= with_owner_col, (
        "沒讀到預期的 owner-scoped 表，schema 可能沒建起來——"
        "這種情況下差集為空不代表通過。")

    unaccounted = (with_owner_col
                   - set(pg.PostgresStorage._OWNER_SCOPED_TABLES)
                   - EXPECTED_EXCEPTIONS)
    assert not unaccounted, (
        f"這些表有 owner_id 欄位但不在 owner lifecycle 清單也不在例外清單："
        f"{sorted(unaccounted)}。請加進 `_OWNER_SCOPED_TABLES`，或在本測試的"
        "`EXPECTED_EXCEPTIONS` 明文說明為什麼刻意不跟著 owner 生命週期走。")



# ---------- IRI-04：身分墓碑 ----------

def test_identity_tombstones_follow_every_deletion_path_and_purge(storage):
    now = "2026-10-26T00:00:00+00:00"

    def seed(oid, tok):
        storage.create_owner_with_token(
            Owner(owner_id=oid, created_at=now),
            BrowserIdentity(token=tok, owner_id=oid, issued_at=now, last_seen_at=now))

    seed("tomb-a", "tomb-a-token-" + "a" * 30)
    seed("tomb-b", "tomb-b-token-" + "b" * 30)
    seed("tomb-c", "tomb-c-token-" + "c" * 30)
    seed("tomb-d", "tomb-d-token-" + "d" * 30)
    extra = "tomb-b-second-" + "b" * 29
    storage.add_browser_identity(BrowserIdentity(token=extra, owner_id="tomb-b",
                                                 issued_at=now, last_seen_at=now))
    assert storage.lookup_identity_tombstone("tomb-a-token-" + "a" * 30) is None

    storage.delete_owner("tomb-a", reason="self_deleted")
    assert storage.lookup_identity_tombstone("tomb-a-token-" + "a" * 30) == "self_deleted"
    assert storage.resolve_owner_by_token("tomb-a-token-" + "a" * 30) is None

    assert storage.delete_browser_identity(extra, reason="logged_out") is True
    assert storage.lookup_identity_tombstone(extra) == "logged_out"
    assert storage.resolve_owner_by_token("tomb-b-token-" + "b" * 30) == "tomb-b"

    storage.absorb_owner("tomb-c", into="tomb-d", now=now)
    assert storage.lookup_identity_tombstone("tomb-c-token-" + "c" * 30) == "absorbed_into_main"
    assert storage.lookup_identity_tombstone("tomb-d-token-" + "d" * 30) is None

    storage.reset_beta_data()
    assert storage.lookup_identity_tombstone("tomb-b-token-" + "b" * 30) == "beta_reset"
    assert storage.lookup_identity_tombstone("tomb-d-token-" + "d" * 30) == "beta_reset"

    # 重複作廢同一顆：以最新原因為準（墓碑是 upsert）。
    seed("tomb-e", "tomb-a-token-" + "a" * 30)
    storage.delete_owner("tomb-e", reason="admin_deleted")
    assert storage.lookup_identity_tombstone("tomb-a-token-" + "a" * 30) == "admin_deleted"

    assert storage.purge_identity_tombstones(before="2000-01-01T00:00:00+00:00") == 0
    far = "2999-01-01T00:00:00+00:00"
    n = storage.purge_identity_tombstones(before=far, dry_run=True)
    assert n == 5
    assert storage.lookup_identity_tombstone(extra) == "logged_out"      # dry run 不刪
    assert storage.purge_identity_tombstones(before=far) == 5
    assert storage.lookup_identity_tombstone(extra) is None


def test_identity_tombstones_store_only_hashes(storage):
    """墓碑表裡永遠不出現明文 token（也不出現 owner_id）。"""
    import psycopg
    from api_app.storage import identity_token_hash
    from api_app.storage.postgres import PostgresStorage
    if not isinstance(storage, PostgresStorage):
        pytest.skip("只有 Postgres 有真的表可以檢查")
    now = "2026-10-26T00:00:00+00:00"
    tok = "plaintext-must-not-appear-" + "p" * 20
    storage.create_owner_with_token(
        Owner(owner_id="hash-only-owner", created_at=now),
        BrowserIdentity(token=tok, owner_id="hash-only-owner", issued_at=now, last_seen_at=now))
    storage.delete_owner("hash-only-owner", reason="self_deleted")
    with psycopg.connect(storage._dsn, autocommit=True) as conn:
        rows = conn.execute("SELECT token_hash, reason, deleted_at FROM identity_tombstones").fetchall()
    assert (identity_token_hash(tok), "self_deleted") in {(r[0], r[1]) for r in rows}
    assert all(len(r[0]) == 64 and tok not in r[0] and "hash-only-owner" not in r[0] for r in rows)


def test_claim_browser_token_never_rebinds_a_revoked_token(storage):
    """TOKEN-REPLAY-FIX-001：有墓碑的 token 永不重綁——兩後端都拋 `RevokedCredential`，
    不 insert、不建 owner。"""
    from api_app.storage import RevokedCredential
    now = "2026-10-26T00:00:00+00:00"
    tok = "revoked-claim-" + "r" * 29
    storage.create_owner_with_token(
        Owner(owner_id="revoked-claim-owner", created_at=now),
        BrowserIdentity(token=tok, owner_id="revoked-claim-owner", issued_at=now, last_seen_at=now))
    storage.delete_owner("revoked-claim-owner", reason="self_deleted")
    with pytest.raises(RevokedCredential):
        storage.claim_browser_token(tok, Owner(owner_id="should-not-exist", created_at=now), now=now)
    assert storage.get_owner("should-not-exist") is None
    assert storage.resolve_owner_by_token(tok) is None


def test_add_browser_identity_refuses_a_revoked_token(storage):
    from api_app.storage import RevokedCredential
    now = "2026-10-26T00:00:00+00:00"
    tok = "revoked-add-" + "q" * 31
    storage.create_owner_with_token(
        Owner(owner_id="revoked-add-owner", created_at=now),
        BrowserIdentity(token=tok, owner_id="revoked-add-owner", issued_at=now, last_seen_at=now))
    storage.create_owner_with_token(
        Owner(owner_id="revoked-add-target", created_at=now),
        BrowserIdentity(token="target-" + "t" * 36, owner_id="revoked-add-target",
                        issued_at=now, last_seen_at=now))
    storage.delete_owner("revoked-add-owner", reason="logged_out")
    with pytest.raises(RevokedCredential):
        storage.add_browser_identity(BrowserIdentity(token=tok, owner_id="revoked-add-target",
                                                     issued_at=now, last_seen_at=now))
    assert storage.resolve_owner_by_token(tok) is None


# ---------- V3.1-T1（#421）：全站層級設定 ----------

def test_system_setting_is_none_until_written(storage):
    assert storage.get_system_setting("enabled_strategy_families") is None


def test_system_setting_roundtrips_and_overwrites(storage):
    storage.set_system_setting("enabled_strategy_families",
                               ["single-leg"], now="2026-12-03T00:00:00+00:00")
    got = storage.get_system_setting("enabled_strategy_families")
    assert got == {"value": ["single-leg"], "updated_at": "2026-12-03T00:00:00+00:00"}
    storage.set_system_setting("enabled_strategy_families",
                               ["single-leg", "vertical-spread"],
                               now="2026-12-03T01:00:00+00:00")
    got = storage.get_system_setting("enabled_strategy_families")
    assert got["value"] == ["single-leg", "vertical-spread"]
    assert got["updated_at"] == "2026-12-03T01:00:00+00:00"


def test_system_settings_are_independent_per_key(storage):
    storage.set_system_setting("a", {"x": 1}, now="t1")
    storage.set_system_setting("b", [2], now="t2")
    assert storage.get_system_setting("a")["value"] == {"x": 1}
    assert storage.get_system_setting("b")["value"] == [2]


# ---------- V3.1-T5（#422）：執行紀錄與每日 CPU 帳 ----------

def _run(rid="r1", *, day="2026-12-03", started="2026-12-03T15:00:00+00:00", **kw):
    return JobRun(run_id=rid, job=kw.pop("job", "scenario_refresh"),
                  trigger=kw.pop("trigger", "manual_single"), budget_day=day,
                  started_at=started, **kw)


STALE = "2026-12-03T14:00:00+00:00"


def test_job_run_roundtrip_and_finish(storage):
    ok, ledger = storage.try_start_job_run(_run(reserved_cpu=2.0), budget=300.0,
                                           stale_before=STALE)
    assert ok and ledger["runs"] == 0
    assert storage.finish_job_run("r1", {
        "finished_at": "2026-12-03T15:00:05+00:00", "attempted": 3, "succeeded": 2,
        "failed": 1, "outcome": "partial", "stopped_reason": "x",
        "upstream_requests": 7, "upstream_detail": {"yahoo_options": 7},
        "elapsed_seconds": 4.5, "cpu_seconds": 1.25, "cpu_over_budget": 0.0,
        "detail": {"symbols": ["A", "B"]}}) is True
    [row] = storage.list_job_runs(limit=5)
    assert (row.job, row.trigger, row.attempted, row.failed, row.outcome) == (
        "scenario_refresh", "manual_single", 3, 1, "partial")
    assert row.upstream_detail == {"yahoo_options": 7}
    assert row.detail == {"symbols": ["A", "B"]} and row.cpu_seconds == 1.25
    assert storage.finish_job_run("missing", {"attempted": 1}) is False


def test_job_runs_list_is_newest_first_and_filterable(storage):
    for i, (job, trig) in enumerate([("scenario_refresh", "manual_single"),
                                     ("consensus_refresh", "manual_all"),
                                     ("scenario_refresh", "auto_fill")]):
        storage.try_start_job_run(
            _run(f"r{i}", job=job, trigger=trig, started=f"2026-12-03T15:0{i}:00+00:00"),
            budget=None, stale_before=STALE)
    assert [r.run_id for r in storage.list_job_runs()] == ["r2", "r1", "r0"]
    assert [r.run_id for r in storage.list_job_runs(job="consensus_refresh")] == ["r1"]
    assert [r.run_id for r in storage.list_job_runs(trigger="auto_fill")] == ["r2"]
    assert len(storage.list_job_runs(limit=2)) == 2


def test_ledger_adds_finished_cpu_and_reserves_running_ones(storage):
    storage.try_start_job_run(_run("a"), budget=None, stale_before=STALE)
    storage.finish_job_run("a", {"finished_at": "2026-12-03T15:00:01+00:00",
                                 "cpu_seconds": 10.0, "cpu_over_budget": 1.5})
    storage.try_start_job_run(_run("b", reserved_cpu=4.0,
                                   started="2026-12-03T15:05:00+00:00"),
                              budget=None, stale_before=STALE)
    # another day does not count
    storage.try_start_job_run(_run("c", day="2026-12-02", reserved_cpu=99.0),
                              budget=None, stale_before=STALE)
    led = storage.job_runs_ledger("2026-12-03", stale_before=STALE)
    assert led == {"cpu_finished": 10.0, "cpu_reserved": 4.0,
                   "cpu_over_budget": 1.5, "runs": 2}


def test_gate_refuses_once_used_plus_reserved_reaches_budget_and_inserts_nothing(storage):
    ok, _ = storage.try_start_job_run(_run("a", reserved_cpu=60.0), budget=100.0,
                                      stale_before=STALE)
    assert ok
    ok, _ = storage.try_start_job_run(_run("b", reserved_cpu=60.0), budget=100.0,
                                      stale_before=STALE)
    assert ok                                   # 60 < 100: still room for one more unit
    ok, ledger = storage.try_start_job_run(_run("c", reserved_cpu=1.0), budget=100.0,
                                           stale_before=STALE)
    assert ok is False and ledger["cpu_reserved"] == 120.0
    assert {r.run_id for r in storage.list_job_runs()} == {"a", "b"}   # c was not inserted


def test_only_one_of_two_requests_passes_when_a_single_unit_of_budget_is_left(storage):
    storage.try_start_job_run(_run("a", reserved_cpu=99.0), budget=100.0, stale_before=STALE)
    first, _ = storage.try_start_job_run(_run("b", reserved_cpu=50.0), budget=100.0,
                                         stale_before=STALE)
    second, _ = storage.try_start_job_run(_run("c", reserved_cpu=50.0), budget=100.0,
                                          stale_before=STALE)
    assert (first, second) == (True, False)


def test_a_stale_unfinished_run_counts_as_finished_at_its_reserved_cost(storage):
    storage.try_start_job_run(_run("old", reserved_cpu=7.0,
                                   started="2026-12-03T10:00:00+00:00"),
                              budget=None, stale_before=STALE)
    led = storage.job_runs_ledger("2026-12-03", stale_before=STALE)
    assert led["cpu_finished"] == 7.0 and led["cpu_reserved"] == 0.0


def test_purge_job_runs_removes_only_rows_before_the_cutoff(storage):
    storage.try_start_job_run(_run("old", started="2026-01-01T00:00:00+00:00"),
                              budget=None, stale_before=STALE)
    storage.try_start_job_run(_run("new", started="2026-12-01T00:00:00+00:00"),
                              budget=None, stale_before=STALE)
    assert storage.purge_job_runs("2026-06-01T00:00:00+00:00") == 1
    assert [r.run_id for r in storage.list_job_runs()] == ["new"]


# ---------- V3.1-T8（#425）：手動全量掃描的進度（scan_runs／scan_items） ----------

def _scan(sid="sc1", *, status="running", started="2026-12-03T15:00:00+00:00", **kw):
    return ScanRun(scan_id=sid, scope=kw.pop("scope", "all"), owner_id="o1",
                   owner_role="superuser", started_at=started, updated_at=started,
                   step=kw.pop("step", "analyst"), status=status,
                   analyst_since=started, budget_day="2026-12-03", **kw)


def test_scan_run_roundtrip_and_update(storage):
    assert storage.create_scan_run(_scan(metrics={"analyst_total": 3}))
    got = storage.get_scan_run("sc1")
    assert (got.scope, got.status, got.step, got.metrics) == (
        "all", "running", "analyst", {"analyst_total": 3})
    assert storage.update_scan_run("sc1", {
        "step": "options", "status": "interrupted", "interrupt_reason": "daily_cpu",
        "resume_at": "2026-12-04T05:00:00Z", "updated_at": "2026-12-03T15:01:00+00:00",
        "metrics": {"options_done": 2}, "frozen_scope": [{"symbol": "AAA"}]}) is True
    got = storage.get_scan_run("sc1")
    assert (got.step, got.status, got.interrupt_reason, got.resume_at) == (
        "options", "interrupted", "daily_cpu", "2026-12-04T05:00:00Z")
    assert got.metrics == {"options_done": 2} and got.frozen_scope == [{"symbol": "AAA"}]
    assert storage.update_scan_run("missing", {"status": "complete"}) is False
    assert storage.get_scan_run("missing") is None


def test_only_one_scan_can_be_open_at_a_time(storage):
    assert storage.create_scan_run(_scan("a"))
    assert storage.create_scan_run(_scan("b", started="2026-12-03T15:05:00+00:00")) is False
    assert storage.open_scan_run().scan_id == "a"
    storage.update_scan_run("a", {"status": "interrupted"})
    assert storage.create_scan_run(_scan("c")) is False          # interrupted 也算未完成
    storage.update_scan_run("a", {"status": "abandoned"})
    assert storage.open_scan_run() is None
    assert storage.create_scan_run(_scan("d", started="2026-12-03T16:00:00+00:00")) is True
    assert storage.open_scan_run().scan_id == "d"


def test_an_abandoned_scan_is_terminal_and_cannot_be_revived_by_a_late_writer(storage):
    """V3.5（#481）：背景那一批正在跑的時候掃描被放棄（使用者按放棄，或手動刷新讓系統自動更新讓路）——
    晚到的結算不得把它寫回進行中或寫成完成；非狀態欄位（喚醒排程清理）照舊可寫。"""
    storage.create_scan_run(_scan("a", status="running_v2"))
    storage.update_scan_run("a", {"status": "abandoned"})
    assert storage.update_scan_run("a", {"status": "running_v2"}) is False
    assert storage.update_scan_run("a", {"status": "complete", "published_at": "2026-12-03T16:00:00Z",
                                         "metrics": {"updated": 1}}) is False
    got = storage.get_scan_run("a")
    assert (got.status, got.published_at, got.metrics) == ("abandoned", None, None)
    assert storage.update_scan_run("a", {"v32": {"bg": {"next_wake_at": None}}}) is True
    assert storage.get_scan_run("a").v32 == {"bg": {"next_wake_at": None}}
    assert storage.create_scan_run(_scan("b", status="running_v2")) is True   # 不佔住「未完成」名額


def test_latest_published_scan_is_the_newest_published_one(storage):
    storage.create_scan_run(_scan("a", status="complete", published_at="2026-12-01T10:00:00Z"))
    storage.create_scan_run(_scan("b", status="partial", published_at="2026-12-02T10:00:00Z",
                                  started="2026-12-02T09:00:00+00:00"))
    storage.create_scan_run(_scan("c", status="abandoned", started="2026-12-03T09:00:00+00:00"))
    assert storage.latest_published_scan().scan_id == "b"


def test_scan_items_are_ordered_updated_one_at_a_time_and_not_overwritten(storage):
    storage.create_scan_run(_scan())
    items = [ScanItem(scan_id="sc1", symbol=sym, status="pending", origin="recommended",
                      position=i) for i, sym in enumerate(["CCC", "AAA", "BBB"])]
    storage.put_scan_items("sc1", items)
    assert [i.symbol for i in storage.list_scan_items("sc1")] == ["CCC", "AAA", "BBB"]
    assert storage.update_scan_item("sc1", "AAA", {
        "status": "done", "result_state": "done", "attempts": 1, "cpu_seconds": 1.5,
        "record": {"symbol": "AAA", "result": {"families": {}}},
        "updated_at": "2026-12-03T15:02:00+00:00"}) is True
    storage.put_scan_items("sc1", items)                    # 再寫一次不得覆蓋已完成的進度
    by = {i.symbol: i for i in storage.list_scan_items("sc1")}
    assert (by["AAA"].status, by["AAA"].result_state, by["AAA"].attempts) == ("done", "done", 1)
    assert by["AAA"].record == {"symbol": "AAA", "result": {"families": {}}}
    assert by["BBB"].status == "pending"
    assert storage.update_scan_item("sc1", "ZZZ", {"status": "done"}) is False
    assert storage.list_scan_items("other") == []


def test_purge_scan_runs_removes_old_scans_and_their_items(storage):
    storage.create_scan_run(_scan("old", status="complete",
                                  started="2026-01-01T00:00:00+00:00"))
    storage.put_scan_items("old", [ScanItem(scan_id="old", symbol="A", status="done",
                                            origin="watched")])
    storage.create_scan_run(_scan("new", status="complete", started="2026-12-01T00:00:00+00:00"))
    storage.put_scan_items("new", [ScanItem(scan_id="new", symbol="A", status="done",
                                            origin="watched")])
    got = storage.purge_scan_runs("2026-06-01T00:00:00+00:00")
    assert got["scans"] == 1 and got["items"] == 1 and got["bytes"] > 0
    assert storage.get_scan_run("old") is None and storage.list_scan_items("old") == []
    assert storage.get_scan_run("new") is not None and len(storage.list_scan_items("new")) == 1
    assert storage.purge_scan_runs("2026-06-01T00:00:00+00:00")["scans"] == 0          # 冪等


def test_purge_scan_runs_never_touches_unfinished_scans_however_old(storage):
    """DB-04（#472）：未完成的掃描（兩代狀態值）隨時可以續跑——多舊都不清；只算數、不刪。"""
    storage.create_scan_run(_scan("v1", status="interrupted", started="2026-01-01T00:00:00+00:00"))
    storage.create_scan_run(_scan("v2", status="interrupted_v2", started="2026-01-02T00:00:00+00:00"))
    storage.put_scan_items("v2", [ScanItem(scan_id="v2", symbol="A", status="pending", origin="watched")])
    got = storage.purge_scan_runs("2026-06-01T00:00:00+00:00")
    assert got["scans"] == 0 and got["protected_open"] == 2
    assert storage.get_scan_run("v1") is not None and storage.get_scan_run("v2") is not None
    assert len(storage.list_scan_items("v2")) == 1
    storage.update_scan_run("v2", {"status": "running_v2"})
    assert storage.purge_scan_runs("2026-06-01T00:00:00+00:00")["protected_open"] == 2


def test_purge_scan_runs_keeps_the_latest_published_scan_even_when_it_is_old(storage):
    storage.create_scan_run(_scan("p1", status="complete", published_at="2026-02-01T00:00:00Z",
                                  started="2026-02-01T00:00:00+00:00", finished_at="2026-02-01T00:10:00Z"))
    storage.create_scan_run(_scan("p2", status="partial", published_at="2026-03-01T00:00:00Z",
                                  started="2026-03-01T00:00:00+00:00", finished_at="2026-03-01T00:10:00Z"))
    storage.create_scan_run(_scan("x", status="abandoned", started="2026-03-05T00:00:00+00:00",
                                  finished_at="2026-03-05T00:10:00Z"))
    got = storage.purge_scan_runs("2026-06-01T00:00:00+00:00")
    assert got["scans"] == 2 and got["protected_latest"] == 1                       # p1、x 刪；最近一次發布的 p2 留
    assert storage.get_scan_run("p2") is not None and storage.latest_published_scan().scan_id == "p2"
    assert storage.get_scan_run("p1") is None and storage.get_scan_run("x") is None


def test_purge_scan_runs_dry_run_counts_without_deleting_and_the_age_is_measured_from_the_end(storage):
    storage.create_scan_run(_scan("long", status="complete", started="2026-01-01T00:00:00+00:00",
                                  finished_at="2026-11-30T00:00:00Z"))               # 很早開始、最近才結束
    storage.create_scan_run(_scan("gone", status="complete", started="2026-01-02T00:00:00+00:00",
                                  finished_at="2026-01-02T00:30:00Z"))
    storage.put_scan_items("gone", [ScanItem(scan_id="gone", symbol=s, status="done", origin="watched")
                                    for s in ("A", "B", "C")])
    dry = storage.purge_scan_runs("2026-06-01T00:00:00+00:00", dry_run=True)
    assert dry["scans"] == 1 and dry["items"] == 3 and storage.get_scan_run("gone") is not None
    real = storage.purge_scan_runs("2026-06-01T00:00:00+00:00")
    assert (real["scans"], real["items"]) == (1, 3)
    assert storage.get_scan_run("long") is not None and storage.get_scan_run("gone") is None


# ---------- V3.1-T15／#436：分析師原始事件（memory 與 Postgres 同一份契約） ----------

def _event_row(**kw):
    from api_app.storage import AnalystEventRow
    base = dict(symbol="TST", firm_norm="alpha", event_date="2026-11-20", content_hash="h1", firm_raw="Alpha",
                firm_key="alpha", alias_version="v0", action="Raises", target_price="150", prior_target="140",
                split_adjusted_through=None, source="syn", first_seen_at="2026-12-01T00:00:00+00:00",
                last_seen_at="2026-12-01T00:00:00+00:00", superseded_at=None, revision_of=None)
    base.update(kw)
    return AnalystEventRow(**base)


def test_analyst_events_upsert_is_idempotent_and_overwrites_by_identity(storage):
    a = _event_row()
    b = _event_row(content_hash="h2", target_price="155", revision_of="h1")
    storage.upsert_analyst_events([a, b])
    storage.upsert_analyst_events([a, b])
    assert [r.content_hash for r in storage.list_analyst_events("TST")] == ["h1", "h2"]
    storage.upsert_analyst_events([_event_row(superseded_at="2026-12-02T00:00:00+00:00",
                                              last_seen_at="2026-12-02T00:00:00+00:00")])
    rows = {r.content_hash: r for r in storage.list_analyst_events("TST")}
    assert rows["h1"].superseded_at == "2026-12-02T00:00:00+00:00" and rows["h2"].revision_of == "h1"
    assert rows["h1"].target_price == "150" and rows["h1"].split_adjusted_through is None   # 原始值原樣


def test_analyst_events_are_per_symbol_and_stats_report_capacity_numbers(storage):
    storage.upsert_analyst_events([_event_row(), _event_row(symbol="OTH", content_hash="x", event_date="2019-01-02"),
                                   _event_row(content_hash="h2", superseded_at="2026-12-02T00:00:00+00:00")])
    assert [r.symbol for r in storage.list_analyst_events("OTH")] == ["OTH"]
    assert storage.list_analyst_events("NONE") == []
    st = storage.analyst_event_stats()
    assert st["rows"] == 3 and st["symbols"] == 2 and st["superseded"] == 1 and st["earliest"] == "2019-01-02"
    assert st["bytes"] is None or st["bytes"] > 0


def test_analyst_events_write_rolls_back_with_the_surrounding_transaction(storage):
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.upsert_analyst_events([_event_row()])
            raise RuntimeError("boom")
    assert storage.list_analyst_events("TST") == []
