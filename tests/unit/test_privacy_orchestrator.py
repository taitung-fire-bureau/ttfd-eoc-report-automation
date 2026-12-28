"""Unit tests for backend.services.privacy_orchestrator（TODO-B5）。

audit §3.8：從 test_privacy_agent.py 改名（agents/ → services/）。
驗證 A6 approved/modified 後自動產出 final_report_internal + final_report_external。
"""
from __future__ import annotations

from backend.agents.a6_human_coordinator import apply_human_decision
from backend.services.privacy_orchestrator import (
    apply_privacy_to_decision,
    generate_final_reports,
)


# ── generate_final_reports：source 來源邏輯 ──────────────


def test_no_source_returns_empty_patch():
    """無 draft 也無 human_modified → 不寫 final。"""
    state = {"run_id": "test"}
    patch = generate_final_reports(state)
    assert patch == {}


def test_uses_draft_body_when_no_modified():
    state = {
        "draft_report": {
            "body": "撤離至卑南鄉，總計 50 人，無傷亡。",
        },
    }
    patch = generate_final_reports(state)
    assert patch["final_report_internal"] == "撤離至卑南鄉，總計 50 人，無傷亡。"
    # 該段乾淨 → external 應等於 internal
    assert patch["final_report_external"] == patch["final_report_internal"]
    assert patch["privacy_classification"]["overall_level"] == "L1_PUBLIC"


def test_human_modified_takes_priority_over_draft():
    state = {
        "draft_report": {"body": "舊草稿"},
        "human_modified_report": "新版本",
    }
    patch = generate_final_reports(state)
    assert patch["final_report_internal"] == "新版本"


def test_pii_stripped_in_external_version():
    state = {
        "draft_report": {
            "body": "傷者王○明（45 歲），身分證 A123456789，住院觀察中。",
        },
    }
    patch = generate_final_reports(state)
    assert "A123456789" in patch["final_report_internal"]
    assert "A123456789" not in patch["final_report_external"]
    assert "45 歲" not in patch["final_report_external"]
    assert patch["privacy_classification"]["overall_level"] == "L3_SENSITIVE"


def test_classification_counts_present():
    state = {
        "draft_report": {
            "body": "電話 0912-111-222 與 0987-999-888 均開放。",
        },
    }
    patch = generate_final_reports(state)
    classification = patch["privacy_classification"]
    assert classification["counts_by_kind"].get("phone") == 2
    assert classification["spans_total"] == 2


# ── apply_privacy_to_decision：A6 hook ──────────────────


def test_rejected_decision_skips_privacy():
    state = {"draft_report": {"body": "any"}}
    patch_in = {"human_decision": "rejected", "human_review_required": False}
    patch_out = apply_privacy_to_decision(patch_in, state)
    assert "final_report_internal" not in patch_out
    assert "final_report_external" not in patch_out


def test_approved_decision_triggers_privacy_generation():
    state = {"draft_report": {"body": "撤離至卑南鄉 30 人。"}}
    patch_in = {"human_decision": "approved", "human_review_required": False}
    patch_out = apply_privacy_to_decision(patch_in, state)
    assert patch_out["final_report_internal"] == "撤離至卑南鄉 30 人。"
    assert patch_out["final_report_external"] == "撤離至卑南鄉 30 人。"


def test_modified_decision_uses_modified_body_for_privacy():
    """modified case：privacy 應對 modified body 跑，不是原 draft。"""
    state = {
        "draft_report": {"body": "原草稿身分證 A123456789。"},
        "human_modified_report": "改寫後內容無 PII。",
    }
    patch_in = {
        "human_decision": "modified",
        "human_review_required": False,
        "human_modified_report": "改寫後內容無 PII。",
    }
    patch_out = apply_privacy_to_decision(patch_in, state)
    assert patch_out["final_report_internal"] == "改寫後內容無 PII。"
    assert patch_out["final_report_external"] == "改寫後內容無 PII。"
    assert "A123456789" not in patch_out["final_report_external"]


def test_pending_decision_skips_privacy():
    """pending（未知決定）不應產出 final。"""
    state = {"draft_report": {"body": "any"}}
    patch_in = {"human_decision": "pending", "human_review_required": True}
    patch_out = apply_privacy_to_decision(patch_in, state)
    assert "final_report_internal" not in patch_out


# ── A6 整合：apply_human_decision ─────────────────────────


def test_a6_approved_writes_final_reports():
    state = {
        "draft_report": {"body": "撤離 20 人至太麻里鄉。"},
        "scorecard": None,
    }
    patch = apply_human_decision(state, "approved")
    assert patch["human_decision"] == "approved"
    assert patch["final_report_internal"] == "撤離 20 人至太麻里鄉。"
    assert patch["final_report_external"] == "撤離 20 人至太麻里鄉。"


def test_a6_rejected_does_not_write_final_reports():
    state = {
        "draft_report": {"body": "草稿"},
    }
    patch = apply_human_decision(state, "rejected")
    assert patch["human_decision"] == "rejected"
    assert "final_report_internal" not in patch
    assert "final_report_external" not in patch


def test_a6_modified_strips_sensitive_in_external():
    state = {
        "draft_report": {"body": "舊內容"},
    }
    new_body = "傷者身分證 B123456789 已通報。"
    patch = apply_human_decision(
        state,
        {"decision": "modified", "modified_report": new_body},
    )
    assert patch["human_decision"] == "modified"
    assert patch["final_report_internal"] == new_body
    assert "B123456789" not in patch["final_report_external"]


def test_a6_approved_classification_overall_level_propagates():
    state = {
        "draft_report": {"body": "通報人 reviewer@ttfd.gov.tw 在第 3 鄰。"},
    }
    patch = apply_human_decision(state, "approved")
    assert patch["privacy_classification"]["overall_level"] == "L2_INTERNAL"


def test_a6_pending_unknown_decision_skips_privacy():
    state = {"draft_report": {"body": "any"}}
    patch = apply_human_decision(state, "weird_unknown_decision")
    assert patch.get("human_decision") == "pending"
    assert "final_report_internal" not in patch
