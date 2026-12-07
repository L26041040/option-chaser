/**
 * 機會頁（V3-05／#414）：打開就是已經算好的選擇權機會排行榜。
 *
 * 依 #159 設計稿與 Owner/GPT 七項修訂：
 * - 「我的關注」永遠在上、「系統推薦」在下，兩區分開、不混排；同一檔可以同時
 *   出現在兩區，各自標示。
 * - 勾選的策略類型（Call / Put、Spread、Butterfly）各自一張排行榜，依「股價達到
 *   平均目標價時的策略報酬」由高到低（成本最低、最大損失最小為次要排序）。
 * - 每檔只列該類型的最佳策略；其他合格策略與共識明細收在展開區。
 * - 不需要按「搜尋選擇權」，也沒有任何自動更新（V3.1-T0／#430）：資料只由兩種手動操作更新——
 *   加入關注時算一次、以及機會頁的「刷新全部」（V3.1-T8／#425：依序更新分析師資料→篩選→
 *   取得選擇權資料並計算→統一發布；中斷後手動「繼續上次掃描」）。進頁、改設定、排序只讀已
 *   保存的結果，掃描期間排行榜維持上一版，發布後才換新。
 * - 分析師資料的狀態與「更新」控制仍保留給 Super User／Super Admin，收在頁尾
 *   的「分析師資料（進階）」裡，不佔首頁。
 *
 * 權限維持現狀：只有 Super User／Super Admin 能進（其他角色導回首頁）。
 */
