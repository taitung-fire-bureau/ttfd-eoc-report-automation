# Pipeline 主流程圖

> 主流程以 `backend/graph/workflow.py` 實際組裝的節點與路由為準。文件與程式描述不一致時，以程式為準。

---

## 0. 判讀依據

| 判讀情境 | 優先依據 |
|---|---|
| 主流程有哪些節點與分支 | `backend/graph/workflow.py` |
| 首頁產報實際執行哪些步驟 | `backend/scripts/run_pipeline.py`、`dashboard/pages/api/run-pipeline.js` |
| 各治理能力的實作位置 | `backend/services/*` 與對應技術文件 |
| Agent B 通過後為何仍需人工審核 | [ADR-0001](adr/0001-agent-b-pass-requires-a6.md) |

---

## 1. 主流程（LangGraph）

下圖只呈現 `backend/graph/workflow.py` 目前真正接在 LangGraph 主線上的節點與路由。Rate Limit、Schema Drift、Ticket、Notifier、Privacy、SLA 等治理能力若存在於 agent 內部、API 層或旁路服務，會在後續章節另外標註，不在此圖畫成必經節點。

```mermaid
flowchart TD
    START([START]) --> A1["A1 CWA Agent"]
    START --> A2["A2 Fire Dept Scraper"]

    A1 --> A3["A3 Anomaly Auditor"]
    A2 --> A3

    A3 -->|"hard_gate_triggered = true"| HARDGATE["Hard Gate<br/>interrupt()"]
    A3 -->|"otherwise"| A4["A4 Context Manager"]

    HARDGATE -->|"approved"| A4
    HARDGATE -->|"rejected / other"| END_REJ([END])

    A4 --> FORMAT["Format Validation Gate"]
    FORMAT -->|"format_gate_passed = true"| A5["A5 Drafting Specialist"]
    FORMAT -->|"failed"| HARDGATE

    A5 --> VALUEGATE["Value Source Gate"]
    VALUEGATE --> AGENTB["Agent B Scorer"]
    AGENTB -->|"scorecard.redo_flag = true"| A5
    AGENTB -->|"human_review_required = true"| A6["A6 Human Coordinator"]
    AGENTB -->|"pass / otherwise<br/>ADR-0001"| A6

    A6 -->|"human_review_required = true"| A6
    A6 -->|"resolved"| END_OK
```

### 1.1 目前主流程的重要判讀

| 節點/能力 | 目前狀態 | 判讀 |
|---|---|---|
| Hard Gate approved | 已接入 | 通過後直接回到 A4，不會重跑 A3。 |
| Agent B pass | 已接入 | 依 ADR-0001，仍需進 A6 人工覆核。 |
| A6 | 已接入 | Agent B 通過、需人工覆核、或重試上限等正式簽核情境都會進入。 |
| Privacy | 服務存在 | 未作為 `workflow.py` 的 graph node；主要由 decision service/A6 決策路徑套用。 |
| Ticket/Notifier/SLA | 服務存在 | 屬於旁路治理能力，不是 `workflow.py` 的必經節點。 |

### 1.2 首頁產報路徑

首頁「執行採集流程」或「產生處置報告」走 `dashboard/pages/api/run-pipeline.js` → `backend/scripts/run_pipeline.py`，依序執行：

```text
A3 → A4 → Format Gate → A5 → 數值來源檢核 → Agent B
```

這條路徑遇到 Hard Gate 等級的異常時不會中斷，仍會產出草稿供承辦人檢視，並以 `hardGateTriggered` 回傳警示。
P1／P2 異常會使 `publicationAllowed=false`，在 A6 審核時禁止核准與發布。
各操作入口的差異見 [`20260830_pipeline_paths_map.md`](../technical/20260830_pipeline_paths_map.md)。

---

## 2. 治理能力全景

下圖呈現流程與各項治理服務的關係。虛線或旁路節點代表治理服務，不一定接在 `workflow.py` 主流程；接入位置見第 2.1 節。

