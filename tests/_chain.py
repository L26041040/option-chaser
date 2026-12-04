"""V3.1-T3（#424）：把既有的選擇權鏈 fixture 搬到「遠期」到期日。

機會的最佳策略要求到期日不早於目標月份（今天所在月份 + 12 個月）。測試的固定日期是
2026-09-28，目標月份因此是 2027-09；原本 fixture（`xyz_v7_butterfly_moderate.json`）
最晚只有 2026-12-18，照新規則每一檔都會是「選擇權到期日不足」。這裡只改到期日字串
（履約價、報價、IV 全部原樣），讓同一份 fixture 有一個剛好落在目標月第三個星期五
（2027-09-17，錨點本身）的到期日。
"""
import dataclasses

from option_chaser.data.snapshot import load_snapshot

# 原到期日 → 遠期到期日。2027-09-17 是 2027-09 的第三個星期五（錨點）。
LONG_DATED = {"2026-09-18": "2027-06-18", "2026-10-16": "2027-07-16",
              "2026-12-18": "2027-09-17"}


def long_dated(snap, mapping: dict[str, str] | None = None):
    mapping = mapping or LONG_DATED
    return dataclasses.replace(snap, contracts=tuple(
        dataclasses.replace(c, expiry=mapping.get(c.expiry, c.expiry))
        for c in snap.contracts))


def load_long_dated(path: str, mapping: dict[str, str] | None = None):
    return long_dated(load_snapshot(path), mapping)
