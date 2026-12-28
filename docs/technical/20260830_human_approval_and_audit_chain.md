# 人工核可、發布權限與稽核鏈

> 相關：`20260830_pipeline_paths_map.md`（產報路徑）、`value_provenance_spec.md`（數值來源）、
> `fixed_rules_vs_ai_hints.md`（五道檢核）

## 一句話

**AI 只能產草稿；「正式發布版本」必須由授權角色人工核可過；每一次核可、退回、
要求修正、發布，以及機器端的來源切換／規則攔截／AI 提示，都會寫進只增不改的稽核帳本。**

---

## 一、「正式發布版本」的定義

判準只有一個地方寫：`backend/services/publication_gate.py`。**六個**條件全部成立才算：

| # | 條件 | 欄位 | 由誰寫入 |
|---|---|---|---|
| 1 | 帳本裡有這一報 | `reports.run_id` | `run_pipeline` 產報時 |
| 2 | 自動數值檢核通過 | `validation_status = 'passed'` | `numeric_validation.validate_numeric_report` |
| 3 | 沒有被 P1／P2 阻擋 | `publication_blocked` **明確為整數 0** | 同上 |
| 4 | **人工核可過** | `human_decision = 'approved'` | `report_store.approve_report`（只有 A6 審核會呼叫） |
| 5 | 核可有明確時點 | `approved_at` 是**可解析的 ISO 時間** | 同上 |
| 6 | **核可綁定了一份具體內容** | `approved_content_sha256` + `approved_artifacts` 那一列存在且就地重算 SHA 相符 | 同上 |

判斷順序是「資料對不對 → 人有沒有簽 → 簽的是不是這一份」。

### 核可的是內容，不是 run_id

| 時機 | 做什麼 |
|---|---|
| 核可時 | `approve_report(run_id, content=...)` 在同一個 transaction 內把 Markdown 寫進 `approved_artifacts`（只增不改），並把 `sha256`／`version` 回寫 `reports` |
| 發布時 | `board_query.py` 的 `render_docx` 只從 `approved_artifacts` 讀內容；呼叫端送來的 `md` 只用來比對，SHA 對不上一律回 409 `CONTENT_MISMATCH` |
| 落帳時 | `publication` 事件記 `contentSha256`／`approvedVersion`／`artifactSha256`，可核對檔案是否為當時發布的那一份 |

- 沒帶 `content` 的核可仍允許（舊 CLI 相容），但發布閘不放行（`NO_APPROVED_ARTIFACT`）。
- 正式文件檔名帶有核可版本與 `run_id` 的 SHA 前 8 碼，不會覆寫另一份正式文件。

### 未知一律不當成安全

- `publication_blocked` 必須明確是整數 0（`'0'` 也接受）；`NULL` 或無法轉整數時回
  `BLOCK_FLAG_UNKNOWN` 並拒絕。
- `approved_at` 必須能解析成時間。空白回報「尚未核可」；有值但格式不合法回報
  `INVALID_APPROVED_AT`，屬於需由系統管理員處理的資料問題。

---

## 二、四個動作與各自的權限

| 動作 | 決策值 | 權限函式 | 角色 |
|---|---|---|---|
| 核可 | `approved` | `canResolveHitlSession` | admin, reviewer |
| 退回 | `rejected` | `canResolveHitlSession` | admin, reviewer |
| 要求修正 | `changes_requested` | `canResolveHitlSession` | admin, reviewer |
| 發布（輸出正式格式文件） | — | **`canPublishReport`** | admin, reviewer |

- 人工直接修改內容（`modified`）一律拒絕，因為會使報告座標與來源快照失效；應回來源資料訂正後重新產報。
- `changes_requested` 與 `rejected` 都會結束本次 run。差別是前者在帳本與工單記為「待訂正重產」，
  而且**理由（`notes`）必填**。
- 發布權限獨立成 `canPublishReport`，與核可權限分開管理。`editor` 不能輸出正式格式文件。
- 看板資料庫回溯產報（`/api/board/generate`）一律以草稿輸出：正文帶「未經人工核可」浮水印、
  存進 `_未核可草稿/` 子目錄、檔名前綴「未核可草稿_」。草稿身分由 API 端決定，不接受請求內容改寫。

---

## 三、兩個審核入口，一份流程

`/api/hitl/review` 與 `/api/workflow/resume` 共用 `dashboard/lib/reviewExecution.js` 的
`executeHumanReview()`，守門規則在 `dashboard/lib/reviewGuards.js`。順序固定為：

```
1. evaluateSessionResolvable   擋重複核可 / 終態
2. evaluateReviewRequest       決策合法性、數值檢核、override 理由
3. DB 二次驗證（action=check） 查目前帳本，不只信 session 快照
4. 呼叫端 preflight            例如 threadId 是否存在
   ── 以上全部唯讀 ──
5. resolveHitlSession          寫入審核結果
6. runtime resume              推進工作流
7. approve_report(content=...) 寫入核可 + 綁定內容
```

