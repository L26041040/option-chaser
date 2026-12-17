"""共識版本修剪（V3.5 FINAL-B5／#463，Owner 裁決只採 P4）——**取代 V3.1「版本永久不修剪」的舊規則**。

每次手動刷新一檔，就在 `consensus_versions`＋`consensus_detail_versions` 永久多一個版本（約 7.1 KB／檔，回報#186 量測）；
每週全掃一次約 +190 MB／年，會吃掉免費儲存額度。這裡只清掉「確認沒有任何引用、而且夠舊」的版本。

**保護規則**（任何一條成立就保留；每個版本只計入第一條成立的原因，優先序如下）
1. `published`：目前已發布的版本（排行榜、歷史走勢所讀的那一版——60 個月序列存在版本本身的 JSON 裡）。
2. `latest_n`：每個 (symbol, 來源) 最新的 N 個版本（預設 3）——含尚未發布的新版本與必要的回滾版本。
3. `scenario_origin`：任何劇本（含封存）的「機會原始推薦」引用的版本（永久保留，#433／#435）。
4. `analysis`：任何目前策略結果（`opportunity_analysis`）所依據的共識版本（歷史分析依據）。
5. `open_scan`：未完成掃描凍結的版本（`scan_runs.frozen_consensus`／`frozen_scope`）——續跑要用。
6. `retention`：計算時間在保留期限內（預設 30 天）。
7. `unparseable`：計算時間讀不懂——不冒險刪。

**安全**：有掃描正在進行（`running`／`running_v2`）時整次不刪（仍照常盤點與記錄）；刪除前在**同一個交易裡**重新盤點引用、
重新確認每一個候選仍然無人引用才刪；`delete_consensus_versions` 冪等；只動版本表（V3 形狀的相容鏡像永遠只有最新值，
V3 回滾不受影響）。**不碰** `consensus_published`／`scenarios`／`opportunity_analysis` 任何一列。

**模式**（環境變數 `CONSENSUS_VERSION_PRUNE`）：`off`（什麼都不做）／`dry_run`（**預設**：盤點並記錄「會刪什麼、省多少」，不刪）／
`delete`（Owner 看過 dry-run 之後才設）。每次非 `off` 的執行都寫一列 `maintenance_runs`。保留期限 `CONSENSUS_VERSION_RETENTION_DAYS`
（預設 30、下限 7）、保留最新版本數 `CONSENSUS_VERSION_KEEP_LATEST`（預設 3、下限 2）。沿用既有每日維護排程
（`/api/cron/cleanup-abandoned-owners` → `data_lifecycle.run_retention`），不新增任何排程或服務。
"""
from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Mapping

from .storage import ConsensusVersionInfo, Storage

JOB = "consensus_version_prune"
MODES = ("off", "dry_run", "delete")
DEFAULT_MODE = "dry_run"
DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 7
DEFAULT_KEEP_LATEST = 3
MIN_KEEP_LATEST = 2
RUN_RECORD_RETENTION_DAYS = 400
REASONS = ("published", "latest_n", "scenario_origin", "analysis", "open_scan", "retention", "unparseable")
RUNNING_SCAN_STATUSES = ("running", "running_v2")


@dataclass(frozen=True)
class PrunePolicy:
    mode: str = DEFAULT_MODE
    retention_days: int = DEFAULT_RETENTION_DAYS
    keep_latest: int = DEFAULT_KEEP_LATEST

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "PrunePolicy":
        import os
        env = os.environ if env is None else env
        mode = (env.get("CONSENSUS_VERSION_PRUNE") or "").strip().lower()
        if mode not in MODES:
            mode = DEFAULT_MODE                 # 打錯字不會變成「刪除」，也不會悄悄關掉
        def number(name: str, default: int, floor: int) -> int:
            try:
                value = int((env.get(name) or "").strip())
            except ValueError:
                return default
            return value if value >= floor else default
        return cls(mode=mode,
                   retention_days=number("CONSENSUS_VERSION_RETENTION_DAYS", DEFAULT_RETENTION_DAYS, MIN_RETENTION_DAYS),
                   keep_latest=number("CONSENSUS_VERSION_KEEP_LATEST", DEFAULT_KEEP_LATEST, MIN_KEEP_LATEST))


def collect_references(storage: Storage) -> dict[str, set[str]]:
    """目前所有引用共識版本的地方（只用既有的公開讀取方法；在交易內呼叫時看到同一個連線）。"""
    runs = storage.open_scan_runs()
    open_scan: set[str] = set()
    for run in runs:
        open_scan |= {v for v in (run.frozen_consensus or {}).values() if isinstance(v, str)}
        scope = run.frozen_scope
        entries = scope.values() if isinstance(scope, dict) else (scope or [])
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get("snapshot_id"), str):
                open_scan.add(e["snapshot_id"])
        for item in storage.list_scan_items(run.scan_id):
            for blob in (item.entry, item.record):      # 逐檔暫存結果也可能帶著它依據的版本
                if isinstance(blob, dict):
                    for key in ("snapshot_id", "consensus_snapshot_id"):
                        if isinstance(blob.get(key), str):
                            open_scan.add(blob[key])
    return {
        "published": {v for v in storage.published_consensus(None).values() if v},
        "scenario_origin": {v for v in storage.scenario_origin_snapshot_ids() if v},
        "analysis": {r.consensus_snapshot_id for r in storage.opportunity_analyses().values()
                     if getattr(r, "consensus_snapshot_id", None)},
        "open_scan": open_scan,
    }


