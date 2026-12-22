"""分析師資料自動更新（V3.5-PERF-02／#481，Owner 裁決 D3＋DATA-OPTIMIZATION-IMPLEMENTATION-001 §1）。

設定值解析與「什麼時候該更新」的純函式。接線在 `api_app/main.py`：既有的 `scan-watchdog` 排程（每天 2 次）
檢查 `due()`，到期且沒有未完成的掃描時，用系統身分開一個 `mode=analyst` 的掃描，之後完全沿用 V3.4 的
Queue 背景續跑、預算、冷卻與有上限的重試。**不新增任何排程項目。**

兩個彼此獨立的開關：
- **頻率**（每週／每月／關閉）存在全站設定（`system_settings`），Super Admin 可改，預設**每月一次**（Owner 採認）；
- **啟用**靠環境變數 `ANALYST_AUTO_UPDATE`（`on`／`1`／`true`／`yes`）。沒設＝不啟用：正式環境要另行授權才會
  自動更新，部署這份程式本身不會讓它跑起來。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Mapping

OFF, WEEKLY, MONTHLY = "off", "weekly", "monthly"
FREQUENCIES = (WEEKLY, MONTHLY, OFF)
DEFAULT = MONTHLY                                   # Owner 採認：每月一次
LABELS = {WEEKLY: "每週一次", MONTHLY: "每月一次", OFF: "關閉"}
_INTERVAL = {WEEKLY: timedelta(days=7), MONTHLY: timedelta(days=30)}

ENV_NAME = "ANALYST_AUTO_UPDATE"                    # 啟用開關（不是頻率）
_ENABLED_VALUES = {"on", "1", "true", "yes"}
SETTING_KEY = "analyst_auto_update"                 # system_settings：{"frequency": …}
STATE_KEY = "analyst_auto_update_state"             # system_settings：{"last_success_at", "last_attempt_at", "scan_id"}
SYSTEM_OWNER = "system:analyst-auto-update"         # 系統自己開的掃描掛在這個身分下（不是任何使用者）
MIN_RETRY_GAP = timedelta(hours=24)                 # 上一次自動嘗試之後至少等這麼久（不成功也不連續重開）
SUCCESS_SHARE = 0.9                                 # 一輪分析師更新至少這麼多檔成功，才算「更新過」


def enabled(env: Mapping[str, str] | None = None) -> bool:
    value = (os.environ if env is None else env).get(ENV_NAME)
    return value is not None and str(value).strip().lower() in _ENABLED_VALUES


def normalize(value: object) -> str:
    """讀不懂的值一律當關閉——打錯字不會變成意外開啟的自動更新。"""
    text = str(value).strip().lower() if value is not None else ""
    return text if text in FREQUENCIES else OFF


def frequency_of(setting: Mapping | None) -> str:
    """全站設定 → 生效頻率：從沒設定過＝預設（每月）；設定值讀不懂＝關閉。"""
    if setting is None:
        return DEFAULT
    return normalize(setting.get("frequency"))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def due(frequency: object, last_success_at: datetime | None, now: datetime) -> bool:
    """該不該排一次分析師資料更新。關閉＝永遠 False；從沒成功更新過＝True（由初始化流程處理，這裡不重複判斷
    範圍）；否則距離上次**成功**更新滿一個週期（每週 7 天、每月 30 天）才到期。失敗的嘗試不算成功、不重設計時。"""
    freq = normalize(frequency)
    if freq == OFF:
        return False
    if last_success_at is None:
        return True
    return now - _aware(last_success_at) >= _INTERVAL[freq]


def next_due_at(frequency: object, last_success_at: datetime | None) -> datetime | None:
    """畫面顯示「下次預計更新」用；關閉或從沒成功過＝`None`。"""
    freq = normalize(frequency)
    if freq == OFF or last_success_at is None:
        return None
    return _aware(last_success_at) + _INTERVAL[freq]


def succeeded(total: int, done: int) -> bool:
    """這一輪分析師更新算不算「更新過」：範圍內至少九成成功。全面失敗（例如上游故障）不重設週期。"""
    return total > 0 and done >= SUCCESS_SHARE * total
