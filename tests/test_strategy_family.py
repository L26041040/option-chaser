"""T06（#221，Initial V2 spec #217）：Strategy Family 詞彙、legacy
subtype→family 映射、分析時的 family×啟用集合展開。

`Scenario.strategies` 從今天起存的是 family 代碼（`single-leg`／
`vertical-spread`／`butterfly`），不是具體 subtype 字串
（`bull-call-spread` 這種）。既有資料（存 subtype 字串）不做遷移，
讀取端用唯一一張靜態對照表換算回 family。分析時再把 family 展開回
subtype 清單，交給既有引擎（`AnalysisRequest.strategies` 本身的介面
完全不變——`option_chaser/service.py` 從頭到尾只認識 subtype，family
概念只活在 `api_app/main.py` 這一層）。
"""
from datetime import date

from fastapi.testclient import TestClient

from api_app.main import create_app
from api_app.storage import Scenario as StoredScenario
from api_app.storage.memory import MemoryStorage
from option_chaser import service
from option_chaser.data.snapshot import load_snapshot
from option_chaser.models import (FAMILIES, FAMILY_SUBTYPES, SPREAD_STRATEGIES,
                                  STRATEGIES, STRATEGY_FAMILY,
                                  normalize_families, subtypes_of)

FIX = "tests/fixtures/xyz_v4_six_expiries.json"


# ---------- 純函式：詞彙表與映射本身 ----------

def test_families_are_exactly_the_three_named_in_the_ticket():
    assert set(FAMILIES) == {"single-leg", "vertical-spread", "butterfly"}


def test_every_existing_subtype_maps_to_exactly_one_family():
    """唯一一張對照表：每個既有 subtype 都查得到 family，且 family 屬於
    `FAMILIES` 詞彙表——沒有第二處硬編碼的對應關係可以互相矛盾。"""
    for s in STRATEGIES:
        assert STRATEGY_FAMILY[s] in FAMILIES


def test_family_subtypes_round_trips_with_strategy_family():
    """`FAMILY_SUBTYPES` 與 `STRATEGY_FAMILY` 是同一份事實的正反兩面：
    對每個 subtype，`FAMILY_SUBTYPES[STRATEGY_FAMILY[subtype]]` 必須
    包含它自己。"""
    for s in STRATEGIES:
        fam = STRATEGY_FAMILY[s]
        assert s in FAMILY_SUBTYPES[fam]


def test_butterfly_now_has_two_subtypes():
    """T15（#230）落地——`call-fly`／`put-fly` 是 butterfly family 底下
    的具體結構，取代 T06／#221 當時「詞彙先行、subtype 未到位」的空
    tuple 狀態。"""
    assert FAMILY_SUBTYPES["butterfly"] == ("call-fly", "put-fly")


def test_strategy_family_keys_and_families_are_disjoint():
    """`normalize_families()` 靠這個互斥性判斷一個字串是舊 subtype
    還是新 family，不需要額外的版本欄位——這條測試把這個前提釘住。"""
    assert set(STRATEGY_FAMILY) & set(FAMILIES) == set()


# ---------- normalize_families() ----------

def test_normalize_families_maps_legacy_subtype_strings_to_family():
    assert normalize_families(("bull-call-spread",)) == ("vertical-spread",)
    assert normalize_families(("long-call",)) == ("single-leg",)


def test_normalize_families_leaves_family_strings_unchanged():
    assert normalize_families(("vertical-spread",)) == ("vertical-spread",)
    assert normalize_families(("single-leg",)) == ("single-leg",)


def test_normalize_families_dedupes_when_both_subtypes_of_same_family_present():
    """舊資料理論上可能存了同一個 family 底下的兩個 subtype
    （`("bull-call-spread", "bear-put-spread")`）——正規化後應收斂成
    一個 family，不是兩份重複。"""
    assert normalize_families(("bull-call-spread", "bear-put-spread")) == (
        "vertical-spread",)


def test_normalize_families_preserves_order_of_first_occurrence():
    assert normalize_families(("long-call", "bull-call-spread")) == (
        "single-leg", "vertical-spread")


# ---------- subtypes_of() ----------

