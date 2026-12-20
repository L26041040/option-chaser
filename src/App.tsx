/**
 * 主畫面（V3／#51）：劇本庫。V4（#52）在此接上刷新編排。
 *
 * 桌面與手機是兩套 responsive layout（MVP-v2／#77 §8），共用同一份資料
 * 與狀態、各自的版面結構：
 * - 桌面（OG-02／#318 起）：64px 頂欄（`TopBar`）常駐＋單一全寬頁面
 *   （劇本庫／詳細頁／垃圾桶／設定依 hash 切換），Binance 式頁面級
 *   導覽——取代 #72／#75 那套「側欄劇本庫常駐＋右側詳細頁」的
 *   master/detail 版面（已退場，`.library-pane`／`.detail-pane`
 *   結構性移除）。劇本庫頁面用 `ScenarioList`（#108 起改用與手機版
 *   同一套 compact row 密度）。
 * - 手機（#81／#82；頂欄 OG-09／#319 起換裝）：52px 頂欄
 *   （`MobileTopBar`：品牌＋角色徽章＋刷新）→ Beta 說明 → Dashboard
 *   佔位 → 就地展開的新增劇本入口 → 高密度劇本清單
 *   （`CompactScenarioList`，三層 compact row，依最新收益率排序、
 *   紅燈沉底），點卡片整頁替換成詳細頁。垃圾桶／設定的導覽入口只在
 *   底部 `BottomNav`（既有），`MobileTopBar` 不重複放一份。
 *
 * 兩套清單元件刻意分開、不共用同一個渲染路徑：`ScenarioList.tsx`
 * 只服務桌面、`CompactScenarioList.tsx` 只服務手機——這樣手機版的密度
 * 改動在結構上不可能牽動桌面版現狀（spec #77 硬紅線一）。
 *
 * 點卡片進詳細頁（`ScenarioDetail`，V5／#53）；V1 的一次性分析畫面
 * 隨詳細頁落地一併移除，候選池診斷搬進詳細頁。
 *
 * 自動／批次刷新時機只有兩種（維護票 #416 取代 QA1-07／#34 的「開站也
 * 刷新」）：頂部「刷新全部」鈕（範圍為全部未過期劇本）、建立劇本後（範圍
 * 只有新建立的那一個）。兩者皆呼叫後端 Refresh Run 批次端點（T08／#196，
 * `runBatch()`）。開站、重新整理、登入、離開再回來、切換頁籤都**只讀已保存
 * 的清單與結果**（`reload()`），不向上游重抓、不重跑引擎。卡片上的「重試」、
 * 詳細頁的手動刷新、編輯後重新分析都不是第四種時機——它們走既有的
 * 單一劇本刷新端點（`refreshOne()`），重跑的是那一個劇本，不牽動
 * Refresh Run 的批次與 Continuation 機制。
 *
 * 這一層只做編排與狀態：排序、格式化在 `./scenarios`，驗證在
 * `./CreateForm`，金融計算全部在後端引擎。
 */
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import BottomNav from "./BottomNav";
import CompactScenarioList from "./CompactScenarioList";
import CreateForm, {
  type DraftScenario,
  type EditTarget,
} from "./CreateForm";
import Footer from "./Footer";
import MobileStatsStrip from "./MobileStatsStrip";
import MobileTopBar from "./MobileTopBar";
import AdminPage from "./AdminPage";
import OpportunityPage from "./OpportunityPage";
import PrivacyPage from "./PrivacyPage";
import ScenarioDetail from "./ScenarioDetail";
import ScenarioList from "./ScenarioList";
import Settings from "./Settings";
import TopBar from "./TopBar";
import TrashLink from "./TrashLink";
import TrashView from "./TrashView";
import { useIsDesktop } from "./useIsDesktop";
import { CloseIcon } from "./icons";
import { invalidateScenarioCache } from "./fetchCache";
import { invalidateUsageSummary } from "./usageSummaryStore";
import {
  archiveScenario,
  createScenario,
  editScenario,
  listScenarios,
  refreshFailureFromBatchResult,
  refreshRun,
  refreshScenario,
  saveOpportunityAsScenario,
  toFailure,
  type EditResult,
  type FailureStage,
  type RefreshFailure,
  type SaveOpportunityRequest,
  type ScenarioSummary,
} from "./api";
import {
  isAdminHash,
  isOpportunityHash,
  isPrivacyHash,
  isSettingsHash,
  isTrashHash,
  scenarioIdFromHash,
} from "./route";
import {
  formatAnalyzedAt, formatBudgetStop, formatRunSummary, scenarioRowDomId,
} from "./scenarios";

/**
 * 桌面／手機兩套 responsive layout 的斷點判斷（#72 引入，OG-02／#318
 * 起桌面版面本身已改為頁面級導覽，見上方檔頭說明，但斷點與判斷方式
 * 不變）：桌面寬度下走 `TopBar`＋全寬頁面，手機寬度維持既有的整頁
 * 替換。用 `matchMedia` 而不是只用 CSS 隱藏——手機版「選了劇本後
 * 建立表單／劇本庫不在畫面上」是既有行為的一部分，CSS `display:none`
 * 只藏視覺，元件仍會掛載並佔用資源。
 *
 * 斷點常數與 hook 本身已搬到 `./useIsDesktop`（Historical IV 手機圖表
 * 瘦身需要同一個判斷，不重寫第二份），這裡改成直接複用。
 */

