# 研究文件索引（部分）

> 這個目錄有 40+ 份研究文件，**本索引只整理「分析師目標價資料來源」這一條線**，不代表完整目錄；其他文件請直接看檔名。

## 分析師目標價資料來源（Consensus Gate 的資料基礎）

| 順序 | 文件 | 日期 | 一句話結論 |
|---|---|---|---|
| 1 | [`analyst-price-target-data-sources.md`](analyst-price-target-data-sources.md) | 2026-11-18 | 付費路線比較；沒有 US$0 的完整方案 |
| 2 | [`free-analyst-price-target-sources.md`](free-analyst-price-target-sources.md) | 2026-11-19（§0 實測 2026-11-22） | 免費且有逐券商目標價的只有 Yahoo `upgradeDowngradeHistory`；四個硬傷（分割基準、約 1,000 列上限、覆蓋不完整、券商名稱字串） |
| 3 | [`opportunity-data-correctness-and-source-evaluation.md`](opportunity-data-correctness-and-source-evaluation.md) | 2026-12 | 殖利率公式正確；報價不同步與 Yahoo 共識覆蓋率的問題 |
| 4 | **[`analyst-source-expansion-research.md`](analyst-source-expansion-research.md)** | **2026-12-13** | **維持 Yahoo**：與獨立上游逐事件吻合 96.2%；缺口在「共識人數對不上」而非少收事件；最有價值的新來源是 #436 自存事件（AMZN 約剩 7 個月） |
| 5 | [`alpaca-news-source-evaluation.md`](alpaca-news-source-evaluation.md) | 2026-12-15 | Alpaca 免費 News API 實測（#458）：來源 fiscal.ai、歷史約 7.5 個月、29% 可解析 → **不採用** |
| 6 | [`final-roadmap-data-quality.md`](final-roadmap-data-quality.md) | 2026-12-15 | #459／#460／#461／#462／#436／#463 的量測：人數差異、別名證據、雙股別、無覆蓋、容量、效能基準 |

證據目錄：[`evidence/analyst-source-expansion/`](evidence/analyst-source-expansion/README.md)（本輪）；其餘見各文件。

## 資料庫與免費額度

| 文件 | 日期 | 一句話結論 |
|---|---|---|
| **[`pre-release-db-audit.md`](pre-release-db-audit.md)** | **2026-12-16** | 發布前資料庫總體審查：P0＝0；P1＝3（#463 修剪的版本冷啟動復活、V3 相容鏡像無上限、排行榜每次 7.15 MB＋掃描時每 10 秒重讀＝看 1 小時 2.58 GB）；#467 可交付但修剪維持 dry-run；證據 [`evidence/pre-release-db-audit/`](evidence/pre-release-db-audit/README.md) |
| **[`pre-release-db-fix.md`](pre-release-db-fix.md)** | **2026-12-17** | 發布前資料庫修復（Epic #468：DB-01～DB-04）施工與量測：排行榜 7.29 → 3.54 MB（SQL 19 → 16）、掃描中重讀 360 → ≤ 61 次／小時、修剪後冷啟動 11→3→3、鏡像每檔 1 列（每週 334 → 35.7 MB）、掃描紀錄 180 天；區分實測／模型，附剩餘風險；證據 `evidence/pre-release-db-fix/` |
| **[`v35-extraction-baseline.md`](v35-extraction-baseline.md)** | **2026-12-21** | V3.5-PERF-01（#480）資料更新成本與時間帳：完整掃描 ≈ 90% 的請求與時間是重抓 503 檔分析師資料、選擇權階段只涉及入選＋關注 9.5–18.3%；選擇權第一頁已帶回與 chart 逐值相同的現價（3／3）→ 不需另一條股價管線；解耦後【推估】牆鐘 −92～−95%、請求 −84～−91%；候選 C1–C7（縮短間隔／劇本精簡抓取只交證據）；實測／推估／未驗證分開；證據 `evidence/v35/perf-baseline/` |
| **[`data-optimization-research.md`](data-optimization-research.md)** | **2026-12-22** | 資料優化研究（DATA-OPTIMIZATION-001，只研究）：分析師頁「約 1 秒」49％是前端身分→設定→排行榜三段排隊、27％是排行榜伺服器（2 條連線＋讀回約 4.7 MB）、前端渲染僅約 1.5％；冷啟動另加 Vercel ≈ 2.0 s＋Neon 睡醒 ≈ 0.84 s；摘要層讀取投影回應逐位元組相同、讀取 −70％、伺服器 −53％；原型：不排隊 1.23 → 0.72 s、再切回先畫快取 36／126 ms；相鄰版本序列 89.9％ 相同 → 去重 −64％；研究保存＋去重 5 年 184 MB；推薦方案 B；證據 [`evidence/data-optimization/`](evidence/data-optimization/README.md) |

相關規格與票：`docs/spec/options-scanner/`（Consensus Gate）、#389（Opportunity Scanner 規格，§12 條款風險）、#397（Yahoo 逐券商抓取）、#436（原始事件保存，外部前置阻塞）。
