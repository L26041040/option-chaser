"""SCALE-08（#258，Scaling Foundation S0：最小可觀測性，七項指標封頂）。

`api_app/storage/__init__.py`／`memory.py`／`postgres.py` 的
`MetricEntry`／`record_metric()`／`metric_summary()`／
`table_size_metrics()` 由 `tests/test_storage_contract.py` 的
「S0 最小可觀測性」區塊覆蓋（雙後端）。這裡專注在 `create_app()` 這一層
的接線——七類指標各自真的在哪個既有動作發生時被記錄、operator 端點、
以及 AC-4／AC-5／AC-6 這幾條跟「不干擾產品」直接相關的斷言。

## AC 對照

- AC-1：`test_ops_metrics_endpoint_answers_all_seven_categories`
- AC-2：`test_metric_catalogue_is_exactly_eight`（PB-08／#300 有意識
  擴充後的新名稱，見該測試上方註解）
- AC-3：見 `test_storage_contract.py`
- AC-4：`test_metrics_on_or_off_produces_byte_identical_product_api_responses`
- AC-5：`test_a_broken_metrics_backend_does_not_break_the_refresh_flow`
- AC-6：`test_ops_metrics_endpoint_requires_authorization`
- AC-7：見 `test_storage_contract.py::test_metric_entry_has_no_disallowed_fields`
"""
import dataclasses

from fastapi.testclient import TestClient

from api_app.main import create_app
from api_app.metrics import METRIC_CATALOGUE, PERSISTED_METRICS
from api_app.storage.memory import MemoryStorage
from api_app.superuser import LEGACY_ROLE_COOKIE_NAME as ROLE_COOKIE_NAME
from option_chaser.data.snapshot import load_snapshot
from option_chaser.models import RateLimitedError
from tests._frozen_clock import fresh_fetched_at
from tests._role_session import role_cookies

FIX = "tests/fixtures/xyz_v4_six_expiries.json"
NEW = {"symbol": "XYZ", "target_price": 130.0, "target_month": "2026-09",
       "strategies": ["vertical-spread"]}


def _fresh_snapshot():
    snap = load_snapshot(FIX)
    return dataclasses.replace(
        snap, fetched_at=fresh_fetched_at())


def _client(monkeypatch, *, storage=None, superadmin_password="admin-secret",
           snap=None, role=None, **overrides):
    """刻意**不**覆寫 `fetch=`——`create_app()` 只有在 `fetch is
    service.fetch_chain`（未被覆寫）時才會走 `_default_fetch()`，而
    指標 #1／#2（chain fetch／429 count）只包在 `_default_fetch()`
    內部的 `_metered_chain_fetch()`。改成 monkeypatch `cboe.
    fetch_chain` 本身（比照 `test_scale04_chain_backoff.py`／
    `test_scale06_ownership_expand.py` 既有手法），讓 production 預設
    路徑真的被走到，指標才有機會被記錄。

    `snap`：選填，讓需要比較兩個獨立 client 之行為的測試（AC-4）能
    共用**同一個**快照物件——否則各自呼叫 `_fresh_snapshot()` 會各自
    取到不同的 `fetched_at`，而 `analyzed_at` 直接就是快照的
    `fetched_at`（既有既定語意），兩個 client 的回應會因為這個與
    metrics 開關完全無關的理由而不同，讓比對失去意義。

    `role`：選填（AUTH-03／#310 起 `/api/ops/metrics` 改由三層角色
    的 Super Admin 把關）——給定時直接寫入一顆對應角色的 role session
    cookie，取代舊版每次請求各自附帶 `Authorization` 標頭的做法。"""
    from option_chaser.data import cboe

    storage = storage or MemoryStorage()
    snap = snap if snap is not None else _fresh_snapshot()
    monkeypatch.setattr(cboe, "fetch_chain", lambda symbol: snap)
    cookies = role_cookies(storage, role, owner_id="solo") if role else None
    return TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        superadmin_password=superadmin_password, **overrides),
        cookies=cookies)


def _create_and_refresh(client, symbol="XYZ"):
    r = client.post("/api/scenarios", json={**NEW, "symbol": symbol})
    sid = r.json()["id"]
    client.post(f"/api/scenarios/{sid}/refresh")
    return sid


# ---------- AC-2：catalogue 曾經恰好七類，PB-08（#300）有意識擴為
# 八類，SW-12（#342）隨 Spread 淨成本走勢退休移除 `history_read_
# volume` 後現有七類（見 `api_app/metrics.py` 檔頭說明）——結構性
# 守門本身不變，只是鎖住的數字與清單需要跟著這次有意識的變動一起改，
# 證明不是隨意鬆綁。 ----------

