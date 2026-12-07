"""V3.1-T6（#426）：合成的 Yahoo v7 選擇權頁面（假 transport，零網路）。

`SyntheticYahoo` 依 URL 回放：第一頁（沒有 `date=`）回 `expirationDates` 與**最近一個**到期日的
合約，其餘到期日各一頁（`?date=<epoch>`）——與真實 Yahoo 相同的形狀，所以抓取請求數可以數。
報價是決定性的近似 Black-Scholes 形狀（只求引擎吃得下、各到期日有差異），不是真實行情。

`amd_shape_expiries()` 是研究量測裡 AMD 的到期日分佈形狀：23 個到期日（近月週選、每月、季、
LEAPS），第一個在資料日之後不久，最後一個到 2029-06。
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from option_chaser.data.yahoo_analyst import HttpResponse

DAY = date(2026, 9, 28)        # tests/conftest.py 凍結的 ny_today()


def _epoch(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    first_friday = first + timedelta(days=(4 - first.weekday()) % 7)
    return first_friday + timedelta(days=14)


def amd_shape_expiries() -> list[date]:
    """23 個到期日：6 個週選、2026-10～2027-12 的每月第三個星期五（15 個）＋三個 LEAPS。"""
    weekly = [DAY + timedelta(days=(4 - DAY.weekday()) % 7 + 7 * i) for i in range(6)]
    monthly = []
    year, month = 2026, 10
    while (year, month) <= (2027, 12):
        monthly.append(_third_friday(year, month))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    leaps = [date(2028, 1, 21), date(2028, 6, 16), date(2028, 12, 15)]
    out = sorted(set(weekly + monthly + leaps))
    assert len(out) == 23, len(out)
    return out


def _price(spot: float, strike: float, years: float, is_call: bool) -> float:
    sigma = 0.35
    width = spot * sigma * math.sqrt(max(years, 1 / 365))
    d = (strike - spot) / width
    time_value = spot * 0.4 * sigma * math.sqrt(max(years, 1 / 365)) * math.exp(-0.5 * d * d)
    intrinsic = max(spot - strike, 0.0) if is_call else max(strike - spot, 0.0)
    return max(intrinsic + time_value, 0.05)


def _rows(spot: float, expiry: date, symbol: str, is_call: bool,
          each_side: int = 8) -> list[dict]:
    years = max((expiry - DAY).days, 1) / 365
    rows = []
    for i in range(-each_side, each_side + 1):
        strike = round(spot * (1 + 0.4 / each_side * i), 2)
        mid = _price(spot, strike, years, is_call)
        rows.append({
            "contractSymbol": f"{symbol}{expiry:%y%m%d}{'C' if is_call else 'P'}{int(strike * 1000):08d}",
            "strike": strike, "bid": round(mid * 0.97, 2), "ask": round(mid * 1.03, 2),
            "lastPrice": round(mid, 2), "volume": 10 + abs(i), "openInterest": 100 + 10 * abs(i),
            "impliedVolatility": 0.35 + 0.01 * abs(i)})
    return rows


class SyntheticYahoo:
    """假 transport：`.option_calls` 是送出的選擇權頁面請求（URL），`.dates_requested`
    是其中帶 `date=` 的到期日 epoch。`status_by_date`：指定某個 `date=`（第一頁用 None）回非 200。"""

    def __init__(self, expiries: list[date] | None = None, *, spot: float = 100.0,
                 status_by_date: dict | None = None, strikes_each_side: int = 8):
        self.strikes_each_side = strikes_each_side
        self.expiries = sorted(expiries if expiries is not None else amd_shape_expiries())
        self.spot = spot
        self.status_by_date = {(None if k is None else int(k)): v
                               for k, v in (status_by_date or {}).items()}
        self.calls: list[str] = []

    @property
    def option_calls(self) -> list[str]:
        return [u for u in self.calls if "/v7/finance/options/" in u]

    @property
    def dates_requested(self) -> list[int]:
        out = []
        for u in self.option_calls:
            q = parse_qs(urlsplit(u).query).get("date")
            if q:
                out.append(int(q[0]))
        return out

    def get(self, url: str) -> HttpResponse:
        self.calls.append(url)
        if "getcrumb" in url:
            return HttpResponse(200, "crumbXYZ", {})
        if "fc.yahoo.com" in url:
            return HttpResponse(404, "", {})
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        symbol = parts.path.rstrip("/").split("/")[-1]
        date_q = query.get("date", [None])[0]
        key = None if date_q is None else int(date_q)
        if key in self.status_by_date:
            status, headers = self.status_by_date[key]
            return HttpResponse(status, '{"finance":{"error":{}}}', headers)
        epochs = [_epoch(d) for d in self.expiries]
        wanted = self.expiries[0] if date_q is None else next(
            (d for d in self.expiries if _epoch(d) == int(date_q)), None)
        if wanted is None:
            return HttpResponse(404, '{"finance":{"result":null}}', {})
        body = {"optionChain": {"result": [{
            "underlyingSymbol": symbol, "expirationDates": epochs,
            "quote": {"regularMarketPrice": self.spot},
            "options": [{"expirationDate": _epoch(wanted),
                         "calls": _rows(self.spot, wanted, symbol, True, self.strikes_each_side),
                         "puts": _rows(self.spot, wanted, symbol, False, self.strikes_each_side)}]}],
            "error": None}}
        return HttpResponse(200, json.dumps(body), {})
