"""機會頁排行榜（V3-04／#413）：只讀背景分析存好的結果，不打上游。

**兩個獨立區塊**：我的關注（這位使用者自己的清單，不受共識門檻限制）與系統
推薦（他的掃描股票範圍裡、依他的門檻入選的股票）。同一檔可以同時出現在兩區，
各自標示它在另一區的狀態。

**策略類型各自排名**：每個勾選的策略類型（Call/Put＝`single-leg`、
Spread＝`vertical-spread`、Butterfly＝`butterfly`）一張獨立排行榜，不混排；
同一檔股票在一張排行榜裡只出現一次，顯示該類型的最佳策略。排序沿用既有的
`opportunity_search.sort_rows()`（預設「股價達到平均目標價時的策略報酬率」由高到
低；「成本最低」「最大損失最小」是次要選項）。不做期望值模型、不估算達標機率。

**如實標示範圍**：展開看到的是**引擎已分析並保留**的合格候選（`kept` 是引擎在
基準到期日保留的數量、`shown` 是這裡顯示的數量），不是全市場無限制窮舉。

沒有最佳策略可以排的股票（計算中、待計算、失敗、無合格策略、無法計算）排在有結果的
後面，依代號排列，各自帶狀態。
"""
from __future__ import annotations

from typing import Container, Iterable, Mapping, Sequence

from . import opportunity_analysis as oa
from .opportunity_search import consensus_summary, sort_rows
from .storage import OpportunityAnalysisRecord

# 系統推薦每張排行榜一次回幾檔（「顯示更多」再要下一頁）。
DEFAULT_PAGE = 10
MAX_PAGE = 100


def _family_result(rec: OpportunityAnalysisRecord | None, family: str) -> dict | None:
    if rec is None or not rec.result:
        return None
    return (rec.result.get("families") or {}).get(family)


def _entry(symbol: str, family: str, *, rec: OpportunityAnalysisRecord | None,
           item: dict | None, status: str, names: Mapping[str, str],
           other: dict | None) -> dict:
    fam = _family_result(rec, family)
    best = fam["rows"][0] if fam and fam.get("rows") else None
    # 無法計算／計算中且從沒算過時沒有結果；過期與失敗沿用舊結果，照實標示。
    return {
        "symbol": symbol,
        "name": names.get(symbol),
        "status": status,
        "stale": status in (oa.STATUS_STALE, oa.STATUS_FAILED) and best is not None,
        "best": best,
        "kept": fam["kept"] if fam else 0,
        "computed_at": rec.computed_at if rec else None,
        "chain_as_of": rec.chain_as_of if rec else None,
        "chain_source": rec.chain_source if rec else None,
        "error": rec.error if rec is not None and status == oa.STATUS_FAILED else None,
        "consensus": consensus_summary(item) if item else None,
        "other_section": other,
    }


def _order(entries: list[dict], sort: str) -> list[dict]:
    ranked = [e for e in entries if e["best"] is not None]
    rest = sorted((e for e in entries if e["best"] is None), key=lambda e: e["symbol"])
    by_key = {(e["best"]["symbol"], e["best"]["family"]): e for e in ranked}
    ordered = [by_key[(r["symbol"], r["family"])]
               for r in sort_rows([e["best"] for e in ranked], sort)]
    return [*ordered, *rest]


def _status(symbol: str, *, rec: OpportunityAnalysisRecord | None, item: dict | None,
            trading_day: str, now_iso: str, policy: oa.AnalysisPolicy,
            scheduled: Container[str]) -> str:
    return oa.display_status(rec, item.get("mean") if item else None, trading_day,
                             now_iso, policy, scheduled=symbol in scheduled)


def boards(symbols: Sequence[str], families: Iterable[str], *,
           records: Mapping[str, OpportunityAnalysisRecord],
           items: Mapping[str, dict], trading_day: str, now_iso: str, sort: str,
           names: Mapping[str, str], policy: oa.AnalysisPolicy,
           scheduled: Container[str],
           other: Mapping[str, dict] | None = None) -> dict[str, dict]:
    """每個策略類型一張完整排行榜：`{family: {"entries", "total"}}`（分頁由
    呼叫端切）。`scheduled` 是系統排程本來就會算的股票（系統推薦、我的關注），
    其餘還沒算過的顯示「待計算」。"""
    out: dict[str, dict] = {}
    for family in families:
        entries = []
        for symbol in dict.fromkeys(symbols):
            item = items.get(symbol)
            rec = records.get(symbol)
            status = _status(symbol, rec=rec, item=item, trading_day=trading_day,
                             now_iso=now_iso, policy=policy, scheduled=scheduled)
            entries.append(_entry(symbol, family, rec=rec, item=item, status=status,
                                  names=names, other=(other or {}).get(symbol)))
        ordered = _order(entries, sort)
        out[family] = {"entries": ordered, "total": len(ordered)}
    return out


def ranks(board: Mapping[str, dict]) -> dict[str, dict]:
    """排行榜上每檔的名次（1 起算，只算有最佳策略的）：給另一區標示用。"""
    out: dict[str, dict] = {}
    for family, b in board.items():
        n = 0
        for e in b["entries"]:
            if e["best"] is None:
                continue
            n += 1
            out.setdefault(e["symbol"], {})[family] = n
    return out


def detail(symbol: str, family: str, *, rec: OpportunityAnalysisRecord | None,
           item: dict | None, trading_day: str, now_iso: str,
           names: Mapping[str, str], policy: oa.AnalysisPolicy,
           scheduled: Container[str]) -> dict:
    """展開一檔：該策略類型引擎保留的其他合格候選，以及共識明細。"""
    fam = _family_result(rec, family) or {"kept": 0, "rows": []}
    status = _status(symbol, rec=rec, item=item, trading_day=trading_day,
                     now_iso=now_iso, policy=policy, scheduled=scheduled)
    no_candidates = (rec.result or {}).get("no_candidates") if rec else None
    return {
        "symbol": symbol,
        "name": names.get(symbol),
        "family": family,
        "status": status,
        "rows": fam["rows"],
        "shown": len(fam["rows"]),
        "kept": fam["kept"],
        "scope_note": "引擎已分析的合格策略（基準到期日），不是全市場無限制窮舉",
        "computed_at": rec.computed_at if rec else None,
        "chain_as_of": rec.chain_as_of if rec else None,
        "chain_source": rec.chain_source if rec else None,
        "error": rec.error if rec else None,
        "no_candidates": no_candidates,
        "consensus": None if item is None else {
            "status": item["status"], "as_of": item["as_of"],
            "n_analysts": item["n_analysts"], "mean": item["mean"],
            "dispersion": item["dispersion"], "percentile": item["percentile"],
            "coverage": item["coverage"], "reasons": item["reasons"],
            "gate": item["gate"], "price": item.get("price"),
            "price_date": item.get("price_date"),
            "target_upside_pct": item.get("target_upside_pct"),
            "target_upside_reason": item.get("target_upside_reason"),
        },
    }
