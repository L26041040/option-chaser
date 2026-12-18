# 分析師目標價資料來源擴充研究：有沒有免費來源能補強或取代 Yahoo？

研究代號：OPTION-CHASER-ANALYST-SOURCE-EXPANSION-RESEARCH-001（回報#184）。研究日：2026-12-13。單一 Agent、US$0、只讀外部、
**未修改任何正式程式與資料庫**，未註冊帳號、未使用任何 API key、未購買或試用任何服務。V3.4 施工成果不受影響。

銜接既有研究（沿用其有效結論，不重做）：
[`free-analyst-price-target-sources.md`](free-analyst-price-target-sources.md)（免費來源，2026-11-19／LIVE-T1 實測 2026-11-22）、
[`analyst-price-target-data-sources.md`](analyst-price-target-data-sources.md)（付費路線，2026-11-18）、
`docs/spec/options-scanner/`（Consensus Gate 規格）、#436（原始事件保存，外部前置阻塞）。
證據與重現腳本：[`evidence/analyst-source-expansion/`](evidence/analyst-source-expansion/README.md)。

**查證標記**（全文每項主張都帶其中一個）：【實測】本輪親自連線或下載取得的資料；【原件】一手來源原文（文件、條款、robots.txt、
定價頁）；【轉述】搜尋摘要／第三方文章；【推論】由前述證據推得的判斷；【未驗證】沒有可核對的證據。

---

## 0. 結論先行

1. **沒有找到「具有實質增益」的免費來源。建議維持 Yahoo，不增加上游。**
   - 與獨立的第二個上游（Benzinga，經 Hugging Face 公開資料集）逐事件比對：在重疊視窗內 501 筆 Benzinga 目標價事件，**Yahoo 有 482 筆（96.2%）**，
     其中 481 筆目標價與日期完全吻合（含 5 筆分割基準差異）；只有 1 筆目標價不同（且 Yahoo 的 `priorPriceTarget` 佐證 Yahoo 是對的）；
     Yahoo 缺的 19 筆（3.8%）有 10 筆是「接手／恢復／新開始覆蓋」類事件。【實測】
   - 反向：這份資料集只能補 **+2.7% 事件**（19／704），而且**落在目前 60 個月視窗內的事件為 0**（資料集止於 2020-06-10）。【實測】
2. **Yahoo 真正的缺口不是「少收事件」，而是「共識人數對不上」**：用事件史重建的 12 個月有效券商數，中位數只有 Yahoo 自家共識人數的
   **57%**（放寬到 24 個月也只有 71%；BABA 20%、GOOG 38%）。這個缺口**沒有任何免費來源能補**，原因不明（§4.6）。【實測】
3. **唯一免費的第二個「個別券商」資料來源是 Benzinga 衍生的歷史標題資料集**（2009–2020-06，HF 公開下載 440 MB，7.3 秒）。它不能進正式站
   （無授權文字、大型股嚴重稀疏、已過期），但適合當**離線回測語料**（規格「歷史高共識股票的目標價達成率比較」）。【實測／原件】
4. **最有價值的「新來源」是自己：#436 自存原始事件。** Yahoo 每檔只回約 1,000 列，重度覆蓋的股票已在流失歷史：AMZN 距離 60 個月序列
   失去最早月份只剩約 **7 個月**，NVDA 約 20、AAPL 約 23、GOOGL 約 29。【實測】這件事有時間壓力，卡在 Owner 對「長期保存 Yahoo 事件」的授權裁決。
5. **額外發現（不屬本輪範圍，未修改）**：
   - GOOG／GOOGL 雙股別：Yahoo 共識人數 16 vs 55，12 個月有效券商 6 vs 33；GOOG 的事件史還有 708 列、64 家券商卻幾乎沒有近期事件。【實測】
   - ERIE 這類**沒有分析師覆蓋**的股票，Yahoo 回的是「沒有 `upgradeDowngradeHistory`、`targetMeanPrice`／`numberOfAnalystOpinions` 皆空」，
     現行客戶端把它當成「回應格式可能已改變」的**失敗**（`yahoo_analyst.py:209`），而不是「無覆蓋」。這會讓這類股票吃掉重試與冷卻額度。【實測／原件】

**一句話建議**：維持 Yahoo；優先解 #436（自存事件）；用 Benzinga 資料集做離線驗證；其餘來源全部淘汰。若 Owner 願意**自行**註冊免費 Alpaca 帳號，
第二輪可驗證「現期第二上游」是否存在（§8，唯一未封死的免費路線）。

---

## 1. 方法、範圍與限制

- **樣本（19 檔 Yahoo 成功＋1 檔無資料）**：熱門 AAPL／MSFT／NVDA／AMZN／GOOGL；低覆蓋 WDFC、LKQ、NWSA、EXPD、FDS；ADR TSM／NVO／ASML／BABA；
  金融 JPM／COF；曾有資料異常或分割 GOOG（雙股別、V3.3 錯配案例）、COF、NVDA（2021／2024 分割）、WMT／AVGO（2024 分割）；ERIE（無覆蓋）。
- **取樣原則**：只對「條款或 robots 未禁止、或 Owner 已採認」的來源做批量取樣（Yahoo＝Owner 於 #389 採認個人使用）。其餘來源只讀文件／條款／robots，
  最多做**單次**狀態探測；**被擋（403／429）就停，不繞過**。
