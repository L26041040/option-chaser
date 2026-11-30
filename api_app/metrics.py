"""S0 最小可觀測性（SCALE-08／#258，Scaling Foundation）。

**SCALE-08 當時只有七類、封頂**——AC-2 要求一條結構性測試鎖住這個清單，
新增類別必須明確改這裡（`tests/test_scale08_observability.py` 會紅）。
**PB-08（#300，Anonymous Public Beta）刻意打破這個封頂、新增第八類**
——`abandoned_owner_cleanup_count`，見下方 `METRIC_CATALOGUE` 定義處
的說明；這是這個清單第一次、也是目前唯一一次擴充，非隨意鬆綁。
**SW-12（#342）**：`history_read_volume`（唯一生產者是 Spread 淨成本
走勢的 `GET /history` 端點）隨該功能整個退休，從清單移除——目前恰好
再度是七類，純屬巧合，不是回退 PB-08 的擴充。
現有七類分兩種形狀：

- **持久化計數／量級**（`record()` 寫進獨立、極小的 `operational_metrics`
  表，`Storage.record_metric()`／`metric_summary()`）：
  `chain_fetch_count`、`chain_429_count`、`stale_serve_count`、
  `cold_miss_count`、`refresh_duration_ms`、
  以及 PB-08 新增的 `abandoned_owner_cleanup_count`。
- **query-time gauge**（不持久化，`Storage.table_size_metrics()` 即時
  查詢 `results`／`snapshots` 兩表大小、列數、單列大小分布）：`table_size`。

**這不是既有 `diagnostics` 系統的擴充，是刻意獨立的第二套**：
`diagnostics` 是 owner-scoped（SCALE-06 起）＋trim-on-write 只留最新
200 筆的**事件流**（服務「這一次 request 發生了什麼」）；這裡是
system-wide（不分 owner）＋day-bucket 聚合的**運維計數**（服務
「這七天／這個月，系統整體發生了多少次什麼」）。硬塞進 diagnostics
會讓兩種語意（owner-scoped vs system-wide、200-事件上限 vs 天級聚合）
互相污染，因此獨立成這個模組與獨立的資料表。

**只存允許的維度**：`source`（哪個上游，例如 `cboe`／`yfinance`／
`treasury`／`dividend`；IRI-05 起身分健康指標借用這個欄位放**墓碑原因**
——`IDENTITY_TOMBSTONE_REASONS` 的封閉清單，仍不是任何個別使用者的
識別）與 `symbol`（哪個標的，只在真的按標的分的指標上有意義）。**不存 `scenario_id`、`owner_id`、任何報價／合約／
chain payload**——見 `tests/test_scale08_observability.py` 的結構性
守門。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Protocol

METRIC_CATALOGUE = (
    "chain_fetch_count",
    "chain_429_count",
    "stale_serve_count",
    "cold_miss_count",
    "refresh_duration_ms",
    "table_size",
    # PB-08（#300，Anonymous Public Beta §7／§22 AC5）：唯一一次刻意
    # 打破「七類封頂」的新增——票面明文要求 cleanup volume（清了幾個
    # owner、多少列）必須被「記錄」，不是只回在單次 HTTP 回應裡就算
    # 數。`count`＝這次批次真正 hard delete 的 owner 數，`amount`＝
    # 這批 owner 加總刪掉的資料列數（`delete_owner()` 回傳的
    # `dict[str,int]` 逐表計數加總）。
    "abandoned_owner_cleanup_count",
    # SECURITY-FIX-01：deferred owner creation 之後，「今天真的新建了幾個
    # 匿名 owner」才有意義（以前任何讀取都會建一個）；以及空 owner
    # 清理量（跟上面有資料 owner 的清理分開記）。
    "new_owner_count",
    "empty_owner_cleanup_count",
    # SECURITY-FIX-02：每一層防護各擋了幾次（只有計數，不含 owner、IP、
    # source key）——Public Beta 上線後拿來校準 limits。上游真實呼叫量
    # 就是既有的 `chain_fetch_count`。
    "owner_quota_block_count",
    "source_burst_block_count",
    "new_owner_tier_block_count",
    "global_fuse_block_count",
    "login_rate_limit_block_count",
    # IRI-05（IDENTITY-RELIABILITY-IMPROVEMENT-001）：身分健康——「身分分裂
    # 還在不在發生」第一次有數字可答。維度只用 `source` 放墓碑原因
    # （`IDENTITY_TOMBSTONE_REASONS`），絕不放 owner_id／token。
    "identity_heal_cookie_from_local",   # cookie 不在／不認得，本機那份補回
    "identity_heal_local_from_cookie",   # 本機那份不在／不一樣，cookie 補回
    "identity_unknown_token",            # 帶著作廢過的 token 來（source＝原因）
    "identity_unknown_write_refused",    # 用已作廢憑證嘗試寫入，被 409 拒絕（換發新憑證）
    "identity_renew_cookie",             # 同顆 cookie 門檻式續簽
    # V2-02（#403）：分析師資料排程（`GET /api/cron/consensus-refresh`）每次
    # **授權成功**的執行記一筆（`count`＝1、`amount`＝這次處理的檔數）——
    # 「排程到底有沒有在跑」只看這個桶，不從 vercel.json 有設定去推論（比照
    # `abandoned_owner_cleanup_count` 的「桶不存在＝排程沒跑到」）。
    "consensus_cron_run_count",
    # V3-03（#412）：選擇權背景分析完成的檔數（`count`）與它們的行程 CPU 秒數合計
    # （`amount`）——成本紀錄；函式經過時間另見每檔紀錄。
    "opportunity_analysis_count",
)

# `table_size` 是 query-time gauge，不經過 `record()`／`operational_
# metrics` 表——這裡單獨列出供 AC-1 的 operator 端點知道要用不同的
# 呼叫路徑組出它的答案。
PERSISTED_METRICS = tuple(m for m in METRIC_CATALOGUE if m != "table_size")

# 足以回答「昨天」與 rollout 前後比較即可（票面原話）；不是無限成長的
# 時序資料庫。每次 `record_metric()` 寫入時，兩個後端各自負責把同一個
# `metric` 底下比這個窗口更舊的桶清掉——見 `memory.py`／`postgres.py`
# 各自的實作，門檻定義只在這裡有一份。
RETENTION_DAYS = 30


class _MetricsStorage(Protocol):
    def record_metric(self, metric: str, bucket: str, *, source: str = "",
                      symbol: str = "", count: int = 0,
                      amount: float = 0.0) -> None: ...


def record(storage: _MetricsStorage, metric: str, today: date, *,
          source: str = "", symbol: str = "", count: int = 1,
          amount: float = 0.0) -> None:
    """唯一的記錄入口——與 `diagnostics.emit()` 同一個哲學：**觀測本身
    絕不能成為新的故障源**，整個包在 try/except 裡，storage 寫入失敗
    吞掉、不影響呼叫端的主流程（AC-5）。

    `metric` 必須是 `METRIC_CATALOGUE` 的成員——這裡用 `assert` 而非
    靜默略過：寫錯 metric 名稱是我們自己程式碼的 bug，應該在開發／
    測試階段就炸出來，不是被這層觀測本身的 fail-open 哲學悄悄蓋掉
    （fail-open 保護的是「storage 這一步本身失敗」，不是「呼叫端傳錯
    參數」）。"""
    assert metric in PERSISTED_METRICS, f"未知的 metric：{metric}"
    try:
        storage.record_metric(metric, today.isoformat(), source=source,
                              symbol=symbol, count=count, amount=amount)
    except Exception:  # noqa: BLE001 — 觀測失敗不得拖垮被觀測的主流程
        pass


def retention_cutoff(today_bucket: str) -> str:
    """`today_bucket`（"YYYY-MM-DD"）往回推 `RETENTION_DAYS` 天——早於
    這個日期的桶，兩個後端的 `record_metric()` 各自負責清掉。單一處
    定義換算規則，不讓兩個後端各自重算一次可能漂移的日期算術。"""
    d = date.fromisoformat(today_bucket)
    return (d - timedelta(days=RETENTION_DAYS)).isoformat()
