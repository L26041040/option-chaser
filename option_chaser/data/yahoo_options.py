"""Yahoo 直連選擇權鏈 adapter（OPTION-CHASER-PRODUCTION-DELIVERY-001）。只用 stdlib。

為什麼需要：Cboe 延遲報價（`cboe.py`）從部分網路（含本沙箱）被 Cloudflare
擋下（307 → cdn-api.cboe.com → 403），而 yfinance 帶 pandas／numpy，Vercel
serverless 不裝（`yf.available()` 為假）——production 原本的 Cboe → yfinance
降級鏈在 Cboe 被擋時等於沒有備援。這個 adapter 直接打 yfinance 背後用的同一個
公開端點，不需要任何新依賴：

    https://query2.finance.yahoo.com/v7/finance/options/{SYMBOL}

第一次呼叫回 `expirationDates`（全部到期日）、最近一個到期日的 chain，以及
`quote.regularMarketPrice`（現價）；其餘每個到期日各打一次 `?date=<epoch>`。
一次完整抓取的請求數＝(cookie＋crumb，同一個 client 只在第一次或 crumb 過期時)
＋到期日數量。

存取方式沿用 `yahoo_analyst.YahooClient` 的 cookie＋crumb 流程（crumb 401 時
重取一次、錯誤訊息不帶底層例外原文，#345 B-3）。**不使用**代理、代理池、
反機器人繞過或付費服務；被擋就照實回報 `FetchError`，交給呼叫端的降級鏈。

欄位對應與 `yf.py` 的 `map_rows` 完全相同（直接共用它，只把 `source` 換成
`"yahoo"`）：到期日字串比照 yfinance，取 epoch 的 **UTC 日期**；缺值／NaN 一律
`None`（volume／open_interest 比照 `map_rows` 記 0）。個別壞掉的列跳過；
沒有現價或一張合約都沒有時丟 `FetchError`。任何一個到期日的頁面抓取失敗，整次
抓取就失敗（不交出缺到期日的殘缺 chain，讓降級鏈試下一個來源）。

V3.1-T6（#426）：**兩段式（精簡）抓取**。引擎只會用「六點規則」從鏈上選中的至多五個
到期日（`service._scoped_to_selected_expiries`），其餘到期日的合約抓了也不會被用到
（研究實測 63% 的經過時間是等這些網路請求）。呼叫端給 `anchors`（要分析的目標月份
的日曆錨點）時：第一個請求照舊取得 `expirationDates`＋最近一個到期日的合約，然後用
**同一條規則、同一個資料日**算出需要的到期日，只抓這些——每檔請求數 ≤ 1 ＋ 選中的
到期日數（`needed_epochs`）。不給 `anchors` 就是原本的完整抓取（切回完整抓取的開關）。
"""
from __future__ import annotations

import dataclasses
import json
import math
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Callable, Iterable, Sequence
from urllib.parse import quote

from ..models import ChainSnapshot, FetchError, RateLimitedError
from ..symbols import canonical_symbol, yahoo_symbol
from ..timeframe import select_expiries, tradable_expiries
from .quote_time import reliable_time
from .snapshot import snapshot_today
from .yahoo_analyst import Transport, YahooClient, YahooError, parse_chart
from .yf import map_rows

SOURCE = "yahoo"
OPTIONS_URL = "https://query2.finance.yahoo.com/v7/finance/options/{symbol}"
_NOT_FOUND = "Yahoo 沒有這個 symbol 的選擇權資料"


@dataclass(frozen=True)
class OptionsPage:
    """一次 v7 options 回應解析後的結果。"""

    spot: float | None                      # quote.regularMarketPrice
    expiration_dates: tuple[int, ...]       # 全部到期日 epoch
    rows: dict[int, list[dict]]             # 到期日 epoch → yfinance 形狀的列
    # V3.1-T2（#423）：quote.regularMarketTime——**股票**現價的時間戳（epoch 秒），不是選擇權
    # 報價時間。選擇權列的 `lastTradeDate` 是最後成交時間，同樣不是報價時間：V3.1-T10（#431）起
    # 只存進每張合約的 `last_trade_time`，當「最後成交」顯示，不參與任何報價時間。
    spot_time: int | None = None


def expiry_string(epoch: int) -> str:
    """到期日 epoch → "YYYY-MM-DD"：與 yfinance 產生 `Ticker.options` 字串的方式
    相同（UTC 日期；Yahoo 的到期日 epoch 是當天 UTC 零時）。"""
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).date().isoformat()


# V3.1-T6（#426）：同一個 client 連續兩個選擇權頁面請求之間至少隔這麼久（秒）。
# 研究在約 3 分鐘內送出 149 個頁面請求後被 Yahoo 限流；請求數砍半之後，再把節奏放
# 平緩一點。分析師資料抓取的 1 秒間隔是另一條路徑，不在這裡也不動。
PAGE_INTERVAL_SECONDS = 0.1


