"""V3.5-UX-02（#483，D9–D11）：劇本庫清單每個劇本多帶「兩類策略各自的最佳達標報酬與狀態」（加性）。

釘住：直接取自已存的每類最佳策略（不重抓、不重算）；各策略類型獨立、不以跨類型最高值取代；四種狀態分得出來；
舊結果沒有每類資料＝「尚未計算」、不自動重算；既有欄位（冠軍 `best_return`）不變。
"""
from __future__ import annotations

from api_app.main import _family_returns
from api_app.storage import Scenario  # noqa: F401  (形狀參考)
from tests.test_api_refresh import FIX, NEW, _client, _create  # 同一個 fixture 與建立手法

BOTH = ["single-leg", "vertical-spread"]
ENABLED = ["single-leg", "vertical-spread"]


def _sc(strategies):
    class S:  # 只用到 strategies
        pass
    s = S()
    s.strategies = strategies
    return s


def test_each_family_reports_its_own_stored_best_and_never_borrows_from_the_other():
    pf = {"single-leg": {"baseline_return": 1.5, "strategy": "long-call"},
          "vertical-spread": {"baseline_return": 3.2, "strategy": "bull-call-spread"}}
    out = _family_returns(_sc(BOTH), pf, ENABLED, has_result=True, stale=False)
    assert out["single-leg"] == {"state": "ok", "return": 1.5, "strategy": "long-call"}
    assert out["vertical-spread"] == {"state": "ok", "return": 3.2, "strategy": "bull-call-spread"}   # 不是兩類取高


def test_the_four_distinguishable_states():
    pf = {"vertical-spread": {"baseline_return": 3.2, "strategy": "bull-call-spread"}}
    # 沒選這一類
    assert _family_returns(_sc(["vertical-spread"]), pf, ENABLED, has_result=True,
                           stale=False)["single-leg"]["state"] == "not_selected"
    # 選了、有算過、但這一類沒有合格策略
    assert _family_returns(_sc(BOTH), pf, ENABLED, has_result=True,
                           stale=False)["single-leg"] == {"state": "no_qualifying", "return": None,
                                                         "strategy": None}
    # 還沒算過／舊結果沒有每類資料／參數已改待重算：都是「尚未計算」，不填 0、不借另一類
    for kw in ({"has_result": False, "stale": False}, {"has_result": True, "stale": True}):
        out = _family_returns(_sc(BOTH), pf, ENABLED, **kw)
        assert {v["state"] for v in out.values()} == {"not_calculated"}
        assert all(v["return"] is None for v in out.values())
    assert _family_returns(_sc(BOTH), None, ENABLED, has_result=True,
                           stale=False)["vertical-spread"]["state"] == "not_calculated"


def test_the_list_carries_family_returns_additively_and_the_champion_is_unchanged():
    c = _client()
    sc = _create(c)                                    # NEW：只選 vertical-spread
    before = c.get("/api/scenarios").json()[0]
    assert before["family_returns"]["vertical-spread"]["state"] == "not_calculated"   # 還沒算過
    assert before["family_returns"]["single-leg"]["state"] == "not_selected"
    refreshed = c.post(f"/api/scenarios/{sc['id']}/refresh")
    assert refreshed.status_code == 200, refreshed.text
    row = c.get("/api/scenarios").json()[0]
    fr = row["family_returns"]
    assert fr["vertical-spread"]["state"] in ("ok", "no_qualifying")
    if fr["vertical-spread"]["state"] == "ok":
        assert fr["vertical-spread"]["return"] == row["best_return"]      # 只選一類時，該類最佳＝冠軍
    assert fr["single-leg"]["state"] == "not_selected"
    # 刷新回應與清單同一個形狀
    assert refreshed.json()["family_returns"] == fr
    # 既有欄位原樣存在
    for key in ("best_return", "representative_candidate", "family_eligibility", "analysis_state"):
        assert key in row


def test_a_result_with_no_candidate_in_any_family_reads_as_computed_not_as_never_computed():
    """分析跑完、兩類都沒有任何候選時存的是 `per_family=None`：重新讀清單要和刷新當下的回應一致
    （「無合格策略」），不能變回「尚未計算」。舊紀錄（沒有 `family_eligibility`）照舊是「尚未計算」。"""
    c = _client()
    first = _create(c, strategies=["single-leg", "vertical-spread"])
    spot = c.post(f"/api/scenarios/{first['id']}/refresh").json()["spot"]
    flat = _create(c, strategies=["single-leg", "vertical-spread"], target_price=spot)
    refreshed = c.post(f"/api/scenarios/{flat['id']}/refresh").json()
    listed = next(r for r in c.get("/api/scenarios").json() if r["id"] == flat["id"])
    assert refreshed["best_return"] is None and listed["best_return"] is None     # 情境：零候選
    assert {v["state"] for v in refreshed["family_returns"].values()} == {"no_qualifying"}
    assert listed["family_returns"] == refreshed["family_returns"]


def test_a_family_that_ran_out_of_time_reads_as_not_calculated_never_as_no_qualifying():
    """第一次分析就逾時、沒有上一份完整結果可保留時，部分結果仍會落盤——沒算完的那一類不是
    「無合格策略」（那是「算完了，沒有」）。刷新回應與重新讀清單一致。"""
    c = _client(analysis_deadline_seconds=-1.0)
    sc = _create(c, strategies=["single-leg", "vertical-spread"])
    refreshed = c.post(f"/api/scenarios/{sc['id']}/refresh").json()
    listed = c.get("/api/scenarios").json()[0]
    for row in (refreshed, listed):
        assert {v["state"] for v in row["family_returns"].values()} == {"not_calculated"}


def test_only_the_unfinished_family_is_not_calculated():
    pf = {"vertical-spread": {"baseline_return": 3.2, "strategy": "bull-call-spread"}}
    out = _family_returns(_sc(BOTH), pf, ENABLED, has_result=True, stale=False,
                          incomplete={"single-leg"})
    assert out["single-leg"]["state"] == "not_calculated"
    assert out["vertical-spread"]["state"] == "ok"
