"""掃描紀錄生命週期（DB-04／#472，PRE-RELEASE-DB-FIX）：`scan_runs`／`scan_items` 的保留與清理。

`scan_runs` 的建表說明寫「保留 180 天」，`Storage.purge_scan_runs()` 也存在，卻**從來沒有任何呼叫端**——每次全量掃描留下一個
`scan_runs` 加約 500 列 `scan_items`（約 0.38 MB，回報#188 實測）。這裡把它接上既有的每日維護排程
（`/api/cron/cleanup-abandoned-owners`，沒有新增排程或服務）。

**保留規則**
- 已結束（`complete`／`partial`／`abandoned`）的掃描，結束時間（`finished_at`，沒有就 `updated_at`／`started_at`）滿 `retention_days`
  （預設 180 天，下限 30）才清，連同它的 `scan_items`，同一個交易。
- **永遠保留**：①未完成的掃描（`running`／`interrupted`／`running_v2`／`interrupted_v2`——含等待額度、等待限流、手動暫停、
  異常中斷、背景任務停滯，它們隨時可以續跑）；②最近一次已發布的掃描（排行榜頂端的「完整結果／部分結果」標示讀它）。
- 判斷與刪除在同一個交易裡完成（刪除時再確認一次狀態），已結束的掃描不會再回到未完成，所以和背景任務的續跑／喚醒沒有競態；
  喚醒訊息指到已被清掉的掃描時是無害的 no-op（`closed`）。冪等。

**模式**（環境變數 `SCAN_RECORD_PRUNE`）：`off`／`dry_run`（**預設**：只盤點並記錄「會清幾個掃描、幾列、多少容量」）／`delete`（Owner 看過
dry-run 之後才設）。每次非 `off` 的執行寫一列 `maintenance_runs`（`job = scan_record_purge`）。保留天數 `SCAN_RECORD_RETENTION_DAYS`。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Mapping

from .storage import Storage

JOB = "scan_record_purge"
MODES = ("off", "dry_run", "delete")
DEFAULT_MODE = "dry_run"
DEFAULT_RETENTION_DAYS = 180
MIN_RETENTION_DAYS = 30
RUN_RECORD_RETENTION_DAYS = 400


@dataclass(frozen=True)
class ScanPrunePolicy:
    mode: str = DEFAULT_MODE
    retention_days: int = DEFAULT_RETENTION_DAYS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ScanPrunePolicy":
        import os
        env = os.environ if env is None else env
        mode = (env.get("SCAN_RECORD_PRUNE") or "").strip().lower()
        if mode not in MODES:
            mode = DEFAULT_MODE                 # 打錯字不會變成「刪除」，也不會悄悄關掉
        try:
            days = int((env.get("SCAN_RECORD_RETENTION_DAYS") or "").strip())
        except ValueError:
            days = DEFAULT_RETENTION_DAYS
        return cls(mode=mode, retention_days=days if days >= MIN_RETENTION_DAYS else DEFAULT_RETENTION_DAYS)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def run(storage: Storage, *, now: datetime, policy: ScanPrunePolicy | None = None,
        dry_run: bool | None = None, trigger: str = "cron", record: bool = True) -> dict:
    """盤點、（視模式）清理、記錄。`dry_run=True` 強制只盤點；`None`＝依 `policy.mode`。`mode == "off"` 什麼都不做、不寫紀錄。"""
    policy = policy or ScanPrunePolicy.from_env()
    if policy.mode == "off":
        return {"mode": "off"}
    cutoff = _iso(now - timedelta(days=policy.retention_days))
    will_delete = policy.mode == "delete" and dry_run is not True
    # 先只盤點（dry-run 的數字）；要刪時才在 storage 的同一個交易裡再算一次並刪除。
    plan = storage.purge_scan_runs(cutoff, dry_run=True)
    done = storage.purge_scan_runs(cutoff) if will_delete and plan["scans"] else \
        {"scans": 0, "items": 0, "bytes": 0}
    report = {
        "mode": "delete" if will_delete else "dry_run", "configured_mode": policy.mode, "trigger": trigger,
        "retention_days": policy.retention_days, "cutoff": cutoff,
        "deletable_scans": plan["scans"], "deletable_items": plan["items"], "deletable_bytes": plan["bytes"],
        "protected_open": plan["protected_open"], "protected_latest_published": plan["protected_latest"],
        "deleted_scans": done["scans"], "deleted_items": done["items"], "deleted_bytes": done["bytes"],
    }
    if record:
        finished = datetime.now(timezone.utc)
        storage.record_maintenance_run(run_id=uuid.uuid4().hex, job=JOB, mode=report["mode"],
                                       started_at=_iso(now), finished_at=_iso(max(finished, now)), report=report)
        storage.purge_maintenance_runs(before=_iso(now - timedelta(days=RUN_RECORD_RETENTION_DAYS)))
    return report
