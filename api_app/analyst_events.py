"""V3.1-T15／#436（FINAL-B1）：分析師**原始事件保存**的純邏輯（無 I/O、不呼叫上游）。

目的：Yahoo `upgradeDowngradeHistory` 每檔只回約 1,000 列，重度覆蓋的股票舊事件會隨新事件進來而永久消失。
本模組在**既有抓取之後**把當次窗口的事件併進已保存的事件，之後共識由「已保存事件 ∪ 本次窗口」計算。

**預設關閉**（`ANALYST_EVENT_ARCHIVE`）：長期保存 Yahoo 原始事件須先確認資料供應商授權（#436 外部前置）。
旗標關閉時整個模組不會被呼叫，行為與施工前逐位元相同。

規則（#436 票內）：
- 事件身分＝(symbol, firm_norm, event_date, content_hash)；`firm_norm` 只做大小寫／空白正規化（不套別名表）。
- 同一個 (symbol, firm_norm, event_date) 內容不同＝上游修訂：保留前一版（標 `superseded_at`），計算採最新版；
  新版 `revision_of` 指向被取代的版本。
- 事件從上游窗口消失（被約 1,000 列上限擠掉）→ 保留，不刪除；窗口裡**沒有新版本**就不會被當成修訂。
- 存**原始未換算**的值；分割換算只在計算時做（沿用 #399 的分割判斷與 `split_adjusted_through`）。
- 保存的事件等於本次窗口時，`union_records()` 回傳的就是窗口記錄本身（同一個物件順序）→ 計算結果逐欄位相同。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Mapping, Sequence

from option_chaser.consensus import AnalystTargetRecord, _normalize_key

from .storage import AnalystEventRow

ARCHIVE_ENV = "ANALYST_EVENT_ARCHIVE"
_TRUE = {"1", "true", "on", "yes"}


def archive_enabled(env: Mapping[str, str] | None = None) -> bool:
    """旗標預設關閉；只有明確寫 1／true／on／yes 才開。"""
    env = os.environ if env is None else env
    return (env.get(ARCHIVE_ENV) or "").strip().lower() in _TRUE


def _dec(v: Decimal | None) -> str | None:
    return None if v is None else format(Decimal(v).normalize(), "f")


def _iso(d: date | None) -> str | None:
    return None if d is None else d.isoformat()


def record_hash(rec: AnalystTargetRecord) -> str:
    """涵蓋會影響計算的欄位；`retrieved_at` 與 `source` 不算（同一事件每次抓取都不同）。"""
    parts = (rec.firm, _iso(rec.published_on), rec.action or "", _dec(rec.target_price) or "",
             _dec(rec.prior_target) or "", _iso(rec.split_adjusted_through) or "")
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]


def alias_version(aliases: Mapping[str, str]) -> str:
    """別名表的內容指紋（別名表尚無版本號時以內容算；#460 之後可改用明確版本）。"""
    body = "\n".join(f"{_normalize_key(a)}={_normalize_key(b)}" for a, b in sorted(aliases.items()))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]


def _firm_key(firm: str, table: Mapping[str, str]) -> str:
    n = _normalize_key(firm)
    return table.get(n, n)


def _row_from(rec: AnalystTargetRecord, *, seen_at: str, table: Mapping[str, str], alias_ver: str,
              revision_of: str | None = None) -> AnalystEventRow:
    return AnalystEventRow(
        symbol=rec.symbol, firm_norm=_normalize_key(rec.firm), event_date=rec.published_on.isoformat(),
        content_hash=record_hash(rec), firm_raw=rec.firm, firm_key=_firm_key(rec.firm, table),
        alias_version=alias_ver, action=rec.action, target_price=_dec(rec.target_price),
        prior_target=_dec(rec.prior_target), split_adjusted_through=_iso(rec.split_adjusted_through),
        source=rec.source or "", first_seen_at=seen_at, last_seen_at=seen_at, revision_of=revision_of)


@dataclass(frozen=True)
class MergeResult:
    rows_to_write: tuple[AnalystEventRow, ...]     # 新增或變動的列（upsert 用）
    after: tuple[AnalystEventRow, ...]             # 合併後該 symbol 的全部列
    stats: dict


