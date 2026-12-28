from copy import deepcopy
import pytest
from backend.services.action_evidence import build_action_evidence, validate_organization_plan
from backend.agents.a5_drafting_specialist import a5_drafting_specialist

SOURCE = {"source_system": "TTFD_BOARD_DB", "source_locator": "board", "source_record_id": "eventdetail#1", "source_field": "eventdetail.content"}
def evidence(text, category="消防救災", source=SOURCE):
    return {"source_type": "Fire_Dept_Scraper", "source": source,
            "content": {"content": text, "department": "消防局", "category": category}}
def plan(pack):
    return {"source_digest": pack["digest"], "groups": [{"segment_ids": r["segment_ids"]} for r in pack["records"]]}

def test_all_events_and_tail_retained_without_character_limit():
    text = "前段\n" + "通報原文。" * 700 + "尚未撤離 987654 人。"
    state = {"raw_evidence": [evidence(text) for _ in range(12)]}
    pack = build_action_evidence(state, chunk_chars=101)
    assert pack["coverage"]["records"] == 12
    for record in pack["records"]:
        segments = [s for s in pack["segments"] if s["record_id"] == record["id"]]
        assert "".join(s["quote"] for s in segments) == text
        assert any(n["text"] == "987654" for n in record["numeric_mentions"])
        assert all(s["quote"] == text[s["start"]:s["end"]] for s in segments)
    assert pack["coverage"]["omitted_characters"] == 0
    assert validate_organization_plan(pack, plan(pack))

def test_routes_match_report_chapter_and_absent_source_is_visible():
    pack = build_action_evidence({"raw_evidence": [evidence("無新增災情", source=None), evidence("停班", "停班停課"), evidence("重要通報", "重要即時訊息")]})
    assert pack["coverage"]["records"] == 2
    assert pack["records"][1]["section"] == "重要即時訊息"
    assert pack["status"] == "needs_source_review"
    with pytest.raises(ValueError, match="來源尚未完整"):
        validate_organization_plan(pack, plan(pack))

@pytest.mark.parametrize("change", ["drop", "duplicate", "unknown", "reverse", "rewrite", "stale"])
def test_proposals_cannot_drop_duplicate_invent_rewrite_or_use_old_sources(change):
    pack = build_action_evidence({"raw_evidence": [evidence("尚未撤離12人；處置中") ]}, chunk_chars=4)
    proposal = plan(pack)
    ids = proposal["groups"][0]["segment_ids"] = list(proposal["groups"][0]["segment_ids"])
    if change == "drop": ids.pop()
    if change == "duplicate": ids.append(ids[0])
    if change == "unknown": ids[0] = "invented"
    if change == "reverse": ids.reverse()
    if change == "rewrite": proposal["groups"][0]["text"] = "已撤離12人"
    if change == "stale": proposal["source_digest"] = "old"
    with pytest.raises(ValueError): validate_organization_plan(pack, proposal)

def test_tampered_snapshot_and_input_mutation():
    raw = evidence("未撤離12人")
    before = deepcopy(raw)
    pack = build_action_evidence({"raw_evidence": [raw]})
    assert raw == before
    proposal = plan(pack)
    pack["segments"][0]["quote"] = "已撤離12人"
    with pytest.raises(ValueError, match="指紋"):
        validate_organization_plan(pack, proposal)

def test_a5_persists_package_without_claiming_ai_summary(monkeypatch):
    monkeypatch.setattr("backend.agents.a5_drafting_specialist._generate_narrative", lambda *_: (None, "fallback"))
    result = a5_drafting_specialist({"run_id": "test", "report_seq": 1, "raw_evidence": [evidence("支援12人，持續待命。") ]})
    package = result["draft_report"]["action_evidence"]
    assert package["mode"] == "source_preparation_only"
    assert package["records"][0]["original_text"] == "支援12人，持續待命。"
    assert "支援12人，持續待命。" in result["draft_report"]["body"]


def test_extra_chapter_text_cannot_silently_claim_complete_coverage():
    pack = build_action_evidence({"raw_evidence": [evidence("支援待命")], "case_remark": "另有支援2人"})
    assert pack["status"] == "needs_source_review"
    assert pack["issues"][0]["field"] == "case_remark"
    with pytest.raises(ValueError): validate_organization_plan(pack, plan(pack))


def test_saved_js_integer_representation_keeps_snapshot_valid():
    pack = build_action_evidence({"raw_evidence": [evidence("鏟裝車20台、藥劑2.5公升")]})
    proposal = plan(pack)
    for mention in pack["records"][0]["numeric_mentions"]:
        if float(mention["value"]).is_integer():
            mention["value"] = int(mention["value"])
    assert validate_organization_plan(pack, proposal)
    pack["records"][0]["numeric_mentions"][0]["value"] = 21
    with pytest.raises(ValueError, match="指紋"):
        validate_organization_plan(pack, proposal)
