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

沒有最佳策略可以排的股票（計算中、待計算、報價不足、失敗、無合格策略、無法計算）排在有結果的
後面，依代號排列，各自帶狀態。

**時間與新舊**（V3.1-T2／#423）：每一列帶五種時間（`times`，各自獨立、不互相冒充）、最近一次
失敗的嘗試（`last_attempt`）與相對最近一個常規時段的標示（`recency`，只依選擇權報價時間）。
不再有依日期判定的「過期」——「待重新分析」（輸入變了）與「資料時間較舊」（純標籤）取代它。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Container, Iterable, Mapping, Sequence

from decimal import Decimal
from zoneinfo import ZoneInfo

from . import market_session, price_quote
from . import opportunity_analysis as oa
from . import status_catalogue
from .opportunity_search import (EXPIRY_INSUFFICIENT, FAMILY_STATUS_LABELS, NO_PROFITABLE,
                                 consensus_summary, row_problem, sort_rows)
from .storage import OpportunityAnalysisRecord

# 系統推薦每張排行榜一次回幾檔（「顯示更多」再要下一頁）。
DEFAULT_PAGE = 10
MAX_PAGE = 100


def _family_result(rec: OpportunityAnalysisRecord | None, family: str) -> dict | None:
    """這個 family 存下來的候選列，**讀取時再防一次**（V3.1-T3／#424）：ROI ≤ 0 的列不當成最佳
    策略顯示（舊結果可能是新規則之前存的）。V3.1-T11（#432）起不再擋「到期日早於目標月份」。不改寫資料；剩下的
    列保持原順序，`kept` 隨之重算（沒有被擋掉任何一列時原值不變）。"""
    if rec is None or not rec.result:
        return None
    fam = (rec.result.get("families") or {}).get(family)
    if not fam:
        return fam
    rows = fam.get("rows") or []
    kept_rows = [r for r in rows if row_problem(r) is None]
    if len(kept_rows) == len(rows):
        return fam
    return {**fam, "rows": kept_rows, "kept": min(fam.get("kept", 0), len(kept_rows)),
            "guarded": [row_problem(r) for r in rows if row_problem(r) is not None]}


def _family_status(rec: OpportunityAnalysisRecord | None, family: str,
                   fam: dict | None) -> dict | None:
    """這個 family 沒有最佳策略的獨立原因（只在沒有最佳策略時有值）：分析時存下的
    `family_status`；舊結果沒有它、但讀取時把列擋光了，就依被擋的原因說明。"""
    if fam and fam.get("rows"):
        return None
    if rec is None or not rec.result:
        return None
    stored = (rec.result.get("family_status") or {}).get(family)
    if stored is not None:
        return stored
    guarded = (fam or {}).get("guarded") or []
    if guarded:
        code = EXPIRY_INSUFFICIENT if EXPIRY_INSUFFICIENT in guarded else NO_PROFITABLE
        return {"code": code, "label": FAMILY_STATUS_LABELS[code],
                "message": "舊結果不符合目前的選取規則（ROI 須大於 0）"}
    return None


def times_of(rec: OpportunityAnalysisRecord | None) -> dict:
    """這份結果的五種時間，**各自獨立、不互相冒充**（V3.1-T2／#423）。

    - `target_published_latest`／`target_published_median`：分析師目標價發布日（最新一筆與中位
      數），算這份結果時的共識；
    - `spot_time`：股票現價時間（上游沒給就是 None）；
    - `option_quote_time`：選擇權 bid／ask 報價的實際時間（多半是 None＝「選擇權報價時間未知」）；
    - `fetched_at`：向上游抓取的時間（`chain_as_of`），**不是**任何一種行情時間；
    - `computed_at`：引擎算完、結果寫入的時間。

    全部取自這份**有效結果**自己存下的值：更新失敗時 `failure_record` 沿用舊的 `computed_at`／
    `chain_as_of`／`result`，所以五種時間維持原樣，不被本次嘗試的時間覆蓋（本次嘗試另見
    `last_attempt`）。沒有結果＝全是 None。"""
    if rec is None or rec.computed_at is None:
        return {"target_published_latest": None, "target_published_median": None,
                "spot_time": None, "option_quote_time": None,
                "fetched_at": None, "computed_at": None}
    stored = (rec.result or {}).get("times") or {}
    return {"target_published_latest": stored.get("target_published_latest"),
            "target_published_median": stored.get("target_published_median"),
            "spot_time": stored.get("spot_time"),
            "option_quote_time": stored.get("option_quote_time"),
            "fetched_at": rec.chain_as_of, "computed_at": rec.computed_at}