def merge_window(stored: Sequence[AnalystEventRow], records: Sequence[AnalystTargetRecord], *,
                 seen_at: str, aliases: Mapping[str, str]) -> MergeResult:
    """把這次窗口併進已保存的事件。純函式：同樣輸入永遠同樣輸出。"""
    table = {_normalize_key(a): _normalize_key(b) for a, b in aliases.items()}
    ver = alias_version(aliases)
    by_id: dict[tuple[str, str, str, str], AnalystEventRow] = {
        (r.symbol, r.firm_norm, r.event_date, r.content_hash): r for r in stored}
    window: dict[tuple[str, str, str], dict[str, AnalystTargetRecord]] = {}
    for rec in records:
        k3 = (rec.symbol, _normalize_key(rec.firm), rec.published_on.isoformat())
        window.setdefault(k3, {})[record_hash(rec)] = rec
    changed: dict[tuple[str, str, str, str], AnalystEventRow] = {}
    stats = {"new": 0, "seen": 0, "revised": 0, "reverted": 0, "retained": 0}
    for k3, versions in window.items():
        old_current = [r for key, r in by_id.items() if key[:3] == k3 and r.superseded_at is None]
        new_hashes = [h for h in versions if (*k3, h) not in by_id]
        gone = [r for r in old_current if r.content_hash not in versions]
        supersede = bool(gone and new_hashes)               # 窗口帶來新版本、舊版本不在窗口裡＝上游修訂
        for h, rec in versions.items():
            key = (*k3, h)
            if key in by_id:
                row = by_id[key]
                new = replace(row, last_seen_at=seen_at, firm_key=_firm_key(rec.firm, table), alias_version=ver)
                if row.superseded_at is not None:           # 上游又改回這一版：它重新是目前版本
                    new = replace(new, superseded_at=None); stats["reverted"] += 1
                stats["seen"] += 1
            else:
                new = _row_from(rec, seen_at=seen_at, table=table, alias_ver=ver,
                                revision_of=(sorted(r.content_hash for r in gone)[0] if supersede else None))
                stats["new"] += 1
            changed[key] = new
        if supersede:
            for r in gone:
                changed[(r.symbol, r.firm_norm, r.event_date, r.content_hash)] = replace(r, superseded_at=seen_at)
                stats["revised"] += 1
    merged = {**by_id, **changed}
    stats["retained"] = sum(1 for key, r in by_id.items() if key[:3] not in window and r.superseded_at is None)
    after = tuple(sorted(merged.values(), key=lambda r: (r.event_date, r.firm_norm, r.content_hash)))
    return MergeResult(tuple(changed.values()), after, stats)


def _parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def union_records(window: Sequence[AnalystTargetRecord],
                  after: Sequence[AnalystEventRow]) -> tuple[AnalystTargetRecord, ...]:
    """共識計算的輸入＝本次窗口記錄（原順序）＋已保存、目前版本、但不在窗口裡的事件。
    保存的事件等於窗口時沒有額外事件 → 回傳窗口本身（結果逐欄位相同）。"""
    in_window = {(r.symbol, _normalize_key(r.firm), r.published_on.isoformat(), record_hash(r)) for r in window}
    extras = [r for r in after if r.superseded_at is None
              and (r.symbol, r.firm_norm, r.event_date, r.content_hash) not in in_window]
    out = list(window)
    for r in extras:
        out.append(AnalystTargetRecord(
            symbol=r.symbol, analyst_key=r.firm_raw, firm=r.firm_raw,
            target_price=None if r.target_price is None else Decimal(r.target_price),
            published_on=date.fromisoformat(r.event_date), source=r.source,
            retrieved_at=_parse_dt(r.last_seen_at), action=r.action,
            prior_target=None if r.prior_target is None else Decimal(r.prior_target),
            split_adjusted_through=(None if r.split_adjusted_through is None
                                    else date.fromisoformat(r.split_adjusted_through))))
    return tuple(out)


def archive_summary(after: Sequence[AnalystEventRow], today: date, stats: dict | None = None) -> dict:
    """每檔的保存與缺口摘要（存在快照的加性鍵 `archive`）：最早可用事件月份、歷史涵蓋月數。
    缺口月份由 60 個月序列本身照實呈現（不插值）；這裡只負責「歷史資料只涵蓋 N 個月」。"""
    live = [r for r in after if r.superseded_at is None and r.target_price is not None]
    earliest = min((r.event_date for r in live), default=None)
    months = None
    if earliest is not None:
        e = date.fromisoformat(earliest)
        months = (today.year - e.year) * 12 + today.month - e.month + 1
    return {"events": len(after), "current": len(live), "superseded": sum(1 for r in after if r.superseded_at),
            "earliest": earliest, "history_months": months, **({"merge": stats} if stats else {})}