- **本輪實際發出的外部請求（完整揭露）**：
  - Yahoo：20 檔×（cookie→crumb→quoteSummary＋chart），間隔 1.5 秒，一般瀏覽器 User-Agent，沿用 repo 既有客戶端；另 1 次無 crumb 的根網址探測（429）與
    ERIE 原始回應 1 次。
  - **對下列主機的請求發生在讀到其 robots 之前，事後確認為「Disallow: /」或爬蟲限制，現已停止**：`api.nasdaq.com`（3 次，僅 AAPL：探測 1＋targetprice＋ratings；
    robots 為 `Disallow: /`）、`feeds.finance.yahoo.com`（1 次，429；robots 為 `Disallow: /`）。`www.nasdaq.com` RSS 1 次（robots 對一般爬蟲 `Crawl-delay: 30`）。
    這些資料**只用於 AAPL 一檔的欄位／名單核對**，不建議採用，也不入庫。
  - 約 30 個主機的**單次狀態碼探測**（不讀內文）：Yahoo、Nasdaq、Finviz、StockAnalysis、MarketBeat、Benzinga、TipRanks、Zacks、Seeking Alpha、Investing、
    CNBC、WSJ、Barchart、GuruFocus、MarketScreener、TheFly、SEC、Stooq、Kaggle、Hugging Face 等（結果見 §3 表 J）。
  - Hugging Face（資料集 API、範圍請求、整檔下載）、Kaggle 原頁 1 次、各 vendor 文件頁（FMP 5 頁、Benzinga／Massive／API Ninjas／Alpaca／OpenBB 各 1 頁）、
    Benzinga／Seeking Alpha／Investing／MarketWatch RSS 各 1 次（Benzinga 三個分類 feed＝403）、FactSet IR 頁（403）、Finviz 首頁與隱私頁；WebSearch 9 次。
- **GitHub 第三方倉庫沒有讀**：本 session 的 GitHub 存取範圍限於本專案，`gh api` 讀 `omerdr/stocks` 等被拒，依規定不繞道；相關主張一律【未驗證】。
- **沒有法律意見**：條款解讀僅是工程風險標示。

---

## 2. 銜接既有研究：已知、本輪新增

| 項目 | 既有結論（沿用） | 本輪新增／更新 |
|---|---|---|
| 免費且有逐券商目標價＋日期＋歷史 | 只有 Yahoo `upgradeDowngradeHistory`【原件】 | 仍成立；本輪找到第二個**離線**來源（Benzinga 衍生資料集），但不能進正式站 |
| Yahoo 事件捕捉品質 | 未曾用獨立上游驗證 | **96.2% 與 Benzinga 事件吻合**【實測】 |
| 有效人數 25–72% 於 Yahoo 共識人數 | LIVE-T1 實測 | 擴大到 19 檔：中位數 57%；證實不是「事件少收」所能解釋 |
| FMP 免費層 | 只有 summary／consensus；個別端點付費【轉述】 | 本輪讀到**方案矩陣原件**：Basic 只涵蓋 87 檔、無個別目標價（§3 F） |
| 條款 | 全部免費來源不允許公開顯示衍生值 | 不變；新增 api.nasdaq.com `robots.txt: Disallow: /`、Finviz／FactSet 抓取受阻的證據 |
| #436 | 技術方向採認，卡在保存授權 | 新增**時效證據**：AMZN 只剩約 7 個月（§4.7） |

---

## 3. 候選來源完整比較表

欄位：**個別**＝逐券商（或逐分析師）目標價；**日期／前次**＝發布日與前次目標價；**同上游？**＝是否與 Yahoo 實際使用同一上游。

### A–E：事件資料（有個別券商）

