"""分析師資料自動更新的排程判斷（V3.5-PERF-02／#481，Owner 裁決 D3）。

只有「**什麼時候該更新**」這一個純函式與設定值解析——**沒有接上任何排程**。Owner 裁決：預設候選每月一次、
保留每週一次／每月一次／關閉與手動更新；**未經 Owner 最終採認，不啟用 Production 的自動排程**。所以這裡的
預設是 `off`（關閉），Production 不會因為部署這個檔案而多出任何自動更新。

接線（尚未做，等 Owner 採認頻率與機制）：既有的 `scan-watchdog` 排程（每天 2 次）檢查 `due()`，到期且沒有
未完成的掃描時，用系統身分開一個 `mode=analyst` 的掃描，之後完全沿用 V3.4 的 Queue 背景續跑、預算、冷卻與
有上限的重試。見 `docs/research/v35-analyst-auto-update-feasibility.md`。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Mapping

OFF, WEEKLY, MONTHLY = "off", "weekly", "monthly"
FREQUENCIES = (OFF, WEEKLY, MONTHLY)
DEFAULT = OFF                      # D3：未採認前不啟用；採認後由 Owner 決定預設值
_INTERVAL = {WEEKLY: timedelta(days=7), MONTHLY: timedelta(days=30)}
ENV_NAME = "ANALYST_AUTO_UPDATE"


def normalize(value: object) -> str:
    """讀不懂的值一律當關閉——打錯字不會變成意外開啟的自動更新。"""
    text = str(value).strip().lower() if value is not None else ""
    return text if text in FREQUENCIES else DEFAULT


def from_env(env: Mapping[str, str] | None = None) -> str:
    return normalize((os.environ if env is None else env).get(ENV_NAME))


def due(frequency: object, last_success_at: datetime | None, now: datetime) -> bool:
    """該不該排一次分析師資料更新。關閉＝永遠 False；從沒成功更新過＝True（由初始化流程處理，這裡不重複判斷
    範圍）；否則距離上次**成功**更新滿一個週期（每週 7 天、每月 30 天）才到期。失敗的嘗試不算成功、不重設計時。"""
    freq = normalize(frequency)
    if freq == OFF:
        return False
    if last_success_at is None:
        return True
    last = last_success_at if last_success_at.tzinfo else last_success_at.replace(tzinfo=timezone.utc)
    return now - last >= _INTERVAL[freq]


def next_due_at(frequency: object, last_success_at: datetime | None) -> datetime | None:
    """畫面顯示「下次預計更新」用；關閉或從沒成功過＝`None`。"""
    freq = normalize(frequency)
    if freq == OFF or last_success_at is None:
        return None
    last = last_success_at if last_success_at.tzinfo else last_success_at.replace(tzinfo=timezone.utc)
    return last + _INTERVAL[freq]