`/api/workflow/resume` 的 `sessionId` 為必填。

### 各層防線

| 層 | 擋什麼 | 位置 |
|---|---|---|
| Node API 守門 | 決策合法性、數值檢核、理由、重複核可 | `lib/reviewGuards.js` |
| Node 執行流程 | 守門、DB 驗證、runtime、核可寫入的順序 | `lib/reviewExecution.js` |
| Node → DB 二次驗證 | 直接查帳本，不只信 session | `approve_numeric_report.py`（`assert_report_publishable`） |
| Node → CLI 協定驗證 | 發布閘回應逐欄比對，型別錯不當授權 | `lib/publicationGate.js` |
| Python 決策層 | 人工修改一律拒絕 | `decision_service.apply_human_decision` |
| Runtime 終態保護 | completed／error 不得再 resume | `workflow_runtime.resume_workflow_run` |
| 發布閘 | 未核可不得輸出正式格式 | `publication_gate.assert_publishable` |

---

## 四、稽核帳本涵蓋的六類事件

帳本本體是 `backend/services/audit_ledger.py`（只增不改、SHA-256 hash chain、可驗章）。
事件語彙在 `backend/services/audit_events.py`：

| 類別 | `event_class` | 寫入時機 | 失敗處理 |
|---|---|---|---|
| 資料來源切換 | `source_switch` | `run_pipeline` 看板採集後，有 `source_degradations` 時 | best-effort |
| 規則攔截 | `rule_block` | `run_pipeline` 的 A3／Format Gate／數值來源檢核／跨報數值檢核，**每次執行都寫** | best-effort |
| AI 提示 | `ai_hint` | `run_pipeline` Agent B 評分後 | best-effort |
| 人工修改 | `human_modification` | `workflow_runtime` resume 帶 `modified_report` 時 | **strict** |
| 最終核可 | `final_approval` | `workflow_runtime` 每次決策（含退回、要求修正） | **strict** |
| 發布 | `publication` | `/api/report-docx` 產出檔案後 | **strict** |

- **規則跑了但沒攔到也要記**，帳本才能分辨「判定通過」與「規則沒有執行」。來源切換沒有發生則不記。
- **決定性事件**（核可／發布／人工修改）寫不進帳本就 raise，並把 thread 標成 `error`；
  `approve_report` 排在 resume 成功之後，所以該報不會被標成已核准。
- **觀測性事件**（來源切換／規則攔截／AI 提示）寫不進去不阻擋產報，但一律記 `logger.error`。
- 事件內容只放數量、規則編號、SHA、狀態等指標與代號，不放報告全文與災民個資。人工修改只記
  SHA 與長度差；差異內容由 `report_store.append_action` 去敏後保存。

---

## 五、每次操作記錄了什麼

| 欄位 | `action_log`（`logAction`） | 稽核帳本（`final_approval`） |
|---|---|---|
| 操作者 | `userId` / `username` / `displayName` | `actor` |
| 角色 | `role` | `actorRole` |
| 時間 | `timestamp` | `recorded_at` |
| workflow run_id | `details.runId`（另有 `threadId`） | `runId` / `threadId` |
| 修改前後狀態 | `details.statusBefore` / `statusAfter`、`runtimeStatusBefore` / `After` | `beforeStatus` / `afterStatus` |
| 核可或退回理由 | `details.reason` | `reason` |

角色取審核當下的快照（session 的 `review.reviewedBy.role`），不回頭查使用者表。

`/api/hitl/review` 的 `PUBLISH` log 記的是「核可」動作，`target` 為 `EOC Report Approval`；
正式文件輸出由 `/api/report-docx` 另記，`target` 為 `EOC Report DOCX`。

---

## 六、相關測試

| 範圍 | 測試 |
|---|---|
| 授權、未授權核可、退回與要求修正、發布閘 | `tests/integration/test_stage6_approval_publication_api.py` |
| 中斷恢復 | `tests/integration/test_workflow_resume_sqlite.py` |
| completed／error 保護 | `tests/unit/test_workflow_runtime.py` |
| 稽核事件完整性 | `tests/unit/test_audit_events.py`、`tests/unit/test_workflow_runtime_audit.py`、`tests/integration/test_human_approval_audit_chain.py` |
| 核可內容綁定、未知不當成安全 | `tests/unit/test_publication_gate.py` |
| 兩個審核入口等價 | `dashboard/__tests__/workflowResumeApproval.test.js` |
| 交付憑證 | `dashboard/__tests__/artifactDelivery.test.js` |
| CLI 協定型別驗證 | `dashboard/__tests__/publicationGateParse.test.js` |

修改 dashboard 後，執行整合測試前先跑 `npm run rebuild:safe`；網頁服務執行中不要重建。