```mermaid
flowchart TD
    START(["🚨 系統啟動<br/>by report_scheduler"]) --> RATE_LIMIT

    subgraph RATE_LIMIT ["🛡️ 採集前限流"]
        RL["rate_limiter.acquire<br/>(ttfd_board)"]
    end

    RATE_LIMIT --> PARALLEL

    subgraph PARALLEL ["📥 並行資料採集（A1 / A2）"]
        A1["A1: CWA Agent<br/>雨量 + 風速"]
        A2["A2: TTFD Scraper<br/>消防局看板"]
    end

    PARALLEL --> SCHEMA_DRIFT
    subgraph SCHEMA_DRIFT ["🔍 Schema Drift 偵測（E007）"]
        SD["schema_drift.detect_drift<br/>比對 CWA_RAINFALL / CWA_WEATHER / TTFD"]
    end

    SCHEMA_DRIFT --> EVIDENCE["📦 Evidence Layer<br/>SHA-256 + 雙時間戳<br/>+ data_valid_until"]
    EVIDENCE --> A3["A3: Anomaly Auditor<br/>E001-E007 + 物理極限<br/>+ Sliding Window 斜率"]

    A3 -->|"✅ 通過"| A4
    A3 -->|"❌ P1/P2 異常"| HARDGATE

    subgraph HARDGATE ["🚫 Hard Gate"]
        HG["graph/runtime_hard_gate<br/>interrupt() + sqlite checkpoint"]
        HG --> A6HG["A6 Human Coordinator<br/>異常確認"]
        A6HG -->|"approved（目前 workflow.py: A4）"| A4
        A6HG -->|"rejected"| END_REJ([END])
        HG -.->|"P1/P2 觸發"| TICKET_HG[("📋 Ticket 建單<br/>create_from_hard_gate")]
    end

    subgraph A4 ["A4: Context Manager（orchestrator）"]
        A4_EXT["d_state_extractor<br/>extract_d_state"]
        A4_DIFF["diff_log_builder<br/>compute_diff_log"]
        A4_DEG["第二路徑 degradation<br/>+ 早期報邏輯 + by-key reuse"]
        A4_EXT --> A4_DIFF
        A4_DIFF --> A4_DEG
    end

    A4 --> FMT_GATE
    subgraph FMT_GATE ["📐 Format Validation Gate"]
        FG["format_validation_gate<br/>必填章節 + 引用標註<br/>+ 禁用詞（rules_library 50 條）"]
    end

    FMT_GATE -->|"✅ 通過"| RAG
    FMT_GATE -->|"❌ 缺章節 / 禁用詞"| HARDGATE

    RAG["🔍 Evidence 語義檢索<br/>FAISS + Metadata"]
    RAG --> A5["A5: Drafting Specialist<br/>LLM 生成草稿<br/>+ model_version + generation_version_id"]
    A5 --> AGENT_B

    subgraph AGENT_B ["Agent B: 四維度評分"]
        SCORE["Faithfulness 0.70 / Context 0.65 /<br/>Relevancy 0.60 / Coherence 0.60<br/>加權閾值 0.85"]
    end

    AGENT_B -->|"≥ 0.85<br/>全 PER_DIM 通過<br/>ADR-0001：正式送出前 A6"| A6_REVIEW
    AGENT_B -->|"< 0.85<br/>≤ 3 次"| A5
    AGENT_B -->|"3 次未達標"| A6_REVIEW
    AGENT_B -.->|"redo 達上限"| TICKET_AB[("📋 Ticket 建單<br/>create_from_agent_b_redo")]

    subgraph A6_REVIEW ["A6 Human Coordinator（runtime-only）"]
        A6["interrupt() + sqlite checkpoint<br/>reviewer 決策：核准 / 退回 / 要求修正"]
        A6 -.->|"退回 / 要求修正"| TICKET_A6[("📋 Ticket 建單<br/>create_from_a6_*")]
    end

    A6_REVIEW -->|"approved"| PRIVACY
    A6_REVIEW -->|"rejected / changes_requested"| END_REJ

    subgraph PRIVACY ["🔒 Privacy Orchestrator"]
        PR["privacy_classifier:<br/>8 類 PII + jieba NER + ±20 字 health context<br/>+ coreference rule-based rerank"]
        PR --> FINAL_INT["final_report_internal<br/>(L3 SENSITIVE)"]
        PR --> FINAL_EXT["final_report_external<br/>(L1 PUBLIC)"]
    end

    PRIVACY --> END_PUB([符合發布條件後可發布]):::end_node

    %% 通知系統 — ticket 建立後非阻塞觸發
    TICKET_HG -.-> NOTIFIER([📨 Notifier<br/>email + Slack<br/>min_severity 過濾])
    TICKET_AB -.-> NOTIFIER
    TICKET_A6 -.-> NOTIFIER

    %% SLA 監控
    TICKET_HG -.-> SLA[("⏰ SLA 監控<br/>P1=2h/P2=8h/<br/>P3=48h/P4=7d")]

    classDef end_node fill:#9f9,stroke:#0a0,stroke-width:2px
    classDef ticket fill:#fef3c7,stroke:#d97706,stroke-width:2px
    class TICKET_HG,TICKET_AB,TICKET_A6,SLA ticket
```

---

### 2.1 各項能力的接入位置

| 能力 | 是否接入 `workflow.py` 主線 | 目前實作位置 | 備註 |
|---|---:|---|---|
| A1/A2/A3/A4/Format Gate/A5/Value Source Gate/Agent B/A6 | 是 | `backend/graph/workflow.py` | LangGraph 主流程。 |
| Rate Limit | 否 | `backend/agents/a2_fire_dept_scraper.py` / `backend/services/rate_limiter.py` | 屬於 A2 內部採集保護，不是 graph node。 |
| Schema Drift | 否 | `backend/agents/a1_cwa_agent.py`、`backend/agents/a2_fire_dept_scraper.py` / `backend/services/schema_drift.py` | 屬於採集 agent 內部偵測。 |
| Evidence TTL / hash | 否 | `backend/models/evidence.py` 等 | evidence 模型能力，不是 graph node。 |
| Ticket / Notifier / SLA | 否 | `backend/services/ticket_store.py`、`backend/services/notifier.py`、dashboard tickets | 旁路治理與後台追蹤能力。 |
| Privacy | 否 | `backend/services/privacy_orchestrator.py`、`backend/services/decision_service.py` | A6/decision 路徑可套用，尚非 graph node。 |