def test_metric_catalogue_is_exactly_seven():
    """名稱保留（歷史），內容隨有意識的擴充更新：SECURITY-FIX-01 加了
    `new_owner_count`／`empty_owner_cleanup_count`，SECURITY-FIX-02 加了
    五個防護擋下計數。"""
    assert set(METRIC_CATALOGUE) == {
        "chain_fetch_count", "chain_429_count", "stale_serve_count",
        "cold_miss_count", "refresh_duration_ms", "table_size",
        "abandoned_owner_cleanup_count",
        "new_owner_count", "empty_owner_cleanup_count",
        # SECURITY-FIX-02：每一層防護的擋下次數
        "owner_quota_block_count", "source_burst_block_count",
        "new_owner_tier_block_count", "global_fuse_block_count",
        "login_rate_limit_block_count",
        # IRI-05：身分健康五類
        "identity_heal_cookie_from_local", "identity_heal_local_from_cookie",
        "identity_unknown_token", "identity_unknown_write_refused",
        "identity_renew_cookie",
        # V2-02（#403）：分析師資料排程實際執行了幾次
        "consensus_cron_run_count",
        # V3-03（#412）：選擇權背景分析完成檔數與 CPU 秒數
        "opportunity_analysis_count"}
    assert len(METRIC_CATALOGUE) == 21


def test_table_size_is_the_only_non_persisted_metric():
    """`table_size` 是 query-time gauge，不經過 `record()`；其餘六個
    （含 PB-08／#300 新增的 `abandoned_owner_cleanup_count`）才是真的
    寫進 `operational_metrics` 表的。"""
    assert set(METRIC_CATALOGUE) - set(PERSISTED_METRICS) == {"table_size"}
    assert len(PERSISTED_METRICS) == len(METRIC_CATALOGUE) - 1


def test_recording_an_unknown_metric_name_is_rejected():
    """新增第八類必須明確改 `METRIC_CATALOGUE`——不是隨便傳一個新字串
    就能悄悄生出一個新指標。"""
    import pytest

    from api_app import metrics as metrics_module

    with pytest.raises(AssertionError):
        metrics_module.record(MemoryStorage(), "totally_new_metric",
                              __import__("datetime").date(2026, 9, 6))


# ---------- AC-1：operator 端點一次回答全部七項 ----------

def test_ops_metrics_endpoint_answers_all_seven_categories(monkeypatch):
    """AC-1——**這條斷言的形狀已隨 PB-11（#303）有意識調整**：回應鍵
    集合不再要求與 `METRIC_CATALOGUE` 完全相等（`==`），因為 PB-11
    新增了三個額外的頂層鍵（`anonymous_owners`／`scenarios`／
    `alerts`，query-time gauge／衍生 alert 判準，見該票 AC8）——這是
    有意的擴充，不是巡邏漏掉的鬆綁。AC-1 本身要求的「一次回答得出
    全部類別」改用子集合關係驗證（`METRIC_CATALOGUE` 逐一都還在），
    PB-11 新增鍵各自的數值正確性由 `tests/test_pb11_ops_digest.py`
    專屬覆蓋，這裡只確認它們存在。"""
    storage = MemoryStorage()
    c = _client(monkeypatch, storage=storage, role="superadmin")
    _create_and_refresh(c)

    r = c.get("/api/ops/metrics")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(METRIC_CATALOGUE) <= set(body)
    assert {"anonymous_owners", "scenarios", "alerts"} <= set(body)
    # 一次刷新至少會產生一筆 chain_fetch_count（真的抓過鏈）與一筆
    # refresh_duration_ms（真的完整跑完一次刷新）。
    assert body["chain_fetch_count"], "應該至少有一筆抓鏈紀錄"
    assert body["refresh_duration_ms"], "應該至少有一筆刷新耗時紀錄"
    assert body["table_size"]["results"]["row_count"] >= 1


def test_chain_fetch_is_recorded_end_to_end(monkeypatch):
    # SW-12（#342）：這條原本還接著走一次 `/history` 驗證
    # `history_read_volume`——該端點隨 Spread 淨成本走勢功能整個退休，
    # 已刪除；`chain_fetch_count` 半邊的既有覆蓋原封不動保留。
    storage = MemoryStorage()
    c = _client(monkeypatch, storage=storage)
    _create_and_refresh(c)

    entries = storage.metric_summary()
    fetch_entries = [e for e in entries if e.metric == "chain_fetch_count"]
    assert fetch_entries
    assert fetch_entries[0].symbol == "XYZ"
    assert fetch_entries[0].source   # cboe 或 custom，視預設路徑而定


