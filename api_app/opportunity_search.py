"""機會搜尋：請求契約與「代表候選 → 結果列」投影（OS-04／#393，母票 #389 §5）。

端點本身（`POST /api/opportunity/search`）在 `api_app/main.py` 的
`create_app()` 裡——它必須走既有的 `_fetch_chain()`（Global Vendor Fuse、
429 退避）與既有的 `_analyze()`（引擎），這兩個都是 closure。這裡只放
不碰 I/O 的部分：

- `SearchRequest`：請求體驗證。
- `rows_for_symbol()`：把一次既有分析的 view，透過**既有**
  `store.representative_candidates_by_family()`（與劇本存檔同一個函式）
  取出每個家族的代表候選，再把同一個候選在 `candidate_pool` 裡的既有
  欄位**原值**搬進結果列。**不做任何損益、報酬、成本或過濾計算**
  （#389 §5.2）——結果列每一個數字都是引擎已經算好的值，只是換個名字。
- `sort_rows()`：依既有欄位排序（不產生新數字）。
- `no_candidates_detail()`／`missing_families()`（LIVE-T4／#400）：零候選或
  缺家族時，把引擎已經寫在 view 裡的原因（基準到期日、每個策略的狀態與
  訊息）照實搬出來——不重新判斷、不放寬過濾。

欄位對應（結果列 ← 既有來源）：

| 結果列 | 來源 |
|---|---|
| `family` | `representative_candidates_by_family()` 的 key |
| `subtype` | 代表候選 `strategy` |
| `candidate_key`／`legs`／`expiry` | 代表候選同名欄位（原樣） |
| `target_return` | 代表候選 `baseline_return`（與劇本頭條同口徑） |
| `entry_cost` | `candidate_pool[key].natural_cost`（每股，最差成交） |
| `max_loss_per_contract` | `candidate_pool[key].max_loss_per_contract`（每口） |
| `breakeven` | `candidate_pool[key].breakeven` |
| `buffer_days` | `candidate_pool[key].buffer_days` |

欄位名刻意不含 expected／probability／win（#389 §9 語意紀律）。

V3.1-T3（#424）：「最佳策略」的選取改走 `store.opportunity_candidates_by_family()`——
到期日不得早於目標月份（視窗內選離錨點最近、有資格的那期）、ROI 必須 > 0；沒有最佳
策略的 family 各有獨立的狀態（`FAMILY_STATUSES`：選擇權到期日不足、目標價成立仍無獲利
策略、方向不明確、沒有合格策略），不再全部混成「無合格策略」。排行榜讀取舊結果時用
同一組規則（`row_problem()`）再防一次，不改寫資料。使用者劇本（卡片、詳細頁、headline）
不受影響，仍是 baseline 規則。
"""
from __future__ import annotations

from datetime import date

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from option_chaser import store
from option_chaser.models import FAMILIES, STRATEGY_FAMILY
from option_chaser.report import STRATEGY_LABELS

from .opportunity_analysis import SELECTION_RULE as _SELECTION_RULE
from .opportunity_settings import SORTS

# 一次搜尋最多處理幾檔（#389 §9，數值待 #386）；`create_app(opportunity_fetch_cap=)`
# 與環境變數 `OPPORTUNITY_FETCH_CAP` 可覆寫。
DEFAULT_FETCH_CAP = 50

# `quote_insufficient`（V3.1-T2／#423）：選擇權報價不足（休市、盤前、上游暫時沒有報價）——
# 不是沒有策略；這一檔沒有寫結果，稍後再按（`next_retry_at` 之後）。
FAILURE_REASONS = ("fetch_failed", "no_candidates", "invalid_month",
                   "analysis_failed", "expiry_insufficient", "no_profitable_strategy",
                   "direction_unclear", "quote_insufficient")


class SearchRequest(BaseModel):
    """`POST /api/opportunity/search` 的請求體；每個欄位都可省略。

    - `symbols`：省略＝目前入選清單；續跑時傳回上次的 `remaining`。
    - `strategies`／`sort`：省略＝使用者的 `opportunity_search` 設定。"""
    model_config = ConfigDict(extra="forbid")

    # 上限＝一次搜尋處理量的十倍，擋掉超長清單（含 400 訊息逐一回顯）。
    symbols: list[str] | None = Field(default=None, min_length=1,
                                      max_length=DEFAULT_FETCH_CAP * 10)
    strategies: list[Literal[FAMILIES]] | None = Field(  # type: ignore[valid-type]
        default=None, min_length=1)
    sort: Literal[SORTS] | None = None  # type: ignore[valid-type]


