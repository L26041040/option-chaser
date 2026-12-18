"""PRE-RELEASE-DB-AUDIT-001：Neon 免費額度長期預測模型（純計算，不連任何資料庫）。

每個單位大小都來自 2026-12-16 Production 唯讀量測（見 prod_measurements.json）；頻率與人數倍數是假設，標在 ASSUMPTIONS。
輸出：1／3／5 年 Storage、每月 Network transfer、每月 Compute 的三種情境（現況程式、#463 切 delete 但未修、修正後）。
"""
from __future__ import annotations

import json

MB = 1_000_000
# ---- 實測（Production，bytes；含索引與 TOAST 分攤） ----
SNAP_VERSION = 10_551_296 / 3568          # consensus_versions 每列
DETAIL_VERSION = 5_619_712 / 1006         # consensus_detail_versions 每列
MIRROR_ROW = 9_232_384 / 3179             # consensus_snapshots（V3 相容鏡像）每列
SCAN = 360_448 + 16_384                   # 一次全量掃描：scan_items 503 列＋scan_runs 一列
SYMBOLS = 503
PER_SCENARIO = (38_486_016 + 12_861_440 + 4_890_624 + 401_408) / 25   # snapshots＋current_results＋results＋events
PER_SCENARIO_MAX = 237_568 * 11 + 514_458 + 212_000                   # 快照保留上限 11 份（最新＋10 份歷史）
RESULT_ROW = 2_200                        # results ledger 每次分析（不帶 view）
BASELINE_TOTAL = 130_195_456              # 整個 Neon project（所有 database）目前邏輯大小
CONSENSUS_NOW = 10_551_296 + 5_619_712 + 9_232_384 + 377_000           # 已在 baseline 裡的共識＋掃描資料
LEADERBOARD_LOAD = 3 * 1_786_476 + 1_388_918 + 3 * 41_642 + 29_778 + 17 * 14_495 + 5_000
DETAIL_OPEN = 443_257                     # 劇本明細（current_results.view 文字）
NETWORK_NOW_PER_30D = 738_191_357 / 14.86 * 30
ACTIVE_HOURS_NOW_PER_30D = 57_440 / 3600 / 14.86 * 30
LIMITS = {"storage_bytes": 1_073_741_824, "network_bytes_month": 5_000_000_000, "cu_hours_month": 100}
ARCHIVE_INITIAL, ARCHIVE_PER_YEAR = 53.1 * MB, 7.0 * MB  # #436 本機實測（final-roadmap-data-quality.md §）

ASSUMPTIONS = {
    "weekly_scans_per_year": 52, "daily_scans_per_year": 252,
    "versions_kept_fixed": {"weekly": 5, "daily": 22},          # 最新 3 個＋30 天內（每週 ~5、每交易日 ~22）
    "analyses_per_scenario_per_month": 4,                       # 實測約值：257 列／25 劇本／2.5 個月
    "scan_retention_days": 180,
    "reload_interval_seconds_during_scan": 10,                  # useScan 輪詢 10 秒、每次有新發布就重讀排行榜
    "cu": 0.25, "cron_wakes_per_day": 5, "minutes_awake_per_wake": 5, "scan_hours_weekly": 1.5,
}


def consensus_growth(years: float, scans_per_year: int, mode: str) -> float:
    n = scans_per_year * years
    if mode == "as_built":          # 預設 dry-run：版本、鏡像、掃描紀錄全部永久累積
        return n * (SYMBOLS * (SNAP_VERSION + DETAIL_VERSION + MIRROR_ROW) + SCAN)
    if mode == "delete_unfixed":    # 切 delete 但未修：明細可修剪；快照版本被冷啟動回填復活；鏡像、掃描不受控
        keep = ASSUMPTIONS["versions_kept_fixed"]["weekly" if scans_per_year < 100 else "daily"]
        return n * (SYMBOLS * (SNAP_VERSION + MIRROR_ROW) + SCAN) + SYMBOLS * keep * DETAIL_VERSION
    if mode == "fixed":             # 修正後：版本穩態、鏡像只留每檔最新、掃描紀錄 180 天
        keep = ASSUMPTIONS["versions_kept_fixed"]["weekly" if scans_per_year < 100 else "daily"]
        scans_kept = min(n, scans_per_year * ASSUMPTIONS["scan_retention_days"] / 365)
        return SYMBOLS * keep * (SNAP_VERSION + DETAIL_VERSION) + SYMBOLS * MIRROR_ROW + scans_kept * SCAN
    raise ValueError(mode)


