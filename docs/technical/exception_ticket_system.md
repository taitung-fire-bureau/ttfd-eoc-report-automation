# 異常 Ticket 系統與修復流程

> 程式入口：`backend/services/ticket_store.py`
> 異常代碼與四大類：`docs/technical/anomaly_taxonomy.md`
> 相關：`docs/technical/privacy_classification.md`（隱私分級）

---

## 1. 目的

- **紀錄**：Hard Gate 或 A6 介入後，留下「誰指派、誰修正、何時解除」的正式紀錄。
- **流程**：以固定的 5 個階段推動修復，不依賴口頭傳承。

操作紀錄只增不改，狀態變更由程式依規則推進，讓修復行為可稽核。

---

## 2. Ticket 結構

| 欄位 | 內容 | 必填 |
|---|---|---|
| `id` | `TKT-YYYYMMDD-XXXXXX`（與 evidence_id 風格一致）| 自動 |
| `source` | 觸發源 — hard_gate / a6_reject / a6_changes_requested / a6_modify / agent_b_redo / manual | ✅ |
| `status` | 5 階段 — open / in_progress / fixed / verified / closed | 自動 |
| `severity` | P1/P2/P3/P4（與 anomaly_taxonomy 一致） | ✅ |
| `class_` | A/B/C/D 四大類 | ✅ |
| `title` | 一行摘要 | ✅ |
| `description` | 完整描述 | ✅ |
| `run_id` | 對應 workflow run（可選） | – |
| `error_codes` | `["E001","E007"]` 等 | – |
| `evidence_ids` | 涉及的 evidence | – |
| `assignees` | 處理人 user_id list | – |
| `fix_actions` | append-only 操作紀錄 | 自動 |
| `created_at` / `updated_at` / `closed_at` | ISO8601 時間戳 | 自動 |

---

## 3. Status Flow（5 階段）

```
   open                   ← 自動建單時
     │
     │ assign / refetch / correct
     ▼
   in_progress           ← 已指派處理中
     │
     │ correct
     ▼
   fixed                  ← 已修正待驗證
     │
     │ verify
     ▼
   verified               ← 已驗證可解 gate
     │
     │ release_gate
     ▼
   closed                 ← 結案
```

### 3.1 FixAction 類型 → 狀態推進

`add_action(ticket_id, FixAction(action_type=...))` 會依下表自動推進 status：

| 當前 status | action_type | → 下一個 status |
|---|---|---|
| open | assign / refetch / correct | in_progress |
| in_progress | refetch | in_progress（保持，但記下動作） |
| in_progress | correct | fixed |
| in_progress | verify | verified |
| fixed | verify | verified |
| verified | release_gate | closed |
| 其他 | comment | 保持 |

非標準 action（如 comment）只記錄不推進 — 避免誤操作改變 status。

### 3.2 直接 transition

若需跳階段（如 reviewer 直接 close 過時 ticket），用 `store.transition(ticket_id, new_status, actor, reason)`：

- 自動補一筆 `comment` 動作說明狀態變更
- `closed` 自動設定 `closed_at`
- 未知 status 直接 raise ValueError

---

## 4. 自動建單時機（4 個 helper）

### 4.1 Hard Gate 觸發

```python
from backend.services.ticket_store import create_ticket_from_hard_gate

create_ticket_from_hard_gate(
    run_id=state["run_id"],
    active_errors=state["active_errors"],
)
```

- 從 unresolved errors 中取**最高 severity** 為主表
- error_codes 收齊全部 unresolved
- 已 resolved 的不算

### 4.2 A6 reject

```python
from backend.services.ticket_store import create_ticket_from_a6_reject

create_ticket_from_a6_reject(
    run_id=state["run_id"],
    reviewer_id="reviewer_chen",
    reason="撤離數據不一致",
)
```

預設 P2 / class_=D（輸出層）

### 4.3 A6 modify

```python
create_ticket_from_a6_modify(
    run_id=state["run_id"],
    reviewer_id="reviewer_lin",
    diff_summary="撤離 50→52 人",
)
```

預設 P3 / class_=D — 不阻擋流程但要記

### 4.4 Agent B redo 達上限

```python
create_ticket_from_agent_b_redo_exhausted(
    run_id=state["run_id"],
    retry_count=3,
    last_score=scorecard,
)
```

