/**
 * Super User 系統／管理操作面板（PB-10／#301，Anonymous Public Beta）。
 *
 * 正式落地 SUPERUSER-007 對舊 OD-6 的 supersede：Super User 是 Normal
 * User 完整權限超集合——這裡讓它能查看其他 owner 的資料、刪除他人資料
 * （含批次）、runtime 設定／取消 `protected` lifecycle 旗標。
 *
 * **刻意不做豪華 Dashboard**（票面 §5 Non-goals）：單一可捲動表格＋
 * 就地展開的劇本清單／劇本內容＋二次確認 modal，沒有圖表、沒有分頁、
 * 沒有搜尋。高風險操作（刪除、批次刪除、變更 protected）一律經過
 * `ConfirmHighRiskAction`（比照 `TrashView.tsx` 既有的 `ConfirmDeleteOne`／
 * `ConfirmDeleteBatch` modal 慣例）——**前端這層 modal 只是 UX**，真正
 * 的護欄是伺服器端逐字比對 `confirm_owner_id`（見 `api.ts` 的
 * `superuserDeleteOwner()`／`superuserSetOwnerProtected()`）。
 *
 * 只在 `Settings.tsx` 判定 `isSuperUser` 為真時掛載；掛載時立刻讀一次
 * owner 清單，不必額外按鈕觸發。
 */
import JobRunsPanel from "./JobRunsPanel";
import { useEffect, useState } from "react";

import {
  getOpsMetrics,
  superuserBatchDeleteOwners,
  superuserDeleteOwner,
  superuserGetAuditLog,
  superuserGetOwnerScenario,
  superuserListOwners,
  superuserListOwnerScenarios,
  superuserResetBetaData,
  superuserSetOwnerProtected,
  type BetaResetResult,
  type OpsMetricBucket,
  type OpsMetrics,
  type ScenarioDetail,
  type ScenarioSummary,
  type SuperUserAuditEntry,
  type SuperUserOwnerInfo,
} from "./api";
import FeedbackInbox from "./FeedbackInbox";
import { formatArchivedAt, formatReturn } from "./scenarios";

type ConfirmTarget =
  | { kind: "delete-one"; ownerId: string }
  | { kind: "delete-batch"; ownerIds: string[] };

/** 這個高風險操作要求使用者打對什麼才能啟用確認鈕——單筆是目標
 *  owner id 本身（伺服器端真正比對的那個值，見 `api.ts::
 *  superuserDeleteOwner()` docstring）；批次是「刪除 N 個」這句話
 *  （N＝這次要刪的數量）。**批次這句話本身不送到伺服器**——伺服器
 *  端 `confirm_owner_ids` 比對的仍是 owner id 集合本身（既有測試
 *  零改動，見 `main.py::superuser_batch_delete_owners()`），這句話
 *  純粹是前端多一道「使用者真的看清楚要刪幾個」的門檻。 */
function requiredConfirmPhrase(target: ConfirmTarget): string {
  return target.kind === "delete-one"
    ? target.ownerId
    : `刪除 ${target.ownerIds.length} 個`;
}

/**
 * 高風險操作二次確認（OG-11／#322 跟進：從純按鈕確認換成 type-to-
 * confirm）——單筆要求打對目標 owner id，批次要求打對「刪除 N 個」
 * 字樣，打對才點得下確認鈕。**這只是前端 UX**，伺服器端既有
 * `confirm_owner_id`／`confirm_owner_ids` 逐字比對照舊是唯一防線
 * （票面明文）；`onConfirm` 把使用者實際打的那一串原樣交給呼叫端，
 * 不由這裡預填或替換成別的值（票面：「modal 送出的 confirm 值就是
 * 使用者輸入的那一串」）。
 */
