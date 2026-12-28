import json
from datetime import timedelta

import pytest

from backend.isa.primitives import now_taipei
from backend.services import db, draft_manifest, report_store
from backend.services.revision_validation import digest, save_context, load_context, remap_trace, revalidate, check_meaning


BODY = "# 處置報告\n持續掌握災情。\n撤離 12 人"
SOURCE = {"source_system": "BOARD", "source_locator": "board/evacuation",
          "source_field": "count", "source_record_id": "42"}


@pytest.fixture
def setup_report(tmp_path, monkeypatch):
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "test.sqlite"))
    state = {"draft_report": {"body": BODY, "sources": []}, "value_trace": [
        {"location_bound": True, "line_no": 3, "start": 3, "end": 5, "value": 12,
         "source": SOURCE, "canonical_key": "evacuation:42:count", "field_class": "snapshot"}],
        "evidence_chunks": [{"evidence_id": "FIRE-1", "source_type": "Fire_Dept_Scraper",
            "observation_time": (now_taipei() - timedelta(hours=1)).isoformat(),
            "content_summary": "撤離 12 人"}]}
    draft_manifest.record_draft("parent", BODY, report_seq=1, event="測試")
    report_store.upsert_report("parent", event="測試", report_seq=1,
                               validation_status="passed", publication_blocked=False)
    save_context("parent", state, BODY)
    return state


def proposal(content):
    return {"id": "v1", "content": content, "contentHash": digest(content),
            "originalHash": digest(BODY), "reason": "排版"}


def check(content, **kwargs):
    return revalidate("parent", proposal(content), BODY, "tester",
        semantic_check=lambda *_: {"status": "passed", "issues": []},
        scorer=lambda _: {"scorecard": {"verdict": "PASS"}}, **kwargs)


def test_new_coordinates_and_independent_approval(setup_report):
    content = BODY.replace("持續掌握", "\n持續掌握")
    result = check(content)
    assert result["status"] == "ready_for_review", result
    run_id = result["runId"]
    assert run_id != "parent"
    values = report_store.get_values(run_id)
    assert values[0]["line_no"] == 4
    assert values[0]["status"] == "sourced"
    with pytest.raises(draft_manifest.DraftMismatch, match="已確認文字修訂"):
        report_store.approve_report(run_id, content=content)
    report_store.approve_report(run_id, content=content, notes="已確認文字修訂未變更事實")
    assert not report_store.get_report("parent")["approved_at"]
    assert report_store.get_report(run_id)["approved_at"]
    assert load_context(run_id, content)["draft_report"]["body"] == content


def test_edit_numeric_sentence_is_not_rebound_by_same_number(setup_report):
    result = check(BODY.replace("撤離 12 人", "未撤離 12 人"))
    assert result["status"] == "blocked"
    assert result["numericValidation"]["summary"]["unverified"] == 1
    assert draft_manifest.get_draft(result["runId"]) is None


def test_semantic_service_failure_blocks_even_when_numbers_unchanged(setup_report):
    content = BODY.replace("持續掌握", "已完成")
    result = revalidate("parent", proposal(content), BODY, "tester",
        semantic_check=lambda *_: {"status": "not_checked", "issues": ["AI 無回應"]})
    assert result["status"] == "blocked"
    assert "AI 無回應" in result["reasons"]


def test_tampered_snapshot_and_legacy_fail_closed(setup_report):
    draft_manifest.record_draft("legacy", BODY)
    with pytest.raises(ValueError, match="重新產報"):
        load_context("legacy", BODY)
    with db.connect(db.get_db_path()) as conn:
        conn.execute("UPDATE revision_contexts SET payload='{}'")
    with pytest.raises(ValueError, match="指紋"):
        load_context("parent", BODY)


def test_digit_change_refused_and_parent_block_cannot_be_cleared(setup_report):
    with pytest.raises(ValueError, match="數字"):
        check(BODY.replace("12", "13"))
    report_store.upsert_report("parent", publication_blocked=True, validation_status="blocked")
    result = check(BODY + "\n")
    assert result["status"] == "blocked"
    assert report_store.get_report("parent")["publication_blocked"]


