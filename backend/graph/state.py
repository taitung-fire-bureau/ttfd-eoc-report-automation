"""
EOC LangGraph State 定義
依據：docs/architecture/state_design.md
"""

import operator
from typing import Any, Dict, List, Optional, TypedDict

from typing_extensions import Annotated, NotRequired


def _or_bool(a: bool, b: bool) -> bool:
    """hard_gate_triggered 的 reducer：任一 Agent 觸發即為 True（OR 語義）"""
    return bool(a) or bool(b)


# ── 子結構 ────────────────────────────────────────────────

class EvidenceMetadata(TypedDict, total=False):
    """Evidence Layer 每筆資料的 Metadata 規範（A1/A2 輸出格式）

    B3：`data_valid_until` 為可選欄位 — 標示資料失效時刻，
    讓 degradation reuse 判斷「previous 是否仍有效」。雨量類 evidence 通常設
    `observation_time + 10min`，災情類設 `observation_time + 3hr`。
    """
    evidence_id: str          # 格式：EVD-YYYYMMDD-SOURCE-NNN，例：EVD-20260326-CWA-001
    source_type: str          # "CWA_API" | "Fire_Dept_Scraper" | "Diff_Log"
    source_path: str          # 原始 API 端點或 HTML 路徑
    observation_time: str     # ISO 8601，資料發生時間（t_obs）
    collection_time: str      # ISO 8601，系統取得時間（t_col）
    sha256_hash: str          # 原始資料 SHA-256 雜湊值
    content_summary: str      # 人類可讀摘要，供 A5 來源標註使用
    content: Dict[str, Any]   # 原始結構化資料（A3 E005 驗證用，A5 RAG 嵌入用）
    source: Dict[str, Any]    # 原始來源描述（SourceDescriptor.to_dict()）
    data_valid_until: str     # B3: ISO 8601，資料失效時刻（可選；缺則由消費端依 source_type 推定）


class ActiveError(TypedDict):
    """Hard Gate 觸發時的異常記錄"""
    code: str           # "E001"～"E010"（完整清單見 backend/isa/primitives.py ERROR_CLASS_MAP）
    severity: str       # "P1" | "P2" | "P3" | "P4"
    class_: str         # 4 大類："A"(來源) | "B"(資料) | "C"(流程) | "D"(輸出)；見 docs/technical/anomaly_taxonomy.md
    triggered_at: str   # ISO 8601
    description: str    # 人類可讀說明
    resolved: bool      # 是否已排除


class DStateVector(TypedDict):
    """D State Vector：跨報次狀態記憶（A4 Context Manager 維護）"""
    rainfall: Dict[str, float]      # 鄉鎮代碼 → 雨量（mm）
    wind_speed: Dict[str, float]    # 測站代碼 → 風速（m/s）
    power_outage: int               # 停電戶數
    evacuation: int                 # 撤離收容人數
    traffic_blocks: List[Dict]      # [{location, status, updated_at}]
    timestamp: str                  # 此 Vector 的對應時間
    # DEVLOG-056: 跨報比對（X1/X2）所需欄位，A4 於 extract_d_state 後補寫，
    # dashboard report-state snapshot 原樣轉存 → 下一報 A3 讀 previous_d_state 比對。
    # 舊版 snapshot 缺這兩鍵 → 檢查自動 skip（NotRequired）。
    cumulative: NotRequired[Dict[str, Any]]        # {evacuated_cumulative, deaths, injuries, missing, casualty_total, source}
    report_observation_time: NotRequired[str]      # 本報觀測時間 = max(raw_evidence.observation_time)