function ConfirmHighRiskAction({
  target,
  busy,
  onCancel,
  onConfirm,
}: {
  target: ConfirmTarget;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (typedConfirm: string) => void;
}) {
  const [typed, setTyped] = useState("");
  const required = requiredConfirmPhrase(target);
  const canConfirm = typed === required;
  const heading =
    target.kind === "delete-one"
      ? `永久刪除 owner ${target.ownerId} 的全部資料？`
      : `永久刪除 ${target.ownerIds.length} 個 owner 的全部資料？`;
  return (
    <div className="confirm-overlay">
      <div
        className="confirm-sheet"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="superuser-confirm-heading"
      >
        <h2 id="superuser-confirm-heading">{heading}</h2>
        <p>無法復原——該 owner 名下的全部劇本、分析歷史、報價快照、
          設定與 credential 會一併刪除。</p>
        {target.kind === "delete-batch" && (
          <ul className="confirm-list">
            {target.ownerIds.map((id) => (
              <li key={id}>{id}</li>
            ))}
          </ul>
        )}
        <label className="settings-field">
          <span className="caption">
            {target.kind === "delete-one"
              ? "請輸入目標 owner id 以確認："
              : `請輸入「${required}」以確認：`}
          </span>
          <input
            className="settings-input"
            type="text"
            autoComplete="off"
            spellCheck={false}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder={required}
            aria-label="輸入以確認"
          />
        </label>
        <div className="confirm-actions">
          <button className="text-button" onClick={onCancel} disabled={busy}>
            取消
          </button>
          <button
            className="batch-pill danger"
            onClick={() => onConfirm(typed)}
            disabled={busy || !canConfirm}
          >
            {busy ? "刪除中……" : "永久刪除"}
          </button>
        </div>
      </div>
    </div>
  );
}

/** owner 清單的前端純過濾（OG-11／#322，AC：「owners 表篩選純前端」）
 *  ——`protected`／`is_synthetic` 都是既有欄位（後者本票才第一次
 *  宣告型別，見 `api.ts::SuperUserOwnerInfo`），不打任何新請求。
 *  票面原話還提到「lifecycle 狀態」篩選，但 owner 清單端點沒有回傳
 *  這個欄位——真正的分類邏輯（`anonymous_lifecycle.classify()`）依賴
 *  可被環境變數覆寫的門檻天數，前端沒有管道知道目前生效值，重寫一份
 *  只會做出可能跟後端清理排程對不上的假分類（違反「不重寫可能漂移
 *  的複本」既有原則，`_anonymous_owner_distribution()` docstring
 *  自己也是這樣說的）。這裡只篩前端誠實掌握、逐字符合後端真相的兩個
 *  欄位；彙整後的 active／abandoned／待清理人數已經在上面的系統指標
 *  區塊顯示（`anonymous_owners`），沒有漏掉這個資訊，只是不做成
 *  「看起來像逐列都算得出來」的假象。 */
type OwnerFilter = "all" | "protected" | "synthetic";

const OWNER_FILTER_OPTIONS: { value: OwnerFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "protected", label: "Protected" },
  { value: "synthetic", label: "Synthetic" },
];

function filterOwners(
  owners: SuperUserOwnerInfo[], filter: OwnerFilter,
): SuperUserOwnerInfo[] {
  if (filter === "protected") return owners.filter((o) => o.protected);
  if (filter === "synthetic") return owners.filter((o) => o.is_synthetic);
  return owners;
}

/** 桶狀指標（`OpsMetricBucket[]`）加總——`count` 是次數本身；桌面
 *  stats 方塊只顯示「累計次數」，不逐 bucket／source／symbol 攤開
 *  （票面既有裁示：刻意不做豪華 Dashboard，沒有圖表）。 */
function sumMetricCount(buckets: OpsMetricBucket[]): number {
  return buckets.reduce((sum, b) => sum + b.count, 0);
}

/** 刷新耗時的平均值（ms）——`total` 是耗時毫秒總和，`count` 是次數，
 *  一次除法就是平均，不是新的計算規則，跟後端註解「count／total／
 *  max_value 供算平均與量級」逐字對應。一次都沒發生過時顯示「—」。 */
