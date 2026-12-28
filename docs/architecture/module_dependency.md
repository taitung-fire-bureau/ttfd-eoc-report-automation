# 模組依賴與分層架構

> 本文件說明程式檔的位置與依賴方向；資料流向見 [pipeline_flow.md](pipeline_flow.md)。

---

## 1. 後端 7 層分層

```mermaid
flowchart TB
    subgraph SCRIPTS ["📜 scripts/（CLI 入口）"]
        S1["workflow_start.py"]
        S2["workflow_resume.py"]
        S3["workflow_status.py"]
        S4["backtest.py"]
        S5["demo.py（CLI 薄殼）"]
    end

    subgraph GRAPH ["🕸️ graph/（流程組裝層）"]
        G1["workflow.py（主圖）"]
        G2["state.py（EOCState TypedDict）"]
        G3["checkpointer.py（sqlite/postgres factory）"]
        G4["runtime_hard_gate.py（Hard Gate sub-graph）"]
    end

    subgraph AGENTS ["🤖 agents/（LangGraph 節點）"]
        A1["a1_cwa_agent"]
        A2["a2_fire_dept_scraper"]
        A3["a3_anomaly_auditor"]
        A4["a4_context_manager（orchestrator）"]
        A5["a5_drafting_specialist"]
        A6["a6_human_coordinator"]
        AB["agent_b_scorer"]
        FG["format_validation_gate"]
        BASE["base.py（BaseAgent 契約）"]
    end

    subgraph SERVICES ["⚙️ services/（純函式服務）"]
        SV1["degradation"]
        SV2["rules_library"]
        SV3["schema_drift"]
        SV4["rate_limiter"]
        SV5["report_scheduler"]
        SV6["coreference"]
        SV7["ticket_store"]
        SV8["notifier"]
        SV9["workflow_runtime"]
        SV10["demo_runner"]
        SV11["privacy_orchestrator"]
        SV12["d_state_extractor"]
        SV13["diff_log_builder"]
        SV14["d_state_postgres"]
        SV15["runtime_persistence"]
        SV_P["privacy/<br/>(types/regexes/ner/<br/>detector/redact)"]
    end

    subgraph MODELS ["📐 models/（Pydantic schema）"]
        M1["evidence.py（EvidenceRecord）"]
        M2["report.py"]
    end

    subgraph ISA ["🧱 isa/（原子積木）"]
        I1["primitives.py（now/sha256/error）"]
    end

    subgraph UTILS ["🔧 utils/（通用工具）"]
        U1["time_utils（TZ_TAIPEI/ISO）"]
        U2["hash_utils（SHA-256）"]
    end

    subgraph CONFIG ["⚙️ config/"]
        C1["settings.py"]
        C2["agent_rules.yaml"]
        C3["shared_constants.json（跨語言）"]
    end

    %% 依賴方向（單向，由上而下）
    SCRIPTS --> GRAPH
    SCRIPTS --> SERVICES
    GRAPH --> AGENTS
    GRAPH --> SERVICES
    AGENTS --> SERVICES
    AGENTS --> MODELS
    AGENTS --> ISA
    SERVICES --> MODELS
    SERVICES --> ISA
    SERVICES --> UTILS
    ISA --> UTILS
    AGENTS --> UTILS
    AGENTS --> CONFIG
    SERVICES --> CONFIG
    MODELS --> UTILS

    %% sub-package 關係
    SV_P -.->|"sub-package"| SERVICES
```

---

## 2. 跨層依賴規則（必須遵守）

| 從 → 到 | 允許 | 範例 |
|---|---|---|
| scripts → graph / services | ✅ | `workflow_start.py` 呼叫 `workflow_runtime` |
| graph → agents | ✅ | `workflow.py` 組裝各個 agent |
| graph → services | ✅ | `runtime_hard_gate` import a6 + workflow_runtime |
| agents → services | ✅ | `a4_context_manager` 用 d_state_extractor 等 |
| agents → models / isa / utils | ✅ | `a1_cwa_agent` 用 EvidenceRecord |
| services → models / isa / utils | ✅ | `ticket_store` 用 utils.time_utils |
| **services → agents** | ❌ 禁止 | A6 決策邏輯放在 `services/decision_service.py`，供兩層共用 |
| services / utils → graph | ❌ 禁止 | （會循環）|
| utils → 任何專案內模組 | ❌ 禁止（utils 是最底層） | – |
| isa → utils | ✅ | primitives re-export time/hash |