def test_subtypes_of_expands_vertical_spread_to_both_directions():
    """展開回既有引擎認得的 subtype 清單——這是本票唯一真正改變行為的
    地方：一個 family 現在會展開成不只一個 subtype。方向不合的那個
    交給既有的 `skipped_direction` 閘門去擋，這裡不做方向判斷。"""
    assert subtypes_of(("vertical-spread",)) == SPREAD_STRATEGIES


def test_subtypes_of_dedupes_across_families():
    assert subtypes_of(("single-leg", "single-leg")) == (
        "long-call", "long-put")


def test_subtypes_of_butterfly_is_the_two_fly_subtypes():
    """T15（#230）：`butterfly` family 展開成 `call-fly`／`put-fly`，
    鏡射 `test_round_trip_legacy_single_subtype_expands_back_to_the_
    whole_family()` 對 `vertical-spread` 的同一種驗證。"""
    assert subtypes_of(("butterfly",)) == ("call-fly", "put-fly")


def test_round_trip_legacy_single_subtype_expands_back_to_the_whole_family():
    """核心行為：舊資料只存了一個 subtype（`bull-call-spread`），正規化
    →展開後會拿回整個 family 的 subtype 集合，不是只有原本那一個。這正是
    #221 AC 的重點——`bear-put-spread` 會出現在分析請求裡，但既有方向
    閘門會把它擋成 `skipped_direction`，使用者看到的候選與今天完全相同。"""
    legacy = ("bull-call-spread",)
    assert subtypes_of(normalize_families(legacy)) == SPREAD_STRATEGIES


# ---------- API 層：建立劇本存的是 family，不是 subtype ----------

def _offline_rate_loader(today):
    return None, "test：離線重放，未啟用利率曲線"


def _offline_dividend_loader(symbol, today):
    return None, "test：離線重放，未啟用股利管線"


def _client(storage=None):
    """固定注入 `None` 利率／股利 loader，比照 `run_offline()` 的預設
    決定性行為（零網路、恆用常數 rate／q=0）——這個檔案要跟直接呼叫
    `service.run_offline()` 的結果逐位元比對，若讓 `create_app()` 落到
    它自己的預設（真的 Treasury／Yahoo 網路 loader），兩條路徑的利率／
    股利輸入來源不同，會製造出與 T06 家族展開完全無關的假性數值差異。"""
    snap = load_snapshot(FIX)
    return TestClient(create_app(identity_resolver=lambda: "solo", fetch=lambda symbol: snap,
                                 storage=storage or MemoryStorage(),
                                 rate_loader=_offline_rate_loader,
                                 dividend_loader=_offline_dividend_loader))


def test_created_scenario_persists_a_family_code_not_a_subtype():
    r = _client().post("/api/scenarios", json={
        "symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09", "strategies": ["vertical-spread"]})
    assert r.status_code == 201, r.text
    sc = r.json()
    assert sc["strategies"] == ["vertical-spread"]


def test_refresh_saves_a_per_family_representative_alongside_the_scalar_champion():
    """T07（#224，Initial V2）：`_refresh_and_save()` 接上
    `store.representative_candidates_by_family()`——落盤的
    `ResultRecord.per_family` 要能指到 `_MVP_STRATEGIES` 唯一啟用的
    family（`vertical-spread`），且其報酬與既有的 scalar 冠軍
    （`representative_candidate`）一致（本輪只有一個 family 啟用，
    兩者理應完全相等）。"""
    storage = MemoryStorage()
    client = _client(storage)
    sc_id = client.post("/api/scenarios", json={
        "symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09", "strategies": ["vertical-spread"]}).json()["id"]
    client.post(f"/api/scenarios/{sc_id}/refresh")

    rec = storage.latest_result(sc_id, owner="solo")
    assert rec.per_family is not None
    assert set(rec.per_family) == {"vertical-spread"}
    assert rec.per_family["vertical-spread"] == rec.representative_candidate