| 代號 | 來源 | 個別 | 日期／前次 | 歷史深度 | 母體覆蓋 | 相對 Yahoo 的新增 | 正確性／更新 | 取得難度與穩定性 | 成本／額度／保存 | 同上游？ | 條款／robots | 判定 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A1 | **Yahoo `upgradeDowngradeHistory`** | ✅ | ✅／✅（`priorPriceTarget`） | 約 1,000 列上限；冷門到 2012，熱門 2018–2020 起【實測】 | 20 檔中 19 檔有資料；ERIE 無覆蓋 | （基準） | 與 Benzinga 事件吻合 96.2%【實測】 | cookie＋crumb；非正式、無 SLA；429 風險 | 無額度公告；每檔 2 請求 | — | 條款禁止自動化／散布；`query2` robots `Disallow: /`【原件】；Owner 個人使用已採認 | **保留** |
| A2 | Yahoo `financialData`（同一次呼叫） | ❌ 只有共識（mean／high／low／n） | ❌ | 現值 | 同上 | 僅作交叉驗證 | n 與事件史重建值差距大（§4.6） | 同 A1 | 同 A1 | — | 同 A1 | **保留（稽核用，已在用）** |
| B | **Nasdaq `api.nasdaq.com/api/analyst/{sym}/targetprice｜ratings`** | ❌ 只有共識＋**券商名單（無目標價）** | 共識有月度歷史（mean＋買／持／賣人數）；名單無日期 | 月度共識約 13 個月（2025-12 → 2026-12）【實測：AAPL 13 點】 | 【未驗證】只測 AAPL | 券商名單可佐證「仍有覆蓋」；無事件 | AAPL mean 342.95 vs Yahoo 重建 344.32（0.4%）、range 250–425 完全相同【實測】 | 免鑰、一般 User-Agent 即 200；非官方 | 無公告額度 | 上游多半是 Zacks（名單含 `ZACKS RESEARCH`）【推論】 | **robots `Disallow: /`（全禁）**【原件】；網站限個人非商業【轉述】 | **淘汰**（只當本輪一次性核對） |
| C | **Benzinga 衍生歷史標題資料集**（HF `khaihernlow/massive-stock-news-analysis-db-for-nlpbacktests`，原 Kaggle `miguelaenlle/...`） | ✅ 從標題解析：券商＋新目標價；❌ 前次目標價需由前一筆推 | 日期 ✅（標題時間）；前次 ❌ | **2009-04 → 2020-06-10**【實測】 | 極不均勻：COF 1,048 列（2009 起）、NVDA 3,146（2011 起）；**AAPL 441（2020-03 起）、AMZN 278（2020-04 起）、MSFT／LKQ 0、WMT／JPM 各 10**【實測】 | 重疊視窗 +19 筆（+2.7%）；**目前 60 個月視窗內 0 筆**；早於 Yahoo 最早日 55 筆（NVDA 52 筆、17 個月） | 嚴格解析後與 Yahoo 吻合 96%；標題偶有錯（BofA GOOGL 2018-10-26 把「前次」寫成新目標） | 一次性下載 440 MB（沙箱 7.3 秒）；標題需自己解析 | 免費；**HF 無授權文字、Kaggle 原頁抓不到授權**【原件／未驗證】 | 事件層高度一致，但**是否同源無法證明**【推論】 | 資料來自 Benzinga 新聞，著作權歸 Benzinga | **加入（僅離線回測，不入庫、不上線）** |
| D1 | **Benzinga 官方 Analyst Ratings API** | ✅ 分析師姓名、券商、`pt_current／pt_prior`、**`adjusted_pt_*`（供應商已做分割調整）**、`ratings_accuracy` | ✅／✅ | 【未驗證】 | 【未驗證】 | 【未驗證：沒有 key】 | — | 官方 API；無 key 回 401 | 付費／洽詢（本輪不評價格） | — | 商業授權 | **超出 US$0；不採用**（但規格寫得最完整，見 §7） |
| D2 | **Massive（原 Polygon）Benzinga partner** | ✅ 同 D1 欄位；`previous_price_target` | ✅／✅ | 【未驗證】 | 【未驗證】 | 【未驗證】 | — | 官方 API | 既有研究：每資料集 US$99／月【轉述：前次研究原件】 | 同 D1 | 個人層限非商業 | **超出 US$0** |
| D3 | **Alpaca News API**（內容來自 Benzinga） | 標題層（同 C 的解析限制） | 標題時間 | 發表稱回溯到 2015【轉述】 | 【未驗證】 | **唯一可能的「現期」免費第二上游**【推論】 | — | 需**註冊免費帳號取得 key**；本輪不得代 Owner 註冊 | 免費方案速率 200 次／分（beta 期文章）【轉述】；現行條款【未驗證】 | 同 C（Benzinga） | 【未驗證】 | **未測；第二輪候選（需 Owner 自行註冊）** |
| E1 | **API Ninjas Analyst Ratings** | ✅ 每次升降等／目標價變動＋券商 | ✅／✅ | 付費方案只給**近 12 個月**；全史需 Business 以上 | 3,500 檔、130+ 券商【原件】 | — | 每 15 分鐘更新（自述） | 官方 API | **付費方案**（免費 key 不含）【原件：`api-ninjas.com/api/analystratings`】 | 【未驗證】 | 商業 | **淘汰（付費）** |
| E2 | Intrinio Target Prices | ✅ | ✅ | — | — | — | — | — | 僅 enterprise 洽詢【轉述】 | — | — | 淘汰 |
| E3 | AnaChart（一次性報告／Snowflake） | ✅ 自述 66 萬筆目標價、2008 起 | ✅ | 2008 起（自述） | 9K+ tickers（自述） | — | — | 無 REST；一次性 custom report | US$149 起一次性【轉述：前次研究原件】 | 【未驗證】 | 授權【未驗證】 | 超出 US$0；僅列為「若要一次性買斷歷史」的選項 |

### F–I：只有共識／不夠用的 API

| 代號 | 來源 | 個別目標價？ | 本輪新證據 | 判定 |
|---|---|---|---|---|
| F | **FMP**（Basic 免費） | ❌ | **方案矩陣原件**（`site.financialmodelingprep.com/api/pricing-md`，2026-12-13）：Price Target Summary／Consensus、Stock Grades（升降等，**無目標價**）在 Basic 皆限 **AAPL、TSLA、AMZN 等 87 檔**，Historical Stock Grades 限 10 筆；Starter 起放開美股；矩陣中**沒有**逐分析師目標價端點（`price-target-news` 文件頁現為 404，v4 `price-target-analyst-name` 標示 Legacy）；Price Target Summary 提供各期平均與「分析師數」和發布者清單（Benzinga／MarketWatch／Barrons）【原件】 | 淘汰 |
| G1 | Finnhub 免費 | ❌ | 官方定價頁把 Upgrade/Downgrade 列為付費（20 年歷史）；免費只剩 recommendation trends【轉述／前次原件】；條款禁止分享 derived results【前次原件】 | 淘汰 |
| G2 | Alpha Vantage／EODHD／Twelve Data／Tiingo／Massive 原生 | ❌ 只有平均或不提供 | 前次研究原件結論；本輪未重查 | 淘汰 |
| H | 集合：Apify 爬蟲 actor（MarketBeat／Nasdaq／TipRanks 等） | ✅（爬站） | 皆按筆計費（約 US$0.005／列起）且違反被爬網站條款【轉述】 | 淘汰 |

