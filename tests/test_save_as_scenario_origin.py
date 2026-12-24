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
    # 劇本參數＝那一列的目標價與月份；策略類型帶全部已啟用的（V3.5 D2），原始推薦仍是被點的那一個。
    assert created["strategies"] == ["single-leg", "vertical-spread"]
    assert origin["recommendation"]["family"] == family
    assert origin["recommendation"]["candidate_key"] == row["candidate_key"]
    assert created["target_price"] == row["scenario"]["target_price"]
    assert created["target_month"] == row["scenario"]["target_month"]
    assert created["origin_modified"] is False
    detail = client.get(f"/api/scenarios/{created['id']}").json()
    assert detail["latest_result"] is None and detail["origin"] == origin


def test_new_saves_use_the_analyst_wording_and_stored_text_is_never_rewritten(
        published, monkeypatch):
    """UX-01（#474）D2：新存的劇本寫「來自分析師的基準到期日分析」（字面固定）；已保存的舊文字原樣讀回，不改寫。"""
    client, _, _, family, row = published
    new_save = _save(client, row, family).json()
    assert new_save["origin"]["scope_label"] == "來自分析師的基準到期日分析"
    # 舊資料：用舊版文字存一筆，之後讀回仍是舊版文字（讀取路徑不重寫已保存的內容）。
    monkeypatch.setattr(opportunity_search, "ORIGIN_SCOPE_LABEL", "來自機會的基準到期日分析")
    old_save = _save(client, row, family).json()
    monkeypatch.undo()
    for created, expected in ((old_save, "來自機會的基準到期日分析"),
                              (new_save, "來自分析師的基準到期日分析")):
        detail = client.get(f"/api/scenarios/{created['id']}").json()
        assert detail["origin"]["scope_label"] == expected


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
    """V3.3-B（#448）：這檔有結果、但使用者點的那一列已經不在（結果重新發布了）→ 409，不創造、不替換。"""
    client, _, _, family, row = published
    r = client.post("/api/opportunity/save-as-scenario", json={
        "symbol": row["symbol"], "family": family, "candidate_key": "nope"})
    assert r.status_code == 409
    assert r.json()["detail"] == {"stage": "recommendation_changed",
                                  "message": "資料已更新，請重新查看"}


def _seen(client, row, family):
    """使用者畫面上看到的版本識別（展開明細回的 `computed_at`／`strategy_snapshot_id`）。"""
    d = client.get(f"/api/opportunity/leaderboard/{row['symbol']}?family={family}").json()
    return d["computed_at"], d["strategy_snapshot_id"]


def test_saving_with_the_version_the_user_saw_succeeds_and_keeps_that_exact_row(published):
    client, _, _, family, row = published
    computed_at, sid = _seen(client, row, family)
    r = client.post("/api/opportunity/save-as-scenario", json={
        "symbol": row["symbol"], "family": family, "candidate_key": row["candidate_key"],
        "computed_at": computed_at, "consensus_snapshot_id": sid})
    assert r.status_code == 201, r.text
    assert r.json()["origin"]["recommendation"]["candidate_key"] == row["candidate_key"]


@pytest.mark.parametrize("field,value", [("computed_at", "2020-01-01T00:00:00+00:00"),
                                          ("consensus_snapshot_id", "0" * 32)])
def test_saving_a_version_that_is_no_longer_published_is_a_409_and_creates_nothing(
        published, field, value):
    client, _, _, family, row = published
    computed_at, sid = _seen(client, row, family)
    before = len(client.get("/api/scenarios").json())
    body = {"symbol": row["symbol"], "family": family, "candidate_key": row["candidate_key"],
            "computed_at": computed_at, "consensus_snapshot_id": sid, field: value}
    r = client.post("/api/opportunity/save-as-scenario", json=body)
    assert r.status_code == 409
    assert r.json()["detail"]["stage"] == "recommendation_changed"
    assert r.json()["detail"]["message"] == "資料已更新，請重新查看"
    assert len(client.get("/api/scenarios").json()) == before      # 沒有存下任何東西


def test_saving_a_stock_that_has_no_analysis_is_a_404(published):
    client, _, _, family, row = published
    r = client.post("/api/opportunity/save-as-scenario", json={
        "symbol": "ZZZZ", "family": family, "candidate_key": row["candidate_key"]})
    assert r.status_code == 404
    # UX-01（#474）：使用者可見的訊息用「分析師頁」。
    assert r.json()["detail"] == "這檔還沒有分析師頁的分析結果，沒有可以存的推薦"


def test_the_row_saved_is_the_row_clicked_not_the_current_best(published):
    """存的是使用者點的那一列（可以是「其他合格策略」裡的），原始計算依據逐欄相同。"""
    client, _, _, family, row = published
    d = client.get(f"/api/opportunity/leaderboard/{row['symbol']}?family={family}").json()
    clicked = d["rows"][-1]
    r = client.post("/api/opportunity/save-as-scenario", json={
        "symbol": clicked["symbol"], "family": family, "candidate_key": clicked["candidate_key"],
        "computed_at": d["computed_at"], "consensus_snapshot_id": d["strategy_snapshot_id"]})
    assert r.status_code == 201, r.text
    saved = r.json()["origin"]["recommendation"]
    assert saved == {k: v for k, v in clicked.items() if k != "scenario"}
    assert saved["verify"]["legs"] == clicked["verify"]["legs"]     # 原始報價依據一併保存


def test_the_referenced_consensus_version_is_kept_by_later_publishes(published):
    client, storage, _, family, row = published
    created = _save(client, row, family).json()
    sid = created["origin"]["consensus_snapshot_id"]
    assert sid in storage.scenario_origin_snapshot_ids()
    _rescan(client)                                          # 發布後清理未被引用的版本
    assert sid in storage.consensus_snapshots_by_id([sid])
