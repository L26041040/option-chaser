"""V3.5（#481）：畫面現價優先採用「同一版共識」的策略結果帶的現價（選擇權頁面，與選擇權行情同批）。
釘住邊界：版本對不上不採用（不讓新價配舊版本）、報價不比共識時的新不採用、分割基準不一致照樣擋下漲跌幅、
過舊規則不變。純函式測試，不需要任何後端。"""
from types import SimpleNamespace

from api_app.leaderboard import display_price_fields

NOW = "2026-10-08T15:00:00Z"
ITEM = {"snapshot_id": "v1", "mean": 120.0, "price": 100.0, "price_date": "2026-09-25",
        "price_at": "2026-09-25T20:00:01+00:00", "price_kind": "close",
        "target_upside_pct": 20.0, "target_upside_reason": None}


def _rec(sid="v1", quote=None):
    return SimpleNamespace(result={"quote": quote} if quote is not None else {}, consensus_snapshot_id=sid)


def _quote(price="105", at="2026-10-08T14:30:00+00:00", mismatch=False):
    return {"price": price, "at": at, "date": "2026-10-08", "kind": "intraday", "split_basis_mismatch": mismatch}


def test_a_newer_quote_from_the_same_consensus_version_replaces_the_stale_consensus_time_price():
    out = display_price_fields(ITEM, _rec(quote=_quote()), NOW)
    assert out["price"] == 105.0 and out["price_date"] == "2026-10-08"
    assert out["target_upside_pct"] == 14.3 and out["target_upside_reason"] is None


def test_a_different_consensus_version_never_lends_its_price_to_this_one():
    out = display_price_fields(ITEM, _rec(sid="older", quote=_quote()), NOW)
    assert out["price"] == 100.0 and out["price_date"] == "2026-09-25"


def test_an_older_or_missing_quote_keeps_the_consensus_price():
    assert display_price_fields(ITEM, _rec(quote=_quote(at="2026-09-01T14:30:00+00:00")), NOW)["price"] == 100.0
    assert display_price_fields(ITEM, _rec(), NOW)["price"] == 100.0
    assert display_price_fields(ITEM, None, NOW)["price"] == 100.0


def test_the_split_basis_and_stale_rules_still_apply_to_the_option_page_quote():
    out = display_price_fields(ITEM, _rec(quote=_quote(mismatch=True)), NOW)
    assert out["price"] == 105.0 and out["target_upside_pct"] is None
    assert out["target_upside_reason"] == "split_mismatch"
    stale = display_price_fields(ITEM, _rec(quote={**_quote(), "date": "2026-10-01"}), NOW)
    assert stale["target_upside_reason"] == "price_stale"          # 報價日 10/01 → 今天 10/08 已過 3 個交易日