### J：網站（只量狀態碼與條款，未爬內容）

| 網站 | 單次狀態碼（沙箱） | robots／條款 | 判定 |
|---|---|---|---|
| StockAnalysis | 200 | 條款禁止 bots／scripts／批量下載【原件，前次】；robots 僅禁 `/e/`、`/p/` | 不爬 |
| Zacks | 200（Incapsula 防護） | 條款禁止自動化擷取【原件，前次】；robots 為 noindex 頁 | 不爬 |
| Finviz | 301→200 | robots 允許 `/quote.ashx`；**條款頁抓不到**（官方路徑 404，首頁只連 `/privacy`）；第三方稱違反條款【轉述】 | 不爬（條款【未驗證】） |
| MarketBeat | 403 | robots 允許；頁面被 bot 防護擋【實測】 | 不繞過 |
| Benzinga 網頁／分類 feed | 403（`/feed` 全站 RSS 為 200） | robots `Allow: /`，但頁面與三個分類 feed＝403【實測】 | 不繞過 |
| TipRanks／Investing／CNBC／MarketScreener／GuruFocus／Seeking Alpha 頁面 | 403 | — | 不繞過 |
| WSJ／MarketWatch（Dow Jones） | 401／— | 條款禁止 scrape／text mining【原件，前次】 | 不爬 |
| TheFly | 307 | robots 允許，內容為付費訂閱【轉述】 | 未測 |
| Barchart | 202（等待頁） | robots 只禁搜尋與排序參數 | 未測 |
| SEC EDGAR | 403（無聲明聯絡資訊的 User-Agent） | 申報資料庫不含賣方目標價【未驗證，通則】 | 不適用 |

### K：新聞 RSS（實測密度）

| Feed | 結果 | 判定 |
|---|---|---|
| Nasdaq `rssoutbound?symbol=AAPL` | 200，15 則，目標價標題 **0** | 深度只有幾天，無結構化欄位 |
| Benzinga `/feed`（全站） | 200，25 則，目標價標題 **1** | 同上 |
| Seeking Alpha `api/sa/combined/AAPL.xml` | 200，30 則，目標價標題 **1** | 同上 |
| Investing／MarketWatch 頭條 RSS | 10 則，**0** | 同上 |
| Yahoo `feeds.finance.yahoo.com` | **429**；robots `Disallow: /` | 停止 |
| Google News RSS | 302；`news.google.com` robots `Disallow: /`（`/rss` 不在允許清單） | 不使用 |

**結論（K）**：RSS 每次只回 10–30 則標題、目標價標題 0–1 則；要捕捉「一天上百筆」的升降等需要高頻輪詢，而本產品已**取消一切自動行情更新**——結構上不相容。【實測／推論】

### L：券商與公司官方公開資訊

| 項目 | 結果 |
|---|---|
| 券商研究 | 賣方研究僅供客戶；目標價變動只會經新聞轉述（Benzinga／TheFly／路透等）出現【推論】；沒有找到任何公開、可程式化取得的券商端來源 |
| 公司 IR 的「Analyst Coverage」頁 | 只有部分公司公開（名單、不含目標價）。LKQ、EXPD 搜尋未見官方名單【轉述】；FactSet 有官方頁，但 `investor.factset.com` 對沙箱回 **403**【實測】，不繞過 → 無法用來量化「Yahoo 漏了哪些券商」 |

### M：開源工具與資料庫

| 項目 | 結論 |
|---|---|
| yfinance／yahooquery／node-yahoo-finance2 | 與 A1 **同一上游**，沒有新資料【原件，前次】 |
| finvizfinance 等 | 爬 Finviz 頁面；依賴 Finviz 條款（【未驗證】）|
| OpenBB | 聚合器：價格目標資料來自 FMP／Benzinga 等 provider，**不是新上游**（OpenBB 文件頁本輪只抓到空殼，【未驗證】） |
| GitHub 上的 MarketBeat 衍生 CSV（`omerdr/stocks`、`ayoungprogrammer/price-targets` 等） | 搜尋摘要稱含 Firm／Action／Date／Old\_Target／New\_Target；筆數、年份、授權**【未驗證】**（session 存取限制未讀）；來源是爬 MarketBeat，授權風險高 |

---

## 4. 跨來源實測

### 4.1 Yahoo 基準（19 檔）【實測，2026-12-13，抓取日美東 2026-12-13】