export default function App() {
  const [rows, setRows] = useState<ScenarioSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failures, setFailures] = useState<Record<string, RefreshFailure>>({});
  // 更新中徽章＋鎖定（T08／#196 P1 首次引入；PC-05／#202，spec #198
  // 恢復反灰＋不可點入）：正在被刷新（不論是 Refresh Run 批次還是
  // 單一劇本刷新）的劇本 id——卡片標「更新中」、反灰、點擊不導向
  // 詳細頁（實際的鎖定視覺與點擊攔截在 `ScenarioList.tsx`／
  // `CompactScenarioList.tsx`，這裡只維護這個 id 集合本身）。一解決
  // （成功或失敗）立刻從這裡移除、該劇本立刻解鎖，不等其他劇本跑完。
  const [updatingIds, setUpdatingIds] = useState<Set<string>>(new Set());
  // 上一輪 Refresh Run 的「N 成功／M 失敗」摘要（P2）；新一輪開始時清空
  // （見 `runBatch`），跑完才重新設定。
  const [runSummary, setRunSummary] = useState<string | null>(null);
  const refreshBusy = updatingIds.size > 0;
  // V3.4-C：編輯後重新分析的協調器狀態（每個劇本一份）與最近一次刷新失敗的分層。
  const reanalysis = useRef(new Map<string, { again: boolean }>());
  const lastStage = useRef(new Map<string, FailureStage>());
  // #75：建立劇本表單預設收合，靠工具列的膠囊鈕展開／收合——不再是
  // 掛在全部劇本卡片下面、永遠展開的表單。
  const [showCreateForm, setShowCreateForm] = useState(false);
  // #132：非 null ＝表單現在是編輯模式。編輯沿用同一張表單，不另開一套。
  const [editing, setEditing] = useState<EditTarget | null>(null);
  // code review 跟進：面板一律掛著、用 `hidden` 屬性切換可見度，不是
  // 條件渲染整個卸載重掛——否則使用者打到一半不小心點到收合鈕，剛打的
  // 字就白打了。`hidden` 原生語意會連帶讓輔助技術忽略內容，不必額外
  // 補 `aria-hidden`。`aria-controls` 沿用 `MonthPicker`（同檔案）
  // 既有的「展開鈕指向自己控制的面板」寫法，兩處手法一致。
  const createPanelId = useId();
  // A2：剛建立成功、還沒被捲動／聚焦處理過的那個劇本 id——`create()`
  // 成功時設定，下面的 effect 處理完（找到卡片、捲進畫面、聚焦）就把
  // 它清空，避免同一個 id 在後續無關的重新渲染時重複觸發。只在「成功」
  // 那一刻設定：`create()` 失敗時例外會在 `setRows` 之前就往上拋，不會
  // 走到設定這個 state 的那一行，因此失敗不會誤觸發捲動／聚焦。
  const [justCreatedId, setJustCreatedId] = useState<string | null>(null);

  const reload = useCallback(async (): Promise<ScenarioSummary[] | null> => {
    try {
      const fresh = await listScenarios();
      setRows(fresh);
      setError(null);
      return fresh;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    }
  }, []);

  const markUpdating = useCallback((ids: string[]) => {
    if (ids.length === 0) return;
    setUpdatingIds((prev) => new Set([...prev, ...ids]));
  }, []);

  /** 解除單一劇本的更新中徽章——成功、失敗都要走到這裡，不能只在成功
   *  分支解除，否則失敗的劇本會永遠卡在「更新中」（票上明文紅線）。 */
  const clearUpdating = useCallback((id: string) => {
    setUpdatingIds((prev) => {
      if (!prev.has(id)) return prev;
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  }, []);

  /**
   * 刷新單一劇本，走既有的單一 Scenario 刷新端點（不是 Refresh Run）
   * ——用於卡片「重試」、詳細頁刷新入口、編輯後重新分析：這三者都不是
   * 正式的三個 Refresh Trigger 之一（開站／頂部刷新鈕／建立劇本），
   * 語意上是「單獨重跑這一個」，不該牽動 Refresh Run 的批次與
   * Continuation 機制。失敗只記在那張卡上，不影響其他劇本。
   *
   * 回傳這一次刷新成不成功——REPAIR-04（#241）的 `runBatch()` 失敗
   * 隔離 fallback 需要逐一計入「N 成功／M 失敗」摘要，既有四個呼叫端
   * （卡片重試、詳細頁刷新、編輯後重新分析）沿用既有 `void refreshOne
   * (id)` 寫法、不讀回傳值，行為不受影響。
   *
   * `manual`（PB-08／#300）：卡片重試／詳細頁刷新是真人主動點擊，
   * 算 activity；編輯後的自動重新分析不是（編輯本身已經算過一次），
   * `runBatch()` 內部的失敗隔離 fallback 則原樣沿用那一輪 Refresh
   * 本來的 `manual` 值——它不是獨立的新動作，只是同一輪刷新在傳輸
   * 層失敗後改用單一端點逐一重試。預設 `false`，呼叫端在真正的使用者
   * 點擊入口明確傳 `true`。
   */
  const refreshOne = useCallback(async (id: string, manual = false,
                                        autoFill = false): Promise<boolean> => {
    markUpdating([id]);
    try {
      const row = await refreshScenario(id, manual, autoFill);
      lastStage.current.delete(id);
      setRows((prev) => prev.map((r) => (r.id === id ? row : r)));
      setFailures((prev) => {
        if (!(id in prev)) return prev;
        const { [id]: _gone, ...rest } = prev;
        return rest;
      });
      // SW-13（PR #344 P2）：新結果可能改變「最佳報酬」。只在成功分支
      // 失效——失敗的刷新沒有改動後端，摘要本來就還是對的。
      invalidateUsageSummary();
      return true;
    } catch (e) {
      const failure = toFailure(e);
      lastStage.current.set(id, failure.stage);
      // V3.4-C（#454）：分析進行中參數又被更新的編輯取代——那份結果已被後端丟棄，**不是失敗**：
      // 不在卡片上亮失敗，由編輯後的重新分析協調器依最新參數再分析一次。
      if (failure.stage !== "superseded") {
        setFailures((prev) => ({ ...prev, [id]: failure }));
      }
      return false;
    } finally {
      clearUpdating(id);
    }
  }, [markUpdating, clearUpdating]);

  /**
   * V3.4-C（#454）：編輯計算參數並成功儲存後，自動單筆重新分析一次（取代 #430 的「編輯只儲存」）。
   * **最新者為準**：同一個劇本同時最多一個分析在跑；分析進行中又有新的編輯，只記下「做完再補一次」
   * （多次修改合併成一次，永遠依最新參數）；舊參數的結果後端已丟棄、卡片在新結果出來之前一直是
   * 「待重新分析」＋「更新中」，不會把舊結果當成目前結果。其他失敗（預算用盡、限流…）就停下，
   * 卡片照實顯示原因與重試鈕，不在背後反覆重試。
   */
  const reanalyze = useCallback((id: string) => {
    const running = reanalysis.current.get(id);
    if (running) {
      running.again = true;
      return;
    }
    const state = { again: false };
    reanalysis.current.set(id, state);
    void (async () => {
      try {
        do {
          state.again = false;
          await refreshOne(id, false, false);
          invalidateScenarioCache(id);
          const stage = lastStage.current.get(id);
          if (stage !== undefined && stage !== "superseded") break;      // 真的失敗：不重試
        } while (state.again || lastStage.current.get(id) === "superseded");
      } finally {
        reanalysis.current.delete(id);
      }
    })();
  }, [refreshOne]);

  /**
   * 一輪刷新（T08／#196，接上後端 Refresh Run／T06＋T07）：三個正式
   * Refresh Trigger（開站、頂部刷新鈕、建立劇本）共用這一個函式，差別
   * 只在傳入的 `ids`——前兩者是「全部未過期劇本」（呼叫端先篩好），
   * 建立劇本只傳新建立的那一個（P4，取代 QA1-07 時期的全量刷新）。
   *
   * P1：涉及的卡片標「更新中」（PC-05／#202 起同時反灰＋不可點入，
   * 見 `ScenarioList.tsx`／`CompactScenarioList.tsx`）。
   * P2：每次 HTTP 回應（含 Continuation 的每一段）一到就逐批落地，不
   * 等全部完成才一次跳動；結束後彙整「N 成功／M 失敗」摘要。
   *
   * 每次呼叫是獨立的一個 Run，彼此互不等待——`updatingIds`／`rows`／
   * `failures` 全部走函式式更新，多個 Run 同時進行（例如開站那輪全量
   * 刷新還沒跑完，使用者已經建立了新劇本）不會互相打架，也不需要像
   * 舊版 `enqueue` 那樣共用一條序列佇列：Refresh Run 端點本身已經把
   * 「一次處理一批」這件事收進後端，前端不必再自己排隊。
   *
   * `manual`（PB-08／#300）：三個 Refresh Trigger 裡只有頂部刷新鈕
   * 是真人主動點擊、算 activity；開站與建立劇本後的自動重跑不算。
   * 呼叫端各自明確傳入，預設 `false`。Continuation 每一段
   * （`response.remaining` 非空時再打一次）與失敗隔離 fallback 都是
   * 同一輪 Run 的延續，沿用這一次呼叫進來的 `manual` 值，不重新判斷。
   */
  const runBatch = useCallback(async (ids: string[], manual = false,
                                      autoFill = false) => {
    if (ids.length === 0) return;
    markUpdating(ids);
    setRunSummary(null);
    let succeeded = 0;
    let failed = 0;
    let budgetStop: string | null = null;
    let pendingIds = ids;
    try {
      for (;;) {
        let response;
        try {
          response = await refreshRun(pendingIds, manual, autoFill);
        } catch {
          // 整趟 HTTP 呼叫本身失敗（504／timeout／其他 transport
          // failure，不是個別劇本的 partial failure——後者由下面
          // `response.results` 逐一處理，本來就只影響那一個劇本）。已知
          // 這次批次呼叫本身失敗；不需要沿用它的錯誤訊息——每個劇本
          // 改用自己那次獨立呼叫的真實結果，故不繫結錯誤物件。
          //
          // REPAIR-04（#241，#052 audit）：修法前這裡會把 `pendingIds`
          // 全部標記失敗，等於單一劇本或單一批次的問題連坐整批還沒
          // 處理到的劇本——這正是「V2 之後刷新失敗比例明顯比 V1 高」
          // 的失敗放大器。改為逐一走既有單一劇本刷新端點
          // （`refreshOne()`），讓每個劇本各自獨立打一次自己的
          // request、各自獨立判定成敗——與 V1 時期「一次一個劇本」
          // 的失敗隔離特性一致，也天生滿足 AC「其餘尚未處理的劇本
          // 不受影響、繼續被嘗試」：各自獨立呼叫，不會因為同批裡
          // 別人失敗（或這次批次呼叫本身失敗）而被牽連。
          //
          // 這裡是一次性平行 fan-out（`Promise.allSettled`），不再重新
          // 進入 Continuation 迴圈重試——`pendingIds` 在這個時間點就是
          // 一輪 Refresh Run Group Limit（後端預設 1）下最多一兩個
          // symbol 分組的殘餘量，量體天生小，不設併發上限；沒有內建
          // retry 是刻意的，個別劇本仍可由使用者透過既有的卡片「重試」
          // 再次呼叫這同一支 `refreshOne()`。
          const outcomes = await Promise.allSettled(
            pendingIds.map((id) => refreshOne(id, manual, autoFill)));
          for (const outcome of outcomes) {
            if (outcome.status === "fulfilled" && outcome.value) succeeded += 1;
            else failed += 1;
          }
          break;
        }
        for (const r of response.results) {
          if (r.ok) {
            succeeded += 1;
            const row = r.row;
            setRows((prev) => prev.map((old) => (old.id === row.id ? row : old)));
            setFailures((prev) => {
              if (!(r.scenario_id in prev)) return prev;
              const { [r.scenario_id]: _gone, ...rest } = prev;
              return rest;
            });
          } else {
            failed += 1;
            setFailures((prev) => ({
              ...prev, [r.scenario_id]: refreshFailureFromBatchResult(r),
            }));
          }
          clearUpdating(r.scenario_id);
        }
        if (response.stopped_reason === "daily_cpu_budget") {
          // V3.1-T0（#430）：今日 CPU 預算用完——停止續跑（不得無限重試）。已完成的
          // 結果已經落地、待辦原樣留在後端（缺失仍是缺失），這些卡片解除「更新中」，
          // 顯示恢復時間，等使用者在額度恢復後手動繼續。
          for (const id of response.remaining) clearUpdating(id);
          budgetStop = formatBudgetStop(response.budget);
          break;
        }
        if (response.stopped_reason === "rate_limited") {
          // V3.1-T6（#426）：報價來源限流——停止續跑、不逐檔重試轟炸。已完成的結果
          // 保留；沒輪到的劇本解除「更新中」，稍後手動再按「刷新全部」就會接著做。
          for (const id of response.remaining) clearUpdating(id);
          budgetStop = response.message
            ?? "報價來源目前限流，已暫停；稍後再按「刷新全部」繼續。";
          break;
        }
        if (response.remaining.length === 0) break;
        // Continuation（T07）：下一次呼叫改用 `remaining`，不是原始
        // `ids`——否則會把已經處理過的劇本重新排進去。
        pendingIds = response.remaining;
      }
    } finally {
      setRunSummary(budgetStop
        ? `${formatRunSummary(succeeded, failed)}。${budgetStop}`
        : formatRunSummary(succeeded, failed));
      // SW-13（PR #344 P2）：一整輪結束才失效一次（不是每個結果各一次），
      // 而且至少有一個劇本真的拿到新結果才需要——全失敗代表後端沒變。
      // 失敗隔離 fallback 走 `refreshOne()` 時它自己也會失效，重複的
      // 失效由 `usageSummaryStore` 合併成最多一個進行中＋一個補抓。
      if (succeeded > 0) invalidateUsageSummary();
    }
  }, [markUpdating, clearUpdating, refreshOne]);

  /** 頂部「刷新全部」：先取回最新清單（別台裝置可能加過劇本），
   *  再整批刷新。
   *
   * 目標月已過完的劇本（#68）不排進去——後端 Refresh Run 端點本身也會
   * 對顯式帶進去的過期劇本短路處理，這裡先篩掉純粹是不浪費一趟網路
   * 往返，讓送出去的批次從一開始就是對的範圍。
   *
   * `manual`（PB-08／#300）：真人按下的頂部刷新鈕，算 activity，因此固定傳
   * `true`。（#416 之前開站也走這裡並傳 `false`。）
   */
  const refreshAll = useCallback(async () => {
    const fresh = await reload();
    if (fresh) {
      await runBatch(fresh.filter((r) => !r.expired).map((r) => r.id), true);
    }
  }, [reload, runBatch]);

  // 開站（含重新整理、登入後、元件重新掛載）：**只讀**已保存的清單與
  // 結果，不刷新（維護票 #416：Owner 只要「首次新增」與「刷新全部」兩種
  // 刷新來源）。只讀一次——`StrictMode` 在開發模式下會把 effect 跑兩遍。
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void reload();
  }, [reload]);

  // 網址 hash ＝ 目前在哪一頁（見 `./route`）。監聽 hashchange 而不是
  // 自己記狀態，返回手勢與返回鍵才會如使用者預期地運作。
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const sync = () => setHash(window.location.hash);
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);
  const detailId = scenarioIdFromHash(hash);
  // TR6（#91）：垃圾桶畫面路由——跟詳細頁同一套 hash 慣例。
  const showTrash = isTrashHash(hash);
  // Settings（#124）：同一套 hash 慣例。
  const showSettings = isSettingsHash(hash);
  // CLAUDE-SETTINGS-ROLE-IA-001：Super Admin 管理中心，從 Settings 升格的
  // 獨立頁面；角色守門在 `AdminPage` 自己身上。導覽上歸在「設定」底下。
  const showAdmin = isAdminHash(hash);
  // 隱私頁（PB-12／#302）：同一套 hash 慣例，但**不分裝置寬度**——
  // 隱私頁不屬於任何工作區脈絡，手機與桌面共用同一個渲染路徑（見下方
  // 最優先的 early return，排在 `isDesktop` 判斷之前）。
  const showPrivacy = isPrivacyHash(hash);
  // OS-05（#394）：機會搜尋頁，同一套 hash 慣例；角色守門在
  // `OpportunityPage` 自己身上（只給 Super User／Super Admin）。
  const showOpportunity = isOpportunityHash(hash);
  const isDesktop = useIsDesktop();

  // 手機版返回劇本庫要停在原本的捲動位置（MVP-v2／#77、#83）：手機版
  // 進詳細頁時劇本庫整個卸載（#72 既有行為，桌面版兩欄常駐、不會卸載、
  // 不需要這段），瀏覽器不會自己記得「回來後要停在哪」。
  //
  // 記錄與還原分成兩個獨立 effect：記錄用一般 `useEffect` 掛
  // `scroll` 監聽器，只在「手機版、劇本庫本身在畫面上」時才掛著，隨時
  // 把最新捲動位置寫進 ref；還原用 `useLayoutEffect`（在瀏覽器繪製前
  // 同步跑），在剛從詳細頁回到劇本庫的那一刻把捲動位置調回去，避免先
  // 畫出「捲到頂」的一瞬間再跳過去的閃爍。
  const libraryScrollY = useRef(0);
  useEffect(() => {
    if (isDesktop || detailId !== null) return;
    const onScroll = () => {
      libraryScrollY.current = window.scrollY;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [isDesktop, detailId]);
  useLayoutEffect(() => {
    if (isDesktop || detailId !== null) return;
    window.scrollTo(0, libraryScrollY.current);
  }, [isDesktop, detailId]);

  // 新鮮度會隨時間變舊，所以「現在」要自己走。只在渲染時取一次的話，
  // 頁面開著放到隔天，那份 12 小時前的資料永遠不會長出「舊資料」標記
  // ——而那正是最需要它的情況。門檻是 12 小時，5 分鐘一跳綽綽有餘。
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const tick = setInterval(() => setNow(new Date()), 5 * 60_000);
    return () => clearInterval(tick);
  }, []);

  // A2：建立成功後把畫面帶到那張新卡片——使用者不必自己往下找就能立刻
  // 看到它已經進入「更新中」狀態（`updatingIds` 與這裡在 `create()` 的
  // 同一批 state 更新裡一起設定，見下方，因此卡片渲染出來時已經帶著
  // 「更新中」徽章）。用 DOM `id` 查找（`scenarioRowDomId()`，見
  // `./scenarios`，`ScenarioList.tsx`／`CompactScenarioList.tsx` 也用
  // 同一個函式掛 id）而不是量測清單位置
  // ——`sortScenarios()` 把新劇本排在清單的哪裡是排序邏輯的事，這裡不
  // 需要知道也不該重算一次。手機／桌面兩份清單元件用同一個 id 命名
  // 慣例、卡片內同一個 `.compact-card-tap` class，這段邏輯因此不必分
  // 平台各寫一份。
  useEffect(() => {
    if (!justCreatedId) return;
    const el = document.getElementById(scenarioRowDomId(justCreatedId));
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      // 捲動只解決「看得到」，鍵盤與螢幕閱讀器使用者還需要焦點真的
      // 移過去才會被唸出來——卡片本身就是一個 `<a>`，直接聚焦它，不必
      // 另外做一個不可見的聚焦目標。
      el.querySelector<HTMLAnchorElement>(".compact-card-tap")?.focus();
    }
    // 找不到就靜默跳過、不重試——`create()` 是在同一批 setState 裡同時
    // 設好 `rows` 與 `justCreatedId` 的（React 18 automatic batching），
    // effect 跑到這裡時那一列必定已經渲染完成，所以「找不到」只可能是
    // DOM id 或 class 名被改壞，那屬於既有 e2e（`toBeInViewport()`／
    // `toBeFocused()`，手機＋桌面各一條）該抓的回歸，不是這裡該用重試
    // 掩蓋的執行期狀況。
    setJustCreatedId(null);
  }, [justCreatedId]);

  async function create(draft: DraftScenario) {
    setBusy(true);
    let created: ScenarioSummary;
    try {
      // 建立端點回傳的形狀與清單列相同，直接併進畫面——不必為了看到
      // 剛建立的那一張卡再打一次清單。
      created = await createScenario(draft);
    } finally {
      setBusy(false);
    }
    // 函式式更新，不是 `[...rows, created]`：`rows` 是 await 之前那次
    // 渲染的閉包，而建立的這段期間刷新佇列很可能正在跑並且已經
    // `setRows` 過——用舊陣列蓋回去會把剛刷新好的卡片打回未分析的樣子。
    // 與 `archive()` 的回滾同一個道理，做法要一致。
    setRows((prev) => [...prev, created]);
    setError(null);
    // SW-13（PR #344 P2）：「進行中劇本」多了一個。建立失敗的話例外在
    // 上面就已經往外拋，走不到這裡。
    invalidateUsageSummary();
    // A2：建立成功才收合表單、捲動並聚焦到新卡片——失敗時 `createScenario`
    // 的例外會在這一行之前就往上拋出整個函式（見上面 `try/finally`），
    // 不會走到這裡，表單因此留在原地（draft 由 `CreateForm` 自己的
    // catch 保留，不受這裡影響）。收合沿用既有 `showCreateForm`，不是
    // 第四種刷新時機——只是「建立成功後」這個既有時機順便多做的畫面
    // 收尾，不牽動 Refresh Run。
    setShowCreateForm(false);
    setJustCreatedId(created.id);
    // 時機二：建立劇本後。刻意不 await——表單要立刻清空並可再輸入，
    // 不該被後面的刷新綁住。P4（2026-08-24 裁示，取代 QA1-07 時期的
    // 全量刷新）：只刷新新建立的這一個，既有劇本的資料與時間戳不受
    // 影響——不再把整份清單一起併進這一輪。PB-08（#300）：不傳
    // `manual=true`——建立這個動作本身已經在後端算過一次 activity
    // （`create_scenario()`），這裡只是它的自動後續，不是獨立的
    // 第二次真人操作。V3.1-T0（#430）：這是「新增當下的補齊」（`auto_fill`）——
    // 後端只在這個劇本還沒有任何結果時才抓，已有結果一律 no-op（0 上游）。
    void runBatch([created.id], false, true);
  }

  /**
   * 機會頁的「存成劇本」。V3.1-T12（#433）：改走專用端點——後端直接保留被點那一列的原始推薦
   * 與計算依據（0 次上游請求、0 次重新計算），額度等建立規則照舊（失敗時例外原樣往外拋給
   * 機會頁顯示）→ 併進清單 → usage summary 失效。**不**自動補齊：完整計算機分析只在使用者
   * 主動「重新整理」時才跑（原始推薦已足夠顯示，不為補足畫面自動抓取）。
   */
  async function saveAsScenario(req: SaveOpportunityRequest): Promise<ScenarioSummary> {
    const created = await saveOpportunityAsScenario(req);
    setRows((prev) => [...prev, created]);
    setError(null);
    invalidateUsageSummary();
    return created;
  }

  /** 點卡片上的編輯：把原資料交給既有表單並展開它。
   *
   * 外部審查（PR #329）跟進：桌面直接開詳細頁網址（deep link）時，
   * 詳細頁本身的資料走 `getScenarioCached()` 獨立抓取，跟這裡的
   * `rows`（劇本庫清單）是兩條不同的 fetch——清單還沒回來前按「編輯」，
   * 舊行為是靜靜地什麼事都不做，使用者以為按鈕壞了。這裡改成清楚地
   * 說明原因，而不是繼續無聲失敗；`rows` 一到位使用者再按一次就會
   * 正常開啟，不需要額外重新整理。 */
  function startEdit(id: string) {
    const row = rows.find((r) => r.id === id);
    if (!row) {
      setError("劇本資料還在載入，請稍候再按一次編輯");
      return;
    }
    setEditing({
      id: row.id, symbol: row.symbol, target_price: row.target_price,
      target_month: row.target_month, best_price: row.best_price,
      worst_price: row.worst_price, strategies: row.strategies,
      family_eligibility: row.family_eligibility,
    });
    setShowCreateForm(true);
    setError(null);
  }

  /** 取消：**隨時**可按。只丟掉表單狀態，不寫入任何東西、不動原劇本。
   *  表單的預填 effect 會在 `editing` 變回 null 時把欄位清空並回到建立
   *  模式，所以這裡不需要（也不該）自己去碰那些欄位。 */
  function cancelEdit() {
    setEditing(null);
    setShowCreateForm(false);
  }

  async function saveEdit(id: string, draft: DraftScenario) {
    setBusy(true);
    let saved: EditResult;
    try {
      saved = await editScenario(id, draft);
    } finally {
      setBusy(false);
    }
    const { reanalysis: hint, ...updated } = saved;
    // 儲存本身只存設定（後端 0 上游、0 引擎），回來的列是 `stale_params`（headline 已清空、舊結果在
    // `previous_result`，標「參數已修改，待重新分析」）。手上那份詳細頁快取仍是舊的一組，主動作廢它。
    invalidateScenarioCache(id);
    // SW-13（PR #344 P2）：「最佳報酬」摘要可能因為 headline 被清空而換人。
    invalidateUsageSummary();
    // 函式式更新：編輯這段期間刷新佇列很可能正在跑並且已經 setRows 過。
    setRows((prev) => prev.map((r) => (r.id === id ? updated : r)));
    setEditing(null);
    setShowCreateForm(false);
    setError(null);
    // V3.4-C（#454）：後端說計算參數實際改變了 → 自動單筆重新分析一次（只改備註、儲存相同內容不會）。
    if (hint?.needed) reanalyze(id);
  }

  async function archive(id: string) {
    // 樂觀移除：封存是軟刪除，後端保留資料與紀錄，畫面先反應。失敗時
    // 把它放回去並說明原因——不能讓一張其實還在的卡片就這樣消失。
    //
    // 回滾只還原**那一列**，而不是把整份陣列存起來蓋回去：存整份的話，
    // 「封存 A（未回應）→ 封存 B（成功）→ A 失敗」會讓已封存的 B 復活，
    // 「封存 A（未回應）→ 建立 C → A 失敗」會讓剛建好的 C 消失。
    const removed = rows.find((r) => r.id === id);
    setRows((prev) => prev.filter((r) => r.id !== id));
    try {
      await archiveScenario(id);
      // SW-13（PR #344 P2）：畫面是樂觀移除，摘要不是——只在後端確認
      // 封存成功後才失效，失敗回滾時摘要從頭到尾都沒動過。
      invalidateUsageSummary();
    } catch (e) {
      if (removed) {
        setRows((prev) =>
          prev.some((r) => r.id === id) ? prev : [...prev, removed]);
      }
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  /**
   * TR4（#92）：垃圾桶還原後把那個劇本交回主清單。`TrashView` 自己的
   * 清單狀態獨立於這裡的 `rows`（它是另一個畫面、另一份資料），還原
   * 成功不會自動同步，得靠這個回呼把資料交回去——`TrashView` 呼叫
   * 還原端點前本來就已經有那一列完整資料，不必為此再打一次清單查詢。
   * 函式式更新＋去重（`some` 檢查）：跟 `create()` 同一個理由，`rows`
   * 可能在還原這段期間被進行中的刷新佇列更新過。
   */
  function restoreFromTrash(row: ScenarioSummary) {
    // `archived_at` 清空：`row` 是從 `TrashView` 的封存清單讀來的，
    // 還帶著封存時間戳；還原成功後後端已經清掉它，主清單這份副本也
    // 得跟著清掉，否則主清單裡會混進一列「archived_at 非 null 但其實
    // 沒被封存」的過期資料。
    const restored: ScenarioSummary = { ...row, archived_at: null };
    setRows((prev) =>
      (prev.some((r) => r.id === restored.id) ? prev : [...prev, restored]));
    // SW-13（PR #344 P2）：`TrashView` 只在還原端點成功後才呼叫這裡。
    // 人還在垃圾桶頁、stats strip 沒有掛著時只會標記過期，回到劇本庫
    // 才抓一次——批量還原 N 筆也不會打出 N 個請求。
    //
    // 永久刪除（`TrashView` 的 `deleteScenario()`）刻意不接：它只作用
    // 在已封存的劇本上，而後端摘要本來就不算已封存的劇本
    // （`list_scenarios()` 預設排除），刪了也不會改變任何一格數字。
    invalidateUsageSummary();
  }

  // ---------- 批次選取移入垃圾桶（TR6／#91） ----------
  //
  // 沒有新增後端批次端點：依序（不併發）呼叫既有單筆 `/archive`——
  // 批次操作本身不搶進行中的刷新（archive 與 refresh 是不同端點，天生
  // 不衝突，這裡的序列只是不讓 N 個請求同時炸出去）。每完成一筆就立刻
  // 從畫面移除那一列，個別失敗不中斷其餘筆——跟單筆 `archive()` 的樂觀
  // 更新同一個原則，只是失敗時不回滾（使用者仍在選取模式裡，看得到
  // 哪些還留著、旁邊的錯誤說明解釋為什麼）。
  const [selectMode, setSelectMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [batchArchiveErrors, setBatchArchiveErrors] =
    useState<Record<string, string>>({});

  function enterSelectMode() {
    setSelectMode(true);
    setSelectedIds(new Set());
    setBatchArchiveErrors({});
  }

  function cancelSelectMode() {
    setSelectMode(false);
    setSelectedIds(new Set());
    setBatchArchiveErrors({});
  }

  function toggleSelected(id: string) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  async function confirmBatchArchive() {
    const ids = [...selectedIds];
    const errors: Record<string, string> = {};
    let archivedAny = false;
    for (const id of ids) {
      try {
        await archiveScenario(id);
        archivedAny = true;
        setRows((prev) => prev.filter((r) => r.id !== id));
        setSelectedIds((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      } catch (e) {
        errors[id] = e instanceof Error ? e.message : String(e);
      }
    }
    // SW-13（PR #344 P2）：整批跑完失效一次，不是每筆各打一次摘要。
    if (archivedAny) invalidateUsageSummary();
    // 全部成功才自動離開選取模式——有失敗的話留在選取模式裡，讓使用者
    // 看得到哪些還沒處理成功、為什麼，而不是靜靜地退出、下次得自己
    // 重新想起哪些沒成功。
    if (Object.keys(errors).length === 0) {
      setSelectMode(false);
      setBatchArchiveErrors({});
    } else {
      setBatchArchiveErrors(errors);
    }
  }

  // 詳細頁（V5／#53）。所有 hook 都在這一行之前跑完，順序不受影響。
  // 手機寬度維持既有行為：整頁替換成詳細頁，劇本庫（含建立表單）
  // 整個不掛載。桌面寬度改走下面 #72 的 master/detail 版面。
  const detailProps = detailId !== null ? {
    id: detailId,
    // 把該劇本在清單上的資料時間一起交出去：開站那輪刷新完成後它會變，
    // 詳細頁據此重新取一次，直接開詳細頁網址的人才不會停在舊快照上。
    refreshedAt: rows.find((r) => r.id === detailId)?.latest_analyzed_at ?? null,
    // #70：詳細頁的刷新走既有的單一劇本刷新端點（`refreshOne`）——
    // `busy` 沿用 `Toolbar` 同一個判準（任何刷新進行中都算，含 Refresh
    // Run 與單一劇本刷新，見 `refreshBusy`）。PB-08（#300）：真人按下
    // 這顆按鈕，算 activity。
    busy: refreshBusy,
    failure: failures[detailId],
    onRefresh: () => void refreshOne(detailId, true),
    // 桌面 master/detail 常駐：右側開著的劇本若本輪還沒刷新完，內容
    // 不能看起來像已經是最新結果（P1 更新中徽章）。手機版此時本來就
    // 整頁替換成詳細頁、不會跟清單同時看到，傳了也無害。
    updating: updatingIds.has(detailId),
    // OG-06（#321）：桌面身分列的「編輯」入口，走既有的 `startEdit`
    // ——跟劇本庫卡片編輯鈕開的是同一個抽屜、同一份 `editing` state。
    // 手機／桌面共用同一份 `detailProps`，`ScenarioDetail.tsx` 自己
    // 用 `isDesktop` 二次守門，手機拿到這個 callback 但不會渲染按鈕。
    onEdit: () => startEdit(detailId),
  } : null;

  // TR6（#91）：批次移入垃圾桶時個別失敗的說明——列在「哪個劇本、
  // 為什麼」，不是只說「有些失敗了」。手機／桌面共用同一段生成邏輯，
  // 各自决定放在畫面的哪裡。
  const batchArchiveErrorNotice = Object.keys(batchArchiveErrors).length > 0 && (
    <div className="notice error" role="alert">
      {Object.entries(batchArchiveErrors).map(([id, message]) => {
        const who = rows.find((r) => r.id === id)?.symbol ?? id;
        return <p key={id} className="caption">{who}：{message}</p>;
      })}
    </div>
  );

  // 隱私頁（PB-12／#302）：最優先判斷、排在裝置寬度分支之前——它不屬於
  // 任何工作區脈絡，手機與桌面共用同一個渲染路徑。全站頁尾（`Footer`）
  // 在這裡也要有，隱私頁自己不例外（票面 §7：頁尾必須「含……隱私頁
  // 自己」）。
  if (showPrivacy) {
    return (
      <>
        <PrivacyPage />
        <Footer />
      </>
    );
  }

  // 手機版：設定是整頁替換（跟垃圾桶、詳細頁同樣的既有模式）。排在
  // 垃圾桶之前只是順序，兩個 hash 互斥。SW-04（#333）起 `BottomNav`
  // 只剩三格、不再帶建立入口（見 `BottomNav.tsx` 檔頭說明）——想從
  // 這幾個畫面建立劇本，先點「劇本庫」分頁回首頁，再按標題列的唯一
  // 入口，不再有第二條捷徑。
  if (!isDesktop && (showSettings || showAdmin)) {
    return (
      <>
        {showAdmin ? <AdminPage /> : <Settings />}
        <Footer />
        <BottomNav active="settings" />
      </>
    );
  }

  if (!isDesktop && showOpportunity) {
    return (
      <>
        <OpportunityPage onSaveAsScenario={saveAsScenario} />
        <Footer />
        <BottomNav active="opportunity" />
      </>
    );
  }

  if (!isDesktop && showTrash) {
    return (
      <>
        <TrashView onRestore={restoreFromTrash} />
        <Footer />
        {/* UX-01（#474）：垃圾桶不在導覽列，停在垃圾桶頁時標示「劇本庫」。 */}
        <BottomNav active="library" />
      </>
    );
  }

  if (!isDesktop && detailProps) {
    return (
      <>
        <ScenarioDetail {...detailProps} />
        <Footer />
        {/* 貼齊設計稿（Mobile-Detail 板）：看著某個劇本的詳細頁仍視為
            「在劇本庫這個大分類底下」，「劇本庫」分頁維持標記 active。 */}
        <BottomNav active="library" />
      </>
    );
  }

  if (!isDesktop) {
    // 手機首頁（MVP-v2／#77、#81、#82；SW-04／#333 起版面重排）：
    // 標題列（標題＋唯一建立入口）→ stat 卡 → 高密度劇本庫，由上而下
    // 三段。與桌面版（下方 `library`）是兩個獨立的 JSX 分支，不共用
    // 同一段標記——這樣手機版的版面決定不會意外牽動桌面版現狀
    // （#72／#75，spec #77 硬紅線一）。
    //
    // SW-04（#333）：原本的 Dashboard 佔位（「跨劇本指標規劃中」）與
    // 手機版專屬的第二個建立入口（`CreateEntry`）整個移除——
    // VISUAL-IDENTITY-001／SEED-WARM-SPEC-001（#330）Owner 明確裁示
    // 「不要同時存在兩個主要建立入口」；`showCreateForm`／
    // `createPanelId` 這組既有狀態原封不動，只是面板的掛載點換成這裡
    // 的標題列 CTA＋原位展開面板，`hidden` 屬性切換可見度的既有教訓
    // （#75：使用者打到一半不小心點到收合鈕，剛打的字不會被清空）
    // 不變。
    const lastAnalyzedAt = rows.reduce<string | null>((latest, row) => {
      if (row.latest_analyzed_at === null) return latest;
      if (latest === null || row.latest_analyzed_at > latest) {
        return row.latest_analyzed_at;
      }
      return latest;
    }, null);

    return (
      <div className="screen">
        <MobileTopBar
          count={rows.length}
          busy={refreshBusy}
          runSummary={runSummary}
          onRefresh={() => void refreshAll()}
        />

        {error && (
          <div className="notice error" role="alert">
            {error}
          </div>
        )}
        {batchArchiveErrorNotice}

        {/* MVP-v2／#77、#82 既有硬性密度要求（手機一屏至少看得到 N 個
            劇本，`smoke.spec.ts` 鎖住）：標題列／Beta 說明／建立面板／
            stat 卡包成一個 wrapper，只吃一份 `.screen` 的 `--gap`
            （16px），內部自己用更窄的間距——沿用已退場的
            `.beta-notice-and-dashboard` 同一種「必要新增區塊，但density
            預算不能因此被吃光」的既有手法，只是這次包的區塊變多了。 */}
        <div className="mobile-home-intro">
          <div className="mobile-home-head">
            <div>
              {/* UX-01（#474）：垃圾桶入口在劇本庫標題列（不在導覽列）。 */}
              <div className="mobile-home-titlerow">
                <h1 className="mobile-home-title">劇本庫</h1>
                <TrashLink />
              </div>
              <p className="mobile-home-sub caption">
                {rows.length} 個劇本
                {lastAnalyzedAt !== null &&
                  ` · 上次更新 ${formatAnalyzedAt(lastAnalyzedAt)}`}
              </p>
            </div>
            <button
              type="button"
              className="pbtn"
              onClick={() => setShowCreateForm((v) => !v)}
              aria-expanded={showCreateForm}
              aria-controls={createPanelId}
            >
              {showCreateForm ? "收合建立表單" : "＋ 建立劇本"}
            </button>
          </div>

          {/* SW-10（#340，Owner 真機驗收）：首頁常駐 Beta／cookie／非
              投資建議說明已移除——PB-12（#302）當時的 AC9 要求「固定
              可見」，SW-04 施工時也確認過這跟「文案降級」精神有衝突，
              但選擇維持不動；這是 Owner 直接看過真機後的裁示：主流程
              不該塞這類解釋式文案，整段搬進「設定 → 免責聲明」
              （`DisclaimerSection.tsx`），取代這裡原本的 `<BetaNotice
              />`。全站頁尾（`Footer.tsx`）仍保留最精簡的一行連結，
              沒有讓這件事在主流程上完全不可得。 */}

          {/* 面板一律掛著、用 `hidden` 屬性切換可見度，不是條件渲染整個
              卸載重掛——沿用 #75 的既有教訓。 */}
          <div id={createPanelId} hidden={!showCreateForm}>
            <CreateForm onCreate={create} onSaveEdit={saveEdit}
                      onCancelEdit={cancelEdit} editing={editing}
                      busy={busy} today={now} />
          </div>

          <MobileStatsStrip />
        </div>

        {/* #82：券商 App 式的高密度三層 compact row，取代大卡片——一個
            手機螢幕能掃過多個劇本。下方 `library` 的 `ScenarioList` 是
            完全獨立的元件與渲染路徑，這裡的手機密度改動不會結構性牽動
            它（#108 起兩者視覺密度趨同純屬各自沿用同一組 CSS class，
            不是共用了元件）。 */}
        <CompactScenarioList
          rows={rows}
          failures={failures}
          updatingIds={updatingIds}
          now={now}
          onArchive={archive}
          onEdit={startEdit}
          // 重試不是第四種刷新時機——它重跑的就是那一次失敗的刷新，走
          // 單一劇本刷新端點，不牽動 Refresh Run。
          onRetry={(id) => void refreshOne(id, true)}
          selectMode={selectMode}
          selectedIds={selectedIds}
          onToggleSelect={toggleSelected}
          onEnterSelectMode={enterSelectMode}
          onCancelSelectMode={cancelSelectMode}
          onConfirmBatchArchive={() => void confirmBatchArchive()}
        />

        {/* PB-12（#302）：全站常駐頁尾——手機首頁也不例外。 */}
        <Footer />
        <BottomNav active="library" />
      </div>
    );
  }

  // 桌面版（OG-02／#318 起）：Binance 式頁面級導覽，取代 #72／#75 的
  // 側欄常駐 master/detail——64px 頂欄（`TopBar`）常駐在最上方，下方是
  // 單一全寬頁面，依 hash 切換內容（劇本庫／垃圾桶／詳細頁／設定），
  // 跟手機版整頁替換是同一種導覽模型，只是斷點與頂欄不同。頁面本身
  // 隨內容自然增長並捲動（不再是「頁面永不捲動，`.library-scroll`／
  // `.detail-pane` 兩個內部容器各自捲」那一套，見 `styles.css` 對應
  // 說明）。建立入口與垃圾桶／設定導覽都收進常駐的 `TopBar`。
  //
  // OG-03（#318 起沿用、#320 收尾）：劇本庫頁面自己的頁首（標題／
  // 劇本數／篩選／刷新）已經整組收進 `ScenarioList.tsx`（artifact
  // 桌面劇本庫板本來就是同一個區塊）——原本獨立的 `Toolbar.tsx`
  // 因此零呼叫端、已刪除，`<ScenarioList>` 直接接手 `busy`／
  // `runSummary`／`onRefresh` 三個 prop。
  const page = showTrash ? (
    <TrashView onRestore={restoreFromTrash} />
  ) : showAdmin ? (
    <AdminPage />
  ) : showOpportunity ? (
    <OpportunityPage onSaveAsScenario={saveAsScenario} />
  ) : showSettings ? (
    <Settings />
  ) : detailProps ? (
    // `.detail-page`：桌面詳細頁專屬 wrapper（見 `styles.css` 對應
    // 說明），前身是已退場的 `.detail-pane`——QA-FIX-3 那批密度調校
    // 逐字沿用，只是掛載點從側欄容器換成這裡。
    <div className="detail-page">
      <ScenarioDetail {...detailProps} />
    </div>
  ) : (
    <div className="screen">
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      {batchArchiveErrorNotice}

      <ScenarioList
        rows={rows}
        failures={failures}
        updatingIds={updatingIds}
        now={now}
        busy={refreshBusy}
        runSummary={runSummary}
        // 時機三：頁首刷新鈕
        onRefresh={() => void refreshAll()}
        onArchive={archive}
        onEdit={startEdit}
        // 重試不是第四種刷新時機——它重跑的就是那一次失敗的刷新，走
        // 單一劇本刷新端點，不牽動 Refresh Run。
        onRetry={(id) => void refreshOne(id, true)}
        selectMode={selectMode}
        selectedIds={selectedIds}
        onToggleSelect={toggleSelected}
        onEnterSelectMode={enterSelectMode}
        onCancelSelectMode={cancelSelectMode}
        onConfirmBatchArchive={() => void confirmBatchArchive()}
      />
    </div>
  );

  return (
    <div className="desktop-shell">
      <TopBar
        active={showSettings || showAdmin ? "settings"
          : showOpportunity ? "opportunity" : "library"}
        onOpenCreate={() => setShowCreateForm(true)}
        createOpen={showCreateForm}
        createPanelId={createPanelId}
      />
      <div className="page">{page}</div>

      {/* UI-IMPL-002（#092）：桌面版建立劇本走右側抽屜＋遮罩（Artifact
          `Desktop-Create.dc.html`）——本身仍是同一個 `showCreateForm`
          狀態、同一組 `onCreate`／`onSaveEdit`／`onCancelEdit` 回呼，
          只是 OG-02 起改為 `position: fixed` 疊在整個 `.page` 之上
          （不含 `TopBar`——使用者開著抽屜仍看得到品牌與導覽，隨時可以
          切走），不再依賴已退場的 `.workspace` 當定位基準。手機版
          （上方 `CreateEntry` 分支）完全不受影響——那是結構上獨立的
          另一段 JSX。

          沿用 #75 的既有教訓：面板一律掛著、用 `hidden` 屬性切換
          可見度，不是條件渲染整個卸載重掛，收合再展開時使用者已經
          打的內容才不會被清空（見下方「收合建立表單不會清空使用者
          已經打的內容」既有測試）。遮罩點擊關閉是抽屜這個版式新增的
          關閉手段，呼叫的是既有 `setShowCreateForm(false)`——跟
          `TopBar` 上「＋ 建立劇本」按鈕呼叫的是同一個狀態轉換，不是
          新發明的語意。 */}
      <div
        className="create-drawer-scrim"
        hidden={!showCreateForm}
        onClick={() => setShowCreateForm(false)}
        aria-hidden="true"
      />
      <aside
        id={createPanelId}
        className="create-drawer"
        hidden={!showCreateForm}
        aria-label={editing ? "編輯劇本" : "建立劇本"}
      >
        <div className="create-drawer-head">
          {/* `<CreateForm>` 自己內部已有 `<h2>建立劇本／編輯劇本</h2>`
              （既有標題，未改動）——這裡只補一句副標，不重複掛一個
              標題。 */}
          <span className="caption">
            {editing ? "標的不可改" : "三欄必填・無預設值"}
          </span>
          <button
            type="button"
            className="drawer-close"
            aria-label="關閉建立表單抽屜"
            onClick={() => setShowCreateForm(false)}
          >
            <CloseIcon />
          </button>
        </div>
        <div className="create-drawer-body">
          <CreateForm onCreate={create} onSaveEdit={saveEdit}
                      onCancelEdit={cancelEdit} editing={editing}
                      busy={busy} today={now} />
        </div>
      </aside>
      {/* PB-12（#302）：全站常駐頁尾——桌面版排在頁面內容之下，跟著
          `.page` 一起在自然文件流裡，捲到底才看得到（跟手機版同一個
          相對位置語意）。 */}
      <Footer />
    </div>
  );
}