def test_scenario_created_event_records_only_the_family():
    """AC：建立事件只記錄 family（使用者的選擇），不記錄任何依賴現價或
    當日而變的推導結果（例如展開後的 subtype 清單、方向 eligibility）。"""
    storage = MemoryStorage()
    r = _client(storage).post("/api/scenarios", json={
        "symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09", "strategies": ["vertical-spread"]})
    sc_id = r.json()["id"]
    events = storage.list_events(scenario_id=sc_id, owner="solo")
    created = next(e for e in events if e["event"] == "SCENARIO_CREATED")
    assert created["payload"]["strategies"] == ["vertical-spread"]
    # 展開後才會出現的 subtype 字串（`bull-call-spread`／`bear-put-spread`）
    # 不該出現在事件 payload 裡——那是分析當下的推導結果，不是使用者的選擇。
    assert "bull-call-spread" not in created["payload"]["strategies"]
    assert "bear-put-spread" not in created["payload"]["strategies"]


# ---------- API 層：分析路徑展開 family，結果與 T06 之前逐位元相同 ----------

def test_refreshing_a_scenario_expands_the_family_and_keeps_today_bitwise_identical():
    """建立劇本走的是 family（`vertical-spread`），刷新後主策略
    （`bull-call-spread`）的候選／排名／劇本報酬必須與直接呼叫引擎、
    只傳 `strategies=("bull-call-spread",)` 逐位元相同——family 展開
    只是多了一個被方向閘門擋掉的 `bear-put-spread` 條目，不改變既有
    subtype 的任何輸出。

    T13（#231，Initial V2）起，`GET /api/scenarios/{id}` 回傳的是
    `store.project_for_detail()` 投影後的瘦身版（`results[].candidates`
    這個全量清單不再上 wire）——這條測試要驗證的是**儲存層**全保真，
    因此改讀 `storage.latest_result(sc_id).view`（落盤那份，未經投影），
    不是 HTTP 回應。這正是 T13 AC「儲存的內容維持全保真」該用的驗證
    方式，比先前透過 HTTP 回應間接驗證更貼近實際保證的對象。
    """
    storage = MemoryStorage()
    c = _client(storage)
    r = c.post("/api/scenarios", json={
        "symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09", "strategies": ["vertical-spread"]})
    sc_id = r.json()["id"]
    c.post(f"/api/scenarios/{sc_id}/refresh")
    view = storage.latest_result(sc_id, owner="solo").view

    by_strategy = {res["strategy"]: res for res in view["results"]}
    assert set(by_strategy) == {"bull-call-spread", "bear-put-spread"}
    assert by_strategy["bull-call-spread"]["status"] == "ok"
    assert by_strategy["bear-put-spread"]["status"] == "skipped_direction"
    assert by_strategy["bear-put-spread"]["candidates"] == []

    # 直接呼叫引擎、只傳既有 subtype，逐位元比對 bull-call-spread 這一份。
    direct = service.run_offline(service.AnalysisRequest(
        symbol="XYZ",
        base_params=_base_params_for(view),
        strategies=("bull-call-spread",)), FIX)
    from option_chaser import store as store_module
    direct_view = store_module.serialize_result(direct, scenario_id=sc_id,
                                                capital=None)
    direct_res = direct_view["results"][0]
    assert by_strategy["bull-call-spread"]["candidates"] == direct_res["candidates"]
    assert (by_strategy["bull-call-spread"]["expiry_best"]
            == direct_res["expiry_best"])
    assert (by_strategy["bull-call-spread"]["expiry_top10"]
            == direct_res["expiry_top10"])
    for key in by_strategy["bull-call-spread"]["candidates"]:
        assert view["candidate_pool"][key] == direct_view["candidate_pool"][key]


def _base_params_for(view):
    from option_chaser.models import AnalysisParams
    p = view["params"]
    return AnalysisParams(target_price=p["target_price"],
                          target_month=p["target_month"],
                          strategy="bull-call-spread", min_return=0.0)


def test_a_legacy_scenario_with_a_bare_subtype_still_refreshes_as_before():
    """既有資料不遷移：舊劇本存的是裸 subtype 字串
    （`bull-call-spread`，不是 family），刷新後照樣只分析這一個
    subtype——`normalize_families()` 把它換算回 `vertical-spread`
    family，展開後拿回同一組（`bull-call-spread`、`bear-put-spread`），
    行為與新資料完全一致，不需要任何遷移腳本。"""
    storage = MemoryStorage()
    sc = StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo")
    storage.create_scenario(sc)
    c = _client(storage)
    c.post("/api/scenarios/legacy-1/refresh")
    view = c.get("/api/scenarios/legacy-1").json()["latest_result"]

    by_strategy = {res["strategy"]: res for res in view["results"]}
    assert set(by_strategy) == {"bull-call-spread", "bear-put-spread"}
    assert by_strategy["bull-call-spread"]["status"] == "ok"
    assert by_strategy["bear-put-spread"]["status"] == "skipped_direction"