def needed_epochs(expiration_dates: Sequence[int], anchors: Iterable[date],
                  today: date, *, baseline_only: bool = False) -> tuple[int, ...]:
    """六點規則在這張鏈上選中的到期日（epoch，由早到晚）——所有 `anchors`（每個要分析的
    目標月份各一個日曆錨點）選中的聯集。

    與引擎**同一個函式、同一個資料日**：`tradable_expiries`（只留晚於資料日者）→
    `select_expiries`（baseline 與前後各二，至多五個）。因此精簡抓取回來的合約，正好是
    引擎之後會留下來窮舉的那些；沒有任何可交易的到期日時回空（引擎會走既有的零合約
    分支）。

    `baseline_only`（V3.1-T11，#432）：只要每個錨點的基準到期日（機會的「只分析基準期」）。"""
    by_string = {expiry_string(e): e for e in expiration_dates}
    tradable = tradable_expiries(by_string, today)
    if not tradable:
        return ()
    chosen: set[str] = set()
    for anchor in anchors:
        sel = select_expiries(tradable, anchor)
        chosen.update((sel.baseline,) if baseline_only else sel.expiries)
    return tuple(by_string[s] for s in sorted(chosen))


def _finite_positive(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def _epoch(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return int(value)


def _row(raw, option_type: str, expiry: str) -> dict | None:
    """一列 → yfinance 形狀的 dict（交給 `map_rows`）；缺代號或履約價壞掉的列
    回 None（跳過，不讓整頁失敗）。"""
    if not isinstance(raw, dict):
        return None
    symbol = raw.get("contractSymbol")
    strike = _finite_positive(raw.get("strike"))
    if not isinstance(symbol, str) or not symbol.strip() or strike is None:
        return None
    return {"contractSymbol": symbol.strip(), "option_type": option_type,
            "strike": strike, "expiry": expiry,
            "bid": raw.get("bid"), "ask": raw.get("ask"),
            "lastPrice": raw.get("lastPrice"), "volume": raw.get("volume"),
            "openInterest": raw.get("openInterest"),
            "impliedVolatility": raw.get("impliedVolatility"),
            # V3.1-T10（#431）：最後成交時間（epoch 秒，不是報價時間）與合約規格。
            "lastTradeDate": raw.get("lastTradeDate"),
            "contractSize": raw.get("contractSize")}


def parse_options_page(body: str) -> OptionsPage:
    """v7 options 回應 → `OptionsPage`。整體結構不對時丟 `YahooError`；個別壞掉
    的列（或缺到期日的區塊）跳過。"""
    try:
        doc = json.loads(body)
        result = (doc.get("optionChain") or {}).get("result")
    except (ValueError, AttributeError) as e:
        raise YahooError("選擇權回應格式無法解析（不是預期的 JSON）") from e
    if not result or not isinstance(result[0], dict):
        raise YahooError(_NOT_FOUND)
    entry = result[0]
    quote_ = entry.get("quote") if isinstance(entry.get("quote"), dict) else {}
    dates = tuple(e for e in (_epoch(x) for x in entry.get("expirationDates") or ())
                  if e is not None)
    rows: dict[int, list[dict]] = {}
    for block in entry.get("options") or ():
        if not isinstance(block, dict):
            continue
        epoch = _epoch(block.get("expirationDate"))
        if epoch is None:
            continue
        expiry = expiry_string(epoch)
        out = rows.setdefault(epoch, [])
        for side, option_type in (("calls", "call"), ("puts", "put")):
            for raw in block.get(side) or ():
                r = _row(raw, option_type, expiry)
                if r is not None:
                    out.append(r)
    return OptionsPage(_finite_positive(quote_.get("regularMarketPrice")), dates, rows,
                       spot_time=_epoch(quote_.get("regularMarketTime")))


class YahooOptionsClient:
    """一個標的的 chain：第一頁＋需要的到期日各一頁（完整抓取時是全部到期日）。"""

    def __init__(self, transport: Transport | None = None, *,
                 client: YahooClient | None = None,
                 min_interval: float = PAGE_INTERVAL_SECONDS,
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic):
        self._client = client or YahooClient(transport)
        self._min_interval = min_interval
        self._sleep = sleep
        self._monotonic = monotonic
        self._pace_lock = threading.Lock()
        self._last_page_at: float | None = None

    def _pace(self) -> None:
        """同一個 client 的頁面請求之間至少隔 `min_interval`（跨執行緒共用，持鎖等待）。"""
        if self._min_interval <= 0:
            return
        with self._pace_lock:
            if self._last_page_at is not None:
                wait = self._last_page_at + self._min_interval - self._monotonic()
                if wait > 0:
                    self._sleep(wait)
            self._last_page_at = self._monotonic()

    def _page(self, symbol: str, epoch: int | None) -> OptionsPage:
        # 股權類別：Yahoo 只認 `BRK-B`（`BRK.B` 回 404），見 `option_chaser.symbols`。
        url = OPTIONS_URL.format(symbol=quote(yahoo_symbol(symbol))) + (
            f"?date={epoch}" if epoch is not None else "")
        self._pace()
        return parse_options_page(self._client.get_with_crumb(
            url, "選擇權資料", not_found=_NOT_FOUND))

    def fetch_chain(self, symbol: str, *,
                    now: Callable[[], datetime] | None = None,
                    anchors: Iterable[date] | None = None,
                    baseline_only: bool = False) -> ChainSnapshot:
        """`anchors`：要分析的目標月份的日曆錨點（空或 None＝完整抓取）。給了就走兩段式：
        只抓六點規則選中的到期日（`needed_epochs`）。快照的 `fetched_at` 在兩段式下取自
        第一個請求之後（現價也出自那一頁），選到期日用的資料日與快照上記的是同一個。"""
        symbol = canonical_symbol(symbol)   # 快照掛 canonical 代號（#404）
        clock = now or (lambda: datetime.now(timezone.utc))
        anchor_list = tuple(anchors) if anchors else ()
        fetched_at: str | None = None
        try:
            first = self._page(symbol, None)
            rows = dict(first.rows)
            epochs: Sequence[int] = first.expiration_dates
            if anchor_list:
                fetched_at = clock().isoformat(timespec="seconds")
                epochs = needed_epochs(first.expiration_dates, anchor_list,
                                       snapshot_today(fetched_at), baseline_only=baseline_only)
            for epoch in epochs:
                if epoch not in rows:
                    rows[epoch] = self._page(symbol, epoch).rows.get(epoch, [])
        except YahooError as e:
            if e.rate_limited:
                # `RateLimitedError` 讓 API 層的 `_vendor_attempt` 記到 429 指標
                raise RateLimitedError(f"Yahoo 選擇權限流（{symbol}）：{e}",
                                       retry_after_seconds=e.retry_after) from e
            raise FetchError(f"Yahoo 選擇權抓取失敗（{symbol}）：{e}") from e
        flat = [r for epoch in sorted(rows) for r in rows[epoch]]
        if first.spot is None or not flat:
            raise FetchError(f"Yahoo 選擇權回傳資料不足（{symbol}）：無現價或無合約")
        if fetched_at is None:
            fetched_at = clock().isoformat(timespec="seconds")
        snap = map_rows(symbol, first.spot, fetched_at, flat, source=SOURCE)
        # 股票現價時間（Yahoo `quote.regularMarketTime`）；選擇權報價時間：Yahoo 的選擇權列
        # 沒有 bid／ask 的時間戳（只有最後成交時間 `lastTradeDate`，不是報價時間），所以
        # 一律 None——不拿股票現價時間或最後成交時間頂替。
        return dataclasses.replace(
            snap, spot_as_of=reliable_time(first.spot_time, fetched_at))


# 同一個 serverless instance 內共用 cookie＋crumb（warm 呼叫省掉 2 個請求）。
_shared: YahooOptionsClient | None = None
_shared_lock = threading.Lock()


def _shared_client() -> YahooOptionsClient:
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = YahooOptionsClient()
        return _shared


def fetch_chain(symbol: str, *, anchors: Iterable[date] | None = None,
                baseline_only: bool = False) -> ChainSnapshot:
    """預設抓鏈降級鏈（`service.fetch_chain`／API `_default_fetch`）用的入口。
    `anchors`：見 `YahooOptionsClient.fetch_chain`（精簡抓取）；不給＝完整抓取。
    `baseline_only`（#432）：只抓基準到期日——正常情況每檔 2 次主要請求（第一頁＋基準期；
    基準期就是第一頁那期時只有 1 次），cookie／crumb 認證請求另計。"""
    if baseline_only and anchors:
        return _shared_client().fetch_chain(symbol, anchors=anchors, baseline_only=True)
    return _shared_client().fetch_chain(symbol, anchors=anchors)


# V3.5（#481 D6）：分割偵測用的小型查詢——只有「現價相對共識時的股價跳動疑似分割」時才發出（平常 0 個請求）。
# 一年期月線＋分割事件（回應約 2 KB）；回 `(生效日, 比例)`，由呼叫端換成 `SplitEvent`。
RECENT_SPLITS_URL = ("https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
                     "?range=1y&interval=1mo&events=splits")


def fetch_recent_splits(symbol: str) -> tuple[tuple[date, "Decimal"], ...]:
    """同一個 instance 共用的 cookie＋crumb client（與選擇權抓取同一個）。失敗丟 `FetchError`，呼叫端把
    「無法確認」當作沒有證據，不假裝沒有分割。"""
    client = _shared_client()._client
    try:
        body = client.get_with_crumb(
            RECENT_SPLITS_URL.format(symbol=quote(yahoo_symbol(canonical_symbol(symbol)))), "分割日曆")
        splits, _closes = parse_chart(body)
    except YahooError as e:
        raise FetchError(f"Yahoo 分割日曆查詢失敗（{symbol}）：{e}") from e
    return tuple((s.effective_on, s.ratio) for s in splits)
