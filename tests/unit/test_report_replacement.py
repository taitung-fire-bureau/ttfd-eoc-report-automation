import json
import pytest
from backend.services import report_store, draft_manifest, db
from backend.services.numeric_validation import validate_numeric_report


def prepare(path, run, seq=1):
    body = "災情處置持續進行。"
    validate_numeric_report(run_id=run, event="測試事件", report_seq=seq,
        provenance_records=[], value_summary={"total": 0, "unsourced_count": 0}, draft_body=body, db_path=path)
    draft_manifest.record_draft(run, body, event="測試事件", report_seq=seq, db_path=path)
    return body


def test_replacement_requires_exact_ack_preserves_old_and_baseline_snapshot(tmp_path):
    path = tmp_path / "test.sqlite"
    body = prepare(path, "old")
    report_store.approve_report("old", content=body, db_path=path)
    prepare(path, "second", 2)
    before = report_store.get_report("second", db_path=path)
    prepare(path, "new")
    with pytest.raises(draft_manifest.DraftMismatch) as exc:
        report_store.approve_report("new", content=body, db_path=path)
    assert exc.value.reason_code == "REPORT_REPLACEMENT_CONFIRMATION"
    assert exc.value.replacement["runId"] == "old"
    assert not report_store.get_report("new", db_path=path)["approved_at"]
    report_store.approve_report("new", content=body, replacement_run_id="old", db_path=path)
    assert report_store.get_report("old", db_path=path)["approved_at"]
    key = report_store.get_report("new", db_path=path)["event_key"]
    assert report_store.get_exact_approved_baseline(key, 2, db_path=path)["run_id"] == "new"
    assert report_store.get_report("second", db_path=path)["baseline_run_id"] == before["baseline_run_id"] == "old"
    with db.connect(path) as conn:
        payload = json.loads(conn.execute("SELECT payload FROM action_log WHERE run_id='new' AND action='NUMERIC_VALIDATION_APPROVE'").fetchone()["payload"])
    assert payload["replacedReport"]["run_id"] == "old"
    assert report_store.approve_report("new", content=body, db_path=path)["idempotent"]
    prepare(path, "third")
    with pytest.raises(draft_manifest.DraftMismatch):
        report_store.approve_report("third", content=body, replacement_run_id="old", db_path=path)


def test_other_event_does_not_require_replacement(tmp_path):
    path = tmp_path / "test.sqlite"
    body = prepare(path, "old")
    report_store.approve_report("old", content=body, db_path=path)
    prepare(path, "seq2", 2)
    report_store.approve_report("seq2", content=body, db_path=path)