預設 P2 / class_=C（流程層）

---

## 5. 與 A6 的 opt-in 整合

`apply_human_decision(state, decision, reviewer_id=...)` 會依決定自動建立 ticket：

- 提供 `reviewer_id` 時：退回（rejected）與要求修正（changes_requested）自動建單
- 未提供 `reviewer_id`：不建單
- ticket 寫入失敗會記 warning，**但不阻擋** A6 決定本身

呼叫端（dashboard `hitl/review.js` / runtime）只要在已知 reviewer 身份時帶入 `reviewer_id` 即啟用。

---

## 6. 儲存格式

`dashboard/data/tickets.json`（與 `hitl-sessions.json` 同目錄）— gitignored，本地與 dashboard 環境各自管理。

整檔為 ticket 物件的 JSON 陣列，每次寫入都重寫整檔，適合小規模、低併發的使用情境。

---

## 7. 統計指標

管理後台的「穩定度 KPI」頁會彙整 ticket 資料：

| 指標 | 計算 | 用途 |
|---|---|---|
| 未結案比率 | open + in_progress / total | 待處理程度 |
| 平均修復時間 | mean(closed_at - created_at)，只計已結案 | 修復效率 |
| 類別分布 | 依 class_ A/B/C/D 計數 | 哪一類異常最多 |
| 來源分布 | 依 source 計數 | 各觸發源的比例 |
| 逾期件數 | 未結案且超過處理時限 | 需要優先處理的件數 |

處理時限預設為 P1＝2 小時、P2＝8 小時、P3＝48 小時、P4＝7 天。

---

## 8. 相關測試

- `tests/unit/test_ticket_store.py`
- `tests/unit/test_a6_ticket_hook.py`

---

## 9. 通知與操作介面

### 9.1 通知設定

- `backend/services/notifier.py` — env-driven 純函式
- **email**：SMTP，需設 `SMTP_HOST` + `NOTIFIER_EMAIL_TO`。**傳輸一律加密、不提供明文模式**：
  `SMTP_SECURITY=starttls`（預設，埠 587，連線後立即 STARTTLS）或 `SMTP_SECURITY=ssl`（埠 465，SMTPS）；
  兩者都驗證伺服器憑證。舊設定 `SMTP_STARTTLS=false` 已不再生效
- **Slack**：incoming webhook，需設 `SLACK_WEBHOOK_URL`
- **opt-in**：兩 channel 各自 `NOTIFIER_{EMAIL,SLACK}_ENABLED` 控制
- **min severity**：`NOTIFIER_MIN_SEVERITY=P2` 可跳過 P3/P4 噪音
- **失敗吞掉**：任一 channel 失敗只 log warning，不阻擋 ticket 流程
- **channel 獨立性**：email 失敗 → slack 仍會嘗試
- `TicketStore.create(notify=True/False)` 接通：預設 True（env 控制是否真送）
- **Slack 提及**：對高嚴重度 ticket 的 Slack 訊息加上提及，讓 P1（禁止生成）能通知到值班人員，而不只是貼到頻道。
  - `NOTIFIER_SLACK_MENTION`：提及字串（`<!channel>` / `<!here>` / `<@U123>` / `<!subteam^ID>`）
  - `NOTIFIER_SLACK_MENTION_MIN_SEVERITY`：觸發門檻（預設 `P1`）
  - 未設 `NOTIFIER_SLACK_MENTION` → 不加提及

### 9.2 操作介面

- `dashboard/lib/ticketStore.js` — JS reader/writer，與 Python `ticket_store.py` 共用 `dashboard/data/tickets.json`（檔案 schema 跨語言）
- `dashboard/pages/api/tickets/index.js` — GET list（admin/reviewer），支援 status/source/runId/classCode 過濾 + includeCounts
- `dashboard/pages/api/tickets/[id].js` — GET single + PATCH 新增 fix_action
- `dashboard/pages/tickets.js` — 兩欄佈局：左 tickets 列表（過濾+選取）/ 右 詳情（含 5 階段 timeline + 動作表單）
- Python 端與 JS 端讀寫同一份檔案，欄位格式一致
- 權限：admin / reviewer 可讀寫；editor 不可（403）
