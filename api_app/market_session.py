"""美股常規交易時段與「結果屬於哪個時段」的純函式（V3.1-T2／#423）。

**只看時鐘與選擇權報價時間**：

- `market_open(now)`：現在（美東）是不是常規交易時段——**只看時鐘**，不是資料時間。
  平日 09:30 ≤ 時間 < 16:00（開盤那一刻算開、收盤那一刻算收）。EST／EDT 由 `zoneinfo` 處理。
- `recency(option_quote_time, now)`：一份結果相對「最近一個常規時段」的標示，**只依選擇權報價
  時間**；不得改用股票現價時間、最後成交時間或抓取時間代替（呼叫端只傳選擇權報價時間）。

**不維護美股假日表**（沿用 `consensus_cache.trading_day()` 的既有決定）：假日以平日近似。
後果只是標示——假日當天會多標成「資料時間較舊」或「上次有效結果」，不觸發任何動作。

標示（`recency` 的 `kind`）：

| kind | 意義 | 畫面 |
|---|---|---|
| `latest_session` | 市場開著，且報價屬於**目前這個**常規時段 | 不加註（報價時間照實顯示） |
| `last_valid` | 報價屬於最近一個常規時段，但現在休市（週末、假日、盤前盤後、美東跨日後到開盤前） | 「上次有效結果（選擇權報價時間…）」 |
| `older` | 報價時間已知，且早於最近一個常規時段 | 「資料時間較舊（選擇權報價時間…）」 |
| `unknown` | 選擇權報價時間未知（目前 Yahoo 直連與 Cboe 多半如此） | 「上次抓取結果（選擇權報價時間未知）」＋抓取時間；不宣稱最新、也不宣稱屬於最近時段 |

美東日期跨日不會讓前一個交易日仍屬最近時段的結果變成「較舊」或失效：美東 00:00 到開盤前，
最近一個時段仍是前一個平日的那一場，結果標「上次有效結果」，沒有任何刷新動作。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)

LATEST_SESSION = "latest_session"
LAST_VALID = "last_valid"
OLDER = "older"
UNKNOWN = "unknown"


def _aware(now: datetime) -> datetime:
    return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def _is_weekday(d: date) -> bool:
    return d.weekday() < 5


def session_bounds(day: date) -> tuple[datetime, datetime]:
    """該美東日期常規時段的 [開, 收]（UTC，tz-aware）。"""
    start = datetime.combine(day, OPEN, tzinfo=NEW_YORK)
    end = datetime.combine(day, CLOSE, tzinfo=NEW_YORK)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def market_open(now: datetime) -> bool:
    """現在是不是常規交易時段（只看時鐘；假日以平日近似）。"""
    local = _aware(now).astimezone(NEW_YORK)
    return _is_weekday(local.date()) and OPEN <= local.time() < CLOSE


def most_recent_session(now: datetime) -> tuple[datetime, datetime]:
    """最近一個**已開始**的常規時段 [開, 收]（UTC）：今天是平日且已過開盤＝今天這一場
    （進行中或已收盤），否則往前找最近的平日。"""
    local = _aware(now).astimezone(NEW_YORK)
    day = local.date()
    if not (_is_weekday(day) and local.time() >= OPEN):
        day -= timedelta(days=1)
        while not _is_weekday(day):
            day -= timedelta(days=1)
    return session_bounds(day)


def recency(option_quote_time: str | None, now: datetime) -> dict:
    """結果相對最近一個常規時段的標示，只依選擇權報價時間（見模組 docstring 的表）。
    回傳 `{"kind": ..., "market_open": bool}`。"""
    is_open = market_open(now)
    if not option_quote_time:
        return {"kind": UNKNOWN, "market_open": is_open}
    try:
        quoted = datetime.fromisoformat(option_quote_time.replace("Z", "+00:00"))
    except ValueError:
        return {"kind": UNKNOWN, "market_open": is_open}
    if quoted.tzinfo is None:
        return {"kind": UNKNOWN, "market_open": is_open}        # 無時區＝格式不明，不猜
    start, end = most_recent_session(now)
    if not (start <= quoted <= end):
        return {"kind": OLDER, "market_open": is_open}
    return {"kind": LATEST_SESSION if is_open else LAST_VALID, "market_open": is_open}
