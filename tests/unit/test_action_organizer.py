import json
from copy import deepcopy
import pytest
from backend.services.action_evidence import build_action_evidence
from backend.services.action_organizer import organize_actions, apply_action_order


def record(text, category="消防救災"):
    return {"source_type": "Fire_Dept_Scraper", "source": {
        "source_system": "TTFD_BOARD_DB", "source_locator": "board",
        "source_record_id": text, "source_field": "eventdetail.content"},
        "content": {"content": text, "category": category, "department": "消防局"}}


def state():
    return {"raw_evidence": [record("支援12人"), record("停止上班", "停班停課"), record("尚待救援34人")]}


def test_reorder_preserves_whole_sources_and_unrelated_slots():
    original = state()
    before = deepcopy(original)
    pack = build_action_evidence(original, chunk_chars=2)
    def caller(system, prompt):
        assert [r["text"] for r in json.JSONDecoder().raw_decode(prompt)[0]["records"]] == ["支援12人", "尚待救援34人"]
        return '{"groups":[["R2","R1"]]}'
    result = organize_actions(pack, caller=caller)
    changed = apply_action_order(original, pack, result)
    assert result["applied"]
    assert original == before
    assert changed["raw_evidence"] == [before["raw_evidence"][2], before["raw_evidence"][1], before["raw_evidence"][0]]


@pytest.mark.parametrize("response", [None, "invalid", '{"groups":[]}', '{"groups":[["R1"]]}',
    '{"groups":[["R1","R1","R2"]]}', '{"groups":[["R1","R9"]]}',
    '{"groups":[["R1","R2"]],"text":"改成已救援"}'])
def test_bad_model_result_falls_back(response):
    original = state()
    pack = build_action_evidence(original)
    result = organize_actions(pack, caller=lambda *_: response)
    assert result["status"] == "fallback"
    assert apply_action_order(original, pack, result) is original


def test_cross_section_groups_rejected():
    pack = build_action_evidence({"raw_evidence": [record("救援"), record("重要通報", "重要即時訊息")]})
    result = organize_actions(pack, caller=lambda *_: '{"groups":[["R1","R2"]]}')
    assert result["status"] == "fallback"


@pytest.mark.parametrize("mode", ["disabled", "oversized", "missing_source", "empty"])
def test_skip_model_without_discarding_source(mode):
    original = state()
    if mode == "missing_source": original["raw_evidence"][0]["source"] = None
    if mode == "empty": original["raw_evidence"] = []
    pack = build_action_evidence(original)
    def never(*_): pytest.fail("model should not be called")
    result = organize_actions(pack, caller=never, enabled=mode != "disabled",
                              max_prompt_chars=1 if mode == "oversized" else 24000)
    assert not result["applied"]
    assert result["status"] != "validated"
    assert apply_action_order(original, pack, result) is original


def test_transport_failure_does_not_save_credentials():
    def fail(*_): raise RuntimeError("secret-api-key")
    result = organize_actions(build_action_evidence(state()), caller=fail)
    assert result["status"] == "fallback"
    assert "secret-api-key" not in json.dumps(result)


def test_gemini_single_attempt_and_no_key_in_audit(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret")
    def call(*args, **kwargs):
        assert kwargs["max_retries"] == 1
        assert "api_key" not in kwargs  # shared pool owns rotation/fallback
        return '{"groups":[["R1","R2"]]}'
    monkeypatch.setattr("backend.services.action_organizer.call_gemini_chat", call)
    result = organize_actions(build_action_evidence(state()))
    assert result["status"] == "validated"
    assert "test-secret" not in json.dumps(result)


def test_a5_applies_order_and_keeps_audit(monkeypatch):
    from backend.agents.a5_drafting_specialist import a5_drafting_specialist
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("EOC_ACTION_ORGANIZATION", "on")
    monkeypatch.setattr("backend.agents.a5_drafting_specialist._generate_narrative", lambda *_: (None, "fallback"))
    monkeypatch.setattr("backend.services.action_organizer.call_ollama_chat", lambda *a, **kw: '{"groups":[["R2","R1"]]}')
    output = a5_drafting_specialist({**state(), "run_id": "test", "organize_actions": True})
    draft = output["draft_report"]
    assert draft["action_organization"]["applied"]
    assert draft["body"].index("尚待救援34人") < draft["body"].index("支援12人")
    assert draft["action_evidence"]["records"][0]["original_text"] == "支援12人"
    from backend.services.value_provenance import run_value_source_check
    checked = run_value_source_check({**state(), **output})
    targeted = [r for r in checked["records"] if r["rendered"] in {"12", "34"}]
    assert targeted and all(r["status"] == "sourced" for r in targeted)


def test_changed_snapshot_cannot_be_applied():
    original = state()
    pack = build_action_evidence(original)
    result = organize_actions(pack, caller=lambda *_: '{"groups":[["R2","R1"]]}')
    original["raw_evidence"][0]["content"]["content"] = "已完成救援"
    with pytest.raises(ValueError, match="快照不同"):
        apply_action_order(original, pack, result)