def scenario_params(symbol: str, item: dict, target_month: str,
                    families: list[str]) -> dict:
    """Consensus Scenario 參數（#389 §5.1）：搜尋用這組參數（全部選取的
    家族）跑分析；每個結果列的 `scenario` 是同一組參數、但 `strategies`
    只留該列家族（`rows_for_symbol`），前端「存成劇本」原封不動送進既有
    `POST /api/scenarios`。best／worst 不帶（#383 預設）。"""
    return {"symbol": symbol, "target_price": item["mean"],
            "target_month": target_month, "strategies": list(families)}


def consensus_summary(item: dict) -> dict:
    """結果列附帶的共識摘要；股價欄位（V2-05／#407）是共識更新時存下的目前
    股價，**不是**這次選擇權搜尋帶回的 spot。"""
    return {key: item[key] for key in
            ("mean", "n_analysts", "dispersion", "percentile", "as_of", "coverage",
             "price", "price_date", "price_at", "price_kind",
             "target_upside_pct", "target_upside_reason")} | {
        # V3.1-T16（#437）：有效月份不足（`insufficient_history`）時 PR 不排序——畫面照實說，不顯示 PR。
        "status": item.get("status"), "history_points": item.get("history_points"),
        # V3.1-T14（#435）：這份共識摘要出自哪一個共識版本（可追溯）。
        "snapshot_id": item.get("snapshot_id"),
        # V3.1 收尾：有分析師資料、但還沒有已發布版本（第一次使用、V3 資料剛遷移、掃描期間新增）
        # 時的最新資料日期；畫面標「尚未發布」，不拿它冒充已發布的共識。
        "unpublished_as_of": item.get("unpublished_as_of")}


#: V3.1-T11（#432）：選取規則版本（定義在 `opportunity_analysis`，`inputs_changed` 用它判斷舊結果）。
SELECTION_RULE = _SELECTION_RULE


def expiry_selection(view: dict | None, *, target_month: str) -> dict:
    """這次分析的到期日依據：目標月份、12 個月錨點（目標月份第三個星期五）、實際分析的基準到期日、
    與錨點相差的天數（負＝早於錨點）。日期差由後端算好，畫面只顯示。"""
    from option_chaser.timeframe import TargetMonth, calendar_anchor
    anchor = calendar_anchor(TargetMonth.from_key(target_month))
    expiry = (view or {}).get("baseline_expiry")
    gap = (date.fromisoformat(expiry) - anchor).days if expiry else None
    return {"target_month": target_month, "anchor": anchor.isoformat(), "expiry": expiry,
            "gap_days": gap}


def selection(view: dict | None, *, scenario: dict) -> dict:
    """這次分析每個 family 的最佳策略選取（`store.opportunity_candidates_by_family()`）。"""
    return store.opportunity_candidates_by_family(
        view, target_month=scenario["target_month"])


def rows_for_symbol(view: dict, *, item: dict, scenario: dict) -> list[dict]:
    """一檔股票一次分析的結果列（每個有最佳策略的家族一列）。沒有任何家族有最佳策略
    → 空清單（原因看 `family_statuses()`）。"""
    # 「存成劇本」只帶這一列的家族（#408 AC：詳細頁＝被點的那一列）；單一家族
    # 劇本的冠軍就是這個代表候選——同一個候選池、同一個排序鍵，只是分組粒度
    # 不同。
    return [candidate_row(view, sel["candidates"][0], item=item, scenario=scenario,
                          family=family)
            for family, sel in selection(view, scenario=scenario).items()
            if sel["status"] == store.SELECTION_OK]