def last_attempt_of(rec: OpportunityAnalysisRecord | None) -> dict | None:
    """最近一次**沒有成功**的更新嘗試（時間、結果、原因、可再試時間）；最近一次成功、或從沒
    嘗試過＝None。顯示為「最近嘗試失敗於…」；舊結果不受影響。"""
    # V3.1-T13（#434）：計算逾時（沿用了上一份完整結果）同樣是一次沒有成功的嘗試。
    if rec is None or rec.status not in (oa.FAILED, oa.QUOTE_INSUFFICIENT, oa.TIMED_OUT):
        return None
    return {"at": rec.attempted_at, "status": rec.status, "error": rec.error,
            "next_retry_at": rec.next_retry_at}


def display_price_fields(item: dict, rec: OpportunityAnalysisRecord | None, now_iso: str) -> dict:
    """畫面上的現價與目標漲跌幅（V3.5 #481）。預設是共識更新時存的股價；**同一版共識**的策略結果若帶有
    更新的現價（`刷新行情` 時由選擇權頁面取得，與選擇權行情同批），改用它——日常刷新不再重抓分析師資料，
    股價才不會一路停在上次分析師更新那天而被判「股價過舊」。共識版本對不上（策略是依舊共識算的）就不採用，
    不讓新價配舊版本。分割基準、過舊規則都在 `price_quote.upside_fields()`，不變。"""
    keys = ("price", "price_date", "price_at", "price_kind", "target_upside_pct", "target_upside_reason")
    base = {k: item.get(k) for k in keys}
    quote = (rec.result or {}).get("quote") if rec is not None and rec.result else None
    if (not isinstance(quote, dict) or not item.get("snapshot_id")
            or rec.consensus_snapshot_id != item.get("snapshot_id")):
        return base
    try:
        newer = (item.get("price_at") is None
                 or datetime.fromisoformat(str(quote["at"])) > datetime.fromisoformat(str(item["price_at"])))
    except (KeyError, TypeError, ValueError):
        return base
    if not newer:
        return base
    mean = Decimal(str(item["mean"])) if item.get("mean") is not None else None
    today = _now(now_iso).astimezone(ZoneInfo("America/New_York")).date()
    fields = price_quote.upside_fields(quote, mean, today)
    return {k: fields.get(k) for k in keys}


def _now(now_iso: str) -> datetime:
    return datetime.fromisoformat(now_iso.replace("Z", "+00:00")).astimezone(timezone.utc)


def _result_state(status: str, best: dict | None, fam_status: dict | None) -> str:
    """這一列在狀態目錄裡的代碼：有最佳策略＝已完成；沒有時用該策略類型自己的獨立原因
    （到期日不足／無正報酬／方向不明確／沒有合格策略）；其餘用記錄狀態。"""
    if best is not None:
        return oa.STATUS_DONE if status == oa.STATUS_DONE else status
    if status in (oa.STATUS_DONE, oa.STATUS_NO_CANDIDATES) and fam_status is not None:
        return fam_status["code"]
    return status


