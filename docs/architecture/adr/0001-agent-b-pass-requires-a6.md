# ADR-0001: Agent B 通過後仍需 A6 人工覆核

> **日期**：1150613（民國 115 年 6 月 13 日）  
> **狀態**：Accepted  
> **決策範圍**：正式 LangGraph runtime 產報流程  
> **關聯文件**：`docs/architecture/pipeline_flow.md`

---

## 背景

`docs/architecture/pipeline_flow.md` v2.1 已將流程拆成兩層：

1. 目前實作主流程。
2. 目標治理全景。

在盤點時發現一個重要分岔：Agent B 評分通過後，舊有 `backend/graph/workflow.py` 會直接路由到 `END`；只有 `human_review_required = true` 或重試上限等狀況才會進 A6。

這對 demo 或內部測試流程很快，但對災害應變處置報告的正式送出責任鏈仍不夠清楚。災害處置報告屬高責任情境，AI 可以協助草擬與評分，但正式報告應保留人工覆核與核准紀錄。

---

## 決策

正式 LangGraph runtime 中，Agent B 通過後仍必須進入 A6 Human Coordinator。

具體路由規則如下：

| Agent B 結果 | 後續路由 |
|---|---|
| `human_review_required = true` | A6 Human Coordinator |
| `scorecard.redo_flag = true` | A5 Drafting Specialist 重寫 |
| 通過且不需重寫 | A6 Human Coordinator |

換句話說，Agent B 的職責是品質把關與重寫判斷；A6 的職責是正式送出前的人工簽核。兩者不可互相取代。

---

## 理由

1. **符合政府正式報告責任鏈**  
   AI 產出與 AI 評分不能取代正式承辦或審核責任。A6 保留人工核准、退回或修改紀錄。

2. **降低自動化誤送風險**  
   即使 Agent B 分數達標，仍可能有語境、政策、發布時機或敏感資訊等需要真人判斷的事項。

3. **讓文件、程式與測試一致**  
   `pipeline_flow.md` 建議「C 作為工程方法，B 作為正式上線目標」。本 ADR 將該建議落成明確決策，並由 workflow route tests 鎖住。

4. **保留 demo 與正式流程差異**  
   `backend/scripts/run_pipeline.py` 仍可作為 dashboard 展示/串流路徑，用於讓使用者看到後續產報結果；正式 runtime 則以 `backend/graph/workflow.py` 的 A6 簽核為準。

---

## 影響

### 程式

- `backend/graph/workflow.py`
  - `route_after_agent_b()` 在通過且不需重寫時，改路由至 `a6_human_coordinator`。
  - Graph conditional edges 不再需要 Agent B 直接到 `END` 的路由。

### 測試

- `tests/unit/test_workflow.py`
  - Agent B passing route 改為期待 A6。
  - 補 Format Gate pass/fail route tests。
  - 補 Hard Gate approved/rejected command route tests。
  - 補 stubbed graph-level test，確認 Agent B passing path 會 interrupt 於 A6。

### 文件

- `docs/architecture/pipeline_flow.md`
  - 已更新第 1 節目前實作主流程，移除「Agent B pass 直接 END」描述。
  - 第 8 節保留工程建議，並標註 ADR-0001 已定案正式流程必經 A6。

---

## 不採用的方案

### 方案 A：Agent B 通過後直接 END

優點是流程較快，適合 demo 與內部測試。

不採用原因：正式災害處置報告缺少最後人工簽核，不利稽核與責任歸屬。

### 方案 B：只在高風險或低分時進 A6

優點是比全人工覆核省時。

不採用原因：是否高風險本身仍可能判斷錯誤；正式報告發布責任不應完全交給自動判斷。

### 方案 C：用環境變數切換 pass→END 或 pass→A6

優點是 demo 與 production 可共用程式。

暫不採用原因：目前先讓正式 runtime 行為單純明確；dashboard 展示路徑已可承擔 demo 需求。未來若確有必要，可另增明確的 demo-only 入口，而不是讓正式 graph 依環境變數改變責任鏈。