function avgRefreshDurationMs(buckets: OpsMetricBucket[]): number | null {
  const count = sumMetricCount(buckets);
  if (count === 0) return null;
  const total = buckets.reduce((sum, b) => sum + b.total, 0);
  return total / count;
}

/** OG-05（#324）：改 `export`——劇本庫 stats strip（`ScenarioList.tsx`）
 *  的 Super Admin-only 方塊重用同一份「一格標籤＋數字」markup，不是
 *  另刻一份一模一樣的 `.stat`／`.stat-label`／`.stat-value` 結構。 */
export function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="pstat">
      <span className="pstat-k">{label}</span>
      <span className="pstat-v">{children}</span>
    </div>
  );
}

/** 系統指標方塊（OG-11／#322，AC：「stats 讀既有 ops metrics 端點且
 *  只顯示聚合數字」）——`getOpsMetrics()` 是既有 `GET /api/ops/
 *  metrics` 端點（S0／SCALE-08 起就在）的前端 client，本票才第一次
 *  包。這個元件只在 `SuperUserAdmin` 掛載時才 mount（外層已經 gate 在
 *  `role === superadmin`），非 Super Admin 不會發出這個請求。 */
function OpsStats() {
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    getOpsMetrics()
      .then((m) => alive && setMetrics(m))
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => { alive = false; };
  }, []);

  if (error) {
    // `role="alert"` 在這裡沒問題——這個元件只在 Super Admin 主動點進
    // 這個後台介面時才掛載，頁面上沒有其他表單驗證會用到同一個 ARIA
    // 角色。OG-05（#324）新增的 `ScenarioList.tsx::UsageStatsStrip`／
    // `OpsSuperAdminStats` 刻意不用這個角色——那兩個元件掛在劇本庫
    // 頁面上，跟「建立劇本」表單驗證錯誤共用同一個頁面，用
    // `role="alert"` 會讓一個背景 stats 讀取失敗跟真正需要打斷螢幕
    // 閱讀器的表單錯誤搶同一個語意頻道；這裡維持原樣是刻意的，不是
    // 忘記同步。
    return (
      <p className="notice error" role="alert">{error}</p>
    );
  }
  if (!metrics) {
    return <p className="caption">系統指標載入中……</p>;
  }

  const avgRefresh = avgRefreshDurationMs(metrics.refresh_duration_ms);
  const triggeredAlerts = metrics.alerts.filter((a) => a.triggered);

  return (
    <section className="card settings-section" aria-label="系統指標">
      <h3 className="settings-usage-title">系統指標</h3>
      {/* `/code-review` Spec 軸跟進（SW-07／#336）：劇本庫頁首的
          `UsageStatsStrip`（同一批 SW-03／#334 施工）已經改用 `.pstat`
          白卡呈現這種「一格標籤＋數字」的統計方塊，這裡是同一個視覺
          概念（票面明文「ops-metrics stats 卡」），之前漏了同步套用，
          這裡補上——`.pstat-grid` 是新增的自動換行版本（`UsageStatsStrip`
          固定 3 欄的 `.lib-stats-strip` 裝不下這裡近 20 格指標）。 */}
      <div className="pstat-grid">
        <Stat label="Chain Fetch（累計）">
          {sumMetricCount(metrics.chain_fetch_count)}
        </Stat>
        <Stat label="429 限流（累計）">
          {sumMetricCount(metrics.chain_429_count)}
        </Stat>
        {/* SW-03（#334，Seed Warm）：原本在劇本庫頁首（`ScenarioList.tsx
            ::OpsSuperAdminStats`）給 Super Admin 看的「Vendor 每日
            預算」搬過來——同一份既有 `metrics`，零新增請求，只是換了
            掛載的畫面。429 事故本身已經由下面既有的 `triggeredAlerts`
            警示列涵蓋（`chain_sustained_incident` 觸發時會出現在那
            裡），不重複做一個恆常顯示「正常／進行中」的方塊。 */}
        <Stat label="Vendor 每日預算">
          {metrics.vendor_fuse.budget === null
            ? "停用"
            : `${metrics.vendor_fuse.used} / ${metrics.vendor_fuse.budget}`}
        </Stat>
        <Stat label="陳舊備援（累計）">
          {sumMetricCount(metrics.stale_serve_count)}
        </Stat>
        <Stat label="Cold Miss（累計）">
          {sumMetricCount(metrics.cold_miss_count)}
        </Stat>
        <Stat label="刷新耗時（平均）">
          {avgRefresh === null ? "—" : `${Math.round(avgRefresh)} ms`}
        </Stat>
        {/* PR #344 review（Codex）：這裡原本還有一格「History 讀取量
            （累計）」讀 `metrics.history_read_volume`——SW-12（#342）
            退休 Spread 淨成本走勢時，後端 `METRIC_CATALOGUE` 已經拿掉
            這個 metric（`api_app/metrics.py`），`/api/ops/metrics` 在
            沒有歷史殘留列的乾淨資料庫上根本不會回這個欄位，導致
            `sumMetricCount(undefined)` 直接讓整個系統指標面板炸掉。
            退休一個功能卻漏拔它在後台的觀測格，是 SW-12 的疏漏，這裡
            整格拿掉（不是加防呆），跟 SW-12「完整移除」的精神一致。 */}
        <Stat label="Results 資料表">
          {(metrics.table_size.results?.row_count ?? "—")} 列
        </Stat>
        <Stat label="Snapshots 資料表">
          {(metrics.table_size.snapshots?.row_count ?? "—")} 列
        </Stat>
        <Stat label="匿名 Owner：Active">{metrics.anonymous_owners.active}</Stat>
        <Stat label="匿名 Owner：Abandoned">{metrics.anonymous_owners.abandoned}</Stat>
        <Stat label="匿名 Owner：待清理">
          {metrics.anonymous_owners.eligible_for_hard_delete}
        </Stat>
        <Stat label="Protected Owner">{metrics.anonymous_owners.protected}</Stat>
        <Stat label="劇本總數">{metrics.scenarios.total}</Stat>
        <Stat label="平均每人劇本數">
          {metrics.scenarios.average_per_owner.toFixed(1)}
        </Stat>
        <Stat label="清理排程（累計）">
          {sumMetricCount(metrics.abandoned_owner_cleanup_count)}
        </Stat>
      </div>
      {triggeredAlerts.length > 0 && (
        <ul className="notice warn">
          {triggeredAlerts.map((a) => <li key={a.key}>{a.message}</li>)}
        </ul>
      )}
    </section>
  );
}

