/**
 * V3.5（#483／#495）：策略報酬排序的型別與純規則。偏好的本機保存在 `./useSortPreference`。
 */

export type ReturnFamily = "single-leg" | "vertical-spread";
export type SortMetric = "return" | "cost" | "max_loss";
export type SortDirection = "asc" | "desc";

export interface SortPreference {
  family: ReturnFamily;
  metric: SortMetric;
  direction: SortDirection;
}

export type SortPage = "library" | "analysts";

export const DEFAULT_SORT: SortPreference = {
  family: "single-leg", metric: "return", direction: "desc",
};

/** 指標的預設方向：達標報酬高→低；每口成本、最大損失低→高。 */
export function defaultDirection(metric: SortMetric): SortDirection {
  return metric === "return" ? "desc" : "asc";
}

/** 點一個策略類型之後的下一個排序狀態：點目前這一類切換升降冪；點另一類改依它排序、方向回預設。 */
export function nextSort(current: SortPreference, family: ReturnFamily): SortPreference {
  if (current.family === family) {
    return { ...current, direction: current.direction === "desc" ? "asc" : "desc" };
  }
  return { family, metric: current.metric, direction: defaultDirection(current.metric) };
}
