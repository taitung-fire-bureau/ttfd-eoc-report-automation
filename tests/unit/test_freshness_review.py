import json
from datetime import timedelta, timezone

import pytest

from backend.isa.primitives import now_taipei
from backend.agents.format_validation_gate import format_validation_gate
from backend.services import db, draft_manifest, report_store


def chunk(hours=30, source="Fire_Dept_Scraper"):
    return {"evidence_id": "EVD-20260918-FIRE-023", "source_type": source,
            "observation_time": (now_taipei() - timedelta(hours=hours)).isoformat(),
            "content_summary": "[海域] 海巡署東部分署：持續掌握災情"}


def test_old_disaster_warns_but_weather_and_future_still_block():
    old = chunk()
    gate = format_validation_gate({"evidence_chunks": [old]})
    assert gate["format_gate_passed"] is True
    warning = gate["format_gate_violations"][0]
    assert warning["requires_confirmation"] is True
    assert old["observation_time"] in warning["message"]
    assert "海巡署" in warning["message"]
    for invalid in (chunk(source="CWA_API"), chunk(hours=-30),
                    {**old, "observation_time": "bad-date"},
                    {**old, "content_summary": ""}):
        assert not format_validation_gate({"evidence_chunks": [invalid]})["format_gate_passed"]


def test_timezone_is_normalized_before_age_check():
    recent = chunk(hours=20)
    recent["observation_time"] = (now_taipei() - timedelta(hours=20)).astimezone(timezone.utc).isoformat()
    assert format_validation_gate({"evidence_chunks": [recent]})["format_gate_violations"] == []


@pytest.mark.parametrize("content_missing", [False, True])
def test_server_requires_confirmation_and_keeps_audit(tmp_path, monkeypatch, content_missing):
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "review.sqlite"))
    report_store.upsert_report("old", validation_status="passed", publication_blocked=False)
    warnings = format_validation_gate({"evidence_chunks": [chunk()]})["format_gate_violations"]
    draft_manifest.record_draft("old", "草稿", freshness_warnings=warnings)
    content = None if content_missing else "草稿"
    for notes in ("", "同意", "已查證"):
        with pytest.raises(draft_manifest.DraftMismatch, match="災情時效"):
            report_store.approve_report("old", content=content, actor="tester", notes=notes)
    notes = "已查證：電話確認海巡署，現況無變化。"
    report_store.approve_report("old", content=content, actor="tester", notes=notes)
    with db.connect(db.get_db_path()) as conn:
        row = conn.execute("SELECT username, timestamp, payload FROM action_log WHERE run_id='old' AND action='NUMERIC_VALIDATION_APPROVE'").fetchone()
    assert row["username"] == "tester" and row["timestamp"]
    assert json.loads(row["payload"])["confirmationNotes"] == notes
    assert json.loads(row["payload"])["freshnessWarnings"] == warnings