def _parse(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Plan:
    deletable: tuple[ConsensusVersionInfo, ...]
    protected: dict[str, int]
    total: int
    total_bytes: int

    @property
    def deletable_bytes(self) -> int:
        return sum(v.snapshot_bytes + v.detail_bytes for v in self.deletable)


def plan(versions: list[ConsensusVersionInfo], refs: Mapping[str, set[str]], *, now: datetime,
         retention_days: int, keep_latest: int) -> Plan:
    """純函式：同樣輸入永遠同樣輸出；不讀不寫任何儲存。"""
    cutoff = now - timedelta(days=retention_days)
    by_key: dict[tuple[str, str], list[ConsensusVersionInfo]] = defaultdict(list)
    for v in versions:
        by_key[(v.symbol, v.source)].append(v)
    latest: set[str] = set()
    for rows in by_key.values():
        rows.sort(key=lambda v: (v.as_of, v.computed_at, v.snapshot_id), reverse=True)
        latest |= {v.snapshot_id for v in rows[:keep_latest]}
    protected: Counter = Counter()
    deletable: list[ConsensusVersionInfo] = []
    for v in versions:
        sid = v.snapshot_id
        when = _parse(v.computed_at)
        if sid in refs.get("published", ()):
            protected["published"] += 1
        elif sid in latest:
            protected["latest_n"] += 1
        elif sid in refs.get("scenario_origin", ()):
            protected["scenario_origin"] += 1
        elif sid in refs.get("analysis", ()):
            protected["analysis"] += 1
        elif sid in refs.get("open_scan", ()):
            protected["open_scan"] += 1
        elif when is None:
            protected["unparseable"] += 1
        elif when >= cutoff:
            protected["retention"] += 1
        else:
            deletable.append(v)
    return Plan(tuple(sorted(deletable, key=lambda v: (v.symbol, v.as_of, v.computed_at, v.snapshot_id))),
                {r: protected.get(r, 0) for r in REASONS}, len(versions),
                sum(v.snapshot_bytes + v.detail_bytes for v in versions))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def run(storage: Storage, *, now: datetime, policy: PrunePolicy | None = None,
        dry_run: bool | None = None, trigger: str = "cron", record: bool = True) -> dict:
    """盤點、（視模式）刪除、記錄。`dry_run=True` 強制只盤點；`None`＝依 `policy.mode`。
    回傳報告（`record=True` 時也寫進 `maintenance_runs`）；`mode == "off"` 什麼都不做、不寫紀錄。"""
    policy = policy or PrunePolicy.from_env()
    if policy.mode == "off":
        return {"mode": "off"}
    started = now
    will_delete = policy.mode == "delete" and dry_run is not True
    skipped: str | None = None
    if will_delete and any(r.status in RUNNING_SCAN_STATUSES for r in storage.open_scan_runs()):
        will_delete, skipped = False, "scan_running"
    versions = storage.list_consensus_versions()
    first = plan(versions, collect_references(storage), now=now, retention_days=policy.retention_days,
                 keep_latest=policy.keep_latest)
    mirror = storage.trim_consensus_mirror(dry_run=True)        # DB-03：V3 相容鏡像（先只盤點）
    deleted = {"snapshots": 0, "details": 0}
    deleted_versions = deleted_bytes = deleted_mirror = 0
    if will_delete and (first.deletable or mirror["trimmable_rows"]):
        with storage.transaction():
            # 同一個交易裡重新盤點，只刪「重新確認後仍然可刪」的候選（收集引用與刪除之間新增的引用不會被誤刪）。
            again = plan(storage.list_consensus_versions(), collect_references(storage), now=now,
                         retention_days=policy.retention_days, keep_latest=policy.keep_latest)
            confirmed = {v.snapshot_id for v in again.deletable} & {v.snapshot_id for v in first.deletable}
            victims = [v for v in again.deletable if v.snapshot_id in confirmed]
            deleted = storage.delete_consensus_versions([v.snapshot_id for v in victims])
            deleted_versions = len(victims)
            deleted_bytes = sum(v.snapshot_bytes + v.detail_bytes for v in victims)
            # 鏡像最後修：判斷條件看的是版本表裡「同一時間點或更新的版本」——最新版本永遠受保護，所以上面刪版本不影響結果；
            # 而且鏡像只刪回填本來就不會再補的列，不會遺失 V3 回滾期間尚未進版本表的資料。
            deleted_mirror = storage.trim_consensus_mirror(dry_run=False)["deleted_rows"]
    report = {
        "mode": "delete" if will_delete else "dry_run",
        "configured_mode": policy.mode, "trigger": trigger,
        "retention_days": policy.retention_days, "keep_latest": policy.keep_latest,
        "skipped_reason": skipped,
        "versions_total": first.total, "bytes_total": first.total_bytes,
        "protected": first.protected,
        "deletable_versions": len(first.deletable), "deletable_bytes": first.deletable_bytes,
        "deleted_versions": deleted_versions, "deleted_bytes": deleted_bytes,
        "deleted_rows": deleted,
        "versions_after": first.total - deleted_versions,
        "bytes_after": first.total_bytes - deleted_bytes,
        # DB-03（#471）：V3 相容鏡像（每檔每來源只留最新一列；V3 回滾只讀那一列）
        "mirror_rows_total": mirror["rows_total"], "mirror_bytes_total": mirror["bytes_total"],
        "mirror_deletable_rows": mirror["trimmable_rows"], "mirror_deletable_bytes": mirror["trimmable_bytes"],
        "mirror_deleted_rows": deleted_mirror, "mirror_rows_after": mirror["rows_total"] - deleted_mirror,
    }
    if record:
        finished = datetime.now(timezone.utc)
        storage.record_maintenance_run(run_id=uuid.uuid4().hex, job=JOB, mode=report["mode"],
                                       started_at=_iso(started), finished_at=_iso(max(finished, started)),
                                       report=report)
        storage.purge_maintenance_runs(before=_iso(now - timedelta(days=RUN_RECORD_RETENTION_DAYS)))
    return report