def test_attempts_are_retained_with_actor_and_content(setup_report):
    first = check(BODY + "\n")
    second = check(BODY + "\n\n")
    with db.connect(db.get_db_path()) as conn:
        rows = conn.execute("SELECT * FROM revision_attempts").fetchall()
    assert len(rows) == 2
    assert {row["id"] for row in rows} == {first["id"], second["id"]}
    assert all(row["actor"] == "tester" and json.loads(row["result"])["contentHash"] == row["content_hash"] for row in rows)


def test_no_legacy_value_matching_when_all_lines_changed():
    traces = remap_trace("撤離 12 人", "安置 12 人", [{"value": 12}])
    assert all(trace.get("source") is None for trace in traces)
    assert traces[0]["location_bound"] is True


def test_semantic_check_covers_all_changed_ranges_and_rejects_invalid_json(monkeypatch):
    calls = []
    monkeypatch.setenv("AGENT_B_LLM_PROVIDER", "gemini")
    def fake(system, prompt, **kwargs):
        calls.append((json.loads(prompt), kwargs))
        return '{"equivalent": true, "issues": []}'
    monkeypatch.setattr('backend.isa.primitives.call_gemini_chat', fake)
    before = "持續查證\n" + "\n".join(f"相同行{x}" for x in range(20)) + "\n尚未完成"
    after = before.replace("持續查證", "繼續查證").replace("尚未完成", "仍未完成")
    assert check_meaning(before, after)["status"] == "passed"
    assert len(calls[0][0]["changes"]) == 2
    assert calls[0][1]["max_retries"] >= 1
    monkeypatch.setattr('backend.isa.primitives.call_gemini_chat', lambda *a, **k: 'true')
    assert check_meaning(before, after)["status"] == "not_checked"


def test_whitespace_revision_does_not_call_semantic_model(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError('unnecessary model call')
    monkeypatch.setattr('backend.isa.primitives.call_ollama_chat', unexpected)
    assert check_meaning(BODY, BODY + '\n')["method"] == 'whitespace_only'


def test_context_keeps_board_snapshot_but_not_credentials(tmp_path):
    path = tmp_path / "context.sqlite"
    state = {"traffic_incidents": [{"內容": "道路封閉", "_source_record_id": 7}],
             "_value_source_registry": {"traffic_incidents|0|內容": SOURCE},
             "electricity": {"影響數目": 182}, "api_key": "do-not-save"}
    save_context("snapshot-test", state, BODY, db_path=path)
    with db.connect(path) as conn:
        payload = json.loads(conn.execute(
            "SELECT payload FROM revision_contexts WHERE run_id=?", ("snapshot-test",)
        ).fetchone()["payload"])
    assert payload["traffic_incidents"] == state["traffic_incidents"]
    assert payload["_value_source_registry"] == state["_value_source_registry"]
    assert payload["electricity"] == state["electricity"]
    assert "api_key" not in payload


def test_revision_chapter_review_uses_new_body_and_persists_evidence(setup_report):
    content = BODY + "\n"
    calls = []
    review = {"status": "completed", "body_sha256": digest(content),
              "model": "test-model", "version": "test-prompt", "chapters": [],
              "raw_response": "test evidence"}
    def reviewer(body):
        calls.append(body)
        return review
    result = check(content, chapter_reviewer=reviewer)
    assert result["status"] == "ready_for_review"
    assert calls == [content]
    assert result["scorecard"]["chapter_review"] == review
    with db.connect(db.get_db_path()) as conn:
        saved = json.loads(conn.execute("SELECT result FROM revision_attempts WHERE id=?",
                                       (result["id"],)).fetchone()["result"])
    assert saved["scorecard"]["chapter_review"] == review
    assert not report_store.get_report(result["runId"])["approved_at"]
    assert load_context("parent", BODY)["draft_report"]["body"] == BODY


def test_blocked_revision_skips_chapter_review(setup_report):
    def unexpected(_):
        pytest.fail("Blocked revisions must not call the chapter model")
    result = check(BODY.replace("撤離 12 人", "未撤離 12 人"), chapter_reviewer=unexpected)
    assert result["status"] == "blocked"
    assert result["scorecard"] is None


def test_unavailable_advice_is_saved_without_faking_success(setup_report):
    unavailable = {"status": "unavailable", "chapters": [], "reason": "模型未回應"}
    result = check(BODY + "\n", chapter_reviewer=lambda _: unavailable)
    assert result["status"] == "ready_for_review"
    assert result["scorecard"]["chapter_review"] == unavailable
    assert not report_store.get_report(result["runId"])["approved_at"]
