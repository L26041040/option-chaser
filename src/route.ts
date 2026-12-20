/**
 * 路由（V5／#53）：只有兩個畫面（劇本庫、劇本詳細頁），用網址 hash 表示。
 *
 * 不引進路由套件，也不用一個 `useState` 記「現在在哪一頁」：hash 進了
 * 瀏覽歷史，手機上的返回手勢／返回鍵就自然可用，詳細頁的網址也能直接
 * 貼給自己（重新整理後仍在同一頁）。純狀態版本這三件事全都做不到。
 */

/** 劇本詳細頁的 hash。 */
export function detailHash(id: string): string {
  return `#/s/${encodeURIComponent(id)}`;
}

/**
 * 從 hash 解出要顯示的劇本 id；不是詳細頁就回 null（＝劇本庫）。
 * 認不得的 hash 一律當成劇本庫，不留在一個空白畫面上。
 */
export function scenarioIdFromHash(hash: string): string | null {
  const hit = /^#\/s\/(.+)$/.exec(hash);
  return hit ? decodeURIComponent(hit[1]) : null;
}

/** 垃圾桶畫面的 hash（TR6／#91）。跟詳細頁同一套「進了瀏覽歷史」的
 *  理由：返回手勢／返回鍵可用，網址可以直接貼給自己。 */
export function trashHash(): string {
  return "#/trash";
}

/** 目前是不是在垃圾桶畫面。 */
export function isTrashHash(hash: string): boolean {
  return hash === trashHash();
}

/** 設定畫面的 hash（Settings／#124）。跟詳細頁、垃圾桶同一套慣例。 */
export function settingsHash(): string {
  return "#/settings";
}

/** 目前是不是在設定畫面。 */
export function isSettingsHash(hash: string): boolean {
  return hash === settingsHash();
}

/**
 * 舊設定連結（OS-05／#394 起「機會搜尋」設定區塊的連結）。UX-02／#475（D3）：設定頁不再有那個區塊，
 * 這個連結改成「進分析師頁並自動展開掃描設定」——`isOpportunityHash()` 認得它，分析師頁看到它就把
 * 「掃描設定」面板展開（`opportunitySettingsRequested()`）。舊書籤因此照常可用。
 */
export function opportunitySettingsHash(): string {
  return "#/settings/opportunity";
}

/** 分析師頁的 hash（OS-05／#394；使用者可見名稱「分析師」，路由與內部名稱不變，UX-01／#474）。
 *  只給 Super User／Super Admin——進得來不代表看得到，`OpportunityPage` 自己依角色守門。 */
export function opportunityHash(): string {
  return "#/opportunity";
}

/** 目前是不是在分析師頁（含要求自動展開掃描設定的舊設定連結，D3）。 */
export function isOpportunityHash(hash: string): boolean {
  return hash === opportunityHash() || hash === opportunitySettingsHash();
}

/** 這個 hash 是不是要求「進分析師頁並展開掃描設定」的舊設定連結（D3）。 */
export function opportunitySettingsRequested(hash: string): boolean {
  return hash === opportunitySettingsHash();
}

/** Super Admin 管理中心的 hash（CLAUDE-SETTINGS-ROLE-IA-001）：從 Settings
 *  裡的一個分頁升格成獨立頁面，同一套 hash 慣例。進得來不代表看得到——
 *  `AdminPage` 自己依角色守門，未達 Super Admin 一律導回設定頁。 */
export function adminHash(): string {
  return "#/admin";
}

/** 目前是不是在管理中心。 */
export function isAdminHash(hash: string): boolean {
  return hash === adminHash();
}

/** 隱私頁的 hash（PB-12／#302，Anonymous Public Beta）。跟其餘三對
 *  同一套慣例——它是全站頁尾／首頁 Beta 說明的連結目標，不屬於
 *  任何裝置寬度專屬的版面（手機／桌面共用同一個渲染路徑，見
 *  `App.tsx` 對 `showPrivacy` 的處理），因此獨立於 `isSettingsHash`
 *  等既有分支之外。 */
export function privacyHash(): string {
  return "#/privacy";
}

/** 目前是不是在隱私頁。 */
export function isPrivacyHash(hash: string): boolean {
  return hash === privacyHash();
}
