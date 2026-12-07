"""V3.1-T12（#433）：從機會存成劇本，直接保留原始推薦與計算依據。

裁決 C：0 次額外上游請求、0 次重新計算；機會只存精簡結果（唯一基準到期日），完整計算機分析
照實標「尚未產生」、不偽造、不為補足畫面自動抓取；使用者主動「重新整理」才跑完整分析；
原始推薦永久獨立保存，不因重新分析或修改劇本而被覆蓋；被引用的共識版本不清除。
"""
from __future__ import annotations

import sys

import pytest

from api_app import opportunity_search
from option_chaser import service
from tests.test_api_opportunity_selection import CFG_SHAPE, Chain, _analyse, _app, _board, _rescan
from tests.conftest import _ORIGINAL_NY_TODAY, _frozen_ny_today
from tests.test_timeout_keeps_previous import _NO_CAP


class CountingChain(Chain):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.calls = 0

    def __call__(self, symbol):
        self.calls += 1
        return super().__call__(symbol)


@pytest.fixture(scope="module")
def published():
    """一次分析、多個測試共用（每個測試各存自己的劇本；最後一個測試才重新發布）。模組層級的
    fixture 早於 conftest 的函式層級時鐘凍結，所以這裡自己凍結同一個 `ny_today()`。"""
    with pytest.MonkeyPatch.context() as mp:
        for module in list(sys.modules.values()):
            if getattr(module, "ny_today", None) is _ORIGINAL_NY_TODAY:
                mp.setattr(module, "ny_today", _frozen_ny_today)
        chain = CountingChain(CFG_SHAPE)
        client, storage = _app(chain, **_NO_CAP)
        _analyse(client)
        board = _board(client)
        family, row = next((f, e["best"]) for f, b in board["picks"]["boards"].items()
                           for e in b["entries"] if e["best"] is not None)
        yield client, storage, chain, family, row


def _save(client, row, family):
    return client.post("/api/opportunity/save-as-scenario", json={
        "symbol": row["symbol"], "family": family, "candidate_key": row["candidate_key"]})


def _no_engine(monkeypatch):
    calls = []
    real = service.run_with_snapshot
    monkeypatch.setattr(service, "run_with_snapshot",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    return calls


def test_saving_copies_the_published_row_with_zero_upstream_and_zero_recompute(
        published, monkeypatch):
    client, _, chain, family, row = published
    engine = _no_engine(monkeypatch)
    chain.calls = 0
    r = _save(client, row, family)
    assert r.status_code == 201, r.text
    created = r.json()
    assert chain.calls == 0 and engine == []                 # 0 上游、0 重算
    origin = created["origin"]
    # 原始推薦＝排行榜上被點的那一列（原值，不是另算一份）。
    assert origin["recommendation"] == {k: v for k, v in row.items() if k != "scenario"}
    assert origin["scope_label"] == opportunity_search.ORIGIN_SCOPE_LABEL
    assert origin["missing"] == {"full_analysis": "尚未產生"}
    assert origin["recommendation"]["expiry"] == "2027-08-20"       # 唯一基準到期日
    assert origin["consensus_snapshot_id"] == row["consensus"]["snapshot_id"]
    assert origin["times"]["fetched_at"] and origin["times"]["computed_at"]
    # 劇本參數＝那一列的參數，只帶這一列的策略類型。
    assert created["strategies"] == [family]
    assert created["target_price"] == row["scenario"]["target_price"]
    assert created["target_month"] == row["scenario"]["target_month"]
    assert created["origin_modified"] is False
    detail = client.get(f"/api/scenarios/{created['id']}").json()
    assert detail["latest_result"] is None and detail["origin"] == origin


def test_a_saved_scenario_is_not_auto_filled(published, monkeypatch):
    client, _, chain, family, row = published
    created = _save(client, row, family).json()
    engine = _no_engine(monkeypatch)
    chain.calls = 0
    body = client.post("/api/scenarios/refresh-run", json={
        "scenario_ids": [created["id"]], "manual": False, "auto_fill": True}).json()
    assert chain.calls == 0 and engine == []
    assert all(res.get("ok", True) for res in body["results"]), body
    assert client.get(f"/api/scenarios/{created['id']}").json()["latest_result"] is None


def test_manual_refresh_runs_the_full_calculator_and_never_overwrites_the_origin(published):
    client, _, chain, family, row = published
    created = _save(client, row, family).json()
    chain.calls = 0
    card = client.post(f"/api/scenarios/{created['id']}/refresh").json()
    assert chain.calls >= 1                                  # 使用者主動刷新才抓
    assert card["representative_candidate"] is not None
    detail = client.get(f"/api/scenarios/{created['id']}").json()
    assert detail["latest_result"] is not None
    assert detail["origin"] == created["origin"]             # 原始推薦不動


def test_editing_keeps_the_origin_and_marks_the_conditions_modified(published):
    client, _, _, family, row = published
    created = _save(client, row, family).json()
    r = client.patch(f"/api/scenarios/{created['id']}", json={
        "target_price": round(created["target_price"] * 1.1, 2),
        "target_month": created["target_month"], "strategies": created["strategies"]})
    assert r.status_code == 200, r.text
    edited = r.json()
    assert edited["origin"] == created["origin"] and edited["origin_modified"] is True


def test_an_unknown_row_is_refused_not_invented(published):
    client, _, _, family, row = published
    r = client.post("/api/opportunity/save-as-scenario", json={
        "symbol": row["symbol"], "family": family, "candidate_key": "nope"})
    assert r.status_code == 404


def test_the_referenced_consensus_version_is_kept_by_later_publishes(published):
    client, storage, _, family, row = published
    created = _save(client, row, family).json()
    sid = created["origin"]["consensus_snapshot_id"]
    assert sid in storage.scenario_origin_snapshot_ids()
    _rescan(client)                                          # 發布後清理未被引用的版本
    assert sid in storage.consensus_snapshots_by_id([sid])