| 股票 | Y 原始列 | 有目標價事件 | 券商數(全史) | 最早事件 | **12 個月有效** | Yahoo 共識 n | 12m／n |
|---|---|---|---|---|---|---|---|
| AAPL | 971 | 946 | 53 | 2012-09（孤立；連續自 2019-01） | 27 | 38 | 71% |
| MSFT | 953 | 900 | 60 | 2012-11 | 31 | 54 | 57% |
| NVDA | 950 | 932 | 50 | 2019-04 | 32 | 58 | 55% |
| AMZN | 986 | 985 | 57 | 2020-05 | 36 | 61 | 59% |
| GOOGL | 994 | 977 | 60 | 2012-03（連續自 2018-07） | 33 | 55 | 60% |
| **GOOG** | 708 | 691 | 64 | 2012-06 | **6** | **16** | **38%** |
| COF | 401 | 352 | 37 | 2012-02 | 17 | 22 | 77% |
| WMT | 761 | 718 | 50 | 2012-02 | 27 | 41 | 66% |
| AVGO | 635 | 597 | 50 | 2012-07 | 27 | 47 | 57% |
| JPM | 452 | 401 | 45 | 2012-02 | 16 | 24 | 67% |
| BABA | 545 | 523 | 49 | 2014-09 | 8 | 40 | **20%** |
| TSM | 107 | 81 | 12 | 2013-02 | 9 | 20 | 45% |
| NVO | 114 | 51 | 13 | 2019-09 | 4 | 13 | 31% |
| ASML | 155 | 95 | 17 | 2012-09 | 6 | 16 | 38% |
| WDFC | 46 | 39 | 6 | 2013-08 | 1 | 3 | 33% |
| EXPD | 200 | 182 | 26 | 2012-02 | 11 | 16 | 69% |
| NWSA | 96 | 75 | 25 | 2012-02 | 4 | 9 | 44% |
| FDS | 259 | 242 | 23 | 2012-03 | 13 | 16 | 81% |
| LKQ | 87 | 74 | 15 | 2012-07 | 5 | 7 | 71% |
| ERIE | — | — | — | **Yahoo 無 `upgradeDowngradeHistory`；`numberOfAnalystOpinions`／`targetMeanPrice` 皆空**（無覆蓋） | — | — | — |

（「12 個月有效」＝每家券商〔`firms.py` 正規化〕最新一筆事件在 12 個月內；僅以人數論、對照現行 `n_min=5`：NVO(4)、WDFC(1)、NWSA(4) 低於門檻；GOOG(6)、ASML(6)、LKQ(5) 貼線；新鮮度與其他規則未計。）

### 4.2 Yahoo × Benzinga 逐事件比對【實測】

方法：資料集 1,407,328 列標題；19 檔中解析出目標價事件 574 筆（另排除 149 筆「十大目標價變動」彙整標題、61 筆跨股／評論標題、44 筆無法切出券商、24 筆無目標價）。
重疊視窗＝兩邊都有資料的日期範圍（Yahoo 接近 1,000 列上限者，排除其最早一天的截斷邊界）。配對：同券商（正規化）、日期差 ≤3 天、目標價差 ≤0.5%，兩輪配對（先配同價）。

| 指標 | 數值 |
|---|---|
| 重疊視窗內 Benzinga 目標價事件 | **501**（13 檔） |
| Yahoo 有同券商 ±3 天事件 | **482（96.2%）** |
| 其中目標價相同（含 5 筆「分割基準不同」：Yahoo 與 Benzinga 一個用分割前、一個用分割後） | 481（96.0%） |
| 目標價不同 | **1**（BofA／GOOGL 2018-10-26：Benzinga 標題「Lowers PT to $1,390」，Yahoo 為 1,350 且 `priorPriceTarget`＝1,390，**Yahoo 的前後關係自洽**） |
| Yahoo 沒有 | 19（3.8%）；其中 1 筆是跨股標題假訊號（Morgan Stanley「Lifts **Amazon's** PT To $2,500」被標在 GOOGL）、3 筆疑為券商名稱對不上 |
| 缺的 19 筆的動作 | Reinstates 5、Assumes 4、Initiates 1（**共 10＝53% 是接手／恢復／新開始覆蓋**）；Maintains 4、Raises 2、Upgrades 1、Lifts 1、Cuts 1 |
| Yahoo 事件在資料集中找得到 | 482／704＝68%（資料集本身稀疏，**不能**據此說 Yahoo 有誤） |

逐檔（缺的筆數／重疊 Benzinga 事件）：AAPL 0／31、NVDA 2／86、GOOGL 4／72、GOOG 1／29、COF 4／48、AVGO 2／92、BABA 5／58、FDS 1／39、ASML 0／12、EXPD 0／22；
MSFT、WMT、JPM、LKQ 在資料集中**沒有任何目標價事件**，無法比對。

**解讀【推論】**：兩個來源在事件層面高度一致（日期、目標價、前後關係），**吻合率高到無法排除兩者其實共用上游**，所以不能把「兩個來源都看到」當成兩票獨立驗證；
但足以說明 Yahoo 的事件捕捉**不是**目前最大的資料風險。Yahoo 較弱的是「**券商重新進入／接手覆蓋**」這類事件（小樣本，10 筆）——這類事件會影響「有效券商」是否出現。

### 4.3 Nasdaq（Zacks 轉載）× Yahoo：AAPL 一檔【實測】

