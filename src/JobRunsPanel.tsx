import { useEffect, useState } from "react";

import { getJobRuns, type JobRunRow, type JobRunsResponse } from "./api";

/**
 * 執行紀錄與今日 CPU 帳（V3.1-T5／#422，SU／SA 唯讀）。
 *
 * 每次手動單筆、手動全部、缺失補齊各一列；**沒有人操作的時候這裡不該有任何一列**。
 * CPU 一律是「程式測得 CPU（process_time）」，不是 Vercel 計費用量——兩者的換算要
 * 靠 Owner 讀 Vercel 後台對帳（見 docs/job-runs.md），這裡不假裝它們相等。
 */
const JOB_LABEL: Record<string, string> = {
  consensus_refresh: "分析師資料",
  option_analysis: "選擇權分析",
  scenario_refresh: "劇本庫刷新",
};
const TRIGGER_LABEL: Record<string, string> = {
  auto_fill: "新增補齊",
  manual_single: "手動單筆",
  manual_all: "手動全部",
};

function fmtTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("zh-TW", { hourCycle: "h23" });
}

function resultText(r: JobRunRow): string {
  if (!r.complete) return "未完成（被中止或仍在跑）";
  const base = r.outcome === "complete" ? "完成" : r.outcome === "partial" ? "部分" : "失敗";
  return r.stopped_reason ? `${base}（${r.stopped_reason}）` : base;
}

export default function JobRunsPanel() {
  const [data, setData] = useState<JobRunsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    getJobRuns(20)
      .then((d) => {
        if (!alive) return;
        if (!Array.isArray(d?.runs) || typeof d?.cpu_today !== "object" || d.cpu_today === null) {
          setError("執行紀錄讀取失敗");
          return;
        }
        setData(d);
      })
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      alive = false;
    };
  }, []);

  if (error) return <p className="notice error" role="alert">{error}</p>;
  if (!data) return <p className="caption">執行紀錄載入中……</p>;

  const { cpu_today: cpu, runs } = data;
  return (
    <section className="card settings-section" aria-label="執行紀錄">
      <h3 className="settings-usage-title">執行紀錄</h3>
      <p className="caption" data-testid="cpu-ledger">
        今日程式測得 CPU 已用 {cpu.used}
        {cpu.budget ? `／${cpu.budget}` : ""} 秒
        {cpu.over_budget > 0 ? `（超出 ${cpu.over_budget} 秒）` : ""}
        ——非 Vercel 計費用量。
      </p>
      {runs.length === 0 ? (
        <p className="caption">沒有任何市場資料更新紀錄（沒有人操作時本來就不該有）。</p>
      ) : (
        <table className="settings-table" aria-label="最近的執行紀錄">
          <thead>
            <tr>
              <th>開始時間</th><th>工作</th><th>觸發</th><th>處理</th>
              <th>結果</th><th>上游請求</th><th>程式 CPU（秒）</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.run_id}>
                <td>{fmtTime(r.started_at)}</td>
                <td>{JOB_LABEL[r.job] ?? r.job}</td>
                <td>{TRIGGER_LABEL[r.trigger] ?? r.trigger}</td>
                <td>
                  {r.attempted}（成功 {r.succeeded}、失敗 {r.failed}
                  {r.remaining ? `、待續 ${r.remaining}` : ""}）
                </td>
                <td>{resultText(r)}</td>
                <td>{r.upstream_requests}</td>
                <td>{r.cpu_seconds ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
