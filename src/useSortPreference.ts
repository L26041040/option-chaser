/**
 * V3.5（#483／#495，D1）：排序偏好只記在本機（localStorage），依「帳號」與頁面隔離。
 *
 * 帳號只有兩種：主帳號（Super User／Super Admin 登入後）與這台裝置的匿名使用者——
 * 用角色分桶即可，不需要、也不保存任何憑證或 owner id。不寫伺服器設定，也不為了讀它
 * 多打任何 API（角色查詢沿用全站共用快取）。
 */
import { useEffect, useState } from "react";

import { getAuthStatusCached, subscribeAuthStatus } from "./fetchCache";
import {
  DEFAULT_SORT, defaultDirection, type SortMetric, type SortPage, type SortPreference,
} from "./sortPreference";
import { type Role } from "./superuser";

type Account = "main" | "device";

/** 上次確認過的帳號桶——只為了首次繪製不跳動，不含任何身分資料。 */
const LAST_ACCOUNT_KEY = "oc_sort_account";

const storageKey = (account: Account, page: SortPage) => `oc_sort_v1:${account}:${page}`;

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // 本機儲存不可用（隱私模式等）：這次分頁內照常排序，只是不記住。
  }
}

const isMetric = (v: unknown): v is SortMetric => v === "return" || v === "cost" || v === "max_loss";

/** 本機存過的合法偏好；沒有（或壞掉）＝`null`。 */
function load(key: string): SortPreference | null {
  const raw = readStorage(key);
  if (raw === null) return null;
  try {
    const v = JSON.parse(raw) as SortPreference;
    const valid = (v.family === "single-leg" || v.family === "vertical-spread")
      && isMetric(v.metric)
      && (v.direction === "asc" || v.direction === "desc");
    return valid ? { family: v.family, metric: v.metric, direction: v.direction } : null;
  } catch {
    return null;
  }
}

const bucketOf = (role: Role | undefined): Account | null =>
  role === "superuser" || role === "superadmin" ? "main" : role === "normal" ? "device" : null;

function useAccountBucket(): Account {
  const [account, setAccount] = useState<Account>(
    () => (readStorage(LAST_ACCOUNT_KEY) === "main" ? "main" : "device"));

  useEffect(() => {
    let alive = true;
    const apply = (role: Role | undefined) => {
      const next = bucketOf(role);
      if (!alive || next === null) return;
      writeStorage(LAST_ACCOUNT_KEY, next);
      setAccount(next);
    };
    const { promise, release } = getAuthStatusCached();
    promise.then((s) => apply(s.role)).catch(() => {});
    const unsubscribe = subscribeAuthStatus((s) => apply(s.role));
    return () => {
      alive = false;
      release();
      unsubscribe();
    };
  }, []);

  return account;
}

/**
 * `compatMetric`（D1）：帳號設定裡以前存過的排序指標——只在本機沒有偏好時當初值，不寫回任何地方。
 * 第三個回傳值＝本機已有偏好（呼叫端據此決定要不要等設定讀回來才發第一個請求）。
 */
export function useSortPreference(
  page: SortPage, compatMetric?: string,
): [SortPreference, (next: SortPreference) => void, boolean] {
  const key = storageKey(useAccountBucket(), page);
  const [state, setState] = useState<{ key: string; value: SortPreference | null }>(
    () => ({ key, value: load(key) }));
  // 帳號確認後換了一把 key：同一次 render 就換成那把 key 的偏好，不先畫一幀舊順序。
  if (state.key !== key) setState({ key, value: load(key) });

  const set = (next: SortPreference) => {
    setState({ key, value: next });
    writeStorage(key, JSON.stringify(next));
  };
  const initial: SortPreference = isMetric(compatMetric)
    ? { family: DEFAULT_SORT.family, metric: compatMetric, direction: defaultDirection(compatMetric) }
    : DEFAULT_SORT;
  return [state.value ?? initial, set, state.value !== null];
}