- Nasdaq 名單：**29 家**券商（`ratings.brokerNames`，名稱被截斷；含 `ZACKS RESEARCH` 自己）；共識 mean 342.95、low 250、high 425、買／持／賣 15／7／6（n＝28）。
- Yahoo：共識 n＝38、mean 349.41；事件史重建 12 個月有效 27 家，mean 344.32、median 350、min 250、max 425。
- **mean 差 0.4%、極值完全相同**→ 重建的 12 個月集合沒有漏掉極端值；對 Gate 的 `σ／mean` 偏差風險有限。【實測／推論】
- 29 家中：**20 家**在 Yahoo 12 個月內有事件、2 家 12–24 個月、**4 家超過 24 個月**（Canaccord 2024-05、Monness 2023-06、Oppenheimer 2024-11、Piper 2024-01）、3 家 Yahoo 完全沒有事件（Edward Jones、Fundamental Research、Zacks Research）。
  Yahoo 12 個月內有、Nasdaq 名單沒有：7 家（Argus、BNP、名稱以 China 開頭的券商、HSBC、KGI、Maxim、MoffettNathanson）。→ **兩邊的券商宇宙本來就不一樣**，名單不能直接當「真相」。【實測】

### 4.4 為什麼 Yahoo 重建人數遠低於自家共識人數？【實測＋未驗證】

| 年齡窗 | 中位數：重建券商數／Yahoo 共識 n |
|---|---|
| 12 個月 | **57%** |
| 24 個月 | **71%** |

放寬到 24 個月仍補不起來 → 缺口不能只用「券商超過 12 個月沒更新」解釋；也不能用「Yahoo 少收事件」解釋（§4.2：96% 吻合）。
最可能是兩個**不同的上游**：事件史來自一條升降等新聞饋送，共識 n 來自另一條統計資料（例如 LSEG 類）【推論】。**【未驗證】**，沒有免費來源可以拆解；已在既有設計中以 `coverage: partial` 標示。

### 4.5 歷史深度與 #436 時效【實測】

60 個月分歧率序列需要 72 個月事件（60＋12 個月有效期）。以「連續覆蓋起點」計：

| 股票 | 連續起點 | 距今月數 | 距 72 個月門檻餘裕 | 約每年新增列 |
|---|---|---|---|---|
| **AMZN** | 2020-05-01 | 79 | **+7 個月** | 162 |
| NVDA | 2019-04-12 | 92 | +20 | 142 |
| AAPL | 2019-01-30 | 95 | +23 | 118 |
| GOOGL | 2018-07-24 | 101 | +29 | 146 |

→ 約 1,000 列上限下，重度覆蓋股票的 60 個月序列**最快 7 個月後開始縮水**。Benzinga 資料集止於 2020-06，**補不到這段**（流失的是 2020-05 之後）。唯一解是**現在開始自存事件**（#436）。

### 4.6 異常股票

| 股票 | 現象 | 影響 |
|---|---|---|
| GOOG | 與 GOOGL 是同一家公司、兩個股別：Yahoo 共識 n 16 vs 55；GOOG 事件史 708 列、64 家券商，但 12 個月有效只有 6 家 | 若對 GOOG 單獨算 Gate，會得到與 GOOGL 非常不同的人數與分歧率；規格需要明確「雙股別以哪一邊的券商事件為準」 |
| BABA | 有效 8／共識 40（20%）；既有研究另記錄「相隔幾分鐘回應不同」 | 新鮮度與人數都最不穩 |
| NVDA／AVGO／WMT／AAPL／GOOGL | 分割（4:1、10:1、20:1…）與目標價基準混雜 | 本輪比對中 5 筆「分割基準差」全是這類；現行 #397 以發布當週股價判斷基準，**不用改** |
| ERIE | 無覆蓋時整個模組缺席；現行客戶端視為格式錯誤 | 被當失敗而非「無覆蓋」【實測／原件】；建議列為後續檢查項（§8） |

### 4.7 取得成本估算（約 500 檔）

| 來源 | 每檔請求 | 約 500 檔 | 備註 |
|---|---|---|---|
| Yahoo A1 | 2（quoteSummary＋chart） | 約 1,000 請求；既有實測每檔 0.4–2.7 秒、每檔回應約 30–185 KB → 約 8–25 分鐘、50–90 MB【前次實測，本輪未重量】 | 無額度公告；429 風險 |
| Nasdaq B | 2 | 約 1,000 請求、約 1.3 MB | **robots 全禁，不採用** |
| Benzinga 資料集 C | 0（一次性） | 440 MB 下載一次（**7.3 秒**）；本機過濾 140 萬列約半分鐘 | 離線；不進正式站 |
| FMP Basic | — | **87 檔上限**，500 檔不可行 | — |
| RSS／網站 | — | 不可行（結構性不相容或被擋） | — |
| 自存事件（#436） | 0（沿用既有抓取） | 估算在 #436 施工前量測（既有票要求） | 容量已在票內 |

---

## 5. 各來源的獨立資料增益（相對 Yahoo）

| 來源 | 新增有效券商 | 新增事件 | 新增歷史月份 | 目前 60 個月視窗內的增益 | 結論 |
|---|---|---|---|---|---|
| Benzinga 資料集（離線） | 未測（需要現期資料） | 重疊視窗 +19 筆（+2.7%） | 早於 Yahoo 最早日：NVDA 17 個月（52 筆）、NWSA 1 個月；AMZN 的 2 筆是 Yahoo 截斷邊界 | **0** | 無法改善現行 Gate；可作離線回測語料 |
| Nasdaq／Zacks | 0 個含目標價的券商；只有名單（AAPL：6 家在 Yahoo 近 12 個月沒事件、3 家完全沒有） | 0 | 共識月度歷史約 12 點，無法重建 σ | 0 | 不採用 |
| FMP（免費） | 0 | 0 | 0 | 0 | 淘汰 |
| 新聞 RSS | 0 | 每 feed 0–1 則標題 | 幾天 | 0 | 淘汰 |
| 自存事件（#436） | 0（不增加新券商） | 0 | **保住**目前將流失的歷史 | **保住**（AMZN 7 個月後開始流失） | **最高價值** |
| 付費來源（D1／D2／E1…） | 【未驗證】（沒有 key／預算） | 【未驗證】 | 【未驗證】 | 【未驗證】 | 以 §4.2 的 96% 估計，增益預期有限 |

