"""V3.1-T0（#430）：測試準備「SU 的自訂清單」前提狀態的捷徑。

`PUT /api/settings` 新增自訂代號時會補齊缺少的分析師資料（新增當下的補齊），這是產品
行為、各有專屬測試；其他測試只是需要「母體是這幾檔」當前提，不該因此多出上游請求。
這裡直接寫 storage（與 `tests/test_api_opportunity_consensus.py::_seed_custom_list`
同一種做法），行為與 API 寫入的設定列相同。
"""
from api_app.storage import DataSourceSettings, UsageSetting

_NOW = "2026-09-01T00:00:00+00:00"


def set_custom_universe(client, symbols, *, owner: str = "solo", **extra) -> None:
    """把這位使用者的機會搜尋設定寫成「自訂清單＝`symbols`」（`extra` 併入，例如
    `percentile_max`／`strategies`／`sort`）。保留已存的其他設定。"""
    db = client.app.state.db()
    previous = db.get_settings(owner=owner)
    stored = dict(previous.opportunity_search or {}) if previous else {}
    stored.update({"universe_id": "custom", "custom_symbols": list(symbols), **extra})
    db.save_settings(DataSourceSettings(
        market_data=previous.market_data if previous else UsageSetting(mode="default"),
        historical_iv=previous.historical_iv if previous else UsageSetting(mode="default"),
        updated_at=_NOW, owner_id=owner, opportunity_search=stored,
        opportunity_watch=previous.opportunity_watch if previous else None))


def set_watchlist(client, symbols, *, owner: str = "solo") -> None:
    """直接把「我的關注」寫成 `symbols`（依序加入）。`POST /api/opportunity/watchlist`
    加入當下會補齊缺的分析師資料與選擇權分析（#430，各有專屬測試）；準備前提狀態時
    不該被它改變。"""
    from api_app import watchlist

    db = client.app.state.db()
    previous = db.get_settings(owner=owner)
    items = previous.opportunity_watch if previous else None
    for i, symbol in enumerate(symbols):
        items, _ = watchlist.add(items, symbol, f"2026-09-01T00:00:{i:02d}+00:00")
    db.save_settings(DataSourceSettings(
        market_data=previous.market_data if previous else UsageSetting(mode="default"),
        historical_iv=previous.historical_iv if previous else UsageSetting(mode="default"),
        updated_at=_NOW, owner_id=owner,
        opportunity_search=previous.opportunity_search if previous else None,
        opportunity_watch=items))
