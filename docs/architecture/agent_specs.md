# Agent 職責規格表

> 程式：`backend/agents/`、`backend/services/`

---

## Agent / Gate 一覽（流程順序）

| # | 元件 | 類型 | 職責 | 程式檔 |
|---|---|---|---|---|
| 1 | **A1 CWA Data Agent** | agent | 調 CWA API 取雨量 + 風速；E001-E007 異常處理 | `agents/a1_cwa_agent.py` |
| 2 | **A2 Fire Dept Scraper** | agent | 爬 TTFD 看板（前置 rate_limiter）；E001-E007 | `agents/a2_fire_dept_scraper.py` |
| 3 | **A3 Anomaly Auditor** | agent | 異常稽核 — Pydantic + 物理極限 + sliding window 斜率；觸發 Hard Gate | `agents/a3_anomaly_auditor.py` |
| 4 | **Hard Gate** | sub-graph | P1/P2 未排除 → interrupt + sqlite checkpoint；A6 確認後 resume | `graph/runtime_hard_gate.py` |
| 5 | **A4 Context Manager** | agent（orchestrator） | 編排 d_state_extractor / diff_log_builder / degradation（第二路徑）/ 可選 postgres 持久化 | `agents/a4_context_manager.py` |
| 6 | **Format Validation Gate** | agent | 必填章節 + 引用標註 + 禁用詞檢查（rules_library 50 條）；失敗 → Hard Gate | `agents/format_validation_gate.py` |
| 7 | **A5 Drafting Specialist** | agent | LLM 生成草稿；加 `model_version` + `generation_version_id`| `agents/a5_drafting_specialist.py` |
| 8 | **Value Source Gate** | agent | 逐一核對草稿數值的來源；缺來源記 E016 | `agents/value_source_gate.py` |
| 9 | **Agent B Scorer** | agent | 四維度評分 + 加權 0.85 + 單項門檻；redo（max 3）| `agents/agent_b_scorer.py` |
| 10 | **A6 Human Coordinator** | agent | reviewer 決策 interrupt（核准／退回／要求修正）；自動建單；後置 privacy_orchestrator | `agents/a6_human_coordinator.py` |
| 11 | **Privacy Orchestrator** | service | 從 internal 版產出 external 版（L1 公開）；8 類 PII + 姓名偵測 + 指代判斷 | `services/privacy_orchestrator.py` |

---

## Agent 輸入輸出對照

| Agent / Gate | 讀取 EOCState | 寫入 EOCState |
|---|---|---|
| A1 | `run_id`, `trigger_type` | `raw_evidence`（累加）, `active_errors`（含 E007 schema drift）|
| A2 | `run_id`, `trigger_type` | `raw_evidence`（累加）, `active_errors`（含 E007）|
| A3 | `raw_evidence` | `active_errors`（含 class_ 四大類）, `hard_gate_triggered` |
| Hard Gate | `active_errors`, `hard_gate_triggered` | `hard_gate_triggered`（解除）, `human_decision` |
| A4 | `raw_evidence`, `previous_d_state`, `report_seq` | `d_state_vector`, `diff_log`, `evidence_chunks`, **`degradation_report`** |
| Format Gate | `draft_report`, `evidence_chunks` | `format_gate_passed`, `format_gate_failures` |
| A5 | `evidence_chunks`, `d_state_vector`, `diff_log`, `scorecard` | `draft_report`（含 `model_version` + `generation_version_id`）|
| Agent B | `draft_report`, `evidence_chunks` | `scorecard`, `retry_count`, `human_review_required` |
| A6 | `draft_report`, `scorecard` | `human_decision`, `human_modified_report`, `final_report_*`, `privacy_classification` |
| Privacy Orchestrator | `draft_report` / `human_modified_report` | `final_report_internal`, `final_report_external`, `privacy_classification` |

---

## Agent B 四維度評分

| 維度 | 權重 | 單項門檻 | 說明 |
|---|---|---|---|
| `faithfulness` | 40% | **≥ 0.70** | 報告對 Evidence 的忠實度 |
| `context_recall` | 25% | **≥ 0.65** | 資料覆蓋完整度 |
| `answer_relevancy` | 20% | **≥ 0.60** | 用語 / 格式相關性 |
| `coherence` | 15% | **≥ 0.60** | 邏輯連貫性 |

四個維度都由語言模型評分，禁用詞扣分由固定規則計算。

**通過條件**：加權總分 ≥ 0.85，且四個維度都達單項門檻。

**退回機制**：不足 → A5 重寫（max 3 次）；仍不足 → A6 人工處理。評分通過後同樣要經 A6 人工簽核。

詳見 `docs/technical/agent_b_judgment_rules.md`。

---

## Privacy Orchestrator

從 internal 版報告產出 external 版（去識別化）：

| Level | 內容 | 對外可見 | redact 動作 |
|---|---|---|---|
| L1_PUBLIC | 鄉鎮 / 災情類型 / 區間人數 | ✅ | 保留 |
| L2_INTERNAL | reviewer email / 鄰別 | ❌ | 替換為 placeholder |
| L3_SENSITIVE | 身分證 / 電話 / 車牌 / 健保 / 詳細地址 / 姓名 / 傷亡含年齡 | ❌ | 替換為 ○○○ |

偵測方式包含 PII 固定規則、中文姓名偵測、健保號前後文判斷，以及跨句指代判斷。

詳見 `docs/technical/privacy_classification.md`。

---

## 層次隔離規則

```
scripts/   ← CLI 入口
graph/     ← 流程組裝（含 runtime_hard_gate sub-graph）
agents/    ← LangGraph 節點（A1-A6 + Agent B + Format Gate）
services/  ← 純函式服務（含 privacy/ 子套件）
models/    ← Pydantic schema
isa/       ← 原子積木（primitives）
utils/     ← 通用工具（time / hash）— 最底層
config/    ← settings + agent_rules.yaml + shared_constants.json
```

**依賴規則**：
- 高層可 import 低層；反之禁止
- 同層之間：services 互相 import OK（少量、有目的）；agents 互相**不可** import（除 base.py 契約）
- 詳見 `docs/architecture/module_dependency.md` §2

---

## 與其他文件交叉索引

| 文件 | 對應 |
|---|---|
| `docs/architecture/pipeline_flow.md` | 資料流向圖 |
| `docs/architecture/module_dependency.md` | 模組依賴規則 |
| `docs/architecture/state_design.md` | EOCState 欄位詳列 |
| `docs/technical/anomaly_taxonomy.md` | E001–E017 + 4 大類 |
| `docs/technical/agent_b_judgment_rules.md` | Agent B 評分規則與門檻 |
| `docs/technical/privacy_classification.md` | Privacy 分級規則 |
| `docs/technical/exception_ticket_system.md` | A6 / Hard Gate / Agent B 自動建單 |
