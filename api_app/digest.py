"""PB-11（#303，Anonymous Public Beta）：daily email digest——內容組裝
（`build_digest_text()`）與寄送（`send_digest_email()`）刻意分成兩個
函式，前者是離線可測的純函式，後者才是唯一碰網路的地方，比照 PB-13
（#293）`api_app/observability.py` 的 Sentry 接線「未設定即嚴格
no-op」哲學。

**FREE-FIRST（spec §13）**：用 Python 標準庫 `smtplib`／`email`，不
引入任何新的第三方套件或付費服務——任何提供免費 SMTP relay 的信箱
（例如個人 Gmail 帳號＋App Password）皆可設定使用，選擇權留給 Owner，
程式碼本身不綁死特定 vendor。

**內容邊界（票面 §10 安全考量）**：`DigestSnapshot` 只含聚合數字與
alert 訊息，**沒有任何欄位可以承載個別 owner_id、劇本內容、或第三方
credential token**——PB-10 的跨 owner 檢視是獨立、需要另外解鎖的
Super User 端點，這裡的每日摘要信刻意不重複那個能力。
"""
from __future__ import annotations

import smtplib
from dataclasses import dataclass
from email.mime.text import MIMEText

from .ops_alerts import AlertCondition
from .opportunity_settings import DEFAULT_DISPERSION_MAX, DEFAULT_PERCENTILE_MAX

# 摘要的「符合條件」用全站預設門檻（使用者各自的門檻不在摘要裡）；寫法與
# 畫面一致：第一道門檻以 PR 表示（PR ＝ 100 − 原百分位，#405）。
_DEFAULT_GATE_LABEL = (f"預設 PR ≥ {100 - DEFAULT_PERCENTILE_MAX:g}、"
                       f"分析師分歧率 ≤ {DEFAULT_DISPERSION_MAX:g}%")


@dataclass(frozen=True)
class DigestSnapshot:
    """一天份的聚合快照——由 `main.py` 組裝（它才碰得到 `Storage`／
    `chain_backoff`），本模組只負責格式化與寄送，不查詢任何資料來源。
    """
    date: str
    owners_active: int
    owners_abandoned: int
    owners_eligible_for_hard_delete: int
    owners_protected: int
    owners_total: int
    scenarios_total: int
    scenarios_average_per_owner: float
    cleanup_owners_deleted_today: int
    cleanup_rows_deleted_today: int
    alerts: tuple[AlertCondition, ...]
    # IRI-05：身分健康（有預設值——既有呼叫端與測試不必跟著改）。
    identity_unknown_today: int = 0
    identity_heals_today: int = 0
    identity_unknown_writes_refused_today: int = 0
    identity_cookie_renewals_today: int = 0
    # OS-03（#392）：分析師共識每日更新統計；`None`＝來源尚未設定。
    # 鍵：source、is_fixture、succeeded、failed、insufficient、selected
    # （`api_app.consensus_cache.digest_counts()` 的輸出）。
    consensus: dict | None = None
    # V3-03（#412）：`opportunity_analysis.digest_counts()`；`None`＝沒有分析師資料來源。
    option_analysis: dict | None = None
    # V3.1-T5（#422）：`job_runs.digest_summary()`；`None`＝沒有帶這一節（舊呼叫端）。
    job_runs: dict | None = None


