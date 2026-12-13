# 研究文件索引（部分）

> 這個目錄有 40+ 份研究文件，**本索引只整理「分析師目標價資料來源」這一條線**，不代表完整目錄；其他文件請直接看檔名。

## 分析師目標價資料來源（Consensus Gate 的資料基礎）

| 順序 | 文件 | 日期 | 一句話結論 |
|---|---|---|---|
| 1 | [`analyst-price-target-data-sources.md`](analyst-price-target-data-sources.md) | 2026-11-18 | 付費路線比較；沒有 US$0 的完整方案 |
| 2 | [`free-analyst-price-target-sources.md`](free-analyst-price-target-sources.md) | 2026-11-19（§0 實測 2026-11-22） | 免費且有逐券商目標價的只有 Yahoo `upgradeDowngradeHistory`；四個硬傷（分割基準、約 1,000 列上限、覆蓋不完整、券商名稱字串） |
| 3 | [`opportunity-data-correctness-and-source-evaluation.md`](opportunity-data-correctness-and-source-evaluation.md) | 2026-12 | 殖利率公式正確；報價不同步與 Yahoo 共識覆蓋率的問題 |
| 4 | **[`analyst-source-expansion-research.md`](analyst-source-expansion-research.md)** | **2026-12-13** | **維持 Yahoo**：與獨立上游逐事件吻合 96.2%；缺口在「共識人數對不上」而非少收事件；最有價值的新來源是 #436 自存事件（AMZN 約剩 7 個月） |

證據目錄：[`evidence/analyst-source-expansion/`](evidence/analyst-source-expansion/README.md)（本輪）；其餘見各文件。

相關規格與票：`docs/spec/options-scanner/`（Consensus Gate）、#389（Opportunity Scanner 規格，§12 條款風險）、#397（Yahoo 逐券商抓取）、#436（原始事件保存，外部前置阻塞）。
