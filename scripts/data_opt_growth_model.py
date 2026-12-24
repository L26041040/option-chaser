"""DATA-OPTIMIZATION-001：共識版本／明細／鏡像／掃描紀錄的 1／3／5 年容量模型（純算術，不連任何資料庫）。

單位大小全部取自 2026-12-21 Production 唯讀量測（`docs/research/evidence/data-optimization/prod-readonly.json`）：
表總大小（含 heap、TOAST、索引）÷ 列數。頻率是【假設】，結果是【推估】。

情境（Owner 指定的四種保存方式）：
  current   ＝現行（`CONSENSUS_VERSION_PRUNE`／`SCAN_RECORD_PRUNE` 維持 dry_run：什麼都不刪）
  cleanup   ＝啟用既有清理（版本：每檔最新 3＋30 天內＋已發布＋被引用；鏡像每檔 1 列；掃描紀錄 180 天）
  dedupe    ＝新的資料結構候選：60 個月序列與快照歷史改「內容定址共用」（相同序列只存一份），
              其餘照 cleanup（實測：相鄰版本 89.9% 整條序列相同、98.8% 月份點相同）
  research  ＝保留未來研究需要的資料：**所有版本永久保留**（Point-in-Time），但用 dedupe 的結構；
              鏡像每檔 1 列、掃描紀錄 180 天
頻率：分析師資料自動更新每月（12 次／年，D3 預設候選）或每週（52 次／年）；外加手動分析師更新 4 次／年；
「刷新行情」每週 2 次（104 次／年）——每次掃描產生 503 列掃描項目，不產生共識版本（V3.5 解耦後）。
"""
from __future__ import annotations

import json
import sys

KB, MB = 1024, 1024 * 1024
SYMBOLS = 503
# ---- Production 實測（2026-12-21，表總大小 ÷ 列數）----
VERSION_ROW = 12_025_856 / 4_072            # consensus_versions：2.95 KB／列（快照 3.55 KB 文字，其中歷史序列 2.74 KB）
DETAIL_ROW = 8_339_456 / 1_510              # consensus_detail_versions：5.52 KB／列（序列 11.7 KB＋有效券商 2.7 KB 文字）
MIRROR_ROW = 10_600_448 / 3_683             # consensus_snapshots（V3 鏡像）：2.88 KB／列
SCAN_ITEM_ROW = 655_360 / 1_007             # scan_items：0.65 KB／列
BASE_OTHER_MB = 106.1 - (12.03 + 8.34 + 10.60 + 0.66 + 0.53 + 3.63)   # neondb 其餘（選擇權鏈快照、劇本結果等；有各自保留上限）
# 文字→實際儲存的比例（pg_column_size ÷ 文字長度，實測）：明細 0.312、快照 0.651
SERIES_SHARE_OF_DETAIL = 11_698 / 14_471     # 明細文字裡序列的占比（實測平均）
HISTORY_SHARE_OF_SNAPSHOT = 2_741 / 3_553    # 快照文字裡歷史序列的占比（實測平均）
SERIES_NEW_FRACTION = 1 - 0.899              # 相鄰版本整條序列不同的比例（實測 102／1,006）


def per_refresh_bytes(mode: str) -> float:
    """一次 503 檔分析師資料更新新增的位元組（不含刪除）。"""
    if mode in ("current", "cleanup"):
        return SYMBOLS * (VERSION_ROW + DETAIL_ROW)
    # dedupe／research：序列與歷史只有「跟上一版不同」的才另存一份（內容定址共用），其餘只存引用（約 40 B）。
    shared = (VERSION_ROW * HISTORY_SHARE_OF_SNAPSHOT + DETAIL_ROW * SERIES_SHARE_OF_DETAIL)
    rest = VERSION_ROW + DETAIL_ROW - shared
    return SYMBOLS * (rest + 80 + shared * SERIES_NEW_FRACTION)


def model(years: int, analyst_per_year: int, scans_per_year: int, mode: str) -> float:
    refreshes = analyst_per_year * years
    scans = scans_per_year * years
    grow = per_refresh_bytes(mode)
    if mode == "current":
        versions = refreshes * grow
        mirror = refreshes * SYMBOLS * MIRROR_ROW          # 每次更新多半是不同交易日 → 鏡像每檔多一列
        scan_rec = scans * SYMBOLS * SCAN_ITEM_ROW
    elif mode in ("cleanup", "dedupe"):
        # 每檔保留：最新 3＋30 天內（月更新＝1 次、週更新＝約 4–5 次）＋已發布（通常是最新那一版）
        per_symbol = max(3, round(analyst_per_year * 30 / 365) + 1)
        kept = min(refreshes, per_symbol)
        versions = kept * grow
        mirror = SYMBOLS * MIRROR_ROW
        scan_rec = min(scans, scans_per_year / 2) * SYMBOLS * SCAN_ITEM_ROW
    elif mode == "research":
        versions = refreshes * grow                          # 全部版本永久保留（Point-in-Time）
        mirror = SYMBOLS * MIRROR_ROW
        scan_rec = min(scans, scans_per_year / 2) * SYMBOLS * SCAN_ITEM_ROW
    else:
        raise ValueError(mode)
    return BASE_OTHER_MB + (versions + mirror + scan_rec) / MB


def main(out: str | None) -> None:
    rows = []
    for label, analyst in (("每月自動＋手動 4 次", 12 + 4), ("每週自動＋手動 4 次", 52 + 4)):
        for mode in ("current", "cleanup", "dedupe", "research"):
            rows.append({"frequency": label, "mode": mode,
                         **{f"{y}y_MB": round(model(y, analyst, 104, mode), 1) for y in (1, 3, 5)}})
    result = {"unit_bytes": {"version_row": round(VERSION_ROW), "detail_row": round(DETAIL_ROW),
                             "mirror_row": round(MIRROR_ROW), "scan_item_row": round(SCAN_ITEM_ROW),
                             "per_refresh_MB_current": round(per_refresh_bytes("current") / MB, 2),
                             "per_refresh_MB_dedupe": round(per_refresh_bytes("dedupe") / MB, 2),
                             "base_other_MB": round(BASE_OTHER_MB, 1)},
              "assumptions": {"scans_per_year": 104, "neon_free_storage_MB": 1024}, "rows": rows}
    print(json.dumps(result, indent=1, ensure_ascii=False))
    if out:
        open(out, "w").write(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