---

## 3. 主要服務模組

```mermaid
flowchart TB
    subgraph CORE_SERVICES ["核心純函式服務"]
        SV_A["degradation<br/>第二路徑"]
        SV_B["rules_library<br/>禁用詞 / STT"]
        SV_C["schema_drift<br/>E007 偵測"]
        SV_D["rate_limiter<br/>A2 限流"]
        SV_E["report_scheduler<br/>等級頻率"]
        SV_F["coreference<br/>跨句指代"]
        SV_G["ticket_store<br/>5 階段 lifecycle"]
        SV_H["notifier<br/>email + Slack"]
        SV_I["demo_runner<br/>展示用 CLI"]
        SV_J["privacy_orchestrator<br/>final 雙版本"]
    end

    subgraph EXTRACTED ["流程支援服務"]
        EX_A["d_state_extractor"]
        EX_B["diff_log_builder"]
        EX_C["d_state_postgres<br/>(feature flag)"]
        EX_D["runtime_persistence<br/>(workflow-runs JSON)"]
        EX_E["workflow_runtime<br/>(主 API 薄殼)"]
        EX_F["decision_service<br/>(A6 決策套用)"]
    end

    subgraph SUBPKG ["privacy/ 子套件（5 子模組）"]
        SP_A["types"]
        SP_B["regexes"]
        SP_C["ner"]
        SP_D["detector"]
        SP_E["redact"]
        SP_A --> SP_B
        SP_A --> SP_C
        SP_B --> SP_D
        SP_C --> SP_D
        SP_D --> SP_E
    end

    %% 服務間關係
    SV_F -.->|"用"| SV_J
    SV_G -.->|"建單時 notify=True 觸發"| SV_H
    EX_A -.->|"用 FIELD_TIERS"| SV_A
    EX_B -.->|"embedding"| SV_J
```

---

## 4. Dashboard 分層

```mermaid
flowchart TB
    subgraph PAGES ["📄 pages/（Next.js 頁面）"]
        P1["index.js（首頁）"]
        P2["history.js"]
        P3["admin.js"]
        P4["tickets.js"]
        P5["login.js"]
    end

    subgraph API ["🔌 api/（API routes）"]
        API1["api/data + data-mock"]
        API2["api/hitl/{sessions,review}"]
        API3["api/tickets/{index,[id]}"]
        API4["api/users / kpi / audit-log<br/>workflow / snapshot ..."]
    end

    subgraph COMPONENTS ["🧩 components/"]
        CO1["PipelineHomeTemplate"]
        CO2["admin/<br/>(UsersTab/ActionLogsTab/<br/>ReviewsTab/KpiTab/helpers)"]
        CO3["ui/<br/>(KpiCard/KpiGrid/Panel/<br/>SeverityBadge/StatusPill/DataTable)"]
    end

    subgraph LIB ["📚 lib/（reusable utilities）"]
        L1["auth"]
        L2["hitlSessionStore"]
        L3["ticketStore<br/>(讀 shared_constants.json)"]
        L4["kpiAggregator"]
        L5["actionLogger"]
        L6["withAuth"]
    end

    subgraph BACKEND_FILES ["共享資源"]
        SHARED["../backend/config/<br/>shared_constants.json"]
        DATA["data/<br/>(hitl-sessions / tickets /<br/>users / action-log /<br/>audit-history)"]
    end

    PAGES --> COMPONENTS
    PAGES --> LIB
    API --> LIB
    LIB --> DATA
    LIB --> SHARED
```

---

## 5. 相關文件

| 文件 | 關係 |
|---|---|
| `docs/architecture/pipeline_flow.md` | 資料流向圖 |
| `docs/architecture/agent_specs.md` | 各 Agent／Gate 的職責與輸入輸出 |
