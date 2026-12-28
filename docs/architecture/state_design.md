# EOCState 欄位設計

> **對應程式碼**：`backend/graph/state.py`

---

## EOCState TypedDict 欄位定義

| 欄位 | 型別 | Reducer | 初始值 | 說明 |
|------|------|---------|--------|------|
| `run_id` | `str` | 覆蓋 | — | 本次執行 ID（RUN-YYYYMMDDHHMMSS-XXXXXX）|
| `trigger_type` | `str` | 覆蓋 | `"manual"` | `"manual"` / `"scheduled"` / `"human_review"` / `"hard_gate"` |
| `raw_evidence` | `Annotated[list, operator.add]` | **累加** | `[]` | A1/A2 並行寫入，reducer 合併 |
| `evidence_chunks` | `list` | 覆蓋 | `[]` | A4 向量嵌入結果，供 A5 RAG |
| `active_errors` | `Annotated[list, operator.add]` | **累加** | `[]` | 異常代碼記錄 |
| `hard_gate_triggered` | `Annotated[bool, or_reducer]` | **or** | `False` | 任一 P1/P2 → True |
| `previous_d_state` | `Optional[dict]` | 覆蓋 | `None` | 上一報次 D State（跨 run 傳遞）|
| `d_state_vector` | `Optional[dict]` | 覆蓋 | `None` | 本次 A4 D State |
| `diff_log` | `Annotated[list, operator.add]` | **累加** | `[]` | 跨報次差異記錄 |
| `degradation_report` | `Optional[dict]` | 覆蓋 | `None` | **第二路徑降級報告**（rejected/field_notes/fallback_used/reused_by_key） |
| `format_gate_passed` | `Optional[bool]` | 覆蓋 | `None` | Format Gate 通過旗標 |
| `format_gate_failures` | `list` | 覆蓋 | `[]` | Format Gate 失敗原因清單 |
| `draft_report` | `Optional[DraftReport]` | 覆蓋 | `None` | A5 生成草稿（含 model_version / generation_version_id） |
| `scorecard` | `Optional[AgentBScorecard]` | 覆蓋 | `None` | Agent B 四維度評分結果 |
| `retry_count` | `int` | 覆蓋 | `0` | A5 重寫次數（上限 3） |
| `human_review_required` | `bool` | 覆蓋 | `False` | Agent B 判定需人工介入 |
| `human_decision` | `Optional[str]` | 覆蓋 | `None` | A6 決定（`approved` / `rejected` / `changes_requested` / `pending`；`modified` 為相容舊資料保留）|
| `human_modified_report` | `Optional[str]` | 覆蓋 | `None` | A6 修改後內容 |
| `final_report_internal` | `Optional[str]` | 覆蓋 | `None` | Privacy Orchestrator 產出（L3 完整）|
| `final_report_external` | `Optional[str]` | 覆蓋 | `None` | Privacy Orchestrator 產出（L1 公開）|
| `privacy_classification` | `Optional[dict]` | 覆蓋 | `None` | **PII 偵測摘要**（overall_level / counts_by_kind / spans_total） |
| `report_seq` | `Optional[int]` | 覆蓋 | `None` | **本次報告序號**（早期報邏輯用，seq ≤ 3 之 CRITICAL 缺漏轉 field_notes）|
| `emergency_response_level` | `Optional[str]` | 覆蓋 | `None` | **應變等級**（`"level_1"` / `"level_2"` / `"standdown"`；連動 report_scheduler 頻率）|
| `report_time` | `Optional[str]` | 覆蓋 | `None` | 報告發布時間（ISO 8601）|

### 子結構

**EvidenceMetadata**：`data_valid_until: str` — 資料失效時刻 ISO 8601（CWA 10min / Fire 3hr / Diff 24hr）

**DraftReport**（TypedDict, total=False）：
- `model_version: str` — LLM 模型識別碼（如 `"gemini-2.5-flash"`）
- `generation_version_id: str` — 格式 `GEN-<run_id>-<retry>-<sha8>`

**ActiveError**：`class_: str` — 4 大類（`"A"`/`"B"`/`"C"`/`"D"`）

---

## 並行衝突欄位（A1 + A2 同時執行）

A1 和 A2 從 START 並行啟動，以下欄位都有寫入，**必須使用 Annotated reducer**：

```python
raw_evidence:        Annotated[List[EvidenceMetadata], operator.add]
active_errors:       Annotated[List[ActiveError], operator.add]
hard_gate_triggered: Annotated[bool, lambda a, b: bool(a) or bool(b)]
```

---

## Evidence ID 格式

```
EVD-YYYYMMDD-{SOURCE}-NNN
```

| source_type | SOURCE | Agent |
|-------------|--------|-------|
| CWA_API | CWA | A1 |
| Fire_Dept_Scraper | FIRE | A2 |
| Diff_Log | DIFF | A4 |

---

## 三種時間定義

| 時間 | 說明 | 來源 |
|------|------|------|
| `observation_time` | 資料觀測的實際時間 | API / 看板的原始時間戳 |
| `collection_time` | Agent 執行採集的時間 | `now_taipei()` |
| `report_time` | 報告正式發布時間 | A6 人工簽核完成後記錄 |

**規則**：`observation_time ≤ collection_time`，否則觸發 E003。

---

## 相關文件

- `docs/architecture/pipeline_flow.md`：資料流向
- `docs/architecture/module_dependency.md`：模組分層