class AgentBScorecard(TypedDict):
    """Agent B 四維度評分結果（RAGAS 指標對齊）

    ⚠ DEVLOG-060：AI judge 不可用時 Agent B 仍回一張 scorecard（「未評分卡」），
    四個維度分數與 overall 皆為 None、`ai_quality_status=AI_QUALITY_UNAVAILABLE`、
    `verdict=NOT_ASSESSED`。故分數欄位型別為 Optional——**沒評分就是沒分數，
    不塞 0.0 假裝評過**（塞 0.0 會被判 FAIL，等於 AI 停擺冒充品質不合格）。
    """
    assessment_id: str
    faithfulness: Optional[float]      # 數據準確度（RAGAS faithfulness，權重 40%）
    context_recall: Optional[float]    # 資料覆蓋完整度（RAGAS context_recall，權重 25%）
    answer_relevancy: Optional[float]  # 語氣符合度（權重 20%；**已扣除禁用詞懲罰的混血值**）
    coherence: Optional[float]         # 邏輯連貫性（Ollama 自訂評分，權重 15%）
    overall_weighted_score: Optional[float]
    passing_threshold: float
    redo_flag: bool
    failed_reasons: List[str]
    agent_feedback: str
    # 以下欄位在 scorecard 字面值建立「之後」蓋上（_build_scorecard），故標 NotRequired。
    verdict: NotRequired[str]             # DEVLOG-003: PASS | PASS_WITH_CONDITIONS | FAIL（統一判決枚舉）
    # DEVLOG-004: 反諂媚——凍結的評分標準快照 + 指紋 + 一致性狀態（可稽核「用什麼尺量的」）
    rubric_snapshot: NotRequired[Dict[str, Any]]   # 此次評分採用的權重/門檻/扣分（canonical 快照）
    rubric_hash: NotRequired[str]                  # 當前 rubric 的 SHA-256 指紋
    frozen_rubric_hash: NotRequired[str]           # 本次評分週期第一次凍結的指紋
    rubric_consistency: NotRequired[str]           # CONSISTENT | DRIFTED | UNVERIFIED
    # DEVLOG-006: 分數軌跡 + 回歸偵測——記錄跨重評輪次的分數，偵測「重寫反而退步」
    score_trajectory: NotRequired[List[Dict[str, Any]]]  # [{round, retry_count, score, recorded_at, verdict}]
    trajectory_status: NotRequired[str]                  # NO_REGRESSION | REGRESSED | INSUFFICIENT
    trajectory_summary: NotRequired[Dict[str, Any]]      # evaluate_trajectory 的完整結果（best/delta…）
    # DEVLOG-052: judge 供應商稽核——換判官分數分布會位移，歷史比對須可按判官分組
    judge_provider: NotRequired[str]        # "ollama" | "gemini"（AGENT_B_LLM_PROVIDER，預設 ollama）
    judge_model: NotRequired[str]           # 實際模型（gemma4:12b / gemini-2.5-flash…）
    judge_fallback_used: NotRequired[bool]  # 四維度中任一次 Gemini 失敗退回 Ollama 即 True
    # DEVLOG-060: AI 品質提示與確定性規則分帳
    ai_quality_status: NotRequired[str]     # AI_QUALITY_SCORED | AI_QUALITY_PARTIAL | AI_QUALITY_UNAVAILABLE
    ai_quality_detail: NotRequired[str]     # 不可用時的原因（哪一段 judge 掛掉）
    answer_relevancy_llm: NotRequired[Optional[float]]   # LLM 原值（未扣禁用詞懲罰）
    rule_violation_penalty: NotRequired[Optional[float]]  # 確定性規則造成的扣分額


class DiffLogEntry(TypedDict):
    """人工修改記錄（Feedback Loop 寫入 Few-shot DB 的單位）"""
    snapshot_id: str
    user_id: str
    timestamp: str
    original_text: str
    modified_text: str
    mod_reason_tag: str     # "語氣錯誤" | "事實不符" | "格式問題" | "政策調整"
    context_vector: List[float]   # 災害情境特徵向量


class DraftReport(TypedDict, total=False):
    """A5 Drafting Specialist 生成的報告草稿（含機器可讀來源清單）

    B4：`model_version` 與 `generation_version_id` 為可選欄位 —
    讓 A6 / 稽核可區分不同 LLM 版本與規則庫版本對輸出的影響。
    - `model_version`：LLM 模型識別碼（如 "gemini-2.5-flash" / "ollama/llama3.1:8b"）
    - `generation_version_id`：每份草稿的唯一識別（含 prompt 版本 + run_id + timestamp）
    """
    title: str                      # 臺東縣災害應變中心處置報告(第N報-HH時)
    body: str                       # 純 Markdown 正文（壹～柒章，含 [EVD-xxx] 來源標註）
    sources: List[Dict[str, Any]]   # citation + 可選 SourceDescriptor.to_dict()
    generated_at: str               # ISO8601 生成時間
    model_version: str              # B4: LLM 模型識別碼
    generation_version_id: str      # B4: 此次生成的唯一識別（格式：GEN-<run_id>-<retry>-<sha8>）
    upstream_evidence_hash: str     # DEVLOG-002: 起草時上游 raw_evidence 指紋（供 STALE 偵測）
    opening_source: str             # DEVLOG-051: 開場白來源 "llm"（LLM 潤飾）/"fallback"（LLM 失敗退官話，前端要提示）/"no_events"（無災情事件，官話為正常路徑）


# ── 主 State ──────────────────────────────────────────────

