/**
 * 分析師頁「掃描設定」面板（OS-02／#391 起是設定頁「機會搜尋」區塊；UX-02／#475 搬進分析師頁，
 * 檔名與內部名稱不變）——只給 Super User／Super Admin（分析師頁自己依角色守門）。
 *
 * **只搬操作介面**：儲存的欄位、預設值、`PUT /api/settings` 部分更新、後端驗證、權限與計算都不變，
 * 搬遷不重置任何已存的值。六項設定分兩組，套用方式各自沿用今天的行為：
 *
 * - 「排行榜顯示」（點選後立即套用）：策略類型（**單選**，寫 `strategies`、只帶一個值）、排序方式（`sort`）。
 *   由分析師頁持有狀態（`family`／`sort`），改了就存並重讀一次已發布的排行榜。
 * - 「篩選門檻與掃描範圍」（按「儲存」後生效）：歷史共識排名門檻 PR ≥、分析師分歧率上限、掃描股票範圍、
 *   自訂 Ticker 清單。「恢復預設」是真的存檔，只送那一道門檻。
 *
 * 任何設定變更（含立即套用的兩項）**都不啟動掃描或任何分析**——掃描只由頁首「刷新行情」啟動；
 * 儲存後最多重新讀一次已發布的排行榜（唯讀、0 上游）。
 *
 * 幾條刻意的決定（沿用 OS-02）：
 * - V2-03（#405）：第一道門檻以 PR 輸入，存回的仍是原百分位 `percentile_max = 100 − PR`（`dispersionRank.ts`）。
 * - 存檔的資料來源兩列照**已存的值**（`view`）帶上，不帶別處還沒按儲存的草稿。
 * - 值的驗證交給後端：輸入框清空或打了不合法的數字照樣送出，畫面顯示後端回來的訊息。
 * - 選項（掃描股票範圍文案、排序、預設值）由後端給。S&P 500 成分股旁照後端給的值顯示檔數與清單版本日期（V2-01／#404）。
 * - 面板一律掛著、用 `hidden` 切換可見度（跟建立劇本面板同一個教訓，#75）：打到一半不小心收合，草稿不會被清掉。
 */
import { useId, useState } from "react";

import {
  saveSettings,
  type OpportunitySearchPatch,
  type OpportunitySearchSettings as Opp,
  type SettingsView,
  type UniverseOption,
} from "./api";
import {
  PR_HISTORY_EXPLAINER,
  percentileMaxFromPrInput,
  prInputError,
  prInputFromPercentileMax,
  prThresholdLabel,
} from "./dispersionRank";
import MetricInfo from "./MetricInfo";
import type { MetricHelpKey } from "./metricHelp";
import { BOARD_LABELS } from "./opportunityText";

/** 面板的 DOM id：頁首「掃描設定」按鈕的 `aria-controls` 指向它。 */
export const SCAN_SETTINGS_ID = "scan-settings";

type Threshold = "percentile_max" | "dispersion_max";

/** 每道門檻的輸入單位：畫面上的值 ↔ 已存的值（API 欄位不變）。 */
const THRESHOLDS: Array<{
  key: Threshold;
  label: string;
  hint: string;
  /** ⓘ 說明（V2-04／#406）。 */
  help: MetricHelpKey;
  /** 已存的值 → 輸入框的值。 */
  toInput: (stored: number) => number;
  /** 輸入框的字串 → 要存的值（不是數字就原字串照送，讓後端回訊息）。 */
  fromInput: (text: string) => number | string;
  /** 已存的值 → 「預設 …」「已恢復預設（…）」裡的寫法。 */
  describe: (stored: number) => string;
}> = [
  {
    key: "percentile_max",
    label: "歷史共識排名門檻：PR ≥",
    hint: PR_HISTORY_EXPLAINER,
    help: "dispersionRank",
    toInput: prInputFromPercentileMax,
    fromInput: percentileMaxFromPrInput,
    describe: prThresholdLabel,
  },
  {
    key: "dispersion_max",
    label: "分析師分歧率上限（%）",
    hint: "分析師目標價的標準差 ÷ 平均",
    help: "dispersionRate",
    toInput: (stored) => stored,
    fromInput: numberOrRaw,
    describe: (stored) => `${stored}%`,
  },
];

const THRESHOLD_BY_KEY = Object.fromEntries(THRESHOLDS.map((t) => [t.key, t])) as
  Record<Threshold, (typeof THRESHOLDS)[number]>;

/** 「按儲存後生效」那一組的草稿（策略類型與排序是點選即存，不在草稿裡）。 */
interface Draft {
  percentile_max: string;
  dispersion_max: string;
  universe_id: string;
  customText: string;
}