def candidate_row(view: dict, rep: dict, *, item: dict, scenario: dict,
                  family: str) -> dict:
    """一個候選的結果列（與 `rows_for_symbol()` 同一個形狀）。"""
    candidate = (view.get("candidate_pool") or {})[rep["candidate_key"]]
    return {
        "symbol": scenario["symbol"],
        "family": family,
        "subtype": rep["strategy"],
        "candidate_key": rep["candidate_key"],
        "legs": rep["legs"],
        "expiry": rep["expiry"],
        "target_month": scenario["target_month"],
        # V3.1-T11（#432）：12 個月錨點與實際到期日的天數差（畫面顯示「比錨點早／晚 N 天」）。
        **{k: v for k, v in expiry_selection(view, target_month=scenario["target_month"]).items()
           if k in ("anchor", "gap_days")},
        "buffer_days": candidate["buffer_days"],
        "entry_cost": candidate["natural_cost"],
        "max_loss_per_contract": candidate["max_loss_per_contract"],
        "target_return": rep["baseline_return"],
        "breakeven": candidate["breakeven"],
        "consensus": consensus_summary(item),
        # V3.1-T17（#438）：可人工驗算的收益率明細——共用計算機已算好的值原樣投影，不另算。
        "verify": verify_detail(candidate, target_price=float(scenario["target_price"])),
        "scenario": {**scenario, "strategies": [family]},
    }


#: 「條件收益率」的固定說明（畫面原文）。
CONDITIONAL_RETURN_NOTE = "條件收益率＝股價到期時剛好等於平均目標價的情況"
_VERIFY_LEG_FIELDS = ("contract_symbol", "side", "option_type", "strike", "expiry",
                      "bid", "ask", "premium", "quantity", "last_trade_time")


def verify_detail(candidate: dict, *, target_price: float) -> dict:
    """V3.1-T17（#438）：一個候選的收益率驗算明細。**全部是共用計算機序列化好的值**（`store._candidate`）：
    各腿合約代碼／買賣／履約價／到期日／Bid／Ask／實際採用的權利金／最後成交時間（不是報價時間），
    合約乘數、每股與每口成本、損益兩平、目標價、到期達標時的合約價值、淨獲利、條件收益率。
    這裡只挑欄位，不做任何金融運算；舊版候選缺欄位時照實為 None（畫面說「舊結果沒有驗算明細」）。

    進得了候選的腿都已通過共用計算機的報價健全性檢查（#431：確定不合理的報價與可執行矛盾的價格面
    不參與排名）；`quality_flags` 是只標示、不排除的品質提醒（寬價差、Ask 單調性）。"""
    flags = [name for name, on in (("wide_spread", candidate.get("wide_spread_warning")),
                                   ("ask_monotonicity", candidate.get("monotonicity_warning")))
             if on]
    return {
        "multiplier": candidate.get("multiplier"),
        "legs": [{k: leg.get(k) for k in _VERIFY_LEG_FIELDS} for leg in candidate["legs"]],
        "quote_check": "passed",
        "quality_flags": flags,
        "cost_per_share": candidate["natural_cost"],
        "cost_per_contract": candidate["capital_per_contract"],
        "breakeven": candidate["breakeven"],
        "target_price": target_price,
        "value_per_share": candidate.get("baseline_value"),
        "value_per_contract": candidate.get("value_per_contract"),
        "pnl_per_share": candidate["baseline_pnl"],
        "pnl_per_contract": candidate.get("pnl_per_contract"),
        "return": candidate["baseline_return"],
        "note": CONDITIONAL_RETURN_NOTE,
    }


#: V3.1-T12（#433）：存成劇本時保存的原始推薦標示（畫面原文）。
ORIGIN_SCOPE_LABEL = "來自分析師的基準到期日分析"
ORIGIN_MISSING_LABEL = "尚未產生"


def published_row(rec, *, family: str, candidate_key: str) -> dict | None:
    """已發布機會分析記錄裡、這個策略類型的某一列（排行榜顯示的同一份）；找不到 → None。"""
    if rec is None or not isinstance(rec.result, dict):
        return None
    block = (rec.result.get("families") or {}).get(family) or {}
    return next((r for r in block.get("rows") or [] if r.get("candidate_key") == candidate_key),
                None)