/** Reset 結果摘要要顯示的數字（CLAUDE-BETA-LAUNCH-FINAL-001 票面列的那幾項）。
 *  metrics／rate-limit 合成一格——對 Owner 來說都是「封測數據歸零」。 */
function resetSummary(counts: Record<string, number>): { label: string; value: number }[] {
  const n = (key: string) => counts[key] ?? 0;
  return [
    { label: "Owners", value: n("owners") },
    { label: "劇本", value: n("scenarios") },
    { label: "分析結果", value: n("results") },
    { label: "報價快照", value: n("snapshots") },
    { label: "意見回饋", value: n("feedback") },
    { label: "Metrics／Rate-limit", value: n("operational_metrics") + n("rate_limits") },
  ];
}

/**
 * Danger Zone（CLAUDE-BETA-LAUNCH-FINAL-001）：封測一鍵清場。Owner 明確
 * 裁定的確認方式——只要逐字打「Reset」，不要求 owner_id、不加第二層
 * modal。按鈕在打對之前不能按；真正的護欄仍是伺服器端的逐字比對與
 * Super Admin gate。清場語意全部在後端 `Storage.reset_beta_data()`。
 */
function DangerZone({ onDone }: { onDone: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BetaResetResult | null>(null);

  async function reset() {
    setBusy(true);
    setError(null);
    try {
      setResult(await superuserResetBetaData(typed));
      setTyped("");
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="danger-zone beta-reset" aria-label="Danger Zone">
      <h3 className="danger-zone-title">Danger Zone</h3>
      <p className="danger-zone-name">Reset Beta Data</p>
      <p className="caption">
        清掉所有非 protected owner 與全部劇本資料、意見回饋、封測指標與
        rate-limit；protected owner 的 provider 設定、shared market cache、
        audit log 保留。無法復原。
      </p>
      <div className="danger-zone-row">
        <input
          className="settings-input"
          type="text"
          autoComplete="off"
          spellCheck={false}
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          placeholder="Reset"
          aria-label="輸入 Reset 以確認"
        />
        <button
          className="batch-pill danger"
          onClick={() => void reset()}
          disabled={busy || typed !== "Reset"}
        >
          {busy ? "Reset 中……" : "Reset"}
        </button>
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}
      {result && (
        <div role="status">
          <p className="caption">已清場，刪除：</p>
          <div className="pstat-grid">
            {resetSummary(result.counts).map((row) => (
              <Stat key={row.label} label={row.label}>{row.value}</Stat>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

export default function SuperUserAdmin() {
  const [owners, setOwners] = useState<SuperUserOwnerInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedOwner, setExpandedOwner] = useState<string | null>(null);
  const [scenariosByOwner, setScenariosByOwner] = useState<
    Record<string, ScenarioSummary[]>
  >({});
  const [expandedScenario, setExpandedScenario] = useState<string | null>(null);
  const [detailByScenario, setDetailByScenario] = useState<
    Record<string, ScenarioDetail>
  >({});
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmTarget, setConfirmTarget] = useState<ConfirmTarget | null>(null);
  const [busy, setBusy] = useState(false);
  const [auditOpen, setAuditOpen] = useState(false);
  const [audit, setAudit] = useState<SuperUserAuditEntry[] | null>(null);
  // OG-11（#322）：owners 表狀態篩選，純前端過濾，不打任何新請求
  // （見 `filterOwners()` docstring：為什麼只有這兩個篩選值）。
  const [ownerFilter, setOwnerFilter] = useState<OwnerFilter>("all");
  // Reset 之後 inbox 要重讀（清場連回饋一起清掉）。
  const [feedbackReload, setFeedbackReload] = useState(0);

  async function load() {
    try {
      const rows = await superuserListOwners();
      setOwners(rows);
      // 已經不存在（被刪掉、被 reset 掉）或剛被設成 protected 的 owner 不能
      // 留在選取集合裡——protected 不能批次刪除，留著只會讓下一次送出 409。
      const alive = new Set(rows.filter((o) => !o.protected).map((o) => o.owner_id));
      setSelected((prev) => new Set([...prev].filter((id) => alive.has(id))));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function toggleScenarios(ownerId: string) {
    if (expandedOwner === ownerId) {
      setExpandedOwner(null);
      return;
    }
    setExpandedOwner(ownerId);
    if (!scenariosByOwner[ownerId]) {
      try {
        const rows = await superuserListOwnerScenarios(ownerId);
        setScenariosByOwner((prev) => ({ ...prev, [ownerId]: rows }));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
  }

  async function toggleDetail(ownerId: string, scenarioId: string) {
    if (expandedScenario === scenarioId) {
      setExpandedScenario(null);
      return;
    }
    setExpandedScenario(scenarioId);
    if (!detailByScenario[scenarioId]) {
      try {
        const detail = await superuserGetOwnerScenario(ownerId, scenarioId);
        setDetailByScenario((prev) => ({ ...prev, [scenarioId]: detail }));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
  }

  async function toggleProtected(ownerId: string, next: boolean) {
    setBusy(true);
    try {
      await superuserSetOwnerProtected(ownerId, next);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  function toggleSelect(ownerId: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(ownerId)) next.delete(ownerId);
      else next.add(ownerId);
      return next;
    });
  }

  /** `typedConfirm`：使用者在 `ConfirmHighRiskAction` 裡實際打的那一串
   *  （單筆＝目標 owner id、批次＝「刪除 N 個」字樣）。單筆直接原樣
   *  交給 `superuserDeleteOwner()` 當伺服器端真正比對的 `confirm_
   *  owner_id`——不再像舊版那樣由這裡自動代填 `ownerId`，票面明文
   *  「送出的 confirm 值就是使用者輸入的那一串」。批次維持既有語意
   *  不變：伺服器端 `confirm_owner_ids` 比對的是 owner id 集合本身
   *  （`superuserBatchDeleteOwners()` 內部仍自動帶 `ownerIds`），
   *  `typedConfirm`（那句「刪除 N 個」）只在 `ConfirmHighRiskAction`
   *  自己判斷要不要讓確認鈕可按，不送到伺服器、也不影響這裡的呼叫。 */
  async function confirmDelete(typedConfirm: string) {
    if (!confirmTarget) return;
    setBusy(true);
    try {
      if (confirmTarget.kind === "delete-one") {
        await superuserDeleteOwner(confirmTarget.ownerId, typedConfirm);
      } else {
        await superuserBatchDeleteOwners(confirmTarget.ownerIds);
      }
      setConfirmTarget(null);
      setSelected(new Set());
      setExpandedOwner(null);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggleAudit() {
    if (!auditOpen) {
      try {
        setAudit(await superuserGetAuditLog());
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
    setAuditOpen((v) => !v);
  }

  const shownOwners = owners ? filterOwners(owners, ownerFilter) : [];
  // protected owner 不能被批次刪除（伺服器端同樣拒絕），所以不列入可選取。
  const selectableIds = shownOwners.filter((o) => !o.protected).map((o) => o.owner_id);
  const allShownSelected =
    selectableIds.length > 0 && selectableIds.every((id) => selected.has(id));
  const someShownSelected = selectableIds.some((id) => selected.has(id));

  function toggleSelectAll() {
    setSelected((prev) => {
      const next = new Set(prev);
      if (allShownSelected) selectableIds.forEach((id) => next.delete(id));
      else selectableIds.forEach((id) => next.add(id));
      return next;
    });
  }

  return (
    <section className="card settings-section" aria-label="Super User 管理面板">
      <h2 className="section-title">Super User 管理面板</h2>
      <OpsStats />
      <JobRunsPanel />
      {error && (
        <p className="notice error" role="alert">
          {error}
        </p>
      )}
      {owners === null ? (
        <p className="caption">載入中……</p>
      ) : owners.length === 0 ? (
        <p className="caption">目前沒有任何 owner。</p>
      ) : (
        <>
          <div className="seg" role="group" aria-label="依狀態篩選 owner">
            {OWNER_FILTER_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                className={ownerFilter === opt.value ? "on" : ""}
                onClick={() => setOwnerFilter(opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <div className="batch-action-bar">
            <label className="select-all">
              <input
                type="checkbox"
                checked={allShownSelected}
                ref={(el) => {
                  if (el) el.indeterminate = someShownSelected && !allShownSelected;
                }}
                disabled={selectableIds.length === 0}
                onChange={toggleSelectAll}
              />
              <span>全選</span>
            </label>
            <span className="caption">已選 {selected.size} 個 owner</span>
            {selected.size > 0 && (
              <button className="text-button" onClick={() => setSelected(new Set())}>
                清除選取
              </button>
            )}
            {selected.size > 0 && (
              <button
                className="batch-pill danger"
                onClick={() =>
                  setConfirmTarget({
                    kind: "delete-batch",
                    ownerIds: Array.from(selected),
                  })
                }
              >
                永久刪除已選
              </button>
            )}
          </div>
          {shownOwners.length === 0 ? (
            <p className="caption">沒有符合篩選條件的 owner。</p>
          ) : (
          <ul className="superuser-owner-list">
            {shownOwners.map((owner) => (
              <li key={owner.owner_id} className="superuser-owner-row">
                <div className="superuser-owner-head">
                  <input
                    type="checkbox"
                    aria-label={`選取 owner ${owner.owner_id}`}
                    checked={selected.has(owner.owner_id)}
                    disabled={owner.protected}
                    title={owner.protected ? "protected owner 不能批次刪除" : undefined}
                    onChange={() => toggleSelect(owner.owner_id)}
                  />
                  <code className="superuser-owner-id">{owner.owner_id}</code>
                  {owner.protected && <span className="tag">protected</span>}
                  {owner.is_synthetic && <span className="tag">synthetic</span>}
                </div>
                <p className="caption">
                  建立於 {formatArchivedAt(owner.created_at)}
                  {owner.last_activity_at
                    ? `・最近活動 ${formatArchivedAt(owner.last_activity_at)}`
                    : "・尚無記錄的活動"}
                </p>
                <div className="settings-actions">
                  <button
                    className="text-button"
                    onClick={() => void toggleScenarios(owner.owner_id)}
                  >
                    {expandedOwner === owner.owner_id ? "收合劇本" : "查看劇本"}
                  </button>
                  <button
                    className="text-button"
                    disabled={busy}
                    onClick={() =>
                      void toggleProtected(owner.owner_id, !owner.protected)
                    }
                  >
                    {owner.protected ? "取消 protected" : "設為 protected"}
                  </button>
                  <button
                    className="text-button danger"
                    onClick={() =>
                      setConfirmTarget({ kind: "delete-one", ownerId: owner.owner_id })
                    }
                  >
                    永久刪除全部資料
                  </button>
                </div>
                {expandedOwner === owner.owner_id && (
                  <ul className="superuser-scenario-list">
                    {(scenariosByOwner[owner.owner_id] ?? []).length === 0 ? (
                      <li className="caption">這個 owner 沒有任何劇本。</li>
                    ) : (
                      (scenariosByOwner[owner.owner_id] ?? []).map((row) => (
                        <li key={row.id}>
                          <button
                            className="text-button"
                            onClick={() => void toggleDetail(owner.owner_id, row.id)}
                          >
                            {row.symbol} · {row.target_month}
                            {row.best_return !== null &&
                              `（${formatReturn(row.best_return)}）`}
                          </button>
                          {expandedScenario === row.id && detailByScenario[row.id] && (
                            <pre className="superuser-scenario-detail">
                              {JSON.stringify(detailByScenario[row.id], null, 2)}
                            </pre>
                          )}
                        </li>
                      ))
                    )}
                  </ul>
                )}
              </li>
            ))}
          </ul>
          )}
        </>
      )}
      <div className="settings-actions">
        <button className="text-button" onClick={() => void toggleAudit()}>
          {auditOpen ? "收合 audit trail" : "查看 audit trail"}
        </button>
      </div>
      {auditOpen && (
        <ul className="superuser-audit-list">
          {(audit ?? []).length === 0 ? (
            <li className="caption">目前沒有任何高風險操作紀錄。</li>
          ) : (
            (audit ?? []).map((e) => (
              <li key={e.event_id} className="caption">
                {formatArchivedAt(e.ts)}・{e.actor}・{e.action}
                {e.target_owner_id && `・目標 ${e.target_owner_id}`}
              </li>
            ))
          )}
        </ul>
      )}
      <FeedbackInbox reloadKey={feedbackReload} />
      <DangerZone
        onDone={() => {
          setExpandedOwner(null);
          setFeedbackReload((n) => n + 1);
          void load();
        }}
      />
      {confirmTarget && (
        <ConfirmHighRiskAction
          target={confirmTarget}
          busy={busy}
          onCancel={() => setConfirmTarget(null)}
          onConfirm={(typed) => void confirmDelete(typed)}
        />
      )}
    </section>
  );
}