---

## 6. 推薦：保留、加入、淘汰

**保留**
- Yahoo `upgradeDowngradeHistory`（唯一免費逐券商＋日期＋前次目標價；與獨立上游 96% 吻合）。
- Yahoo `financialData` 共識（稽核與 `coverage: partial` 的分母，已在用）。

**加入（皆零預算、零新增上游請求）**
1. **#436 自存原始事件**——最高優先，時效證據見 §4.5；卡在 Owner 保存授權。
2. **券商別名表擴充**——用本輪實測的別名（見 §7.2）擴充 `FIRM_ALIASES`；正式環境**不可**用研究腳本的「第一詞後備」規則。
3. **雙股別與「無覆蓋」兩個行為規格**（GOOG／GOOGL、ERIE；見 §8），先裁決再施工。
4. **離線**：Benzinga 衍生資料集作回測語料（規格「歷史高共識股票的目標價達成率比較」的 2012–2020 年段）；不入庫、不上線、不隨產品散布。

**淘汰**
- Nasdaq（robots 全禁、非官方、只有共識＋名單）；FMP／Finnhub／Alpha Vantage／EODHD／Twelve Data／Tiingo／Massive 原生（免費層沒有個別目標價）；
  Apify 爬蟲 actor（按筆計費＋違反被爬網站條款）；StockAnalysis／Zacks／Finviz／MarketBeat／TipRanks／Benzinga 網頁／Dow Jones／Seeking Alpha 頁面（條款禁止或被擋）；
  新聞 RSS（深度與結構不足、與「不自動更新行情」不相容）；GitHub 第三方 CSV（授權與來源風險、未驗證）。
- 付費來源（Benzinga API、Massive、API Ninjas、Intrinio、AnaChart）：**超出 US$0，且 §4.2 顯示 Yahoo 已涵蓋 96%**，現階段不值得。

**尚有一條未封死的免費路線**：Alpaca News（Benzinga 內容、免費帳號）。若 Owner 自行註冊免費帳號並提供「key 放進環境變數」（不經過聊天）的方式，第二輪可驗證「現期（2025–2026）是否存在獨立於 Yahoo 的第二上游」；
在那之前，**不應**因為它存在就增加系統複雜度。

---

## 7. 建議整合架構

### 7.1 三個方案

| 方案 | 內容 | 增益 | 複雜度／資源 |
|---|---|---|---|
| **最佳單一來源（建議）** | Yahoo ＋ #436 自存事件；Benzinga 資料集只放離線腳本 | 保住 60 個月歷史；零新上游 | 最低（沿用既有抓取；新增一張事件表） |
| 最佳多來源互補 | 上列 ＋ 第二上游（Alpaca News 若第二輪證實可用）做**事件交叉驗證／補接手事件** | 預期補 3–4% 事件、主要是接手／恢復類 | 中（標題解析器、第二條抓取、衝突處理、條款風險） |
| 最低資源消耗 | 只有 Yahoo，不存事件 | 無；歷史持續流失 | 最低，但違背 #436 的需求 |

### 7.2 券商身分正規化、去重、衝突處理原則

1. **永遠保存原始券商字串**，另存 `firm_key`（衍生欄位，附 `alias_version`）；別名表改版時可重算，不覆蓋原始值。
2. **別名只收「人工確認同一研究團隊」的對應**（現行 `FIRM_ALIASES` 原則）；本輪實測出現的寫法差異可作候選：`B of A Securities`／`Bank of America`／`BofA`、`Keybanc`／`KeyBanc`／`Pacific Crest`、
   `Cowen & Co.`／`TD Cowen`、`SunTrust Robinson Humphrey`／`Truist`、`Nomura`／`Nomura Instinet`、`Evercore ISI`／`Evercore ISI Group`、`Rothschild & Co`／`Redburn`、`Exane BNP Paribas`／`BNP Paribas`；
   Nasdaq 式截斷名稱（`B OF A GLBL RES`、`KEYBANC CAP MKT`）只在診斷用。**沒有把握就不合併**（寧可多算一家，不把兩家併成一家）。
3. **事件去重鍵**：`(symbol, firm_key, event_date, new_target)`；日期容差 ±3 天只用於**跨來源**配對，不用於同來源去重。
4. **同鍵內容不同**（#436 既有規則）：保留前一版並標「上游已修訂」，計算用最新版；**跨來源**不一致時，兩邊都存、標 `conflict`，計算預設採 Yahoo；
   若一方的 `prior_target` 與另一方「新目標」相等，視為「對方把前次寫成新值」的標題錯誤（BofA GOOGL 案例），不當成真衝突。
5. **目標價基準**：保存原始值；分割換算只在計算時做，沿用 #397／#399（發布當週股價判斷基準），不改共識公式與統計規則。
6. **雙股別**：事件與券商以**公司**為單位對應到一個主要股別（待 Owner 裁決，§8）。
7. **來源標籤**：每筆事件帶 `source`（`yahoo`｜`offline_benzinga`）與 `first_seen`／`last_seen`；離線來源**永遠不得**寫入正式資料庫（授權與已過期）。