class EOCState(TypedDict):
    """
    LangGraph StateGraph 主狀態
    所有 Agent 共用此結構，透過 key 讀寫自己負責的欄位
    """

    # ── A1 / A2：採集層 ──
    raw_evidence: Annotated[List[EvidenceMetadata], operator.add]  # A1/A2 並行累加，不覆蓋
    evidence_chunks: List[Dict[str, Any]]     # RAG 語義檢索後的 Chunks（帶 Metadata）

    # ── A3：異常審核層 ──
    active_errors: Annotated[List[ActiveError], operator.add]   # 累加，每個 Agent 只回傳自己新增的
    hard_gate_triggered: Annotated[bool, _or_bool]  # 任一 Agent 觸發即維持 True（OR reducer）
    # DEVLOG-060（第二道固定規則）：邏輯自洽檢查逐條結果 pass/fail/skip(含 skip 理由)
    logic_check_results: NotRequired[List[Dict[str, Any]]]
    # DEVLOG-060（第三道固定規則）：跨報比對「因故沒跑」的可稽核記錄（原本只有 logger.warning）
    cross_report_skips: NotRequired[List[Dict[str, Any]]]
    # DEVLOG-060：承辦人標註的跨報資料訂正 [{field, reason, actor, recorded_at}]
    # 命中欄位的 E009 由 P2 降為 P3（不觸發 Hard Gate），描述引用訂正理由
    cross_report_overrides: NotRequired[List[Dict[str, Any]]]

    # ── A4：狀態管理層 ──
    d_state_vector: DStateVector              # 當前報次狀態
    previous_d_state: Optional[DStateVector]  # 上一報次狀態（用於 Diff）
    diff_log: Annotated[List[DiffLogEntry], operator.add]  # 累積 Diff Log
    degradation_report: Optional[Dict[str, Any]]  # 第二路徑降級報告（KPI: 降級啟動率/第二路徑成功率）

    # ── Format Gate：格式驗證層（A4 → A5 之間）──
    # 階段 5（DEVLOG-061）數值來源檢核：
    #   value_trace            composer 記錄的「每個數字來自哪一欄」（TV-nnnn）
    #   value_provenance       草稿側逐一數值的判定結果（VP-nnnn）
    #   value_provenance_summary  可安全落帳／回前端的摘要
    #   manual_value_entries   人工補入數值（需 field/value/source/reason/actor/recorded_at）
    value_trace: NotRequired[List[Dict[str, Any]]]
    value_provenance: NotRequired[List[Dict[str, Any]]]
    value_provenance_summary: NotRequired[Dict[str, Any]]
    manual_value_entries: NotRequired[List[Dict[str, Any]]]

    format_gate_passed: Optional[bool]        # 格式驗證是否通過
    format_gate_failures: List[str]           # 格式驗證失敗原因清單
    format_gate_verdict: Optional[str]        # DEVLOG-003: PASS | FAIL（統一判決枚舉）
    # DEVLOG-060: 非阻擋警告（單位／範本用語）與結構化違規明細（帶 rule_id）
    format_gate_warnings: NotRequired[List[str]]
    format_gate_violations: NotRequired[List[Dict[str, Any]]]

    # ── A5：草稿生成層 ──
    draft_report: Optional[DraftReport]       # LLM 生成的報告草稿（含機器可讀來源清單）
    report_sources: NotRequired[List[Dict[str, Any]]]  # 本報使用的九欄來源彙整；不進正文
    source_usage_records: NotRequired[List[Dict[str, Any]]]  # 實際採用／勾稽來源與用途，供 run_steps
    source_conflicts: NotRequired[List[Dict[str, Any]]]  # 看板／自由文字／EMIC 雙值衝突，供 A6
    source_degradations: NotRequired[List[Dict[str, Any]]]  # 兩來源皆失效時的明確降級記錄
    retry_count: int                          # Agent B 退回重寫次數
    event_name: Optional[str]                 # 颱風事件名（golden 回溯餵 A5 開場白；live 未帶→None）

    # ── Agent B：評分層 ──
    scorecard: Optional[AgentBScorecard]      # 最新一次評分結果
    frozen_rubric_hash: Optional[str]         # DEVLOG-004: 評分標準凍結指紋（反諂媚，跨重評輪次比對漂移）
    score_trajectory: Optional[List[Dict[str, Any]]]  # DEVLOG-006: append-only 分數軌跡（跨重評輪次，回歸偵測用）

    # ── 交棒新鮮度（DEVLOG-002）──
    draft_verification: Optional[Dict[str, Any]]  # {status, upstream_evidence_hash, current_evidence_hash, evaluated_at}

    # ── A6：人工介入層 ──
    human_review_required: bool               # 是否需要人工介入
    human_decision: Optional[str]             # 操作員決策（"approved" | "rejected" | "modified"）
    human_modified_report: Optional[str]      # 人工修改後的報告內容
    # W1：`failed_run` 卷宗用——這一次為什麼沒產出草稿（Format Gate 失敗清單／
    # A5 無回應／例外）。沒有草稿可審時，這是承辦人唯一看得到的事實依據，
    # 所以它是狀態的一部分，不是 metadata 裡的附註。
    failure_reason: NotRequired[Optional[str]]

    # ── Privacy Agent：輸出層（B5）──
    final_report_internal: Optional[str]      # 內部版（Level 3，完整資訊）
    final_report_external: Optional[str]      # 外部版（Level 1，去識別化）
    privacy_classification: Optional[Dict[str, Any]]  # B5: PII 偵測摘要（overall_level / counts / spans_total）
    report_time: Optional[str]               # 簽核發布時間（t_rpt）

    # ── 系統追蹤 ──
    run_id: str                               # 本次執行 ID
    trigger_type: str                         # "scheduled" | "manual"
    report_seq: Optional[int]                 # F6: 本次報告序號（1=第一報），用於早期報 CRITICAL 缺漏例外
    emergency_response_level: Optional[str]   # E3: 應變等級 "level_1"|"level_2"|"standdown"（None=未指定，scheduler 採保守預設 6hr）