import { useCallback, useEffect, useMemo, useState } from "react";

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
import { Board, BOARD_LABELS, type RowActions } from "./Leaderboard";
import MetricInfo from "./MetricInfo";
import ScanPanel, { WatchScanButton } from "./ScanPanel";
import { BANNER_TITLES } from "./scanUi";
import { statusLabel } from "./statusCatalogue";
import { formatInstant } from "./dataTimes";
import { useEnabledFamilies } from "./strategyPolicy";
import { roleAtLeast, type Role } from "./superuser";
import { useScan } from "./useScan";
import WatchlistPanel from "./WatchlistPanel";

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

  // 勾選的策略類型與排序：讀既有設定（`opportunity_search.strategies`／`sort`），
  // 改了就存回去。
  const [settings, setSettings] = useState<SettingsView | null>(null);
  const [families, setFamilies] = useState<string[] | null>(null);
  const [sort, setSort] = useState<string | null>(null);
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    getSettings(controller.signal)
      .then((s) => {
        setSettings(s);
        setFamilies(s.opportunity_search.strategies);
        setSort(s.opportunity_search.sort);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setFamilies([...enabledFamilies]);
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
  useEffect(() => {
    if (!allowed || families === null || sort === null) return;
    const controller = new AbortController();
    getLeaderboard({ families, sort, limit }, controller.signal)
      .then((data) => setBoard({ state: "ok", data }))
      .catch((e) => {
        if (!controller.signal.aborted) setBoard({ state: "error", message: errorMessage(e) });
      });
    return () => controller.abort();
  }, [allowed, families, sort, limit, version]);

  // V3.1-T0（#430）：沒有任何自動輪詢。排行榜只在進入頁面、改類型／排序／分頁、
  // 或使用者明確操作（加入／移出關注、更新資料）之後讀一次——每次進入機會頁排行榜
  // API 至多一次，頁面開著也不會自己再抓。

  // 分析師資料（進階）：只在展開時讀共識清單。
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [consensus, setConsensus] = useState<Load<OpportunityConsensusResponse> | null>(null);
  useEffect(() => {
    if (!allowed || !advancedOpen) return;
    const controller = new AbortController();
    getOpportunityConsensus(controller.signal)
      .then((data) => setConsensus({ state: "ok", data }))
      .catch((e) => !controller.signal.aborted
        && setConsensus({ state: "error", message: errorMessage(e) }));
    return () => controller.abort();
  }, [allowed, advancedOpen, version]);

  const data = board.state === "ok" ? board.data : null;
  const watchSet = useMemo(() => new Set(data?.watch.symbols ?? []), [data]);
  const [watchError, setWatchError] = useState<string | null>(null);
  const [watchNote, setWatchNote] = useState<string | null>(null);

  const refresh = () => setVersion((v) => v + 1);
  // V3.1-T8（#425）：手動掃描。排行榜只在**發布之後**才重讀（掃描中 DOM 不動）。
  const scan = useScan({ enabled: allowed, onPublished: refresh });
  const save = async (row: OpportunityRow) => (await onSaveAsScenario({
    symbol: row.symbol, family: row.family, candidate_key: row.candidate_key })).id;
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
  const watchActions: RowActions = { onSave: save };
  const pickActions: RowActions = {
    onSave: save,
    watched: (s) => watchSet.has(s),
    onToggleWatch: (s) => void toggleWatch(s),
  };

  if (!allowed) {
    return <div className="screen opp-page">{role === null && <p className="caption">載入中……</p>}</div>;
  }

  const shown = families ?? [];
  const toggleFamily = (f: string) => {
    const next = shown.includes(f) ? shown.filter((x) => x !== f) : [...shown, f];
    if (next.length === 0) return;   // 至少留一個
    const ordered = enabledFamilies.filter((x) => next.includes(x));
    setFamilies(ordered);
    persist({ strategies: ordered });
  };

  return (
    <div className="screen opp-page">
      <header className="settings-head opp-head" aria-label="機會頁首">
        <a className="nav-back" href="#/">‹ 劇本庫</a>
        <h1 className="toolbar-title">機會</h1>
        <p className="caption opp-sub">
          排行榜顯示上次發布的結果；要更新請按「刷新全部」。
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

      <div className="lb-controls" role="group" aria-label="排行榜設定">
        <fieldset className="lb-families">
          <legend className="lb-legend">策略類型</legend>
          {enabledFamilies.map((f) => (
            <label key={f} className="lb-check">
              <input type="checkbox" checked={shown.includes(f)}
                     onChange={() => toggleFamily(f)} />
              {BOARD_LABELS[f]}
            </label>
          ))}
        </fieldset>
        <label className="lb-sort">
          <span className="lb-legend">排序</span>
          <select value={sort ?? "return"} onChange={(e) => {
            setSort(e.target.value);
            persist({ sort: e.target.value });
          }}>
            {(data?.sort_options ?? [{ id: "return", label: "股價達標時的策略報酬（高→低）" }])
              .map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
          </select>
        </label>
      </div>

      <ScanPanel scan={scan} />

      {data?.scan?.banner && (
        <div className={`scan-banner scan-banner-${data.scan.banner.kind}`} role="status"
             aria-label="排行榜結果完整度">
          <strong>{BANNER_TITLES[data.scan.banner.kind]}</strong>
          <span>{data.scan.banner.label}</span>
          <span className="caption">發布於 {formatInstant(data.scan.published_at)}</span>
        </div>
      )}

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

      <section className="card lb-section" aria-label="我的關注">
        <div className="scan-watch-row"><WatchScanButton scan={scan} /></div>
        <WatchlistPanel compact onChange={refresh} version={version} />
        {data && data.source.configured && data.watch.symbols.length > 0 && (
          <div className="lb-boards">
            {data.families.map((f) => (
              <Board key={f} sectionLabel="我的關注" family={f}
                     board={data.watch.boards[f]} actions={{
                       ...watchActions,
                       watched: () => true,
                       onToggleWatch: (s) => void toggleWatch(s),
                     }} ranked={false} />
            ))}
          </div>
        )}
      </section>

      {data && data.source.configured && (
        <section className="card lb-section" aria-label="系統推薦">
          <div className="lb-section-head">
            <h2 className="section-title">系統推薦</h2>
            <span className="caption">
              分析師看法一致的股票（{data.picks.symbols.length} 檔）
            </span>
          </div>
          <p className="caption lb-help">
            怎麼看：<span>策略報酬 <MetricInfo metric="scenarioReturn" /></span>
            <span>成本與最大損失 <MetricInfo metric="costAndMaxLoss" /></span>
            <span>目標漲跌幅 <MetricInfo metric="targetUpside" /></span>
            {/* V3.1-T16（#437）：列上的分歧率與集中度 PR 共用這裡的 ⓘ（分開說明兩者），列本身保持緊湊。 */}
            <span>分歧率 <MetricInfo metric="dispersionRate" /></span>
            <span>集中度 PR <MetricInfo metric="dispersionRank" /></span>
          </p>
          <div className="lb-boards">
            {data.families.map((f) => (
              <Board key={f} sectionLabel="系統推薦" family={f} board={data.picks.boards[f]}
                     actions={pickActions} ranked onMore={() => setLimit((n) => n + PAGE)} />
            ))}
          </div>
          <p className="caption lb-note">{RETURN_DISCLAIMER} {data.scope_note}。</p>
        </section>
      )}

      <details className="card lb-advanced"
               onToggle={(e) => setAdvancedOpen((e.target as HTMLDetailsElement).open)}>
        <summary>分析師資料（進階）</summary>
        {consensus?.state === "loading" || (advancedOpen && consensus === null)
          ? <p className="caption">載入中……</p> : null}
        {consensus?.state === "error" && (
          <div className="notice error" role="alert">{consensus.message}</div>
        )}
        {consensus?.state === "ok" && consensus.data.source.configured && (
          <AnalystUpdatePanel consensus={consensus.data} onUpdated={refresh} />
        )}
      </details>
    </div>
  );
}
