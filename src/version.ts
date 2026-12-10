/**
 * 版本資訊（OPTION-CHASER-VERSION-DISPLAY-HOTFIX-001）：設定頁最底部顯示
 * 「版本／Commit／發布時間」。
 *
 * 來源（沒有任何寫死的 commit 或時間）：
 * - Commit：先用現有 `GET /api/health` 的 `backend.commit`（後端實際部署的 commit，
 *   `VERCEL_GIT_COMMIT_SHA` 前 7 碼）；打不到時退回建置時壓進這包前端的同一個值。
 * - 發布時間：Vercel 沒有任何執行期的「部署時間」環境變數，所以在**每次部署的建置**當下
 *   （`vite.config.ts` 的 `define`）把建置時間壓進前端——它是這一次部署的時間，不是網頁
 *   開啟的時間，也不是 API 查詢的時間；每次部署重新建置，自動換成新的。
 *   只有前端壓進去的 commit 與後端回報的 commit 相同時才顯示（開著舊分頁、後端已經換版時
 *   不顯示一個對不上的時間）。
 * - 版本名稱 `RELEASE_VERSION` 是產品版本標籤（Owner 指定；現為「V3.3」），發新版本時改這一行。
 */
declare const __BUILD_TIME__: string;
declare const __BUILD_COMMIT__: string;

export const RELEASE_VERSION = "V3.3";

/** 建置時間（ISO，UTC）與建置 commit（短 SHA）；本機開發／測試沒有 Vercel 環境時 commit 為空。 */
export const BUILD_TIME_ISO: string = typeof __BUILD_TIME__ === "string" ? __BUILD_TIME__ : "";
export const BUILD_COMMIT: string = typeof __BUILD_COMMIT__ === "string" ? __BUILD_COMMIT__ : "";

const PARTS = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", hourCycle: "h23",
  year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit",
});

/** `2026/12/08 02:29:20`（台灣時間 UTC+8）；讀不懂的時間回 null。 */
export function formatTaiwanDateTime(iso: string): string | null {
  const t = new Date(iso);
  if (!iso || Number.isNaN(t.getTime())) return null;
  const p: Record<string, string> = {};
  for (const part of PARTS.formatToParts(t)) p[part.type] = part.value;
  return `${p.year}/${p.month}/${p.day} ${p.hour}:${p.minute}:${p.second}`;
}

export interface VersionRows {
  version: string;
  commit: string | null;
  releasedAt: string | null;
}

/** 組出要顯示的三列。`healthCommit`＝`/api/health` 的 `backend.commit`（打不到是 null）。 */
export function versionRows(
  healthCommit: string | null,
  build: { commit: string; timeIso: string } = { commit: BUILD_COMMIT, timeIso: BUILD_TIME_ISO },
): VersionRows {
  const commit = healthCommit || build.commit || null;
  // 前端這包就是後端這個 commit 建出來的才顯示建置時間；沒有後端資料時只信前端自己帶的 commit。
  const sameDeployment = Boolean(build.commit) && (!healthCommit || healthCommit === build.commit);
  return {
    version: RELEASE_VERSION,
    commit,
    releasedAt: sameDeployment ? formatTaiwanDateTime(build.timeIso) : null,
  };
}