function draftFrom(opp: Opp): Draft {
  return {
    percentile_max: String(THRESHOLD_BY_KEY.percentile_max.toInput(opp.percentile_max)),
    dispersion_max: String(THRESHOLD_BY_KEY.dispersion_max.toInput(opp.dispersion_max)),
    universe_id: opp.universe_id,
    customText: opp.custom_symbols.join(", "),
  };
}

/** 能解析成數字就送數字；否則把原字串送出，讓後端回它的驗證訊息。 */
function numberOrRaw(text: string): number | string {
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) ? n : text;
}

/** 逗號（含全形）、空白、換行都當分隔；順手轉成大寫。後端會再 canonical 化
 *  一次（大小寫、`BRK-B`／`brk/b` → `BRK.B`，#404）才驗證，去重與合法性由
 *  後端判斷。 */
function parseSymbols(text: string): string[] {
  return text.split(/[\s,，、]+/).filter(Boolean).map((s) => s.toUpperCase());
}

/** 範圍選項後面的「（503 檔，版本 2026-11-08）」；自訂清單沒有固定檔數，不顯示。
 *  舊後端沒有 `version_date` 時只顯示檔數。 */
function universeFacts(u: UniverseOption): string {
  if (u.symbol_count == null) return "";
  const version = u.version_date ? `，版本 ${u.version_date}` : "";
  return `（${u.symbol_count} 檔${version}）`;
}

/** 草稿跟已存的值有沒有差（顯示「有未儲存的修改」）。 */
function isDirty(draft: Draft, saved: Draft): boolean {
  return (Object.keys(saved) as (keyof Draft)[]).some((k) => draft[k] !== saved[k]);
}

export interface ScanSettingsProps {
  view: SettingsView;
  /** 存好之後回來的設定（頁面據此更新並重讀一次排行榜）。 */
  onSaved: (next: SettingsView) => void;
  /** 目前排行榜顯示的策略類型（單選）與可選的類型。 */
  family: string;
  families: readonly string[];
  onFamily: (family: string) => void;
  /** 目前排序方式（後端的 sort id）。 */
  sort: string;
  onSort: (sort: string) => void;
  open: boolean;
}

/** 舊後端（回滾期間的過期分頁）沒有 `opportunity_search_options` 時不渲染，
 *  不讓整個分析師頁崩潰。 */
export default function OpportunitySearchSettings(props: ScanSettingsProps) {
  if (!props.view.opportunity_search_options || !props.view.opportunity_search) return null;
  return <ScanSettingsForm {...props} />;
}

