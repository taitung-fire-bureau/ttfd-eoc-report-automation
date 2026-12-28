"""來源描述在 A3→A4→Format Gate→A5→composer→DOCX 匯出的相容性整合測試。"""
from __future__ import annotations

import json
from pathlib import Path

from backend.agents import a4_context_manager as a4_module
from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
from backend.agents.a5_drafting_specialist import a5_drafting_specialist
from backend.agents.format_validation_gate import format_validation_gate
from backend.graph.workflow import make_initial_state
from backend.isa.primitives import compute_sha256, now_taipei, to_iso8601
from backend.services.diff_log_builder import _chunk_base
from backend.services.report_renderer import render_markdown_to_docx


def _source(workflow_run_id: str) -> dict:
    now = to_iso8601(now_taipei())
    return {
        "source_system": "MANUAL",
        "source_mode": "manual",
        "source_locator": "人工輸入表單",
        "source_field": "rainfall_1hr",
        "source_record_id": "MANUAL-RAIN-001",
        "observation_time": now,
        "fetched_at": now,
        "fallback_reason": None,
        "workflow_run_id": workflow_run_id,
    }


def _evidence(workflow_run_id: str, *, with_source: bool) -> dict:
    now = to_iso8601(now_taipei())
    content = {
        "station_id": "MANUAL-RAIN-001",
        "station_name": "人工測站",
        "township": "臺東市",
        "rainfall_10min": 1.0,
        "rainfall_1hr": 12.0,
        "rainfall_3hr": 18.0,
        "rainfall_24hr": 36.0,
    }
    evidence = {
        "evidence_id": "EVD-20260826-CWA-001",
        "source_type": "CWA_API",
        "source_path": "人工輸入表單",
        "observation_time": now,
        "collection_time": now,
        "sha256_hash": compute_sha256(content),
        "content_summary": "臺東市人工測站 1小時累積雨量 12mm",
        "content": content,
    }
    if with_source:
        evidence["source"] = _source(workflow_run_id)
    return evidence


def _run_source_pipeline(monkeypatch, tmp_path, *, with_source: bool):
    workflow_run_id = "RUN-20260826090000-SOURCE"
    state = make_initial_state(workflow_run_id, report_seq=1)
    state["raw_evidence"] = [_evidence(workflow_run_id, with_source=with_source)]

    state.update(a3_anomaly_auditor(state))
    monkeypatch.setattr(
        a4_module,
        "_embed_evidence_chunks",
        lambda raw_evidence: [_chunk_base(item) for item in raw_evidence],
    )
    state.update(a4_module.a4_context_manager(state))
    state.update(format_validation_gate(state))
    assert state["format_gate_passed"] is True
    state.update(a5_drafting_specialist(state))
    assert state["draft_report"] is not None

    out = tmp_path / ("sourced.docx" if with_source else "legacy.docx")
    render_markdown_to_docx(
        state["draft_report"]["body"],
        str(out),
        workflow_run_id=workflow_run_id,
        sources=state.get("report_sources"),
    )
    exported = json.loads(Path(f"{out}.sources.json").read_text(encoding="utf-8"))
    return state, exported


def test_manual_source_survives_full_pipeline_and_export(monkeypatch, tmp_path):
    state, exported = _run_source_pipeline(
        monkeypatch, tmp_path, with_source=True
    )

    citation_source = state["draft_report"]["sources"][0]["source"]
    assert citation_source["source_mode"] == "manual"
    assert citation_source["source_system"] == "MANUAL"
    assert exported == state["report_sources"]


def test_legacy_evidence_without_source_completes_with_empty_sidecar(monkeypatch, tmp_path):
    state, exported = _run_source_pipeline(
        monkeypatch, tmp_path, with_source=False
    )

    assert "source" not in state["draft_report"]["sources"][0]
    assert state["report_sources"] == []
    assert exported == []
