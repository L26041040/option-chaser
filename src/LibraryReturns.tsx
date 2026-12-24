/**
 * V3.5（#483）劇本庫雙策略並列——手機與桌面清單共用的兩件事：欄名（D9 固定口徑）
 * 與「某一類策略的那一格」怎麼寫。數字與狀態直接取自清單列的 `family_returns`，
 * 這裡不做任何金融計算。
 */
import type { FamilyReturn } from "./api";
import { formatReturn } from "./scenarios";
import type { ReturnFamily } from "./sortPreference";
import { statusLabel } from "./statusCatalogue";

export const RETURN_COLUMNS: { family: ReturnFamily; label: string }[] = [
  { family: "single-leg", label: "Call / Put 報酬" },
  { family: "vertical-spread", label: "Spread 報酬" },
];

/**
 * 一格報酬。沒有數字的三種狀態照實寫字，不顯示 0、不借另一類的數字。
 * 後端沒帶 `family_returns`（舊快取）＝尚未計算；帶了但沒有這一類＝全域政策停用了它。
 */
export function ReturnValue({ returns, family }: {
  returns: Record<string, FamilyReturn> | undefined;
  family: ReturnFamily;
}) {
  const fr = returns?.[family];
  if (fr?.state === "ok" && fr.return !== null) {
    return (
      <span className={`ret-value ${fr.return >= 0 ? "positive" : "negative"}`}>
        {formatReturn(fr.return)}
      </span>
    );
  }
  if (returns !== undefined && fr === undefined) {
    return <span className="ret-value ret-none">{statusLabel("strategy_disabled")}</span>;
  }
  if (fr?.state === "not_selected") return <span className="ret-value ret-none">未選擇</span>;
  if (fr?.state === "no_qualifying") return <span className="ret-value ret-none">無合格策略</span>;
  return <span className="ret-value ret-pending">尚未計算</span>;
}

/** 排序方向的箭頭（只給看得到的人）＋給螢幕閱讀器的文字。 */
export function SortArrow({ direction }: { direction: "asc" | "desc" }) {
  return (
    <>
      <span aria-hidden="true">{direction === "desc" ? "▼" : "▲"}</span>
      <span className="sr-only">（{direction === "desc" ? "由高到低" : "由低到高"}）</span>
    </>
  );
}