def scenario_origin(rec, row: dict, *, saved_at: str, strategies: list[str]) -> dict:
    """V3.1-T12（#433）：存成劇本時保存的原始推薦——`published_row()` 取出的那一列原樣保存。

    零額外上游請求、零重新計算：所有數字都是記錄裡已存的那一列（與排行榜顯示的同一份），
    另附可追溯的依據（共識版本、資料時間、選擇權來源、選取規則）。機會只存精簡結果——完整
    計算機分析（Heatmap、全部到期日、原始行情快照、歷史）**不偽造**：`missing` 照實列出
    「尚未產生」，等使用者主動「重新整理」才跑完整分析。"""
    times = rec.result.get("times") or {}
    return {
        "source": "opportunity",
        "scope": "baseline",
        "scope_label": ORIGIN_SCOPE_LABEL,
        "saved_at": saved_at,
        "recommendation": {k: v for k, v in row.items() if k != "scenario"},
        # 保存當時的劇本條件（判斷「劇本條件已修改」用；原始推薦本身永遠不改）。
        # 策略類型記**實際存下的那一組**（V3.5 D2：全部已啟用），不是被點那一列的類型——否則剛存好就被標成
        # 「劇本條件已修改」。被點的那一個策略在 `recommendation`。
        "scenario": {**{k: row["scenario"][k] for k in ("target_price", "target_month")},
                     "strategies": strategies},
        "consensus_snapshot_id": rec.consensus_snapshot_id,
        "selection_rule": rec.result.get("selection_rule"),
        "expiry_selection": rec.result.get("expiry_selection"),
        "chain_source": rec.chain_source,
        "times": {**times, "fetched_at": rec.chain_as_of, "computed_at": rec.computed_at},
        "missing": {"full_analysis": ORIGIN_MISSING_LABEL},
    }


def family_rows(view: dict, *, item: dict, scenario: dict,
                limit: int | None = None) -> dict[str, dict]:
    """V3-03（#412）：每個有最佳策略的 family 的候選列（報酬由高到低，第一列＝
    `rows_for_symbol()` 那一列），`kept`＝引擎在選定到期日保留且 ROI > 0 的合格候選數，
    `rows` 最多 `limit` 列。沒有任何 family 有最佳策略 → 空 dict。"""
    out = {}
    for family, sel in selection(view, scenario=scenario).items():
        if sel["status"] != store.SELECTION_OK:
            continue
        reps = sel["candidates"]
        shown = reps if limit is None else reps[:limit]
        out[family] = {"kept": len(reps),
                       "rows": [candidate_row(view, rep, item=item, scenario=scenario,
                                              family=family) for rep in shown]}
    return out


# ---------- 沒有最佳策略的原因（各自獨立的狀態，V3.1-T3／#424） ----------

EXPIRY_INSUFFICIENT = store.SELECTION_EXPIRY_INSUFFICIENT
NO_PROFITABLE = store.SELECTION_NO_PROFITABLE
DIRECTION_UNCLEAR = "direction_unclear"
NO_CANDIDATES = "no_candidates"
# V3.1-T9（#428）：引擎超過安全上限、這個策略類型本輪沒算完。**絕不**寫成「沒有合格策略」。
TIMED_OUT = "timed_out"
FAMILY_STATUSES = (EXPIRY_INSUFFICIENT, NO_PROFITABLE, DIRECTION_UNCLEAR, NO_CANDIDATES,
                   TIMED_OUT)

# 畫面文案由前端各有一份（`src/Leaderboard.tsx`），測試守住兩邊同一組字。
FAMILY_STATUS_LABELS = {
    EXPIRY_INSUFFICIENT: "選擇權到期日不足",
    NO_PROFITABLE: "目標價成立仍無獲利策略",
    DIRECTION_UNCLEAR: "方向不明確",
    NO_CANDIDATES: "沒有合格策略",
    TIMED_OUT: "計算逾時",
}