def _family_view(rec: OpportunityAnalysisRecord | None, family: str, status: str) -> dict:
    """一檔股票在一個策略類型下的結果：最佳策略、沒有最佳策略的獨立原因、狀態代碼。"""
    fam = _family_result(rec, family)
    best = fam["rows"][0] if fam and fam.get("rows") else None
    # V3.1-T13（#434）：部分完成的結果可以看，但不進正式排行榜（沒有排名、不算有效完成）。
    partial_best = None
    if status == oa.STATUS_PARTIAL:
        partial_best, best = best, None
    fam_status = _family_status(rec, family, fam)
    result_state = _result_state(status, best, fam_status)
    # 有結果、但裡面根本沒有這一類（舊結果當時沒算）：只在這種情形多帶一個旗標，畫面寫「尚未計算」，
    # 不冒充「沒有合格策略」。
    families = (rec.result or {}).get("families") if rec is not None else None
    # 分析過但沒有任何列（方向不明確時 `families` 是空的）會帶著 `family_status`——那是算過，不是沒算。
    missing = families is not None and family not in families and fam_status is None
    return {
        **({"not_computed": True} if missing else {}),
        "best": best,
        "partial_best": partial_best,
        "kept": fam["kept"] if fam else 0,
        # V3.1-T9（#428）：這一列在統一狀態目錄裡的代碼（`status_catalogue`），以及它算不算有效完成。
        "result_state": result_state,
        "valid_completion": status_catalogue.valid_completion(result_state),
        # V3.1-T3（#424）：沒有最佳策略的獨立原因（到期日不足／無正報酬／方向不明確／沒有合格策略）。
        "family_status": fam_status,
    }


def _entry(symbol: str, family: str, *, rec: OpportunityAnalysisRecord | None,
           item: dict | None, status: str, names: Mapping[str, str],
           other: dict | None, now_iso: str, all_families: Sequence[str]) -> dict:
    # V3.5（#495）：同一列帶全部啟用類型各自的結果——出自同一筆分析記錄，版本與時間一致。頂層欄位照舊是
    # 這張排行榜（排序鍵所屬）那一類的。
    by_family = {f: _family_view(rec, f, status)
                 for f in dict.fromkeys([*all_families, family])}
    view = by_family[family]
    best = view["best"]
    times = times_of(rec)
    attempt = last_attempt_of(rec)
    recency = market_session.recency(times["option_quote_time"], _now(now_iso))
    px = display_price_fields(item, rec, now_iso) if item is not None else {}
    # 無法計算／計算中且從沒算過時沒有結果；待重新分析與更新失敗沿用舊結果，照實標示。
    return {
        "symbol": symbol,
        "name": names.get(symbol),
        "status": status,
        **view,
        "by_family": by_family,
        # V3.1-T14（#435）：這份策略結果實際使用的共識版本；#435 之前的舊結果是 None（版本未知）。
        "consensus_snapshot_id": rec.consensus_snapshot_id if rec else None,
        # V3.2（#443）：單檔狀態與排名資格、已發布共識版本與策略依據版本、原計算目標價。
        **single_state(rec, item, status, best),
        # `computed_at`＝分析完成時間；`chain_as_of`＝抓取時間（舊欄位名，值是**抓取時間**，
        # 不是行情時間，畫面標「抓取」）。五種時間完整見 `times`。
        "computed_at": rec.computed_at if rec else None,
        "chain_as_of": rec.chain_as_of if rec else None,
        "chain_source": rec.chain_source if rec else None,
        "times": times,
        "last_attempt": attempt,
        # 相對最近一個常規時段的標示，只依選擇權報價時間（`market_session.recency`）。
        "recency": recency["kind"],
        "error": (rec.error if rec is not None and status in (
            oa.STATUS_FAILED, oa.STATUS_QUOTE_INSUFFICIENT) else None),
        "consensus": consensus_summary({**item, **px}) if item else None,
        "other_section": other,
        # V3.1-T3（#424）：方向依據（現價、平均目標價、方向、目標漲跌幅、方向近期切換）。
        "direction": ((rec.result or {}).get("direction") if rec is not None else None),
    }


def _order(entries: list[dict], sort: str, direction: str | None) -> list[dict]:
    # V3.2（#443）：只有「策略與已發布共識同版本」的列參與排名；其餘（策略為上一版、尚未分析…）仍然顯示，
    # 排在最後、沒有名次——有舊策略的先、依代號。
    ranked = [e for e in entries if e["rank_eligible"]]
    rest = sorted((e for e in entries if not e["rank_eligible"]),
                  key=lambda e: (e["best"] is None, e["symbol"]))
    by_key = {(e["best"]["symbol"], e["best"]["family"]): e for e in ranked}
    ordered = [by_key[(r["symbol"], r["family"])]
               for r in sort_rows([e["best"] for e in ranked], sort, direction)]
    return [*ordered, *rest]