def storage(years: float, scans_per_year: int, mode: str, users: int, archive: bool) -> float:
    scenarios = 25 * users
    scen = scenarios * PER_SCENARIO + scenarios * ASSUMPTIONS["analyses_per_scenario_per_month"] * 12 * years * RESULT_ROW
    base_other = BASELINE_TOTAL - CONSENSUS_NOW - 25 * PER_SCENARIO
    total = base_other + scen + consensus_growth(years, scans_per_year, mode)
    if mode == "fixed":
        total = base_other + scen + consensus_growth(years, scans_per_year, mode)
    if archive:
        total += ARCHIVE_INITIAL + ARCHIVE_PER_YEAR * years
    return total


LEADERBOARD_LOAD_FIXED = 1_786_476 + 1_388_918 + 41_642 + 29_778 + 17 * 14_495   # 去掉重複讀取後


def scan_watch_bytes_per_hour(fixed: bool) -> float:
    """掃描進行中、頁面開著：每 10 秒輪詢、有新發布就重讀排行榜（現況）；修正後至多每 60 秒一次、單次讀取減半。"""
    reloads = 3600 / (60 if fixed else ASSUMPTIONS["reload_interval_seconds_during_scan"])
    return reloads * (LEADERBOARD_LOAD_FIXED if fixed else LEADERBOARD_LOAD)


def network_month(users: int, scans_per_month: float, watch_minutes: int, fixed: bool) -> float:
    """以實測（12/1–12/15 的 738 MB 換算 30 天＝1.49 GB，已含當月一次掃描）× 使用量倍數，加上「看掃描」的額外重讀。"""
    base = NETWORK_NOW_PER_30D * users * (LEADERBOARD_LOAD_FIXED / LEADERBOARD_LOAD if fixed else 1)
    return base + scans_per_month * watch_minutes / 60 * scan_watch_bytes_per_hour(fixed)


def compute_month(users: int, scans_per_month: float) -> float:
    a = ASSUMPTIONS
    base = 30 * a["cron_wakes_per_day"] * a["minutes_awake_per_wake"] / 60
    interactive = ACTIVE_HOURS_NOW_PER_30D * users
    scans = scans_per_month * a["scan_hours_weekly"]
    return a["cu"] * (base + interactive + scans)


def main():
    out = {"unit_sizes_bytes": {"snapshot_version": round(SNAP_VERSION), "detail_version": round(DETAIL_VERSION),
                                "mirror_row": round(MIRROR_ROW), "scan_record": SCAN,
                                "per_scenario_now": round(PER_SCENARIO), "per_scenario_max": PER_SCENARIO_MAX,
                                "leaderboard_load": LEADERBOARD_LOAD, "scenario_detail_open": DETAIL_OPEN},
           "measured_now": {"network_bytes_per_30d": round(NETWORK_NOW_PER_30D),
                            "active_hours_per_30d": round(ACTIVE_HOURS_NOW_PER_30D, 1),
                            "cu_hours_per_30d": round(ACTIVE_HOURS_NOW_PER_30D * 0.25, 1)},
           "limits": LIMITS, "assumptions": ASSUMPTIONS, "storage_mb": {}, "network_gb_month": {},
           "compute_cu_hours_month": {}}
    for freq, spy in (("weekly", 52), ("daily", 252)):
        for mode in ("as_built", "delete_unfixed", "fixed"):
            for users in (1, 5, 10):
                for archive in (False, True):
                    key = f"{freq}|{mode}|users_x{users}|archive_{'on' if archive else 'off'}"
                    out["storage_mb"][key] = {f"{y}y": round(storage(y, spy, mode, users, archive) / MB, 1)
                                              for y in (1, 3, 5)}
    out["scan_watch_gb_per_hour"] = {"as_built": round(scan_watch_bytes_per_hour(False) / 1e9, 2),
                                      "fixed": round(scan_watch_bytes_per_hour(True) / 1e9, 2)}
    for freq, spm in (("weekly", 52 / 12), ("daily", 252 / 12)):
        for users in (1, 5, 10):
            for watch in (0, 10, 30):
                for fixed in (False, True):
                    out["network_gb_month"][f"{freq}|users_x{users}|watch_{watch}min|{'fixed' if fixed else 'as_built'}"] = \
                        round(network_month(users, spm, watch, fixed) / 1e9, 2)
            out["compute_cu_hours_month"][f"{freq}|users_x{users}"] = round(compute_month(users, spm), 1)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