def test_refresh_duration_tracks_count_and_amount(monkeypatch):
    storage = MemoryStorage()
    c = _client(monkeypatch, storage=storage)
    _create_and_refresh(c)
    _create_and_refresh(c, symbol="ABC")

    (entry,) = [e for e in storage.metric_summary()
               if e.metric == "refresh_duration_ms"]
    assert entry.count == 2
    assert entry.total > 0
    assert entry.max_value >= entry.total / entry.count


def test_chain_429_is_recorded_separately_from_a_plain_fetch_failure():
    """429 記兩筆（`chain_429_count`＋`chain_fetch_count`，因為那也是一次
    真的打過上游的嘗試），一般失敗只記 `chain_fetch_count`。"""
    from option_chaser.data import cboe, yf

    storage = MemoryStorage()

    def rate_limited(symbol):
        raise RateLimitedError("429", retry_after_seconds=60.0)

    fallback = dataclasses.replace(_fresh_snapshot(), source="yfinance")
    c = TestClient(create_app(identity_resolver=lambda: "solo", storage=storage))
    import unittest.mock as mock
    with mock.patch.object(cboe, "fetch_chain", side_effect=rate_limited), \
         mock.patch.object(yf, "fetch_chain", return_value=fallback):
        r = c.post("/api/scenarios", json=NEW)
        c.post(f"/api/scenarios/{r.json()['id']}/refresh")

    entries = {(e.metric, e.source): e.count for e in storage.metric_summary()}
    assert entries.get(("chain_429_count", "cboe")) == 1
    assert entries.get(("chain_fetch_count", "cboe")) == 1
    assert entries.get(("chain_fetch_count", "yfinance")) == 1


# ---------- AC-6：Super Admin-only（PB-09／#298 起取代 OPS_SECRET，
# AUTH-03／#310 起改用三層角色的 `require_role(minimum=SUPERADMIN)`，
# 取代已退役的 `ADMIN_SECRET`） ----------

def test_ops_metrics_endpoint_requires_authorization(monkeypatch):
    storage = MemoryStorage()
    c = _client(monkeypatch, storage=storage)
    _create_and_refresh(c)

    assert c.get("/api/ops/metrics").status_code == 401
    # 401 不是只有「沒帶 cookie」才會發生——帶了一個查不到任何 session
    # 的 token，一樣是 401（`require_role()` 明文要求：兩者對外一致）。
    # `test_admin_secret_not_configured_fails_closed`（舊斷言：沒設定
    # `ADMIN_SECRET` 就一律 401）已隨舊機制退役——role session 一旦
    # 簽發即持久有效、不受密碼是否配置影響（AUTH-01／AUTH-02 明確裁示，
    # 見 `superuser.py` 檔頭），這條舊斷言在新模型下已不成立，其核心
    # 關切（沒有任何憑證就進不去 `/api/ops/metrics`）已被上面那一行
    # 完整涵蓋，此處不再重複驗證。
    assert c.get("/api/ops/metrics",
                 cookies={ROLE_COOKIE_NAME: "wrong"}).status_code == 401


def test_a_superadmin_session_is_independent_from_cron_secret(monkeypatch):
    """不同的信任邊界，不共用同一把——cron 的 secret 對 Super Admin
    端點無效，反之亦然（PB-09／#298：`ops_secret` 已退役；AUTH-03／
    #310：`admin_secret` 也已退役，這裡改測角色 session cookie）。"""
    storage = MemoryStorage()
    c = _client(monkeypatch, storage=storage, cron_secret="cron-only-secret")
    assert c.get("/api/ops/metrics",
                 headers={"Authorization": "Bearer cron-only-secret"}
                 ).status_code == 401
    assert c.get("/api/cron/warm-rate-cache",
                 cookies=role_cookies(storage, "superadmin", owner_id="solo")
                 ).status_code == 401


# ---------- AC-4：觀測 ON/OFF 對產品 API 回應逐位元一致 ----------

