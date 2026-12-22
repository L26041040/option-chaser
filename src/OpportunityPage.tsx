/**
 * 分析師頁（V3-05／#414；V3.2 #444 依已採認設計稿重構；UX-01／#474 使用者可見名稱由「機會」改為「分析師」，
 * 路由與內部名稱不變；UX-02／#475 極簡頁首。畫面規格：`docs/spec/options-scanner/analysts-ux.md`）。
 *
 * 版面由上到下：頁首（只有「掃描設定」「刷新行情」兩顆主要操作）→〔掃描設定面板，預設收合〕→ 掃描進度區 →
 * 排行榜（一張卡：標題列有「名詞說明」與唯讀摘要；兩個群組「我的關注」「系統推薦」，各自排名、不混排；桌面有表頭）
 * → 一句免責說明 → 分析師資料（進階，收合）。
 *
 * - 策略類型是**單選**（Call / Put 與 Spread 各自呈現），記住使用者上次的選擇，首次預設 Spread；策略類型與排序都在
 *   「掃描設定」面板裡（點選即存並重排已發布的結果，不啟動掃描）。
 * - 掃描逐檔發布（V3.2 #443）：每批回應之後、已發布成果有變就重讀排行榜（只讀資料庫、0 上游）；
 *   重讀時保留展開的股票、它裡面的展開狀態、策略類型、排序與閱讀位置（以展開列或畫面最上方那一列為錨點）。
 * - 沒有任何自動更新行情：資料只由使用者手動操作更新（加入關注時算一次、頁首「刷新行情」）；
 *   進頁、改設定、排序只讀已保存的結果。
 * - 既有功能都在：加入／移出關注（展開後）、關注清單管理與刷新關注行情（「我的關注」標題右側）、分析師資料
 *   （進階，頁尾）、放棄掃描（掃描進度區）、方向近期切換提示（列的狀態行）。
 *
 * 權限維持現狀：只有 Super User／Super Admin 能進（其他角色導回首頁）。
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import AnalystUpdatePanel from "./AnalystUpdatePanel";
import { describeAutoFill } from "./autoFill";
import {
  addToWatchlist,
  getAuthStatus,
  getLeaderboard,
  getOpportunityConsensus,
  getSettings,
  removeFromWatchlist,
  saveSettings,
  type LeaderboardResponse,
  type OpportunityConsensusResponse,
  type OpportunityRow,
  type OpportunitySearchPatch,
  type SaveOpportunityRequest,
  type SettingsView,
} from "./api";
import { setAuthStatusCache, subscribeAuthStatus } from "./fetchCache";
import { prInputFromPercentileMax } from "./dispersionRank";
import { Board, BOARD_LABELS, ColumnHeads, type RowActions } from "./Leaderboard";
import type { SaveVersion } from "./opportunityText";
import { METRIC_HELP, type MetricHelpKey } from "./metricHelp";
import OpportunitySearchSettings, { SCAN_SETTINGS_ID } from "./OpportunitySearchSettings";
import { opportunitySettingsRequested } from "./route";
import ScanPanel, {
  ClosedMarketConfirm, RefreshAllButton, RefreshAllReason, WatchScanButton,
} from "./ScanPanel";
import { statusLabel } from "./statusCatalogue";
import { useEnabledFamilies } from "./strategyPolicy";
import { roleAtLeast, type Role } from "./superuser";
import { useScan } from "./useScan";
import WatchlistPanel from "./WatchlistPanel";
import "./opportunity.css";

export const RETURN_DISCLAIMER =
  "策略報酬是「到期時股價剛好等於分析師平均目標價」的試算，不是預期報酬，也不是勝率。";

// V3.1-T1（#421）：類型選項來自全域策略政策（`useEnabledFamilies()`），不再寫死。
const PAGE = 10;

type Load<T> = { state: "loading" } | { state: "error"; message: string } | { state: "ok"; data: T };

function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : "載入失敗，請稍後再試";
}

export default function OpportunityPage({
  onSaveAsScenario,
}: {
  /** 既有建立劇本流程（`App.tsx`：`createScenario` → 併入清單）。失敗時往外拋
   *  （例如既有的額度訊息），這頁照實顯示。 */
  /** V3.1-T12（#433）：只指名哪一列；數字由後端從已發布結果原樣保存。 */
  onSaveAsScenario: (row: SaveOpportunityRequest) => Promise<{ id: string }>;
}) {
  const enabledFamilies = useEnabledFamilies();
  // `null`＝還不知道角色——不能預設 Normal，否則 SU/SA 會先被導走。
  const [role, setRole] = useState<Role | null>(null);
  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    getAuthStatus(controller.signal)
      .then((s) => {
        if (!alive) return;
        setRole(s.role);
        setAuthStatusCache(s);
      })
      .catch(() => alive && setRole("normal"));
    const unsubscribe = subscribeAuthStatus((s) => alive && setRole(s.role));
    return () => {
      alive = false;
      controller.abort();
      unsubscribe();
    };
  }, []);
  const allowed = role !== null && roleAtLeast(role, "superuser");
  useEffect(() => {
    if (role !== null && !allowed) window.location.replace("#/");
  }, [role, allowed]);

  // 策略類型（單選）與排序：讀既有設定（`opportunity_search.strategies`／`sort`），改了就存回去。
  // 單選記住上次的選擇；沒有存過單一類型（含 V3.1 的複選）就是首次使用，預設 Spread。
  const [settings, setSettings] = useState<SettingsView | null>(null);
  const [family, setFamily] = useState<string | null>(null);
  const [sort, setSort] = useState<string | null>(null);
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    getSettings(controller.signal)
      .then((s) => {
        setSettings(s);
        setFamily(initialFamily(s.opportunity_search.strategies, enabledFamilies));
        setSort(s.opportunity_search.sort);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setFamily(initialFamily([], enabledFamilies));
        setSort("return");
      });
    return () => controller.abort();
  }, [allowed]);

  const persist = useCallback((patch: OpportunitySearchPatch) => {
    if (!settings) return;
    void saveSettings({
      market_data: { mode: settings.market_data.mode, provider: settings.market_data.provider },
      historical_iv: { mode: settings.historical_iv.mode, provider: settings.historical_iv.provider },
      opportunity_search: patch,
    }).then(setSettings).catch(() => undefined);
  }, [settings]);

  const [limit, setLimit] = useState(PAGE);
  const [version, setVersion] = useState(0);
  const [board, setBoard] = useState<Load<LeaderboardResponse>>({ state: "loading" });
  // 重讀排行榜（逐檔發布）前先記下閱讀位置的錨點，換上新資料之後把捲動位置補回去。
  const anchor = useRef<{ key: string; top: number } | null>(null);
  useEffect(() => {
    if (!allowed || family === null || sort === null) return;
    const controller = new AbortController();
    getLeaderboard({ families: [family], sort, limit }, controller.signal)
      .then((data) => {
        anchor.current = captureAnchor();
        setBoard({ state: "ok", data });
      })
      .catch((e) => {
        // 重讀失敗時保留畫面上已有的排行榜（只在還沒有資料時才顯示錯誤）。
        if (!controller.signal.aborted) {
          setBoard((prev) => (prev.state === "ok" ? prev
            : { state: "error", message: errorMessage(e) }));
        }
      });
    return () => controller.abort();
  }, [allowed, family, sort, limit, version]);
  useLayoutEffect(() => {
    const a = anchor.current;
    anchor.current = null;
    if (a === null) return;
    const el = document.querySelector<HTMLElement>(`[data-row-key="${CSS.escape(a.key)}"]`);
    if (el === null) return;
    const delta = el.getBoundingClientRect().top - a.top;
    if (Math.abs(delta) > 1) window.scrollBy(0, delta);
  }, [board]);

  // V3.1-T0（#430）：沒有任何自動更新行情。排行榜只在進入頁面、改類型／排序／分頁、使用者明確操作
  // （加入／移出關注、更新資料）、以及掃描逐檔發布（V3.2）之後讀一次——只讀資料庫，不打上游。

  // V3.5（#481 D7）：「分析師資料更新」收進掃描設定面板（頁尾的「分析師資料（進階）」已移除）——
  // 面板展開時才讀共識清單。
  const [consensus, setConsensus] = useState<Load<OpportunityConsensusResponse> | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(() => opportunitySettingsRequested(window.location.hash));
  useEffect(() => {
    if (!allowed || !settingsOpen) return;
    const controller = new AbortController();
    getOpportunityConsensus(controller.signal)
      .then((data) => setConsensus({ state: "ok", data }))
      .catch((e) => !controller.signal.aborted
        && setConsensus({ state: "error", message: errorMessage(e) }));
    return () => controller.abort();
  }, [allowed, settingsOpen, version]);

  const data = board.state === "ok" ? board.data : null;
  const watchSet = useMemo(() => new Set(data?.watch.symbols ?? []), [data]);
  const [watchError, setWatchError] = useState<string | null>(null);
  const [watchNote, setWatchNote] = useState<string | null>(null);
  const [glossary, setGlossary] = useState(false);
  const [managing, setManaging] = useState(false);
  // 掃描設定面板：預設收合；唯一例外是舊設定連結 `#/settings/opportunity`（D3）——進頁就展開。
  useEffect(() => {
    // 舊連結只負責「進頁並展開」：之後網址改成分析師頁本身，重新整理或回上一頁不會一直重開面板。
    if (opportunitySettingsRequested(window.location.hash)) {
      window.history.replaceState(null, "", "#/opportunity");
    }
  }, []);
  const [closedConfirm, setClosedConfirm] = useState(false);

  const refresh = () => setVersion((v) => v + 1);
  // 手動掃描（V3.1-T8／#425；V3.2 逐檔發布 #443）：成果每發布一檔就重讀排行榜（只讀資料庫）。
  const scan = useScan({ enabled: allowed, onPublished: refresh, onUpdate: refresh });
  const save = async (row: OpportunityRow, version?: SaveVersion) => (await onSaveAsScenario({
    symbol: row.symbol, family: row.family, candidate_key: row.candidate_key,
    ...(version ? { computed_at: version.computed_at,
                    consensus_snapshot_id: version.consensus_snapshot_id } : {}) })).id;
  const toggleWatch = async (symbol: string) => {
    setWatchError(null);
    setWatchNote(null);
    try {
      if (watchSet.has(symbol)) await removeFromWatchlist(symbol);
      else {
        setWatchNote(`${statusLabel("filling")}：正在補齊 ${symbol} 的資料……`);
        setWatchNote(describeAutoFill((await addToWatchlist(symbol)).auto_fill));
      }
      refresh();
    } catch (e) {
      setWatchError(errorMessage(e));
    }
  };
  // 面板按「儲存」之後：更新設定、只重讀一次已發布的排行榜（唯讀、0 上游）；不啟動掃描。
  const onSettingsSaved = (next: SettingsView) => {
    setSettings(next);
    refresh();
  };
  const watchActions: RowActions = { onSave: save, onStale: refresh };
  const pickActions: RowActions = {
    onSave: save,
    onStale: refresh,
    watched: (s) => watchSet.has(s),
    onToggleWatch: (s) => void toggleWatch(s),
  };

  if (!allowed) {
    return <div className="screen opp-page">{role === null && <p className="caption">載入中……</p>}</div>;
  }

  const shownFamily = family ?? initialFamily([], enabledFamilies);
  const selectFamily = (f: string) => {
    if (f === family) return;
    setFamily(f);
    persist({ strategies: [f] });
  };
  const selectSort = (id: string) => {
    if (id === sort) return;
    setSort(id);
    persist({ sort: id });
  };
  // 掃描設定內的「分析師資料更新」區（D7：全頁唯一的分析師資料更新入口）：上次更新與進度、手動更新（啟動
  // 「分析師資料更新」掃描，不抓選擇權行情）、單檔失敗重試與詳細錯誤。
  const scanOpen = scan.load.state === "ok" && scan.load.data.scan !== null;
  const analystUpdate = (
    <div className="scan-settings-analyst" aria-label="分析師資料更新" hidden={!settingsOpen}>
      {consensus?.state === "loading" || (settingsOpen && consensus === null)
        ? <p className="caption">載入中……</p> : null}
      {consensus?.state === "error" && (
        <div className="notice error" role="alert">{consensus.message}</div>
      )}
      {consensus?.state === "ok" && consensus.data.source.configured && (
        <AnalystUpdatePanel
          consensus={consensus.data} onUpdated={refresh}
          onStartUpdate={() => scan.start("all", "analyst")}
          updateDisabledReason={scanOpen || scan.driving
            ? "目前有未完成的更新：請先在上方繼續或放棄它。" : null} />
      )}
    </div>
  );
  const sortOptions = data?.sort_options ?? [{ id: "return", label: "股價達標時的策略報酬（高→低）" }];
  const sortLabel = sortOptions.find((o) => o.id === (sort ?? "return"))?.label ?? "";
  const prMin = data?.thresholds ? prInputFromPercentileMax(data.thresholds.percentile_max) : null;

  return (
    <div className="screen opp-page">
      <header className="settings-head opp-head" aria-label="分析師頁首">
        <div className="opp-head-row">
          <div className="opp-head-title">
            <a className="nav-back" href="#/">‹ 劇本庫</a>
            <h1 className="toolbar-title">分析師</h1>
          </div>
          {/* 頁首只有兩顆主要操作：掃描設定（開／關同一顆）與刷新行情（全頁唯一）。 */}
          <div className="opp-head-actions">
            <button type="button" className="pbtn line opp-settings-btn" aria-expanded={settingsOpen}
                    aria-controls={SCAN_SETTINGS_ID} onClick={() => setSettingsOpen((v) => !v)}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                   strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                <path d="M4 7h10M18 7h2M4 17h4M12 17h8" /><circle cx="16" cy="7" r="2" /><circle cx="10" cy="17" r="2" />
              </svg>
              掃描設定
              <svg className="opp-settings-chev" width="12" height="12" viewBox="0 0 24 24" fill="none"
                   stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round"
                   aria-hidden="true">
                <path d={settingsOpen ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6"} />
              </svg>
            </button>
            <RefreshAllButton scan={scan} describedBy="refresh-all-why"
                              onClosedMarket={() => setClosedConfirm(true)} />
          </div>
        </div>
        <RefreshAllReason scan={scan} id="refresh-all-why" />
        <p className="caption opp-sub">
          高共識股票，與目標價成立時的最佳選擇權策略。
          {data?.trading_day && <span className="opp-asof"> 資料交易日 {data.trading_day}</span>}
        </p>
        {data?.source.is_fixture && (
          <p className="opp-fixture" role="note">測試資料，非真實市場資料</p>
        )}
        {data && data.market_open === false && (
          <p className="caption opp-closed" role="note">
            美股目前休市：顯示的是上次抓取的結果，不會自動更新。休市時選擇權報價可能不足——
            這時手動更新若報價不足，會保留上次結果並說明原因，不會寫成「沒有策略」。
          </p>
        )}
      </header>

      {closedConfirm && (
        <ClosedMarketConfirm onCancel={() => setClosedConfirm(false)}
                             onStart={() => { setClosedConfirm(false); scan.start("all"); }} />
      )}

      {/* 掃描設定面板：一律掛著、用 `hidden` 切換（打到一半收合，草稿不會被清掉）。 */}
      {settings && (
        <OpportunitySearchSettings view={settings} open={settingsOpen} onSaved={onSettingsSaved}
                                   family={shownFamily} families={enabledFamilies} onFamily={selectFamily}
                                   sort={sort ?? "return"} onSort={selectSort} />
      )}
      {/* V3.5（#481 D7）：分析師資料更新跟著掃描設定面板一起展開／收合，全頁唯一的更新入口。 */}
      {analystUpdate}

      <ScanPanel scan={scan} />

      {board.state === "loading" && <p className="caption">載入中……</p>}
      {board.state === "error" && <div className="notice error" role="alert">{board.message}</div>}
      {data && !data.source.configured && (
        <section className="card" aria-label="資料來源">
          <h2 className="section-title">分析師資料來源已關閉</h2>
          <p className="caption">緊急關閉開關生效中：暫停抓取分析師資料與選擇權分析。重新開啟後，這裡會恢復排行榜。</p>
        </section>
      )}
      {watchError && <div className="notice error" role="alert">{watchError}</div>}
      {watchNote && <div className="notice warn" role="status">{watchNote}</div>}

      {data && data.source.configured && (
        <section className="card lb-card" aria-label="分析師排行榜">
          {/* 標題列：名詞說明（不是設定）與唯讀摘要（目前顯示的策略類型與排序，設定在「掃描設定」面板）。 */}
          <div className="lb-card-head">
            <h2 className="lb-card-title">排行榜</h2>
            <button type="button" className="lb-info-btn" aria-label="名詞說明" aria-expanded={glossary}
                    onClick={() => setGlossary((v) => !v)}>
              <svg width="18" height="18" viewBox="0 0 16 16" aria-hidden="true">
                <circle cx="8" cy="8" r="6.3" /><path d="M8 7.3v3.5M8 5.1v.2" />
              </svg>
            </button>
          </div>
          <p className="caption lb-summary">{BOARD_LABELS[shownFamily] ?? shownFamily} · {sortLabel}</p>
          {glossary && (
            <div className="lb-glossary" role="note" aria-label="名詞說明">
              {GLOSSARY.map((k) => (
                <p key={k} data-metric={k}>
                  <strong>{METRIC_HELP[k].name}</strong>　{METRIC_HELP[k].definition}{" "}
                  {METRIC_HELP[k].direction}
                  <span className="lb-gloss-basis">計算口徑：{METRIC_HELP[k].basis}</span>
                </p>
              ))}
              <p><strong>12 個月錨點</strong>　今天起算 12 個月那個月的第三個星期五；各股取最接近的掛牌到期日，並標示相差幾天。</p>
            </div>
          )}
          <ColumnHeads />
          <Board sectionLabel="我的關注" family={shownFamily} board={data.watch.boards[shownFamily]}
                 trends={data.trends} thresholds={data.thresholds} sort={sort ?? "return"}
                 ranked note={`${data.watch.symbols.length} 檔 · 自己加入的股票`}
                 emptyText="尚未加入任何股票"
                 headRight={(
                   <>
                     <button type="button" className="pbtn sm line watch-add-entry" aria-expanded={managing}
                             onClick={() => setManaging((v) => !v)}>＋ 新增</button>
                     <WatchScanButton scan={scan} />
                   </>
                 )}
                 actions={{ ...watchActions, watched: () => true,
                            onToggleWatch: (s) => void toggleWatch(s) }}>
            {managing && <WatchlistPanel compact onChange={refresh} version={version} />}
          </Board>
          <Board sectionLabel="系統推薦" family={shownFamily} board={data.picks.boards[shownFamily]}
                 trends={data.trends} thresholds={data.thresholds} sort={sort ?? "return"}
                 ranked actions={pickActions} onMore={() => setLimit((n) => n + PAGE)}
                 note={`${data.picks.symbols.length} 檔 · 通過雙門檻：分歧率 ≤ ${data.thresholds?.dispersion_max ?? "—"}%、PR ≥ ${prMin ?? "—"}`} />
        </section>
      )}
      {data && data.source.configured && (
        <p className="caption lb-note">{RETURN_DISCLAIMER} {data.scope_note}。</p>
      )}

    </div>
  );
}

/** 名詞說明卡裡列的指標（文字來自 `metricHelp.ts` 唯一來源）。 */
const GLOSSARY: MetricHelpKey[] = [
  "targetUpside", "dispersionRate", "dispersionRank", "validBrokerCount", "scenarioReturn",
];

/** 首次使用（沒有存過單一類型）預設 Spread；存過單一類型就沿用。 */
export function initialFamily(stored: readonly string[], enabled: readonly string[]): string {
  if (stored.length === 1 && enabled.includes(stored[0])) return stored[0];
  if (enabled.includes("vertical-spread")) return "vertical-spread";
  return enabled[0] ?? "single-leg";
}

/** 閱讀位置的錨點：展開中的那一列；沒有展開就是畫面最上方看得到的那一列。 */
function captureAnchor(): { key: string; top: number } | null {
  const open = document.querySelector<HTMLElement>(".lb-row.is-open");
  const el = open ?? Array.from(document.querySelectorAll<HTMLElement>(".lb-row"))
    .find((r) => r.getBoundingClientRect().bottom > 0) ?? null;
  const key = el?.dataset.rowKey;
  return el !== null && el !== undefined && key ? { key, top: el.getBoundingClientRect().top } : null;
}
