"""全域策略政策（V3.1-T1／#421）——全站「現在允許使用哪些策略」的唯一來源。

兩個層次，不要混淆：
- **全域政策**（這裡）：系統允許哪些策略 family。Super Admin 管理，存在
  `system_settings` 的 `enabled_strategy_families`；沒有資料列時是預設值，
  所以部署不需要資料遷移。
- **個人選擇**：使用者想在允許的策略中顯示哪些（機會設定、劇本勾選）。個人
  選擇永遠是全域允許集合的子集合；使用者過去存過、現在被停用的值**不刪**，
  只是不參與計算、不出現在可選清單。

Butterfly 目前是 `LOCKED`：Owner 裁決全站停用，重新啟用前必須先完成正確性
驗收（排名口徑、兩翼不等寬的組合爆量等），所以連 Super Admin 也不能打開。
底層計算程式與歷史資料都保留，不在這裡刪任何東西。

**新增策略 family 或 subtype 的擴充入口**：在 `option_chaser/models.py` 的
`FAMILIES`、`FAMILY_SUBTYPES`、`STRATEGY_FAMILY` 加進去，再提供演算法。這裡的
目錄（`catalog()`）直接由那三張表產生，後端各入口與前端選項都從目錄／政策端點
取值，沒有其他硬編碼的 family 清單（`tests/test_strategy_policy.py` 的 drift
測試守著）。新 family 預設**不在** `DEFAULT_ENABLED`，要由 Super Admin 打開。
不做 Plugin Framework：全域開關不會憑空產生演算法。
"""
from __future__ import annotations

from typing import Iterable, Sequence

from option_chaser.models import (FAMILIES, FAMILY_SUBTYPES, STRATEGY_FAMILY,
                                  normalize_families)

SETTING_KEY = "enabled_strategy_families"

# 預設只開單腿與垂直價差（Owner 裁決）。
DEFAULT_ENABLED: tuple[str, ...] = ("single-leg", "vertical-spread")

# 被鎖定的 family：Super Admin 也不能啟用，要先通過正確性驗收再改程式解鎖。
LOCKED: dict[str, str] = {
    "butterfly": "全站停用；重新啟用前必須先完成策略正確性驗收",
}

_LABELS = {"single-leg": "Single Leg", "vertical-spread": "Vertical Spread",
           "butterfly": "Butterfly"}


class PolicyError(ValueError):
    """政策寫入或策略要求不合法；訊息是中文、可直接回給使用者。"""


def catalog() -> list[dict]:
    """策略目錄（唯讀、全角色可見）：每個 family 的標籤、subtype 與鎖定狀態。"""
    return [{"id": fam, "label": _LABELS.get(fam, fam),
             "subtypes": list(FAMILY_SUBTYPES[fam]),
             "locked": fam in LOCKED, "locked_reason": LOCKED.get(fam)}
            for fam in FAMILIES]


def effective(stored: object) -> tuple[str, ...]:
    """`system_settings` 裡存的值 → 目前實際有效的 family（正規順序）。
    沒存過、格式不對、全部被過濾掉時回預設值；鎖定的 family 永遠不有效。"""
    if not isinstance(stored, (list, tuple)):
        return DEFAULT_ENABLED
    picked = tuple(f for f in FAMILIES
                   if f in stored and f not in LOCKED)
    return picked or DEFAULT_ENABLED


def validate(requested: object) -> tuple[str, ...]:
    """Super Admin 的寫入驗證：必須是非空的 family 清單，沒有未知值、沒有鎖定值。
    回傳正規順序。"""
    if not isinstance(requested, (list, tuple)) or not requested:
        raise PolicyError("至少要啟用一個策略類型")
    unknown = [f for f in requested if f not in FAMILIES]
    if unknown:
        raise PolicyError(f"未知的策略類型：{'、'.join(map(str, unknown))}")
    locked = [f for f in requested if f in LOCKED]
    if locked:
        raise PolicyError(
            f"這些策略類型目前被鎖定、不能啟用：{'、'.join(locked)}（{LOCKED[locked[0]]}）")
    return tuple(f for f in FAMILIES if f in requested)


def filter_families(families: Iterable[str], enabled: Sequence[str]) -> tuple[str, ...]:
    on = set(enabled)
    return tuple(f for f in normalize_families(tuple(families)) if f in on)


def filter_subtypes(subtypes: Iterable[str], enabled: Sequence[str]) -> tuple[str, ...]:
    """分析邊界的最後一道防線：被停用 family 的 subtype 一律濾掉，所以任何
    漏接政策的呼叫路徑也算不到停用的策略。"""
    on = set(enabled)
    return tuple(s for s in subtypes if STRATEGY_FAMILY.get(s) in on)


def enabled_subtypes(enabled: Sequence[str]) -> tuple[str, ...]:
    return tuple(s for f in enabled for s in FAMILY_SUBTYPES[f])


def split_families(stored: Iterable[str], enabled: Sequence[str]
                   ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """劇本存的 family（含舊 subtype 字串）→（啟用中的, 已被停用的）。"""
    on = set(enabled)
    fams = normalize_families(tuple(stored))
    return (tuple(f for f in fams if f in on), tuple(f for f in fams if f not in on))


def merge_edit(*, requested: Iterable[str], stored: Iterable[str],
               enabled: Sequence[str]) -> tuple[str, ...]:
    """編輯劇本時要存的 family 集合：使用者勾選的（只能是啟用中的，或本來就已
    存在的）＋劇本原本存著、但現在被停用的（保留，不因為表單看不到就被刪掉）。"""
    on = set(enabled)
    old = normalize_families(tuple(stored))
    req = normalize_families(tuple(requested))
    refused = [f for f in req if f not in on and f not in old]
    if refused:
        raise PolicyError(f"這些策略類型目前未啟用，不能新增：{'、'.join(refused)}")
    keep_disabled = [f for f in old if f not in on]
    chosen = [f for f in req if f in on]
    return tuple(dict.fromkeys([*chosen, *keep_disabled]))


def personal_selection(personal: Iterable[str] | None, enabled: Sequence[str]
                       ) -> tuple[str, ...]:
    """個人選擇 ∩ 全域允許。交集為空（或沒設定）時用全部啟用的 family。"""
    if personal is None:
        return tuple(enabled)
    got = tuple(f for f in enabled if f in set(personal))
    return got or tuple(enabled)