def _strip_random_ids(body: dict) -> dict:
    """比對兩個獨立建立的劇本（各自隨機 id、各自真實 wall-clock
    `created_at`）之前，把「這個劇本是誰、什麼時候建立的」這些跟
    metrics 開關完全無關、但每次跑測試都會真的不同的欄位拿掉——AC-4
    要驗證的是「開關 metrics 有沒有改變回應內容」，不是「兩個不同的
    劇本剛好連建立時間都一樣」。

    `created_at`：`create_scenario()` 用 `now_utc_iso()`（秒精度）
    蓋章，兩個 client 各自的 `POST /api/scenarios` 呼叫若剛好跨過同一
    秒的邊界，這個欄位就會真的不同——第一版測試沒有濾掉它，在全套
    測試裡真的因為時間點不巧而紅過一次，不是理論風險。`analyzed_at`／
    `latest_analyzed_at` 不需要濾：它們是快照自己的 `fetched_at`
    （既有既定語意），呼叫端傳同一個 `snap` 物件時這兩個值本來就
    逐位元相同，不是靠運氣。`id` 在頂層與 `latest_result`（view dict
    本身回顯 `scenario_id`）各出現一次。"""
    body = dict(body)
    body.pop("id", None)
    body.pop("created_at", None)
    if body.get("latest_result"):
        body["latest_result"] = {k: v for k, v in body["latest_result"].items()
                                 if k != "scenario_id"}
    return body


def test_metrics_on_or_off_produces_byte_identical_product_api_responses(monkeypatch):
    storage_on = MemoryStorage()
    storage_off = MemoryStorage()
    shared_snap = _fresh_snapshot()   # 見 _client() docstring：兩邊必須共用同一份
    c_on = _client(monkeypatch, storage=storage_on, enable_metrics=True,
                   snap=shared_snap)
    c_off = _client(monkeypatch, storage=storage_off, enable_metrics=False,
                    snap=shared_snap)

    r_on = c_on.post("/api/scenarios", json=NEW)
    r_off = c_off.post("/api/scenarios", json=NEW)
    assert _strip_random_ids(r_on.json()) == _strip_random_ids(r_off.json())

    sid_on, sid_off = r_on.json()["id"], r_off.json()["id"]
    refresh_on = c_on.post(f"/api/scenarios/{sid_on}/refresh").json()
    refresh_off = c_off.post(f"/api/scenarios/{sid_off}/refresh").json()
    assert _strip_random_ids(refresh_on) == _strip_random_ids(refresh_off)

    detail_on = c_on.get(f"/api/scenarios/{sid_on}").json()
    detail_off = c_off.get(f"/api/scenarios/{sid_off}").json()
    assert _strip_random_ids(detail_on) == _strip_random_ids(detail_off)

    # 關閉時，storage 裡完全沒有 operational_metrics 紀錄；開啟時有。
    assert storage_off.metric_summary() == []
    assert storage_on.metric_summary() != []


# ---------- AC-5：觀測失敗 fail-open ----------

def test_a_broken_metrics_backend_does_not_break_the_refresh_flow(monkeypatch):
    """`record_metric()` 本身炸掉時，主流程（建立→刷新）必須完全不受
    影響——`api_app.metrics.record()` 的 try/except 是這個保證的
    落地點。"""
    class _BrokenMetricsStorage(MemoryStorage):
        def record_metric(self, *args, **kwargs):
            raise RuntimeError("metrics 後端暫時掛了")

    storage = _BrokenMetricsStorage()
    c = _client(monkeypatch, storage=storage)

    r = c.post("/api/scenarios", json=NEW)
    assert r.status_code == 201
    refresh = c.post(f"/api/scenarios/{r.json()['id']}/refresh")
    assert refresh.status_code == 200, refresh.text


def test_a_broken_metrics_backend_does_not_break_chain_fetch_paths(monkeypatch):
    """AC-5 明列的其餘主流程（429、Treasury 路徑本身）同樣不受記錄
    失敗影響——`refresh` 已在上一條測試驗證過，這裡補一次帶 429 的
    刷新。SW-12（#342）：Spread 淨成本走勢的 `/history` 端點已整個
    退休，原本這裡驗證它也不受影響的那段一併移除。"""
    from option_chaser.data import cboe

    class _BrokenMetricsStorage(MemoryStorage):
        def record_metric(self, *args, **kwargs):
            raise RuntimeError("metrics 後端暫時掛了")

    storage = _BrokenMetricsStorage()
    c = _client(monkeypatch, storage=storage)
    _create_and_refresh(c)

    def rate_limited(symbol):
        raise RateLimitedError("429", retry_after_seconds=60.0)

    import unittest.mock as mock

    from option_chaser.data import yf
    fallback = dataclasses.replace(_fresh_snapshot(), source="yfinance")
    with mock.patch.object(cboe, "fetch_chain", side_effect=rate_limited), \
         mock.patch.object(yf, "fetch_chain", return_value=fallback):
        r2 = c.post("/api/scenarios", json={**NEW, "symbol": "DEF"})
        refresh2 = c.post(f"/api/scenarios/{r2.json()['id']}/refresh")
    assert refresh2.status_code == 200, refresh2.text
