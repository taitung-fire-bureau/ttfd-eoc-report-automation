# 退回修正的雙帳本保存協定

承辦人按下「標記需修正」時，系統要同時完成三件事：

1. 讓工作流的 checkpoint 前進
2. 在**報告帳本** `data/eoc.sqlite` 記下這一報「待訂正重產」
3. 在**稽核帳本**（只增不改、hash chain）記下誰、以什麼身分、基於什麼理由、把它從什麼狀態改成什麼狀態

本文說明這三件事的寫入順序，以及中斷後如何補帳。

---

## 協定：`intent` → `ledger_written` → `complete`

跨兩個 SQLite 檔沒有原子交易可用，所以用 outbox。`review_operations` 表
（`backend/services/db.py`）每次人工決策一列，**在 resume 之前**就寫下：

```
begin_operation()          → state='intent'          （resume 之前，無條件寫）
…runtime resume…                                      （checkpoint 前進）
record_decision_ledger()   → state='ledger_written'   （報告帳本四表，單一交易）
append_audit_event()       → state='complete'         （稽核事件，冪等）
```

沒走到 `complete` 的列就是**待補的證據**。用來分辨「按了但沒記完」與「沒按」。

實作在 `backend/services/review_persistence.py`。

### 四表寫了什麼（全部共用 `operation_id`）

| 表 | 內容 |
|---|---|
| `reports` | `human_decision='changes_requested'`、**`disposition='pending_correction'`**、`review_operation_id`、`completed_at` |
| `run_steps` | `human_review:changes_requested` 一步（不是 runtime 的 `resume:<node>`——單看那個分不出退回與不採用） |
| `action_log` | 完整理由（不截斷）、身分與角色、前後 runtime 狀態、thread／session／operation ID；`dedup_key=review_decision:<op>`（UNIQUE） |
| `run_alarms` | `alarm_type='correction_requested'`、`code='A6-CORRECTION'`、`severity='P3'`、detail 含「待訂正重產」與理由 |
| 稽核帳本 | 使用 `event_class=final_approval`，並帶 `operationId`／`disposition`／`operationDigest` |

`run_alarms` 只在 `pending_correction` 時寫——那是唯一有後續工作要做的處置。
alarm 是 append，**既有的 P1/P2 自動檢核警示不會被清掉，也不冒用它們的代碼**。

### 為什麼不看 `EOC_RUN_LEDGER`

比照 `report_store.record_cross_report_baseline` 與 `validate_numeric_report`：
「這個案子在等訂正重產」不是營運觀測資料，是案件本身的狀態。

### 冪等與內容指紋

冪等鍵是 `review_op:<operation_id>`，**外加 `operation_digest` 比對**。
撞到同一個 key 只代表「有人用過這個代號」，不代表寫進去的是同一個決策；
指紋不同一律 `ReviewOperationConflict`，不得默默視為已完成。

---

## 中斷怎麼補

```bash
python backend/scripts/reconcile_review_decisions.py --list
python backend/scripts/reconcile_review_decisions.py --operation-id OP-...
```

這支 CLI **只補帳本**：

- **不重跑 runtime resume**（那個決策在工作流上早就生效了，重跑等於套用兩次）
- **不批量重簽**（一次只處理一個指定的操作）
- **不覆蓋不同內容**（指紋不符 → exit 3）