# ---------- REPAIR-02（#239，FIX-01）：序列化路徑正規化 read-boundary ----------
#
# #052 audit Root Cause A：`Scenario.strategies` 有四條讀取路徑會被消費，
# 其中 `create_scenario()`（寫入前正規化）、`edit_scenario()`（寫入前
# 正規化）兩條本來就正確——寫進去的值本身已經是合法 family 代碼；分析／
# 刷新路徑（`subtypes_of(normalize_families(sc.strategies))`）也早就
# 正確，但那是**為了展開成要分析的 subtype 清單**才做的正規化，不代表
# 它回傳給前端的 HTTP 回應也正確——`_refresh_and_save()` 把同一個未經
# 正規化的 `sc` 傳進 `_row_json()`，而 `_row_json` 內部呼叫的
# `_scenario_json()` 正是唯一真正沒有正規化 `strategies` 欄位的那個
# 序列化函式。⚠ 這代表本票的修法**不只**影響 `GET /api/scenarios`／
# `GET /api/scenarios/{id}` 兩個端點，`POST /api/scenarios/{id}/refresh`
# 與 `POST /api/scenarios/refresh-run` 的回應（同樣走 `_row_json`）對
# legacy 劇本也一併被修正——`_scenario_json()` 是全站唯一的序列化點，
# 修在那裡就是修給全部呼叫端，不是只挑兩個 GET 端點動。舊（pre-V2）
# 劇本存的是 legacy subtype 字串（例如 `"bull-call-spread"`），前端
# `CreateForm` 的 checkbox 判斷式 `families.includes(opt.code)` 拿
# family 代碼跟這個字串比對永遠對不上，checkbox 顯示未勾選；使用者不
# 改動任何 checkbox 直接送出，前端把讀到的原始值原封不動塞進 PATCH
# body，後端 `EditScenarioRequest.strategies: list[Literal[FAMILIES]]`
# 白名單驗證到這個 legacy subtype 字串直接拒絕（422）。
#
# OD-01 裁示：只修讀取端的正規化，不做任何 DB migration、不 backfill
# 歷史 Scenario 資料——舊 stored 值原樣留在資料庫裡。


def test_get_scenario_normalizes_a_legacy_subtype_string_to_its_family():
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)

    r = c.get("/api/scenarios/legacy-1")

    assert r.status_code == 200, r.text
    assert r.json()["strategies"] == ["vertical-spread"]


def test_list_scenarios_also_normalizes_legacy_subtype_strings():
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)

    rows = c.get("/api/scenarios").json()

    row = next(r for r in rows if r["id"] == "legacy-1")
    assert row["strategies"] == ["vertical-spread"]


def test_editing_a_legacy_scenario_with_the_value_it_reads_back_now_succeeds():
    """核心 round trip——這條測試不手造中繼值，直接串接 GET→PATCH：
    先讀（正規化前是唯一有問題的一步），把讀回來的 `strategies` 原封
    不動塞進 PATCH body（模擬使用者打開編輯表單、一個 checkbox 都沒動
    就按儲存）。正規化修好之前，GET 回傳的是 legacy 字串
    `["bull-call-spread"]`，塞進 PATCH 會被 pydantic 白名單拒絕、這條
    測試在這裡就會紅（422）；修好之後 GET 回傳合法 family 代碼，PATCH
    必須成功。"""
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)
    got = c.get("/api/scenarios/legacy-1").json()

    r = c.patch("/api/scenarios/legacy-1", json={
        "target_price": got["target_price"], "target_month": got["target_month"],
        "notes": got["notes"], "strategies": got["strategies"],
        "best_price": got["best_price"], "worst_price": got["worst_price"]})

    assert r.status_code == 200, r.text
    assert r.json()["strategies"] == ["vertical-spread"]