def family_statuses(view: dict, *, scenario: dict, families: list[str]) -> dict[str, dict]:
    """沒有最佳策略的 family → `{"code", "label", "message"}`（四種原因各自獨立，不混成
    「無合格策略」）。有最佳策略的 family 不在其中。只讀 view 與選取結果，不重新判斷。

    - 方向不明確：目標價＝現價（`direction == "flat"`），引擎的方向閘門擋下所有單腿
      與價差——是方向沒有意義，不是沒有可用策略；
    - 目標價成立仍無獲利策略：基準到期日有候選，但最佳的 ROI ≤ 0；
    - 沒有合格策略：基準到期日這個 family 完全沒有候選（引擎自己的原因在 `no_candidates`）——
      不會到別的到期日補（V3.1-T11／#432）；
    - 「選擇權到期日不足」只留給 #432 之前的舊紀錄，新結果不再產生；
    - 計算逾時（V3.1-T9／#428）：這個 family 有策略超過引擎安全上限、本輪沒算完——結果不完整，
      所以不管其他原因，一律說「計算逾時」，**不是**沒有合格策略，也不算有效完成。"""
    sel = selection(view, scenario=scenario)
    flat = (view or {}).get("direction") == "flat"
    timed_out = {STRATEGY_FAMILY.get(r.get("strategy"), r.get("strategy"))
                 for r in (view or {}).get("results") or () if r.get("status") == "timed_out"}
    out: dict[str, dict] = {}
    for family in families:
        picked = sel.get(family)
        if picked is not None and picked["status"] == store.SELECTION_OK:
            continue
        if family in timed_out:
            code = TIMED_OUT
            message = ("分析耗時超過安全上限，這個策略類型本輪沒有算完；"
                       "不是沒有合格策略，請手動重新分析")
        elif flat:
            code = DIRECTION_UNCLEAR
            message = "目標價等於現價，看不出方向（Call／Put 都不適用）；不是沒有可用策略"
        elif picked is None:
            code = NO_CANDIDATES
            base = (view or {}).get("baseline_expiry")
            message = (f"基準到期日 {base} 沒有符合流動性與報價條件的合約（不改用其他到期日）"
                       if base else "選擇權鏈沒有可交易的到期日")
        else:
            code = NO_PROFITABLE
            best = picked["candidates"][0]["baseline_return"]
            message = (f"到期日 {picked['expiry']} 的最佳策略在股價達到平均目標價時"
                       f"報酬率 {best * 100:.1f}%（不大於 0），不列入推薦")
        out[family] = {"code": code, "label": FAMILY_STATUS_LABELS[code], "message": message}
    return out


def direction_info(view: dict, *, item: dict) -> dict:
    """每筆結果存並顯示的方向依據（V3.1-T3／#424）：所用現價、平均目標價、方向、目標
    漲跌幅。不加任何漲跌幅門檻——方向沿用 `derive_direction`（只有完全相等才是 flat）。"""
    meta = view.get("meta") or {}
    return {"direction": view.get("direction"), "spot": meta.get("spot"),
            "target_price": item.get("mean"), "target_move": meta.get("target_move"),
            "flipped": False}


def flipped(previous: dict | None, current: dict | None, *, same_mean: bool) -> bool:
    """同一個平均目標價下，方向和上一次完成的分析不同（例如現價在目標價附近來回）。
    只標示、**照常排名**（Owner 裁決 5：不設任何門檻）。"""
    prev = (previous or {}).get("direction")
    cur = (current or {}).get("direction")
    return bool(same_mean and prev and cur and prev != cur)


def row_problem(row: dict) -> str | None:
    """讀取舊結果時的第二道防線：這一列不該當成最佳策略的原因，沒有問題回 `None`。
    ROI ≤ 0 → `no_profitable_strategy`。V3.1-T11（#432）：「到期日早於目標月份」的防線已移除
    ——12 個月公平比較的基準期本來就可能早於目標月份，擋掉它會藏住合法的結果。
    只用來決定顯示，不改寫資料。"""
    ret = row.get("target_return")
    if ret is not None and ret <= 0:
        return NO_PROFITABLE
    return None


def _engine_reasons(results) -> list[dict]:
    """引擎對每個策略的狀態與訊息（`view["results"]` 原值）。"""
    return [{"strategy": r["strategy"], "status": r["status"],
             "message": r["message"], "n_qualified": r["n_qualified"]}
            for r in results]


def _label(strategy: str) -> str:
    return STRATEGY_LABELS.get(strategy, strategy)


