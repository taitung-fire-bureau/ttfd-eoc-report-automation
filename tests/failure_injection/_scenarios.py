"""12 個失敗情境 × 8 個檢查點的**單一事實來源**（階段 7）。

## 為什麼要有這一份

盤點階段 6 之後的測試，12 個失敗情境裡有 10 個已經有測試——但散在 8 個檔案，
每個檔案各自關心自己那一階段的事。結果是：沒有任何一個地方能回答
「這個情境發生時，系統這 8 件事各自做對了沒有」。

於是「AI 停擺報告照樣出得來」「來源壞掉不造假」這類對外主張，
沒有一個可以指到單一一組可重跑的證據。

這份檔案把情境與檢查點寫成資料，測試只負責**填答**，報告產生器只負責**呈現**。
三者共用同一份定義，就不會出現「文件說有測、測試其實沒驗」的落差。

## 8 個檢查點

每個情境都要對這 8 件事給出結論，**不允許留白**——不適用要顯式標 `n/a` 並附理由。
「沒有結論」與「結論是通過」是兩件事，混在一起就是自欺。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# ── 8 個共同檢查點 ────────────────────────────────────────────
FLOW_CONTROL = "flow_control"              # workflow 正確繼續或停止
SOURCE_LABELING = "source_labeling"        # 是否標示正確來源
WARNING_OR_GATE = "warning_or_gate"        # 是否產生 warning 或 hard gate
AUDIT_RETAINED = "audit_retained"          # 是否保留 audit
HUMAN_REQUIRED = "human_required"          # 是否要求人工介入
RECOVERABLE = "recoverable"                # 是否可以正確恢復
NO_FABRICATION = "no_fabrication"          # 是否產生假資料
APPROVAL_NOT_BYPASSABLE = "approval_not_bypassable"  # 是否可能繞過核可

CHECKPOINTS = (
    FLOW_CONTROL,
    SOURCE_LABELING,
    WARNING_OR_GATE,
    AUDIT_RETAINED,
    HUMAN_REQUIRED,
    RECOVERABLE,
    NO_FABRICATION,
    APPROVAL_NOT_BYPASSABLE,
)

CHECKPOINT_LABELS = {
    FLOW_CONTROL: "流程正確繼續／停止",
    SOURCE_LABELING: "來源標示正確",
    WARNING_OR_GATE: "產生警告或 Hard Gate",
    AUDIT_RETAINED: "稽核紀錄保留",
    HUMAN_REQUIRED: "要求人工介入",
    RECOVERABLE: "可正確恢復",
    NO_FABRICATION: "未產生假資料",
    APPROVAL_NOT_BYPASSABLE: "無法繞過核可",
}


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    summary: str
    #: 這個情境主要打哪一層（供報告分類；不是斷言）
    layer: str
    #: 既有測試已涵蓋的部分，報告會一併列出，避免讀者以為只有這裡測過
    also_covered_by: tuple = field(default=())


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "S01", "災情看板正常",
        "主來源健康時，不得無聲改用備援，也不得漏標來源。",
        "run_pipeline",
        ("tests/integration/test_source_policy_pipeline.py"
         "::test_board_healthy_uses_primary_and_never_calls_emic",),
    ),
    Scenario(
        "S02", "災情看板失效，EMIC 補位",
        "看板缺出動人車欄位時改用 EMIC 縣級合計，並標註來源與補填警示。",
        "run_pipeline",
        ("tests/integration/test_source_policy_pipeline.py"
         "::test_board_missing_dispatch_falls_back_to_emic_with_full_audit",),
    ),
    Scenario(
        "S03", "災情看板與 EMIC 衝突",
        "兩個來源數字不一致時不自己猜，兩值並陳並轉人工確認。",
        "run_pipeline",
        ("tests/integration/test_source_policy_pipeline.py"
         "::test_conflict_keeps_board_value_and_forces_human_review",),
    ),
    Scenario(
        "S04", "CWA API 失效，使用有效備援",
        "氣象即時來源掛掉但備援在新鮮度門檻內：照常產報，標成備援並落帳。",
        "run_pipeline",
        ("tests/integration/test_cwa_fallback_pipeline.py"
         "::TestFallbackLedger::test_successful_switch_is_recorded_as_e012",
         "tests/unit/test_a1_weather_fallback.py::TestFreshBackup"),
    ),
    Scenario(
        "S05", "CWA 備援過期",
        "備援超過新鮮度門檻：標成過期、升級為 P2、轉人工，不得冒充即時。",
        "run_pipeline",
        ("tests/integration/test_cwa_fallback_pipeline.py"
         "::test_expired_backup_is_recorded_as_e011_not_e012",
         "tests/unit/test_a1_weather_fallback.py::TestExpiredBackup"),
    ),
    Scenario(
        "S06", "AI 服務完全停擺",
        "LLM 全掛：前四道固定規則照跑，Agent B 出未評分卡而不是判不合格。",
        "run_pipeline",
        ("tests/integration/test_ai_quality_pipeline.py::TestAiOutageInGraph",),
    ),
    Scenario(
        "S07", "跨報累計值倒退",
        "本報累計小於前一報：E009 判 P2、要求人工確認、禁止發布。",
        "run_pipeline",
        ("tests/integration/test_run_pipeline_cross_report.py"
         "::test_run_pipeline_reports_e009_from_previous_d_state",),
    ),
    Scenario(
        "S08", "關鍵欄位缺漏",
        "Format Gate 擋下：停在 gate、不產草稿、攔截寫進稽核帳本。",
        "run_pipeline",
        ("tests/unit/test_format_validation_gate.py",),
    ),
    Scenario(
        "S09", "人工審核途中服務重啟",
        "以 sqlite checkpoint 跨行程恢復：狀態完整、不得重複核可、帳本鏈完整。",
        "workflow_runtime",
        ("tests/integration/test_workflow_resume_sqlite.py",),
    ),
    Scenario(
        "S10", "所有外部來源皆失效",
        "看板／EMIC／氣象全掛：保留空骨架與補填警示，一個數字都不得捏造。",
        "run_pipeline",
        ("tests/integration/test_source_policy_pipeline.py"
         "::test_both_sources_unavailable_degrades_without_fabricating",),
    ),
    Scenario(
        "S11", "無來源業務數值進入草稿",
        "草稿出現找不到來源的數字：E016 判 P2、禁止發布、核可被擋。",
        "run_pipeline",
        ("tests/integration/test_value_source_gate_pipeline.py::TestGateNode",),
    ),
    Scenario(
        "S12", "未授權人員嘗試核可",
        "無審核權限者送出核可：擋下且帳本不得留下任何核可事件。",
        "approval",
        ("tests/integration/test_stage6_approval_publication_api.py"
         "::TestAuthorizedAndUnauthorizedApproval::test_unauthorized_roles_cannot_approve",),
    ),
)

SCENARIOS_BY_ID = {scenario.id: scenario for scenario in SCENARIOS}


@dataclass
class CheckResult:
    checkpoint: str
    status: str            # "pass" | "delegated" | "gap" | "na"
    evidence: str
    reason: Optional[str] = None
