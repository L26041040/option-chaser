# 證據：機會排行榜資料正確性與來源評估（DATA-CORRECTNESS-WAYFINDER-002）

報告：`docs/research/opportunity-data-correctness-and-source-evaluation.md`（§13 有每個檔案的說明與重跑指令）。

- 這些腳本只讀資料、不寫任何資料庫、不改產品程式。`staleness_probe.py` 與 `live_probe.py` 會打真實上游（各 ≤ 10 個請求），其餘離線。
- `repro_consistency.py` 的測試在**缺陷存在時通過**；修好之後應改寫成正向測試並移進 `tests/`。
- `inputs/` 是 2026-12-01 美股盤中的真實 Yahoo 選擇權鏈（只留選中的到期日）與當時的真實分析師平均目標價。