### 7.3 與 #436 的整合

- #436 的表結構（股票、券商、事件時間、動作、前後評等、原始與前次目標價、首次／最後看到、內容雜湊）**不需要為本研究改動**；僅建議加兩個可空欄位：`firm_key`（衍生）與 `source`。
- 容量：Yahoo 每檔約 1,000 列上限、每年新增約 2–160 列（§4.5）；500 檔全數保存的容量仍以 #436 施工前的量測為準（票內已要求）。
- 由於 §4.5 的時效，建議 #436 的**授權裁決先於其他分析師資料來源議題**。

---

## 8. 尚未解決的問題與後續施工建議（本輪不開票）

| # | 問題 | 建議的下一步 | 需要 Owner |
|---|---|---|---|
| 1 | #436 保存授權（Yahoo 條款禁止散布與衍生作品；保存是新行為） | 裁決「個人自用、僅存在自己的資料庫、不對外顯示原始事件」是否可接受 | ✅（時效：最快 7 個月） |
| 2 | Yahoo 共識 n 與重建人數的差距（中位 57%）無法解釋 | 屬於「分析師資料品質」議題（既有已列為 V3.3 後的另案研究）；本輪結論：免費來源無法拆解 | 決定是否另案 |
| 3 | GOOG／GOOGL 雙股別 | 規格裁決：以哪一個股別的事件為準；或兩者共用一份事件集 | ✅ |
| 4 | 無覆蓋股票（ERIE 型）被當「格式可能已改變」的失敗 | 小型後續工單：把「模組缺席且共識欄位皆空」歸為「無覆蓋」（`insufficient_analysts`），不進重試／冷卻；先量測 S&P 500 中有多少檔屬於此類 | 決定是否施工 |
| 5 | 現期（2025–2026）第二上游是否存在 | 第二輪：Owner **自行**註冊免費 Alpaca 帳號、把 key 設進環境變數，我再驗證現期 Benzinga 標題的覆蓋與延遲、與 Yahoo 的獨立性 | ✅（帳號與 key 只能 Owner 做） |
| 6 | Benzinga 資料集授權（HF 無授權文字；Kaggle 原頁抓不到） | 只當本機離線語料，不入庫；若要在產品文件引用，需 Owner 自行確認 Kaggle 原頁授權 | 可選 |
| 7 | Finviz 條款頁抓不到、第三方稱禁止 | 維持不爬；若 Owner 想評估，需自行到瀏覽器讀官方條款 | 可選 |
| 8 | Yahoo 與 Benzinga 是否同源 | 無免費方式可證；以「不當成獨立兩票」處理 | — |
| 9 | 券商「接手／恢復／新開始」事件 Yahoo 較易漏（19 筆中 10 筆，樣本小） | 若 Alpaca 第二輪證實可用，優先量測這類事件 | — |
| 10 | 付費路線（Benzinga API／Massive／API Ninjas／AnaChart 一次性報告） | 超出 US$0；§4.2 的 96% 吻合顯示增益有限，除非 Owner 改變預算，不建議 | 預算裁決 |

**後續施工建議（待 Owner 裁決，不是工單）**：①#436；②雙股別規格；③「無覆蓋」分類；④券商別名表擴充；⑤離線回測腳本（把 Benzinga 資料集放進研究工具，不入正式程式）。

---

## 9. 證據與重現

見 [`evidence/analyst-source-expansion/README.md`](evidence/analyst-source-expansion/README.md)：腳本（Yahoo 倒檔、比對）、結果（`benzinga_vs_yahoo.json`、`yahoo_staleness_vs_consensus.txt`、
`yahoo_history_headroom.txt`、`nasdaq_vs_yahoo_AAPL.txt`）。第三方原始回應與 440 MB 資料集**不入庫**。

## 10. 來源

- Nasdaq：`https://api.nasdaq.com/robots.txt`、`https://www.nasdaq.com/robots.txt`、`api.nasdaq.com/api/analyst/AAPL/{targetprice,ratings}`（實測回應）
- Benzinga 衍生資料集：<https://huggingface.co/api/datasets/khaihernlow/massive-stock-news-analysis-db-for-nlpbacktests>、<https://www.kaggle.com/datasets/miguelaenlle/massive-stock-news-analysis-db-for-nlpbacktests>
- Benzinga API 文件：<https://docs.benzinga.com/api-reference/calendar-api/get-ratings>；Massive：<https://massive.com/docs/rest/partners/benzinga/analyst-ratings>
- FMP 方案矩陣：<https://site.financialmodelingprep.com/api/pricing-md>；定價頁：<https://site.financialmodelingprep.com/pricing-plans>
- API Ninjas：<https://api-ninjas.com/api/analystratings>；Alpaca News（Benzinga 內容）：<https://alpaca.markets/blog/introducing-news-api-for-real-time-fiancial-news>
- Finnhub 定價：<https://finnhub.io/pricing>；各網站 robots.txt（Yahoo、Finviz、Google News、Barchart、StockAnalysis、Morningstar、MarketBeat、Benzinga、TheFly、Zacks）
- 既有研究：`free-analyst-price-target-sources.md`、`analyst-price-target-data-sources.md`
