# `reports` 欄位權責與合格基準

`reports` 同時保存三類資訊：產報結果、完成核准、工作流狀態。各欄位只能由指定的程式寫入。
實作在 `backend/services/report_store.py` 與 `backend/services/workflow_runtime.py`，
測試在 `tests/unit/test_baseline_integrity.py`。

## 欄位權責

| 欄位 | 誰可以寫 | 備註 |
|---|---|---|
| `human_decision = 'approved'` | **只有 `approve_report()`** | 與 `approved_at`／產物綁定在同一個 transaction |
| `human_decision` 其餘值 | `record_runtime_decision()` | `rejected`／`changes_requested`／`modified`／`pending`；收到 `approved` 一律 raise |
| `approved_at`／`approved_content_sha256`／`approved_version` | 只有 `approve_report()` | — |
| `validation_status`／`publication_blocked` | 只有 `validate_numeric_report()` | 檢核的結論不接受人工覆寫 |
| `status`／`completed_at`／分數 | runtime 與 pipeline | 觀測性欄位，寫失敗不擋流程 |

`upsert_report()` 這個低階寫入口仍然什麼都能寫——它是 store 層的通用 upsert。**正式流程不得直接用它寫 `approved`**，
一般決策請用 `record_runtime_decision()`。

## 合格基準的五個條件

`get_exact_approved_baseline()` 要求（缺一不可）：

```sql
human_decision = 'approved'
AND validation_status = 'passed'
AND publication_blocked = 0            -- NULL 不算通過
AND approved_at IS NOT NULL            -- 核准鏈真的走完
AND approved_content_sha256 IS NOT NULL -- 核可的是一份具體內容，不是一個 run_id
```

- `publication_blocked` 為 `NULL` 代表沒有跑過數值檢核，不視為通過。
- `approve_report(content=None)` 仍可核可（舊 CLI 相容），但沒有綁定內容，不能當下一報的比對基準。
- 有多筆符合時，依 `approved_at` 取最近核准的一筆。