def _status(symbol: str, *, rec: OpportunityAnalysisRecord | None, item: dict | None,
            trading_day: str, now_iso: str, policy: oa.AnalysisPolicy,
            scheduled: Container[str], enabled: Sequence[str] | None = None) -> str:
    # V3.1-T14（#435）：畫面顯示已發布版本，但輸入有沒有變依**最新**版本（`latest_mean`）判斷。
    mean = (item.get("latest_mean", item.get("mean")) if item else None)
    month = (item.get("latest_target_month", item.get("target_month")) if item else None)
    # V3.2（#443）：版本比對——策略依據的共識版本 ≠ 已發布的共識版本＝策略為上一版（待重新分析）。
    return oa.display_status(rec, mean, trading_day, now_iso, policy,
                             scheduled=symbol in scheduled, month=month, enabled=enabled,
                             published_snapshot_id=(item.get("snapshot_id") if item else None))


STATE_CONSISTENT = "consistent"          # 結果的共識版本＝已發布版本
STATE_STALE = "stale_strategy"           # 策略為上一版：版本不同（或版本未知），舊收益率照原始依據顯示
STATE_NOT_ANALYZED = "not_analyzed"      # 已發布共識，但這檔還沒有任何策略結果
STATE_FAILED = "update_failed"           # 最近一次更新失敗，保留上一份有效結果
STATE_NO_CONSENSUS = "no_consensus"      # 連已發布的共識都還沒有


def single_state(rec: OpportunityAnalysisRecord | None, item: dict | None, status: str,
                 best: dict | None) -> dict:
    """V3.2（#443，manual-scan.md 第 7 節）：這一檔共識與策略的版本關係與排名資格。

    - 一致：正常排名；
    - 策略為上一版：顯示最新共識，舊收益率改灰、標原計算目標價，**不排名**；
    - 尚未分析：顯示共識，策略與收益率留空，不排名；
    - 更新失敗：保留上一份有效結果；只有與已發布共識同版本（狀態仍是已完成）才參與排名。
    沒有合格策略、資料不足等既有終態不是「尚未分析」——它們在版本一致時照自己的狀態顯示。"""
    published = item.get("snapshot_id") if item else None
    has_result = rec is not None and rec.computed_at is not None
    match = (None if (not has_result or published is None)
             else rec.consensus_snapshot_id == published)
    if item is None or published is None and not has_result and item.get("status") == "no_data":
        state = STATE_NO_CONSENSUS
    elif not has_result:
        state = (STATE_NOT_ANALYZED if status in (oa.STATUS_QUEUED, oa.STATUS_PENDING)
                 else STATE_NO_CONSENSUS if status == oa.STATUS_UNAVAILABLE
                 else STATE_NOT_ANALYZED)
    elif status == oa.STATUS_NEEDS_REANALYSIS:
        state = STATE_STALE
    elif last_attempt_of(rec) is not None:
        state = STATE_FAILED
    else:
        state = STATE_CONSISTENT
    eligible = (best is not None and status == oa.STATUS_DONE
                and state in (STATE_CONSISTENT, STATE_FAILED))
    return {"state": state, "version_match": match, "rank_eligible": eligible,
            "published_snapshot_id": published,
            "strategy_snapshot_id": rec.consensus_snapshot_id if has_result else None,
            # 策略實際計算用的目標價與月份：取結果本身保存的值，沒保存就是 None（畫面寫「原計算目標價未記錄」），
            # 不得以目前共識補上。
            "strategy_target_price": rec.target_price if has_result else None,
            "strategy_target_month": rec.target_month if has_result else None}