function ScanSettingsForm({
  view, onSaved, family, families, onFamily, sort, onSort, open,
}: ScanSettingsProps) {
  const options = view.opportunity_search_options;
  const familyLabelId = useId();
  const savedDraft = draftFrom(view.opportunity_search);
  const [draft, setDraft] = useState<Draft>(() => savedDraft);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const dirty = isDirty(draft, savedDraft);

  function edit(patch: Partial<Draft>) {
    setDraft((prev) => ({ ...prev, ...patch }));
    // 改了就把上一次的「已儲存」收掉——留著會讓人以為剛改的也存好了。
    setNotice(null);
  }

  async function put(opportunity: OpportunitySearchPatch): Promise<SettingsView | null> {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const next = await saveSettings({
        market_data: { mode: view.market_data.mode, provider: view.market_data.provider },
        historical_iv: { mode: view.historical_iv.mode, provider: view.historical_iv.provider },
        opportunity_search: opportunity,
      });
      onSaved(next);
      return next;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    const prError = prInputError(draft.percentile_max);
    if (prError) {
      setNotice(null);
      setError(prError);
      return;
    }
    const next = await put({
      universe_id: draft.universe_id,
      custom_symbols: parseSymbols(draft.customText),
      percentile_max: THRESHOLD_BY_KEY.percentile_max.fromInput(draft.percentile_max),
      dispersion_max: THRESHOLD_BY_KEY.dispersion_max.fromInput(draft.dispersion_max),
    });
    if (next) {
      setDraft(draftFrom(next.opportunity_search));
      setNotice("已儲存");
    }
  }

  async function restore(key: Threshold) {
    const t = THRESHOLD_BY_KEY[key];
    const next = await put({ [key]: options.defaults[key] });
    if (next) {
      setDraft((prev) => ({ ...prev, [key]: String(t.toInput(next.opportunity_search[key])) }));
      setNotice(`已恢復預設（${t.describe(options.defaults[key])}）`);
    }
  }

  return (
    <section id={SCAN_SETTINGS_ID} className="card scan-settings" aria-label="掃描設定" hidden={!open}>
      <div className="scan-settings-head">
        <h2 className="scan-settings-title">掃描設定</h2>
        <span className="caption">只影響分析師頁 · 任何變更都不會自動開始掃描</span>
      </div>

      <section className="scan-settings-group" aria-label="排行榜顯示">
        <h3 className="scan-settings-sub">
          排行榜顯示 <span className="caption">· 點選後立即套用</span>
        </h3>
        <div className="settings-field">
          <span id={familyLabelId} className="caption">策略類型（單選）</span>
          <div className="lb-seg scan-settings-seg" role="radiogroup" aria-labelledby={familyLabelId}>
            {families.map((f) => (
              <button key={f} type="button" role="radio" aria-checked={family === f}
                      className={family === f ? "is-on" : undefined}
                      onClick={() => onFamily(f)}>{BOARD_LABELS[f] ?? f}</button>
            ))}
          </div>
          <span className="caption">只切換排行榜顯示的策略類型，不重新計算</span>
        </div>
        <label className="settings-field">
          <span className="caption">排序方式</span>
          <select className="settings-select" aria-label="排序方式" value={sort}
                  onChange={(e) => onSort(e.target.value)}>
            {options.sorts.map((s) => (
              <option key={s.id} value={s.id}>{s.label}</option>
            ))}
          </select>
        </label>
      </section>

      <section className="scan-settings-group" aria-label="篩選門檻與掃描範圍">
        <h3 className="scan-settings-sub">
          篩選門檻與掃描範圍 <span className="caption">· 按「儲存」後生效</span>
        </h3>

        {THRESHOLDS.map(({ key, label, hint, help, describe }) => (
          <div className="settings-field" key={key}>
            <span className="settings-label-row">
              <label className="caption" htmlFor={`opp-${key}`}>{label}</label>
              <MetricInfo metric={help} />
            </span>
            <div className="settings-threshold-row">
              <input
                id={`opp-${key}`}
                className="settings-input"
                type="number"
                // PR 門檻只收整數（畫面上的 PR 向下取整，見 `prInputError()`）；
                // 分歧率上限可以有小數。
                inputMode={key === "percentile_max" ? "numeric" : "decimal"}
                min={0}
                max={100}
                step={key === "percentile_max" ? 1 : "any"}
                value={draft[key]}
                onChange={(e) => edit({ [key]: e.target.value } as Partial<Draft>)}
              />
              <button
                type="button"
                className="pbtn line sm"
                onClick={() => void restore(key)}
                disabled={busy}
              >
                恢復預設
              </button>
            </div>
            <p className="caption">
              {hint}（預設 {describe(options.defaults[key])}）
            </p>
          </div>
        ))}

        <fieldset className="settings-fieldset" aria-labelledby="opp-universe-legend">
          <legend className="caption settings-label-row">
            <span id="opp-universe-legend">掃描股票範圍</span>
            <MetricInfo metric="scanUniverse" />
          </legend>
          {options.universes.map((u) => (
            <label className="settings-choice" key={u.id}>
              <input
                type="radio"
                name="opp-universe"
                checked={draft.universe_id === u.id}
                onChange={() => edit({ universe_id: u.id })}
              />
              <span>{u.label}{universeFacts(u)}</span>
            </label>
          ))}
          {draft.universe_id === "custom" && (
            <div className="settings-field">
              <label className="caption" htmlFor="opp-custom-symbols">Ticker 清單</label>
              <textarea
                id="opp-custom-symbols"
                className="settings-input"
                rows={3}
                value={draft.customText}
                onChange={(e) => edit({ customText: e.target.value })}
              />
              <p className="caption">
                以逗號或空白分隔，最多 {options.custom_symbols_max} 檔
              </p>
            </div>
          )}
        </fieldset>

        {error && (
          <p className="notice error" role="alert">
            {error}
          </p>
        )}

        <div className="settings-actions">
          <button type="button" className="pbtn sm" onClick={() => void save()} disabled={busy}>
            {busy ? "儲存中……" : "儲存"}
          </button>
          {dirty && <span className="scan-settings-dirty">有未儲存的修改</span>}
        </div>
        {notice && (
          <p className="caption" role="status">
            {notice}
          </p>
        )}
        <p className="caption">
          儲存後只重新讀取排行榜，不會開始掃描；要用新範圍重新掃描，請按「刷新行情」。
        </p>
      </section>
    </section>
  );
}
