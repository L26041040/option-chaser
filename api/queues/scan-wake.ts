/**
 * V3.4-A（#452）背景掃描的 Queue 消費端（Vercel Queues 推送模式）。
 *
 * **這裡不做任何掃描邏輯。** Neon（`scan_runs.v32.bg`）是掃描進度與任務狀態的唯一真相來源；Queue 只負責在指定
 * 時間喚醒。收到 `{scan_id, seq}` 就呼叫後端的內部端點 `GET /api/cron/scan-wake`（`CRON_SECRET` 保護、不建立
 * owner），由後端決定這則喚醒是不是過期、有沒有工作可做、要不要排定下一次。後端回 2xx＝這則訊息已處理
 * （含「過期」「已暫停」這類 no-op），不 2xx 才丟例外讓 Vercel 依 `vercel.json` 的 `retryAfterSeconds`／
 * `maxDeliveries` 重投遞（有上限，不會無限重試）。
 *
 * 為什麼是 TypeScript 而不是 Python 訂閱者：Python 的推送訂閱者要在 `pyproject.toml` 宣告
 * `[[tool.vercel.subscribers]]`，而本專案的 pyproject 刻意**不能**有 `[tool.vercel]`（會讓 Vercel 把整個專案
 * 判成 Python 後端、跳過前端建置，見 pyproject 註解）。`vercel.json` 的 `experimentalTriggers` 是官方文件
 * 載明的另一條路，而且這個函式沒有公開網址（只有 Queue 基礎設施能呼叫）。
 */
import { handleCallback } from '@vercel/queue';

interface ScanWake {
  scan_id: string;
  seq: number;
}

/** 後端的位置：優先用明確設定，其次是正式網域，最後是這個部署自己的網址。 */
function backendBase(): string {
  const explicit = process.env.SCAN_WAKE_BASE_URL;
  if (explicit) return explicit;
  const prod = process.env.VERCEL_PROJECT_PRODUCTION_URL;
  if (prod) return `https://${prod}`;
  const self = process.env.VERCEL_URL;
  if (self) return `https://${self}`;
  throw new Error('no backend URL available');
}

export const POST = handleCallback<ScanWake>(async (message) => {
  const secret = process.env.CRON_SECRET;
  if (!secret) throw new Error('CRON_SECRET is not configured');
  if (typeof message?.scan_id !== 'string' || !message.scan_id) return;   // 格式不對的訊息：確認掉，不重試

  const url = new URL('/api/cron/scan-wake', backendBase());
  url.searchParams.set('scan_id', message.scan_id);
  if (Number.isInteger(message.seq)) url.searchParams.set('seq', String(message.seq));

  // 一次喚醒最多 ~180 秒＋最後一批；函式上限 300 秒，留餘裕。
  const res = await fetch(url, {
    headers: { authorization: `Bearer ${secret}` },
    signal: AbortSignal.timeout(290_000),
  });
  if (!res.ok) {
    // 只記狀態碼：不印網址、不印任何標頭或密鑰。
    throw new Error(`scan-wake endpoint answered ${res.status}`);
  }
});
