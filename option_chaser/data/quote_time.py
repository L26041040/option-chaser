"""行情時間的可靠性判斷（V3.1-T2／#423）。

五種時間不得互相冒充：分析師目標價發布時間、**股票現價時間**、**選擇權報價時間**、資料抓取時間、
分析完成時間。這個模組只負責前面兩種「上游行情時間」要不要採信——

- 股票現價時間：標的現價的時間戳（Yahoo 回應 `quote.regularMarketTime`）。
- 選擇權報價時間：選擇權合約 **bid／ask** 報價的實際時間。**多半沒有**：Yahoo 的選擇權列只有
  `lastTradeDate`（最後**成交**時間，不是報價時間，**絕不使用**）；Cboe 延遲報價檔只有整份檔案的
  `timestamp`（無時區，格式不明，見 `cboe.map_payload`）。沒有可靠的值就是 `None`，畫面顯示
  「選擇權報價時間未知」——不得用股票現價時間、最後成交時間或抓取時間頂替。

**「可靠」的判斷規則**（`reliable_time`）——全部符合才採信，任何一條不符合都回 `None`：

1. 上游有給，且是字串（ISO 8601）或數字（epoch 秒），解析得出來；
2. **帶明確的時區**（ISO 字串必須有 UTC 偏移；沒有時區的字串＝格式不明，不猜是美東還是 UTC）；
3. 不在未來（容許與抓取時間差 `FUTURE_TOLERANCE`，時鐘微小誤差）；
4. 與抓取時間的差距合理：不早於抓取時間 `MAX_AGE` 之前（休市長週末的凍結報價最多約 4 天，
   取 5 天；更舊的視為上游沒有更新、不可信）。

輸出一律是 UTC 的 ISO 8601 字串（秒精度），與 `fetched_at` 同一個格式。
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

FUTURE_TOLERANCE = timedelta(minutes=2)
MAX_AGE = timedelta(days=5)


def _parse(raw) -> datetime | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        if not math.isfinite(raw) or raw <= 0:
            return None
        try:
            return datetime.fromtimestamp(raw, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else None      # 無時區＝格式不明
    return None


def reliable_time(raw, fetched_at: str) -> str | None:
    """見模組 docstring 的四條規則；採信就回 UTC ISO 字串，否則 `None`。"""
    parsed = _parse(raw)
    if parsed is None:
        return None
    try:
        fetched = datetime.fromisoformat(fetched_at)
    except ValueError:
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if parsed > fetched + FUTURE_TOLERANCE:
        return None
    if parsed < fetched - MAX_AGE:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def last_trade_time(raw, fetched_at: str) -> str | None:
    """V3.1-T10（#431）：合約**最後成交**時間——只給「最後成交」欄位使用，永遠不是報價時間。

    規則同 `reliable_time` 的 1–3（解析得出、帶明確時區、不在未來），但**沒有** `MAX_AGE`：
    遠月合約幾個月沒成交是常態，舊的最後成交時間仍是真實資料（照實顯示，不因舊而排除）。"""
    parsed = _parse(raw)
    if parsed is None:
        return None
    try:
        fetched = datetime.fromisoformat(fetched_at)
    except ValueError:
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if parsed > fetched + FUTURE_TOLERANCE:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
