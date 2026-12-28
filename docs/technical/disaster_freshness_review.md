# 災情舊通報的產稿與核准

災情證據（`Fire_Dept_Scraper`）的觀測時間早於目前超過 Format Gate 的
`datetime.window_hours`（預設 24 小時）時，產生 `FMT-STALE-DISASTER`：

- 允許繼續產稿，不變更原始通報時間，不推論「沒有新災情」。
- Format Gate 卡片以黃框標示「時效待確認」與待確認筆數；阻擋（未通過）為紅框。
- 警示列出資料摘要、單位、原始通報時間；草稿附上時效待確認提醒。
- A6 核准備註須以「已查證」開頭，並填寫查證方式及各項確認結果。
  若現況有變更，先回來源訂正再重新產報。
- 警示與草稿內容雜湊在同一交易保存；後端核准前從帳本檢查，不能靠移除
  前端警示繞過。核准紀錄保存確認人、時間、備註與原始警示。

氣象過期、日期無法解析、必要欄位缺漏及超出合理範圍的未來時間仍維持
既有阻擋；數值來源檢核及跨報累計倒退規則不變。

本規則適用於首頁 `run_pipeline` 產報路徑，不會改寫看板原始資料或原始時間。
規則啟用前已失敗的紀錄不會回溯更新，須重新產報。

相關測試：`tests/unit/test_freshness_review.py`、`tests/integration/test_stale_disaster_pipeline.py`、
`dashboard/__tests__/freshnessReview.test.js`。