def boards(symbols: Sequence[str], families: Iterable[str], *,
           records: Mapping[str, OpportunityAnalysisRecord],
           items: Mapping[str, dict], trading_day: str, now_iso: str, sort: str,
           names: Mapping[str, str], policy: oa.AnalysisPolicy,
           scheduled: Container[str],
           other: Mapping[str, dict] | None = None,
           enabled: Sequence[str] | None = None,
           direction: str | None = None) -> dict[str, dict]:
    """每個策略類型一張完整排行榜：`{family: {"entries", "total"}}`（分頁由
    呼叫端切）。`scheduled` 是系統本來就會算的股票（系統推薦、我的關注），其餘還沒算過的
    顯示「待計算」。`enabled`＝目前全域啟用的策略類型，算結果時啟用的類型比現在少＝待重新分析。"""
    out: dict[str, dict] = {}
    families = list(families)
    all_families = list(enabled) if enabled is not None else families
    for family in families:
        entries = []
        for symbol in dict.fromkeys(symbols):
            item = items.get(symbol)
            rec = records.get(symbol)
            status = _status(symbol, rec=rec, item=item, trading_day=trading_day,
                             now_iso=now_iso, policy=policy, scheduled=scheduled,
                             enabled=enabled)
            entries.append(_entry(symbol, family, rec=rec, item=item, status=status,
                                  names=names, other=(other or {}).get(symbol),
                                  now_iso=now_iso, all_families=all_families))
        ordered = _order(entries, sort, direction)
        out[family] = {"entries": ordered, "total": len(ordered)}
    return out


def ranks(board: Mapping[str, dict]) -> dict[str, dict]:
    """排行榜上每檔的名次（1 起算，只算有最佳策略的）：給另一區標示用。"""
    out: dict[str, dict] = {}
    for family, b in board.items():
        n = 0
        for e in b["entries"]:
            if not e["rank_eligible"]:
                continue
            n += 1
            out.setdefault(e["symbol"], {})[family] = n
    return out


def detail(symbol: str, family: str, *, rec: OpportunityAnalysisRecord | None,
           item: dict | None, trading_day: str, now_iso: str,
           names: Mapping[str, str], policy: oa.AnalysisPolicy,
           scheduled: Container[str], enabled: Sequence[str] | None = None) -> dict:
    """展開一檔：該策略類型引擎保留的其他合格候選、共識明細，以及**五種時間**（各自標示、
    不互相冒充）與最近一次失敗的嘗試。"""
    fam = _family_result(rec, family) or {"kept": 0, "rows": []}
    by_family = {}
    for f in dict.fromkeys([*(enabled or []), family]):
        block = _family_result(rec, f) or {"kept": 0, "rows": []}
        by_family[f] = {"rows": block["rows"], "kept": block["kept"],
                        "family_status": _family_status(rec, f, _family_result(rec, f))}
    px = display_price_fields(item, rec, now_iso) if item is not None else {}
    status = _status(symbol, rec=rec, item=item, trading_day=trading_day,
                     now_iso=now_iso, policy=policy, scheduled=scheduled, enabled=enabled)
    no_candidates = (rec.result or {}).get("no_candidates") if rec else None
    times = times_of(rec)
    return {
        "symbol": symbol,
        "name": names.get(symbol),
        "family": family,
        "status": status,
        **single_state(rec, item, status,
                       fam["rows"][0] if fam.get("rows") and status != oa.STATUS_PARTIAL else None),
        "rows": fam["rows"],
        "by_family": by_family,        # V3.5（#495）：同一次讀取的全部啟用類型，展開時不必再打一次
        "shown": len(fam["rows"]),
        "kept": fam["kept"],
        "scope_note": ("引擎在唯一基準到期日（離 12 個月錨點最近的掛牌到期日）已分析的合格策略"
                       "（只列報酬大於 0 的），不是全市場無限制窮舉"),
        "family_status": _family_status(rec, family, fam),
        "direction": (rec.result or {}).get("direction") if rec else None,
        "computed_at": rec.computed_at if rec else None,
        "chain_as_of": rec.chain_as_of if rec else None,        # 抓取時間，不是行情時間
        "chain_source": rec.chain_source if rec else None,
        "times": times,
        "last_attempt": last_attempt_of(rec),
        "recency": market_session.recency(times["option_quote_time"], _now(now_iso))["kind"],
        "error": rec.error if rec else None,
        "no_candidates": no_candidates,
        "consensus": None if item is None else {
            "status": item["status"], "as_of": item["as_of"],
            "n_analysts": item["n_analysts"], "mean": item["mean"],
            "dispersion": item["dispersion"], "percentile": item["percentile"],
            "coverage": item["coverage"], "reasons": item["reasons"],
            "gate": item["gate"], "price": px["price"], "price_date": px["price_date"],
            "target_upside_pct": px["target_upside_pct"],
            "target_upside_reason": px["target_upside_reason"],
        },
    }