def no_candidates_detail(view: dict, *, symbol: str, target_month: str) -> dict:
    """零候選時把引擎已經算好的原因照實搬出來（LIVE-T4／#400）。只讀既有
    view 欄位，不重新判斷、不放寬任何過濾：

    - `baseline_expiry`：最接近目標月份的到期日——劇本頭條（與這裡的代表
      候選）只取這一期（`store.representative_candidates_by_family()`）。
    - `other_expiries`：其他**有**合格候選的到期日（`expiry_groups` 裡有列
      的期）。真實 chain 的長天期合約常常沒有報價，基準期全被剔除而近月
      仍有候選時，使用者才知道不是整條鏈都不能用。
    - `strategies`：引擎對每個策略的狀態與訊息（`view["results"]` 原值）；
      方向不適用而沒跑的（`skipped_direction`）不是原因，略過。
    """
    baseline = view.get("baseline_expiry")
    others = [g["expiry"] for g in view.get("expiry_groups") or ()
              if g["rows"] and g["expiry"] != baseline]
    strategies = _engine_reasons(r for r in view.get("results") or ()
                                 if r["status"] != "skipped_direction")
    parts = [f"{symbol} 在基準到期日 {baseline}（最接近目標月份 {target_month}）"
             "沒有合格候選" if baseline else f"{symbol} 的選擇權鏈沒有可用的到期日"]
    if others:
        parts.append(f"其他到期日有合格候選（{'、'.join(others)}），"
                     "但劇本頭條只取基準到期日")
    parts += [f"{_label(r['strategy'])}：{r['message']}"
              for r in strategies if r["status"] != "ok" and r["message"]]
    return {"message": "；".join(parts), "baseline_expiry": baseline,
            "other_expiries": others, "strategies": strategies}


# 與前端 `src/family.ts` 的家族顯示名稱同一組字。
FAMILY_LABELS = {"single-leg": "Call / Put", "vertical-spread": "Vertical Spread",
                 "butterfly": "Butterfly"}


def missing_families(view: dict, *, symbol: str, families: list[str],
                     rows: list[dict], scenario: dict | None = None) -> dict | None:
    """有結果的股票，某個選了的家族卻沒有列（LIVE-T4／#400：真實 chain 的
    長天期流動性差）→ 說是哪個家族、為什麼：引擎對每個策略的原話
    （`view["results"]` 原值），以及（V3.1-T3／#424，給了 `scenario` 時）這個
    家族沒有最佳策略的獨立原因——選擇權到期日不足、目標價成立仍無獲利策略、
    沒有合格策略。方向不適用（`skipped_direction`，引擎本來就不跑）不算缺。
    都齊了 → `None`。"""
    present = {r["family"] for r in rows}
    ran = [r for r in view.get("results") or ()
           if r["status"] != "skipped_direction"
           and STRATEGY_FAMILY.get(r["strategy"]) in families
           and STRATEGY_FAMILY[r["strategy"]] not in present]
    missing = [f for f in families if any(STRATEGY_FAMILY[r["strategy"]] == f for r in ran)]
    if not missing:
        return None
    strategies = _engine_reasons(ran)
    statuses = (family_statuses(view, scenario=scenario, families=missing)
                if scenario is not None else {})
    parts = []
    for r in strategies:
        family = STRATEGY_FAMILY[r["strategy"]]
        st = statuses.get(family)
        if st is not None and st["code"] != NO_CANDIDATES:
            parts.append(f"{FAMILY_LABELS[family]}：{st['label']}（{st['message']}）")
        else:
            parts.append(f"{_label(r['strategy'])}："
                         f"{r['message'] or '基準到期日沒有合格候選'}")
    out = {"symbol": symbol, "families": missing, "strategies": strategies,
           "message": f"{symbol} 的 {'、'.join(FAMILY_LABELS[f] for f in missing)} "
                      f"沒有結果：{'；'.join(dict.fromkeys(parts))}"}
    if statuses:
        out["statuses"] = statuses
    return out


_SORT_KEYS = {
    # 目標價情境報酬由高到低（同既有 Scenario Bet Ranking 口徑）。
    "return": lambda r: -r["target_return"],
    "cost": lambda r: r["entry_cost"],
    "max_loss": lambda r: r["max_loss_per_contract"],
}


# 每個排序指標的預設方向（也是 `_SORT_KEYS` 本身的方向）：報酬高→低，成本與最大損失低→高。
DIRECTIONS = ("asc", "desc")
DEFAULT_DIRECTIONS = {"return": "desc", "cost": "asc", "max_loss": "asc"}


def sort_rows(rows: list[dict], sort: str, direction: str | None = None) -> list[dict]:
    """依既有欄位排序；`direction` 不給就是該指標的預設方向。同值一律依 (symbol, family) 保持決定性。"""
    sign = 1 if (direction or DEFAULT_DIRECTIONS[sort]) == DEFAULT_DIRECTIONS[sort] else -1
    return sorted(rows, key=lambda r: (sign * _SORT_KEYS[sort](r), r["symbol"], r["family"]))
