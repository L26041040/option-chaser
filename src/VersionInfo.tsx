import { useEffect, useState } from "react";

import { versionRows, type VersionRows } from "./version";

/**
 * 設定頁最底部的版本資訊。Commit 沿用 `GET /api/health`（不連外、不打行情、不寫資料庫）；
 * 打不到就退回建置時壓進前端的值，不影響設定頁其他部分。
 */
export default function VersionInfo({ rows: injected }: { rows?: VersionRows }) {
  const [rows, setRows] = useState<VersionRows>(() => injected ?? versionRows(null));

  useEffect(() => {
    if (injected) return;
    let alive = true;
    fetch("/api/health")
      .then((r) => (r.ok ? r.json() : null))
      .then((body: { backend?: { commit?: string | null } } | null) => {
        if (alive && body?.backend?.commit) setRows(versionRows(body.backend.commit));
      })
      .catch(() => undefined);          // 版本資訊是附帶的：失敗就維持前端自己帶的值
    return () => { alive = false; };
  }, [injected]);

  return (
    <section className="card settings-section" aria-label="版本資訊">
      <h2 className="section-title">版本資訊</h2>
      <p className="caption">版本：{rows.version}</p>
      <p className="caption">Commit：{rows.commit ?? "—"}</p>
      <p className="caption">
        發布時間：{rows.releasedAt ? `${rows.releasedAt}（台灣時間 UTC+8）` : "—"}
      </p>
    </section>
  );
}