---

## 3. Gate 序列（依執行順序）

各 Gate 依下表順序執行：

| # | Gate | 程式 | 攔截 | 不通過行為 |
|---|---|---|---|---|
| 0 | Rate Limit | `services/rate_limiter` | A2 burst | A2 內部保護，不是 LangGraph 節點 |
| 1 | Schema Drift | `services/schema_drift` | E007 | A1/A2 內部偵測，可能轉為異常訊號 |
| 2 | A3 Anomaly | `agents/a3_anomaly_auditor` | E001-E005 | P1/P2 → Hard Gate |
| 3 | Hard Gate | `backend/graph/workflow.py` / `graph/runtime_hard_gate` | unresolved P1/P2 | interrupt；approved → A4，rejected → END |
| 4 | Format Gate | `agents/format_validation_gate` | 禁用詞 / 章節 / 引用 | 拒絕 → Hard Gate |
| 5 | Value Source | `agents/value_source_gate` | E016 | 首頁產報路徑禁止發布，草稿仍可檢視 |
| 6 | Agent B | `agents/agent_b_scorer` | 四維度 + 0.85 | redo（max 3） → A5；通過 → A6 |
| 7 | A6 Human | `agents/a6_human_coordinator` | reviewer 決策 | resolved → END |
| 8 | Privacy | `services/privacy_orchestrator` | L3 PII | 核准時套用；不是 LangGraph 節點 |

---

## 4. 第二路徑 degradation（A4 內部）

```mermaid
flowchart LR
    EV["raw_evidence"] --> FT["FIELD_TIERS 分級<br/>CRITICAL / IMPORTANT / SECONDARY"]
    PREV["previous_d_state"] --> DELTA["compute_previous_delta_hours<br/>(依 obs_time 計算)"]
    FT --> DEGRADE["build_degraded_payload<br/>(報告序 ≤ 3 → field_notes)"]
    DELTA --> DEGRADE
    DEGRADE --> BY_KEY["degrade_by_key<br/>wind_speed by-station reuse"]
    BY_KEY --> REPORT["DegradationReport<br/>{rejected, field_notes,<br/>fallback_used, reused_by_key}"]
```

---

## 5. 連動的橫切關注（cross-cutting）

```mermaid
flowchart LR
    subgraph CROSS ["⚙️ 橫切關注 / 共用服務"]
        SHARED_CONST["config/shared_constants.json<br/>SLA / STATUS / FIX_ACTION<br/>(Python + JS 共讀)"]
        UTILS["utils/<br/>time_utils + hash_utils"]
        TICKET["services/ticket_store<br/>+ notifier"]
        KPI["dashboard/lib/kpiAggregator<br/>觀測指標"]
    end

    PIPELINE[各 Agent / Gate] -.->|"異常 / 失敗"| TICKET
    PIPELINE -.->|"完成"| KPI
    PIPELINE -.->|"時間 / hash"| UTILS
    TICKET -.->|"SLA / status"| SHARED_CONST
```

---

## 6. 相關文件

| 文件 | 對應段落 |
|---|---|
| `docs/architecture/module_dependency.md` | 模組依賴與分層 |
| `docs/technical/anomaly_taxonomy.md` | 異常代碼與 4 大類 |
| `docs/technical/agent_b_judgment_rules.md` | Agent B 評分規則與各節點門檻 |
| `docs/technical/privacy_classification.md` | Privacy 分級規則 |
| `docs/technical/exception_ticket_system.md` | Ticket 5 階段 |
| `docs/technical/auto_generation_policy.md` | report_scheduler 觸發 |
| `docs/architecture/adr/0001-agent-b-pass-requires-a6.md` | Agent B 通過後仍需 A6 的正式決策 |

---

## 7. 常見術語白話說明

| 術語 | 白話意思 |
|---|---|
| Pipeline | 一連串固定順序的工作流程，就像報告產製的生產線。 |
| LangGraph | 用來定義 AI/程式節點如何一步步執行、在哪裡分岔、何時暫停的工具。 |
| workflow.py | 目前後端主流程的程式檔；本文件第 1 節依它整理。 |
| Agent | 負責某一項工作的程式角色，例如抓氣象資料、檢查異常、草擬報告。 |
| Gate | 關卡。資料或報告必須通過檢查，才能進入下一步。 |
| Hard Gate | 嚴格關卡。遇到重大異常時，流程暫停，必須人工確認。 |
| A6 Human Coordinator | 人工覆核節點，由審核人員核准、退回或要求修正。 |
| Agent B | 報告品質評分節點，檢查內容是否有依據、是否完整、語氣是否合適、前後是否一致。 |
| Privacy | 去識別化處理，將內部報告轉成可對外公開的版本。 |
| Ticket | 異常追蹤單，用來記錄問題、負責人、處理狀態與期限。 |
| SLA | 服務處理期限，例如 P1 問題 2 小時內要處理。 |
