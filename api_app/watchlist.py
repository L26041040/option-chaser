"""機會頁「我的關注」（V3-02／#411）的契約與純函式。

與 `opportunity_search` 的自訂清單是**兩個不同功能**（#411 規格修訂）：
自訂清單決定「搜尋母體」，關注清單是使用者自己想追的股票——不受共識門檻
限制、不改名也不搬移舊清單。兩份可以有相同股票，各自新增、移除。

存放：`DataSourceSettings.opportunity_watch`，每筆 `{"symbol", "added_at"}`，
依加入順序。全站的關注股票（只算目前權限為 SU／SA 的 owner）併入分析師資料
的每日更新範圍（`consensus_cache.refresh_universe()`）。
"""
from __future__ import annotations

from typing import Iterable, Sequence

from option_chaser.symbols import canonical_symbol

from . import search_universe, sp500_constituents

# 每人上限（#411 規格修訂：暫採 30 檔）。
PER_OWNER_CAP = 30
# 建議清單最多回幾筆。
SUGGEST_LIMIT = 8

NAMES: dict[str, str] = dict(sp500_constituents.CONSTITUENTS)


class WatchlistError(ValueError):
    """新增被拒：`code` 給前端分辨，`message` 直接顯示。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def normalize(symbol: object) -> str:
    """去空白、轉大寫、股份類別統一成點寫法（`brk/b`、`BRK-B` → `BRK.B`）；
    格式不對丟 `WatchlistError("invalid_symbol")`。"""
    if not isinstance(symbol, str):
        raise WatchlistError("invalid_symbol", "請輸入股票代碼")
    canonical = canonical_symbol(symbol.strip().upper().replace("/", "."))
    if not search_universe.is_valid_ticker(canonical):
        raise WatchlistError("invalid_symbol",
                             f"「{symbol.strip()}」不是有效的美股代碼")
    return canonical


def symbols(items: Iterable[dict] | None) -> list[str]:
    return [i["symbol"] for i in items or () if i.get("symbol")]


def add(items: Sequence[dict] | None, symbol: str, now_iso: str) -> tuple[list, bool]:
    """回傳 (新清單, 是否真的新增)。已經在清單裡就原樣回傳（冪等）；超過每人
    上限丟 `WatchlistError("owner_cap")`。`symbol` 必須已 `normalize()`。"""
    current = list(items or ())
    if symbol in symbols(current):
        return current, False
    if len(current) >= PER_OWNER_CAP:
        raise WatchlistError("owner_cap",
                             f"「我的關注」最多 {PER_OWNER_CAP} 檔，請先移除一些再加入")
    return [*current, {"symbol": symbol, "added_at": now_iso}], True


def remove(items: Sequence[dict] | None, symbol: str) -> tuple[list, bool]:
    current = list(items or ())
    kept = [i for i in current if i.get("symbol") != symbol]
    return kept, len(kept) != len(current)


def suggest(query: str, limit: int = SUGGEST_LIMIT) -> list[dict]:
    """輸入時的建議：S&P 500 成分股以代號或公司名稱比對（代號開頭優先，再來
    名稱開頭，再來名稱包含）。其他美股不在名單裡，直接用代號加入。"""
    q = (query or "").strip().upper()
    if not q:
        return []
    by_symbol, by_name_start, by_name_in = [], [], []
    for symbol, name in sp500_constituents.CONSTITUENTS:
        upper = name.upper()
        if symbol.startswith(q) or symbol.replace(".", "-").startswith(q):
            by_symbol.append((symbol, name))
        elif upper.startswith(q):
            by_name_start.append((symbol, name))
        elif q in upper:
            by_name_in.append((symbol, name))
    by_symbol.sort(key=lambda p: (len(p[0]), p[0]))
    ranked = [*by_symbol, *by_name_start, *by_name_in][:limit]
    return [{"symbol": s, "name": n, "in_sp500": True} for s, n in ranked]