def build_digest_text(snapshot: DigestSnapshot) -> str:
    """純文字信件內文——**五類指標分開陳列**（票面 §7 implementation
    constraint：product usage／system health／vendor usage-quota／
    storage growth／security-abuse signals 不得混成一個總分）。每一段
    的存在理由都寫在小標題旁——「看了會做什麼決定」說不出來的欄位，
    本函式結構上就沒有地方可以塞。"""
    lines: list[str] = []
    lines.append(f"Option Chaser 每日摘要 — {snapshot.date}")
    lines.append("")

    triggered = [a for a in snapshot.alerts if a.triggered]
    if triggered:
        lines.append("⚠ 需要留意")
        for a in triggered:
            lines.append(f"  - {a.message}")
        lines.append("")

    lines.append("使用量（product usage）——決定要不要提高／降低額度")
    lines.append(f"  活躍 owner：{snapshot.owners_active}")
    lines.append(f"  尚在緩衝期（abandoned）：{snapshot.owners_abandoned}")
    lines.append(f"  等待下次清理：{snapshot.owners_eligible_for_hard_delete}")
    lines.append(f"  受保護（不受清理影響）：{snapshot.owners_protected}")
    lines.append(f"  owner 總數：{snapshot.owners_total}")
    lines.append(f"  劇本總數：{snapshot.scenarios_total}"
                f"（平均每 owner {snapshot.scenarios_average_per_owner:.1f} 個）")
    lines.append("")

    lines.append("清理排程（storage growth）——決定 30+7 天門檻是否要調整")
    lines.append(f"  今天刪除的 owner 數：{snapshot.cleanup_owners_deleted_today}")
    lines.append(f"  今天刪除的資料列數：{snapshot.cleanup_rows_deleted_today}")
    lines.append("")

    lines.append("身分健康（identity health）——決定要不要追查身分分裂")
    lines.append(f"  帶著已作廢憑證來的請求：{snapshot.identity_unknown_today}")
    lines.append(f"  用已作廢憑證嘗試寫入（被拒、已換發）：{snapshot.identity_unknown_writes_refused_today}")
    lines.append(f"  兩腿互補（任一腿補回另一腿）：{snapshot.identity_heals_today}")
    lines.append(f"  cookie 門檻式續簽：{snapshot.identity_cookie_renewals_today}")
    lines.append("")

    lines.append("分析師共識更新（analyst consensus）——決定資料來源是否可靠")
    c = snapshot.consensus
    if c is None:
        lines.append("  尚未設定分析師資料來源（今天沒有更新）")
    else:
        label = "（測試資料，非真實市場資料）" if c.get("is_fixture") else ""
        lines.append(f"  來源：{c['source']}{label}")
        lines.append(f"  成功：{c['succeeded']}")
        lines.append(f"  失敗：{c['failed']}")
        lines.append(f"  資料不足或無資料：{c['insufficient']}")
        lines.append(f"  符合條件（{_DEFAULT_GATE_LABEL}）：{c['selected']}")
        if "not_reached" in c:
            lines.append(f"  尚未輪到：{c['not_reached']}（每日更新範圍 {c['universe']} 檔）")
        cron = c.get("cron")
        if cron is not None:
            lines.append(f"  排程：{cron_line(cron)}")
    lines.append("")

    lines.append("選擇權背景分析（option analysis）——機會頁排行榜的資料")
    a = snapshot.option_analysis
    if a is None:
        lines.append("  尚未設定分析師資料來源（今天沒有分析）")
    else:
        lines.append(f"  已完成：{a['done']}")
        lines.append(f"  無合格策略：{a['no_candidates']}")
        lines.append(f"  失敗：{a['failed']}")
        lines.append(f"  無法計算（沒有平均目標價）：{a['unavailable']}")
        lines.append(f"  耗時：經過時間 {a['elapsed_seconds']:g} 秒、CPU {a['cpu_seconds']:g} 秒")
    lines.append("")

    if snapshot.job_runs is not None:
        lines.append("市場資料更新紀錄（job_runs）——沒有人操作就不該有任何一筆")
        j = snapshot.job_runs
        if j["count"] == 0:
            lines.append("  無市場資料更新")
        else:
            names = {"auto_fill": "新增補齊", "manual_single": "手動單筆",
                     "manual_all": "手動全部"}
            lines.append("  次數：" + "、".join(
                f"{names.get(k, k)} {v}" for k, v in sorted(j["by_trigger"].items())))
            lines.append(f"  沒有結束（被中止或仍在跑）：{j['unfinished']}")
            lines.append(f"  程式測得 CPU（process_time，非 Vercel 計費用量）：{j['cpu_seconds']:g} 秒")
            lines.append(f"  上游請求：{j['upstream_requests']}")
        lines.append("")

    lines.append("系統健康 ／ vendor 用量 ／ 異常訊號（system health ＋ "
                 "vendor usage-quota ＋ security-abuse）——決定要不要介入")
    for a in snapshot.alerts:
        mark = "⚠" if a.triggered else "✓"
        lines.append(f"  {mark} {a.message}")

    return "\n".join(lines)


def cron_line(cron: dict) -> str:
    """排程實際執行情形的一句話（V2-02／#403）——只依授權成功的執行紀錄
    （`consensus_cache.cron_view()`），不從 vercel.json 有設定去推論。"""
    if cron.get("known") is False:
        return "無法確認（觀測指標已關閉，沒有排程執行紀錄）"
    if cron["runs_today"] > 0:
        return f"今天已執行 {cron['runs_today']} 次（處理 {cron['symbols_today']} 檔）"
    if cron["last_run_day"] is None:
        return (f"尚未執行（近 {cron['lookback_days']} 天沒有任何一次授權成功的排程呼叫）")
    return f"今天尚未執行；最近一次在 {cron['last_run_day']}"


def send_digest_email(
    text: str,
    *,
    smtp_host: str | None,
    smtp_port: int | None,
    smtp_user: str | None,
    smtp_password: str | None,
    mail_from: str | None,
    mail_to: str | None,
    subject: str,
) -> bool:
    """任一必要設定缺席即嚴格 no-op、回傳 `False`——比照
    `api_app/observability.py` 的 Sentry 接線同一套「未設定就什麼都
    不做」哲學，讓 `build_digest_text()` 在完全沒有 SMTP 設定的環境
    （例如本地開發、CI）也能被單獨測試，不需要一把真的信箱密碼。

    回傳 `True` 代表確實嘗試送出（`smtplib` 若真的連線/驗證失敗會讓
    例外往上炸，呼叫端決定要不要吞掉——這裡不吞，寄信失敗不該被
    靜默掩蓋成「寄了」）。"""
    if not all([smtp_host, smtp_port, smtp_user, smtp_password,
               mail_from, mail_to]):
        return False

    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = mail_from
    msg["To"] = mail_to

    with smtplib.SMTP(smtp_host, int(smtp_port), timeout=15) as server:
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.sendmail(mail_from, [mail_to], msg.as_string())
    return True