def test_editing_a_legacy_scenario_to_add_a_family_succeeds():
    """AC「加勾其他 family 後送出編輯表單，必須成功」——同樣先讀正規化後
    的值，在上面加一個 family 再送出。V3.1（#421）：Butterfly 全站停用，改加
    單腿；加停用的 Butterfly 會被拒絕（另有政策測試）。"""
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)
    got = c.get("/api/scenarios/legacy-1").json()

    r = c.patch("/api/scenarios/legacy-1", json={
        "target_price": got["target_price"], "target_month": got["target_month"],
        "notes": got["notes"], "strategies": got["strategies"] + ["single-leg"],
        "best_price": got["best_price"], "worst_price": got["worst_price"]})

    assert r.status_code == 200, r.text
    assert set(r.json()["strategies"]) == {"vertical-spread", "single-leg"}


def test_the_stored_legacy_value_itself_is_never_migrated():
    """OD-01：只修讀取端正規化，不做任何 DB migration／backfill——
    stored 的原始 legacy subtype 字串必須原封不動留在資料庫裡，即使
    讀取端點已經回傳正規化後的 family 代碼。"""
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)

    c.get("/api/scenarios/legacy-1")   # 讀取本身不得有寫入副作用

    stored = storage.get_scenario("legacy-1", owner="solo")
    assert stored.strategies == ("bull-call-spread",)


def test_refreshing_a_legacy_scenario_also_returns_a_normalized_strategies_field():
    """`/code-review` Spec 軸抓到的真缺口：`_refresh_and_save()` 把
    尚未正規化的 `sc` 傳進 `_row_json()`，而 `_row_json` 內部同樣呼叫
    `_scenario_json()`——`POST /api/scenarios/{id}/refresh` 這個端點
    的回應在本票之前，對 legacy 劇本回傳的也是未正規化的 `strategies`
    （只是原本沒被測到）。這裡直接證明：本票的修法連帶把這個端點也
    修好了，不是只有兩個 `GET` 端點。"""
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)

    r = c.post("/api/scenarios/legacy-1/refresh")

    assert r.status_code == 200, r.text
    assert r.json()["strategies"] == ["vertical-spread"]


def test_refresh_run_also_returns_a_normalized_strategies_field_for_legacy_scenarios():
    """同上，涵蓋批次端點 `POST /api/scenarios/refresh-run`（T06／#190）
    ——`refresh_run()` 內部同樣呼叫 `_refresh_and_save()`，走的是同一條
    `_row_json`／`_scenario_json` 序列化路徑。"""
    storage = MemoryStorage()
    storage.create_scenario(StoredScenario(
        id="legacy-1", symbol="XYZ", direction="bullish", target_price=130.0,
        target_month="2026-09", notes="", strategies=("bull-call-spread",),
        created_at="2019-06-01T00:00:00+00:00", owner_id="solo"))
    c = _client(storage)

    r = c.post("/api/scenarios/refresh-run", json={"scenario_ids": ["legacy-1"]})

    assert r.status_code == 200, r.text
    entry = next(x for x in r.json()["results"] if x["scenario_id"] == "legacy-1")
    assert entry["ok"] is True
    assert entry["row"]["strategies"] == ["vertical-spread"]


# ---------- direction 欄位是 legacy 遺留，不再被任何判斷邏輯讀取 ----------

def test_direction_field_is_never_read_by_any_decision_logic():
    """結構性證明：`sc.direction`／`Scenario.direction` 在 `api_app/` 與
    `option_chaser/` 原始碼裡只出現在寫入（建立時填入 `_MVP_DIRECTION`）
    與純顯示（`_scenario_json` 把它原樣塞進回應 dict）兩處，從未出現在
    任何比較式或條件判斷裡——不靠『反正沒被踩到』，靠原始碼字面。"""
    import re
    from pathlib import Path

    hits: list[str] = []
    for base in ("api_app", "option_chaser"):
        for path in Path(base).rglob("*.py"):
            for lineno, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), start=1):
                if re.search(r"\.direction\b", line):
                    hits.append(f"{path}:{lineno}: {line.strip()}")

    assert hits, "預期至少找得到既有的寫入／顯示兩處引用"
    forbidden_patterns = ("==", "!=", " in ", "is_bullish(")
    for hit in hits:
        for pat in forbidden_patterns:
            assert pat not in hit, (
                f"`.direction` 出現在疑似判斷邏輯裡，違反 T06 AC：{hit}")
