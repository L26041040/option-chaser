"""DB-01（#469，PRE-RELEASE-DB-FIX）：排行榜一次請求只讀每種資料一次，而且**回應完全不變**。

回報#188 實測：一次 `GET /api/opportunity/leaderboard` 約 7.15 MB——503 檔共識快照 JSON 讀了三次、
`consensus_refresh_states` 讀了三次，其中兩次只需要「有沒有更新版」的版本識別。這支測試釘住兩件事：

1. **等價**：在固定時鐘與固定資料下，改善前後的回應逐位元組相同（記憶體 adapter）／結構相同（Postgres：jsonb
   會重排鍵順序，所以比對排序後的正規化文字）。金標準 `tests/fixtures/leaderboard_read_path_golden.json` 是在
   改善**之前**（commit 4e182ed）用 `OC_WRITE_GOLDEN=1` 產生的；之後排行榜輸出若有「刻意」的改動，到那個
   commit 之後重新產生即可（`OC_WRITE_GOLDEN=1 pytest tests/test_leaderboard_read_path.py`）。
2. **讀取量**：同一請求內 refresh state 只讀 1 次；完整共識快照只讀「已發布版本」＋「最新版本不同於已發布的那幾檔」，
   不再讀整份最新版本；展開明細不再為了判斷一檔而讀整個 S&P 500。

涵蓋情境：①最新＝已發布；②有未發布的更新版本與完全沒有發布指標的股票；③預設 S&P 500 母體＋關注；
④自訂母體、同時庫裡有母體以外的 S&P 資料；⑤分析師資料來源未設定；每個情境各種策略類型／排序／分頁；展開明細。
Postgres 那一半沒有 `OC_TEST_DATABASE_URL` 時跳過（＝沒被驗證過）。
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api_app import consensus_cache, search_universe
from api_app.analyst_source import FixtureAnalystSource
from api_app.main import create_app
from api_app.storage import ConsensusDetailRecord, ConsensusSnapshotRecord
from api_app.storage.memory import MemoryStorage
from scripts.gen_contract_sample import _sample_dividend_loader, _sample_rate_loader
from tests._chain import load_long_dated
from tests._refresh_pass import cron
from tests._role_session import grant_role
from tests._universe import set_custom_universe, set_watchlist

GOLDEN = Path(__file__).parent / "fixtures" / "leaderboard_read_path_golden.json"
ANALYST_FIXTURE = "tests/fixtures/analyst_targets_fixture.json"
CHAIN_FIXTURE = "tests/fixtures/xyz_v7_butterfly_moderate.json"
FIXTURE_SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
BOARD = "/api/opportunity/leaderboard"
TEST_DB_URL = os.environ.get("OC_TEST_DATABASE_URL")
# 固定時鐘：紐約 2026-09-28 上午 11:00（＝conftest 凍結的 `ny_today()` 那一天，所有時間欄位因此可重現）。
FROZEN_EPOCH = datetime(2026, 9, 28, 15, 0, 0, tzinfo=timezone.utc).timestamp()
_TABLES = ("scenarios, results, current_results, snapshots, events, owner_settings, owners, browser_identities, "
           "consensus_snapshots, consensus_details, consensus_published, consensus_versions, "
           "consensus_detail_versions, consensus_refresh_state, consensus_refresh_leases, opportunity_analysis, "
           "scan_runs, scan_items, maintenance_runs, system_settings, job_runs, rate_limits, operational_metrics, "
           "diagnostics, analyst_events, iv_observations, iv_backfill_runs, contract_iv_history, dividend_cache, "
           "rate_cache, treasury_year_cache, chain_backoff")


# ---------- 建立情境 ----------

@pytest.fixture(autouse=True)
def _freeze_utc_now(monkeypatch):
    """回應裡的 `computed_at` 等時間欄位來自 `api_app.clock.now_utc_iso()`（真實時刻）——凍結它，兩次執行才可能逐位元組相同。
    作法同 `tests/conftest.py` 凍結 `ny_today()`：每個已經 `from api_app.clock import now_utc_iso` 的模組都換掉。"""
    from api_app import clock
    original = clock.now_utc_iso
    frozen = datetime.fromtimestamp(FROZEN_EPOCH, timezone.utc).isoformat(timespec="seconds")
    for module in list(sys.modules.values()):
        if getattr(module, "now_utc_iso", None) is original:
            monkeypatch.setattr(module, "now_utc_iso", lambda: frozen)


def _postgres():
    if not TEST_DB_URL:
        pytest.skip("需要 OC_TEST_DATABASE_URL（一個跑著的 Postgres）才能驗證 Postgres adapter")
    import psycopg
    from api_app.storage.postgres import PostgresStorage
    st = PostgresStorage(TEST_DB_URL)
    st._ensure_schema()
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {_TABLES} RESTART IDENTITY")
    return st


@pytest.fixture(params=["memory", "postgres"])
def adapter(request):
    return request.param


def _storage(adapter: str):
    return MemoryStorage() if adapter == "memory" else _postgres()


def _client(storage, *, source=True) -> TestClient:
    grant_role(storage, "superuser", owner_id="solo")
    snap = load_long_dated(CHAIN_FIXTURE)
    return TestClient(create_app(
        identity_resolver=lambda: "solo", storage=storage,
        analyst_source=FixtureAnalystSource(ANALYST_FIXTURE) if source else None,
        cron_secret="test-secret", fetch=lambda symbol: snap, rate_loader=_sample_rate_loader,
        dividend_loader=_sample_dividend_loader, clock=lambda: FROZEN_EPOCH))


def _analyze_fixtures(client, storage, *, publish=tuple(FIXTURE_SYMBOLS)) -> None:
    """AAA…GGG 的分析師資料與選擇權分析（凍結時鐘），再把 `publish` 裡每檔的最新版本發布出去（沒列的＝只有未發布版本）。"""
    for _ in range(10):
        body = cron(client).json()
        if "option_analysis" in body and body["option_analysis"]["processed"] == []:
            break
    latest = storage.latest_consensus_snapshots(list(publish), source="fixture")
    storage.publish_consensus({s: r.snapshot_id for s, r in latest.items()}, published_at="2026-09-28T14:00:00Z")


def _clone(storage, src: str, symbol: str, *, tag: str, mean_delta: str | None = None,
           published: bool = True, later_by: int = 0) -> str:
    """把 `src` 目前最新的共識版本複製成 `symbol` 的一個新版本（同一個 id 的快照與明細）。`published` 時順便發布指標。"""
    rec = storage.latest_consensus_snapshots([src], source="fixture")[src]
    det = storage.get_consensus_detail_by_id(rec.snapshot_id)
    snap = json.loads(json.dumps(rec.snapshot))
    snap["symbol"] = symbol
    if mean_delta is not None and snap.get("mean") is not None:
        snap["mean"] = str(float(snap["mean"]) + float(mean_delta))
    computed_at = f"2026-09-28T16:{later_by:02d}:00+00:00"      # 晚於凍結時鐘 15:00 的 cron 版本
    sid = consensus_cache.version_id("fixture", symbol, rec.as_of, computed_at, {"tag": tag, **snap})
    storage.save_consensus_snapshot(ConsensusSnapshotRecord(
        symbol=symbol, as_of=rec.as_of, source="fixture", is_fixture=True, snapshot=snap,
        computed_at=computed_at, snapshot_id=sid))
    storage.save_consensus_detail(ConsensusDetailRecord(
        symbol=symbol, as_of=rec.as_of, source="fixture", detail=det.detail,
        computed_at=computed_at, snapshot_id=sid))
    if published:
        storage.publish_consensus({symbol: sid}, published_at="2026-09-28T14:30:00Z")
    return sid


def _sp500_clones(storage, n_published: int, n_newer: int, n_unpublished: int) -> list[str]:
    """S&P 500 的前幾檔用 AAA…GGG 的真實快照複製出來：一部分已發布、一部分另有未發布的更新版本、一部分只有未發布版本。"""
    symbols = list(search_universe.SP500_SYMBOLS)[: n_published + n_unpublished]
    for i, symbol in enumerate(symbols):
        src = FIXTURE_SYMBOLS[i % 5]            # AAA…EEE 有資料（FFF 無資料、GGG 模擬上游逾時）
        if i < n_published:
            _clone(storage, src, symbol, tag="v1", published=True)
            if i < n_newer:
                _clone(storage, src, symbol, tag="v2", mean_delta="3.5", published=False, later_by=45)
        else:
            _clone(storage, src, symbol, tag="only", published=False)
    return symbols


def _scenario(name: str, adapter: str):
    storage = _storage(adapter)
    client = _client(storage, source=(name != "no_source"))
    if name == "no_source":
        set_custom_universe(client, FIXTURE_SYMBOLS)
        return client, storage
    set_custom_universe(client, FIXTURE_SYMBOLS)
    if name == "newer_and_unpublished":
        # FFF、GGG 完全沒有發布指標、只有最新版本（模擬掃描期間新增、尚未發布）
        _analyze_fixtures(client, storage, publish=[s for s in FIXTURE_SYMBOLS if s not in ("FFF", "GGG")])
    else:
        _analyze_fixtures(client, storage)
    if name == "latest_is_published":
        set_watchlist(client, ["DDD"])
    elif name == "newer_and_unpublished":
        set_watchlist(client, ["DDD", "EEE", "GGG"])
        assert set(storage.published_consensus(FIXTURE_SYMBOLS)) == set(FIXTURE_SYMBOLS) - {"FFF", "GGG"}
        _clone(storage, "BBB", "BBB", tag="newer-b", mean_delta="4.0", published=False, later_by=50)
        _clone(storage, "CCC", "CCC", tag="newer-c", mean_delta="-2.5", published=False, later_by=51)
    elif name == "sp500_default_with_watch":
        set_custom_universe(client, [], universe_id="sp500")
        clones = _sp500_clones(storage, n_published=36, n_newer=8, n_unpublished=6)
        set_watchlist(client, [clones[1], clones[3], clones[40], "AAA"])
    elif name == "custom_universe_with_sp500_data":
        _sp500_clones(storage, n_published=20, n_newer=5, n_unpublished=4)
        set_watchlist(client, ["AAPL", "DDD"])
    else:                                                          # pragma: no cover
        raise AssertionError(name)
    return client, storage


SCENARIOS = ("latest_is_published", "newer_and_unpublished", "sp500_default_with_watch",
             "custom_universe_with_sp500_data", "no_source")
REQUESTS = (
    {},
    {"families": "single-leg"},
    {"families": "vertical-spread", "sort": "cost"},
    {"families": "single-leg,vertical-spread", "sort": "max_loss"},
    {"offset": 2, "limit": 3},
    {"offset": 100, "limit": 10},
)
DETAILS = (("AAA", "single-leg"), ("BBB", "vertical-spread"), ("DDD", "single-leg"), ("GGG", "vertical-spread"),
           ("AAPL", "single-leg"), ("MSFT", "vertical-spread"), ("ZZZZ", "single-leg"))


def _digests(text: str) -> dict:
    """`raw`＝原始回應文字（記憶體 adapter 要逐位元組相同）；`norm`＝鍵排序後的正規化文字（Postgres jsonb 會重排鍵）。"""
    parsed = json.loads(text)
    return {"raw": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text.encode()),
            "norm": hashlib.sha256(json.dumps(parsed, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}


def _collect(client, dump: Path | None = None) -> dict:
    """每個請求的回應摘要。`dump` 給了就把原始回應文字也寫進去（比對兩次執行的差異用：`OC_DUMP_DIR`）。"""
    out: dict[str, dict] = {}
    calls = [(f"board {json.dumps(p, sort_keys=True)}", BOARD, p) for p in REQUESTS]
    calls += [(f"detail {s} {f}", f"{BOARD}/{s}", {"family": f}) for s, f in DETAILS]
    for key, url, params in calls:
        r = client.get(url, params=params)
        out[key] = {"status": r.status_code, **_digests(r.text)}
        if dump is not None:
            dump.mkdir(parents=True, exist_ok=True)
            (dump / (hashlib.md5(key.encode()).hexdigest() + ".json")).write_text(r.text)
    return out


def _golden() -> dict:
    return json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}


# ---------- 1. 等價 ----------

@pytest.mark.parametrize("name", SCENARIOS)
def test_responses_are_identical_to_the_pre_change_golden(name, adapter):
    client, _ = _scenario(name, adapter)
    dump = os.environ.get("OC_DUMP_DIR")
    got = _collect(client, Path(dump) / f"{adapter}-{name}" if dump else None)
    if os.environ.get("OC_WRITE_GOLDEN") == "1" and adapter == "memory":
        golden = _golden()
        golden[name] = got
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(golden, indent=1, sort_keys=True))
        return
    expected = _golden().get(name)
    assert expected is not None, f"沒有 {name} 的金標準——先在改善前的 commit 用 OC_WRITE_GOLDEN=1 產生"
    assert set(got) == set(expected)
    for key, g in got.items():
        e = expected[key]
        assert g["status"] == e["status"], key
        assert g["norm"] == e["norm"], f"{name} / {key}：回應內容與改善前不同"
        if adapter == "memory":
            assert g["raw"] == e["raw"] and g["bytes"] == e["bytes"], f"{name} / {key}：回應位元組與改善前不同"


# ---------- 2. 讀取量 ----------

def _instrument(storage, names):
    calls: dict[str, list[int]] = {n: [] for n in names}
    for n in names:
        orig = getattr(storage, n)

        def wrapper(*a, __orig=orig, __n=n, **k):
            result = __orig(*a, **k)
            try:
                calls[__n].append(len(result))
            except TypeError:
                calls[__n].append(1)
            return result
        setattr(storage, n, wrapper)
    return calls


WATCHED = ("latest_consensus_snapshots", "consensus_snapshots_by_id", "consensus_refresh_states",
           "latest_consensus_versions", "published_consensus", "opportunity_analyses",
           "opportunity_analyses_for", "consensus_details_by_ids")


def test_one_leaderboard_request_reads_each_kind_of_data_once():
    storage = MemoryStorage()
    client = _client(storage)
    set_custom_universe(client, FIXTURE_SYMBOLS)
    _analyze_fixtures(client, storage)
    set_custom_universe(client, [], universe_id="sp500")
    clones = _sp500_clones(storage, n_published=36, n_newer=8, n_unpublished=6)
    set_watchlist(client, [clones[1], clones[40], "AAA"])
    published_count = len(storage.published_consensus(None))
    calls = _instrument(storage, WATCHED)
    assert client.get(BOARD).status_code == 200
    assert len(calls["consensus_refresh_states"]) == 1                       # 改善前 3～4 次
    assert calls["latest_consensus_snapshots"] == []                         # 不再整份讀最新版本
    # 完整快照：已發布版本一次＋「最新版本不同於已發布」那幾檔一次（改善前 3 次整份）
    full = calls["consensus_snapshots_by_id"]
    assert len(full) <= 2, full
    assert full[0] <= published_count
    assert sum(full[1:]) <= 8 + 6                                            # 8 檔有未發布更新版、6 檔只有未發布版本
    assert calls["opportunity_analyses"] == []                              # 不再整張表讀
    assert len(calls["opportunity_analyses_for"]) == 1                      # 只讀畫面上的檔


def test_expanding_one_row_does_not_read_the_whole_universe():
    storage = MemoryStorage()
    client = _client(storage)
    set_custom_universe(client, FIXTURE_SYMBOLS)
    _analyze_fixtures(client, storage)
    set_custom_universe(client, [], universe_id="sp500")
    _sp500_clones(storage, n_published=36, n_newer=8, n_unpublished=6)
    calls = _instrument(storage, WATCHED)
    assert client.get(f"{BOARD}/AAPL", params={"family": "single-leg"}).status_code == 200
    assert calls["latest_consensus_snapshots"] in ([], [1])                  # 最多只讀這一檔
    assert all(n <= 2 for n in calls["latest_consensus_snapshots"])
    assert sum(calls["consensus_snapshots_by_id"]) <= 3
    assert len(calls["consensus_refresh_states"]) <= 1
    assert calls["opportunity_analyses"] == [] and calls["opportunity_analyses_for"] == [1] or \
        calls["opportunity_analyses_for"] == [0]                            # 只讀這一檔的分析結果


def test_latest_version_refs_follow_the_same_ordering_as_the_full_read(adapter):
    storage = _storage(adapter)
    client = _client(storage)
    set_custom_universe(client, FIXTURE_SYMBOLS)
    _analyze_fixtures(client, storage)
    _clone(storage, "AAA", "AAA", tag="n1", mean_delta="1", published=False, later_by=40)
    _clone(storage, "AAA", "AAA", tag="n2", mean_delta="2", published=False, later_by=41)
    full = storage.latest_consensus_snapshots(FIXTURE_SYMBOLS + ["NOPE"], source="fixture")
    refs = storage.latest_consensus_versions(FIXTURE_SYMBOLS + ["NOPE"], source="fixture")
    assert set(refs) == set(full) and "NOPE" not in refs
    for symbol, rec in full.items():
        ref = refs[symbol]
        assert (ref.snapshot_id, ref.as_of, ref.computed_at) == (rec.snapshot_id, rec.as_of, rec.computed_at)
    assert storage.latest_consensus_versions(FIXTURE_SYMBOLS, source="someone-else") == {}
    assert storage.latest_consensus_versions([], source="fixture") == {}
