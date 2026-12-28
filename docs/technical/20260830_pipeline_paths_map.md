# 產報流程地圖：三條實際路徑與一張完整流程圖

> 目的：說明「哪個按鈕 → 哪支程式 → 走到哪裡」。
> 詳細的檢核清單與已知限制見 `fixed_rules_vs_ai_hints.md`。

## 一句話

系統有三套會實際執行的流程，外加一張目前只有測試會執行的完整流程圖。它們彼此獨立、互不呼叫。

## 總覽表

| | 觸發它的動作 | 程式入口 | 會跑數值檢核嗎 | 能不能真的暫停等人 |
|---|---|---|:-:|:-:|
| **路徑乙** | 首頁「執行採集流程」或「產生處置報告」按鈕 | `backend/scripts/run_pipeline.py` | ✅ 會 | ❌ 沒有暫停機制，用 `publicationAllowed=false` + 前端擋核准代替 |
| **路徑甲** | A6 審核畫面送出決策 | `backend/services/workflow_runtime.py`（`/api/workflow/start`、`/api/hitl/review`） | ❌ 不會，這是審核階段，草稿已經產出 | ✅ 有 `interrupt()`，但編譯的是極小子圖，不含 A3/A5/Agent B |
| **看板 DB 回溯產報** | 首頁選歷史事件＋報次，直接產報 | `backend/scripts/board_query.py` → `board_replay_generate.py` | ❌ 完全不會，純資料庫統計套範本，不經 AI | 不適用（沒有 AI 判斷步驟） |
| **完整圖**（⚠ 不是「路徑甲」） | **沒有任何前端動作會執行到** | `backend/graph/workflow.py` `build_graph()` | ✅ 圖上有節點，但沒有前端會跑 | ✅ 有 `hard_gate` 節點，但只有 pytest 在跑這張圖 |

## 逐條說明

### 路徑乙 —— 正式產報

首頁主按鈕（`dashboard/components/PipelineHomeTemplate.js`，`runFullPipeline`）→
`/api/run-pipeline`（`dashboard/pages/api/run-pipeline.js`）→
`backend/scripts/run_pipeline.py`。

流程（依序直接呼叫，不是流程圖）：

```
A1 氣象採集 → A2 看板採集 → A3 異常稽核（含跨報比對）
   → A4 情境 → Format Gate → A5 起草
   → value_source_gate 數值來源檢核
   → numeric_validation 跨報/表內公式檢核
   → Agent B 評分 → 產出報告 → 自動建立 A6 審核卡
```

**沒有暫停機制**——這條不是 LangGraph 圖，沒有「節點」概念。阻擋方式是回傳
`publicationAllowed=false`，由前端／`review.js` 擋住核准按鈕（見
`dashboard/lib/reviewGuards.js` 的守門）。

**首頁「正式資料」／「模擬資料」兩顆按鈕都走這條**，差別只在餵進去的資料來源
（`/api/data` 真打 CWA／看板 DB；`/api/data-mock` 讀本機 demo fixture）。

### 路徑甲 —— A6 審核執行時

觸發：路徑乙跑完自動建立審核卡；承辦人在 A6 畫面送出審核決策時走這條。

程式：`/api/hitl/sessions`（建立）、`/api/hitl/review`（送出決策）→
`workflow_start.py` / `workflow_resume.py` → `backend/services/workflow_runtime.py`。

`workflow_runtime.py` 編譯的**不是**完整圖，是 `backend/graph/runtime_hard_gate.py`
的極小子圖：

```
START → hard_gate（interrupt 節點） → a4_context_manager（空殼 stub） → END
```

或（審核類型是 `human_review` 時）：

```
START → a6_human_coordinator → END
```

**不含 A3／Format Gate／A5／Agent B／value_source_gate**——這條只負責「把承辦人的
決定套用上去」，不會重新產草稿、不會重跑任何檢核。人工修改版（`modified`）由
`backend/services/decision_service.py` 獨立拒絕。

### 看板 DB 回溯產報 —— 純統計，無 AI

觸發：首頁選一個歷史事件與報次，直接產報。

程式：`/api/board/generate` → `board_query.py` → `board_replay_generate.py`：
讀 41 張看板結構表 → 套範本 A → 直接輸出 md + docx。**中間沒有 AI，也沒有數值
檢核**，一律以未核可草稿輸出。

### 完整圖 —— 目前只有測試會執行

`backend/graph/workflow.py` 的 `build_graph()`：

```
A1 ─┐
    ├→ A3 ─(嚴重異常?)→ hard_gate ←【真的能暫停等人】
A2 ─┘        └─→ A4 → Format Gate ─(過?)→ A5
                                      └─→ hard_gate
             A5 → value_source_gate → Agent B → A6 → END
```

**目前只有 `pytest` 在跑這張圖**（`tests/integration/test_pipeline_e2e.py`、
`tests/integration/test_value_source_gate_pipeline.py`）。它以
`interrupt()` 暫停流程，沒有前端按鈕會執行到它。

⚠ **這張圖不等於「路徑甲」。**
