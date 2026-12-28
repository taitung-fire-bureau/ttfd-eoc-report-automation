import importlib
import json
from backend.scripts import run_pipeline as rp
from backend.services import bounded_rewrite, db


def test_only_final_rewritten_body_is_registered_for_approval(monkeypatch):
    before = '# 報告\n## 重點處置\n目前持續辦理協調作業。\n'
    after = before.replace('目前持續辦理協調作業。', '目前持續協調。')
    def patch(module, name, fn):
        monkeypatch.setattr(importlib.import_module(module), name, fn)
    patch('backend.services.pipeline_board_enrich', 'enrich_state_from_board',
          lambda s: {'event':'測試事件', 'sourceUsed':'db'})
    patch('backend.services.dispatch_sheet', 'enrich_dispatch', lambda *a: None)
    patch('backend.agents.a3_anomaly_auditor', 'a3_anomaly_auditor', lambda s: {})
    patch('backend.agents.a4_context_manager', 'a4_context_manager',
          lambda s: {'d_state_vector':{},'evidence_chunks':[]})
    patch('backend.agents.format_validation_gate', 'format_validation_gate',
          lambda s: {'format_gate_passed':True, 'format_gate_violations':[]})
    patch('backend.agents.a5_drafting_specialist', 'a5_drafting_specialist',
          lambda s: {'draft_report':{'body':before}, 'value_trace':[]})
    patch('backend.agents.value_source_gate', 'value_source_gate', lambda s:
          {'value_provenance_summary':{'status':'ok','unsourced_count':0}, 'value_provenance':[]})
    checked = []
    def numeric(**kw):
        checked.append(kw['draft_body'])
        return {'publicationAllowed':True, 'checks':[], 'status':'passed'}
    patch('backend.services.numeric_validation', 'validate_numeric_report', numeric)
    def score(s):
        changed = s['draft_report']['body'] == after
        return {'scorecard':{'verdict':'PASS' if changed else 'FAIL', 'redo_flag':not changed,
            'overall_weighted_score':.9 if changed else .8, 'rubric_hash':'frozen',
            'faithfulness':.9, 'context_recall':.9, 'answer_relevancy':.9, 'coherence':.9}}
    patch('backend.agents.agent_b_scorer', 'agent_b_scorer', score)
    monkeypatch.setattr(bounded_rewrite, 'propose', lambda *a: {'edits':[{
        'line':3, 'before':'目前持續辦理協調作業。', 'after':'目前持續協調。'}]})
    monkeypatch.setattr(bounded_rewrite, 'check_meaning', lambda *a: {'status':'passed','issues':[]})
    patch('backend.services.chapter_review', 'review_chapters', lambda body: {'body':body})
    registered = []
    monkeypatch.setattr(rp, '_record_draft_manifest', lambda run, s, draft, seq:
                        registered.append(draft['body']) or {'saved':True})
    result = rp.run_pipeline({'data':{},'runId':'RUN-REWRITE-INTEGRATION','reportSeq':1})
    assert result['draftReport']['body'] == after
    assert registered == [after]
    assert checked == [before, after]
    assert result['scorecard']['chapter_review']['body'] == after
    assert result['retryCount'] == 1
    with db.connect(db.get_db_path()) as conn:
        row = conn.execute('SELECT payload FROM automatic_rewrite_history WHERE run_id=?',
                           ('RUN-REWRITE-INTEGRATION',)).fetchone()
    saved = json.loads(row['payload'])
    assert saved['attempts'][0]['before'] == before
    assert saved['attempts'][0]['after'] == after
    assert saved['accepted_count'] == 1
