"""
Format Validation Gate — A4 與 A5 之間的格式驗證節點（第一道固定規則）
依據：若資料屬性與格式不符，應在 A5 之前就拒絕

驗證項目（階段 4 / DEVLOG-060 起全部外置到 `backend/services/format_rules.py`
＋ `backend/config/agent_rules.yaml` 的 `format_rules:` 區段）：

| rule_id        | 檢查              | 阻擋 |
|----------------|-------------------|:----:|
| FMT-EMPTY-INPUT| evidence_chunks 非空 | ✅ |
| FMT-REQUIRED   | 必填欄位 + 空值政策  | ✅ |
| FMT-TYPE       | 型別                | ✅ |
| FMT-ENUM       | source_type 白名單   | ✅ |
| FMT-DATETIME   | 日期可解析、氣象時效與未來時間範圍 | ✅ |
| FMT-STALE-DISASTER | 災情舊通報超過 24hr | ⚠ 可產稿，核准前須查證 |
| FMT-SCHEMA     | chunk schema        | ✅ |
| FMT-UNIT       | 單位一致性           | ⚠ 警告 |
| FMT-TEMPLATE   | 已知範本錯字         | ⚠ 警告 |
| FMT-FORBIDDEN  | 禁用詞（規則庫）      | ✅ |

**本節點全程不呼叫 LLM**（簡報 P8「前三道安全檢查是固定規則、不依賴 AI」的第一道）。
"""

import logging
from typing import List

from backend.graph.state import EOCState
from backend.isa.primitives import now_taipei
from backend.models.source_types import VALID_SOURCE_TYPES
from backend.services.format_rules import (
    RULE_EMPTY_INPUT,
    is_blocking,
    load_format_rules,
    validate_chunk,
)
from backend.services.gate_verdict import classify_format_gate

logger = logging.getLogger(__name__)

# ── back-compat：這三個名字被既有測試 import，維持可用 ────────────────
# 真正生效的規則來源是 agent_rules.yaml 的 format_rules:（缺區段時回退到
# format_rules._DEFAULT_RULES，值與下列常數相同）。
REQUIRED_FIELDS = ["evidence_id", "source_type", "observation_time", "content_summary"]
TIME_RANGE_HOURS = 24

__all__ = [
    "format_validation_gate",
    "REQUIRED_FIELDS",
    "TIME_RANGE_HOURS",
    "VALID_SOURCE_TYPES",
]


# ── LangGraph Node ──────────────────────────────────────────────

def format_validation_gate(state: EOCState) -> dict:
    """
    Format Validation Gate LangGraph Node

    位於 A4 → A5 之間，在 LLM 生成報告前先驗證資料格式。
    不通過時設定 format_gate_passed = False，由路由函式決定後續處理。
    """
    evidence_chunks: list = state.get("evidence_chunks") or []
    run_id: str = state.get("run_id", "")

    logger.info(f"[FormatGate] 開始格式驗證，run_id={run_id}，chunks={len(evidence_chunks)} 筆")

    rules = load_format_rules()

    # 檢查 1：evidence_chunks 不為空（空批次沒東西可驗，直接判不過）
    if not evidence_chunks:
        failure = "無任何 Evidence Chunks，無法生成報告"
        logger.warning(f"[FormatGate] 失敗：無 Evidence Chunks，run_id={run_id}")
        return _build_result(
            passed=False,
            failures=[failure],
            warnings=[],
            violations=[{
                "rule_id": RULE_EMPTY_INPUT,
                "field": "evidence_chunks",
                "message": failure,
                "blocking": is_blocking(RULE_EMPTY_INPUT, rules),
                "chunk_id": None,
            }],
        )

    now = now_taipei()

    violations: List[dict] = []
    for i, chunk in enumerate(evidence_chunks):
        chunk_id = (chunk.get("evidence_id") if isinstance(chunk, dict) else None) or f"chunk_{i}"
        for violation in validate_chunk(chunk, now, rules):
            violations.append({**violation, "chunk_id": chunk_id})

    # 阻擋類 → failures（沿用「<chunk_id>：<訊息>」格式，dashboard 與既有測試都在讀）
    # 非阻擋類 → warnings（不影響 passed）
    failures = [
        f"{v['chunk_id']}：{v['message']}" for v in violations if v.get("blocking")
    ]
    warnings = [
        f"{v['chunk_id']}：{v['message']}" for v in violations if not v.get("blocking")
    ]

    passed = len(failures) == 0

    if passed:
        logger.info(
            f"[FormatGate] 格式驗證通過，{len(evidence_chunks)} 筆全部合格，"
            f"run_id={run_id}，警告 {len(warnings)} 項"
        )
    else:
        logger.warning(
            f"[FormatGate] 格式驗證不通過，{len(failures)} 項問題，run_id={run_id}：\n"
            + "\n".join(f"  - {f}" for f in failures)
        )
    if warnings:
        logger.info(
            f"[FormatGate] 非阻擋警告 {len(warnings)} 項（單位／範本用語），run_id={run_id}"
        )

    return _build_result(
        passed=passed, failures=failures, warnings=warnings, violations=violations
    )


# ── 輔助函式 ────────────────────────────────────────────────────

def _build_result(
    passed: bool,
    failures: List[str],
    warnings: List[str],
    violations: List[dict],
) -> dict:
    """組裝 Format Gate 回傳結果。

    `format_gate_passed` / `format_gate_failures` / `format_gate_verdict` 為既有契約，
    形狀不變；階段 4 新增 `format_gate_warnings`（非阻擋）與
    `format_gate_violations`（結構化、帶 rule_id，供帳本與 A6 用）。
    """
    return {
        "format_gate_passed": passed,
        "format_gate_failures": failures,
        # DEVLOG-003: 統一判決枚舉（PASS / FAIL），供 KPI / 稽核共用語彙
        "format_gate_verdict": classify_format_gate(passed, failures),
        # DEVLOG-060: 非阻擋警告與結構化違規明細
        "format_gate_warnings": warnings,
        "format_gate_violations": violations,
    }
