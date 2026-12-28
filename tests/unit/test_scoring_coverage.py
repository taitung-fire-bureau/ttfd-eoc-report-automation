from backend.services.scoring_coverage import coverage_manifest, MAX_PROMPT_BYTES
from backend.agents import agent_b_scorer as scorer


def test_manifest_covers_every_character_including_tail():
    body = '# 報告\n前言\n## 災情簡要\n' + '文字' * 2000 + '\n## 最末章\n鏟裝車20台'
    manifest = coverage_manifest(body)
    assert ''.join(body[s['start']:s['end']] for s in manifest['sections']) == body
    assert sum(s['characters'] for s in manifest['sections']) == len(body)
    assert manifest['sections'][-1]['title'] == '最末章'


def test_all_four_judges_receive_full_report_and_persist_coverage(monkeypatch):
    body = '## 重點處置作為\n' + '待命\n' * 900 + '\n## 後段\n鏟裝車20台'
    prompts = []
    def call(**kwargs):
        prompts.append(kwargs['user_prompt'])
        assert kwargs['context_window'] == 65536
        return '0.95'
    monkeypatch.setenv('AGENT_B_LLM_PROVIDER', 'ollama')
    monkeypatch.setattr(scorer, 'call_ollama_chat', call)
    result = scorer.agent_b_scorer({'draft_report': {'body': body}, 'evidence_chunks': []})
    assert len(prompts) == 4 and all(body in p for p in prompts)
    coverage = result['scorecard']['scoring_coverage']
    assert coverage['status'] == 'completed'
    assert coverage['body_characters'] == len(body)
    assert '評分範圍：完整正文' in result['scorecard']['agent_feedback']
    assert result['scorecard']['rubric_snapshot']['evaluation_scope'] == 'full-report-v1'
    assert [c['dimension'] for c in coverage['calls']] == ['faithfulness', 'context_recall', 'answer_relevancy', 'coherence']


def test_over_capacity_is_unassessed_never_prefix_pass(monkeypatch):
    def never(**kwargs): raise AssertionError('Oversized report must not call model')
    monkeypatch.setattr(scorer, 'call_ollama_chat', never)
    monkeypatch.setattr(scorer, 'call_gemini_chat', never)
    result = scorer.agent_b_scorer({'draft_report': {'body': '字' * MAX_PROMPT_BYTES}})
    card = result['scorecard']
    assert card['overall_weighted_score'] is None
    assert card['scoring_coverage']['status'] == 'incomplete'
    assert '未截斷' in card['ai_quality_detail']


def test_final_dimension_failure_keeps_incomplete_audit(monkeypatch):
    replies = iter(['0.95', '0.95', '0.95', None])
    monkeypatch.setenv('AGENT_B_LLM_PROVIDER', 'ollama')
    monkeypatch.setattr(scorer, 'call_ollama_chat', lambda **kw: next(replies))
    card = scorer.agent_b_scorer({'draft_report': {'body': '## 報告\n內容'}})['scorecard']
    assert card['overall_weighted_score'] is None
    assert card['scoring_coverage']['status'] == 'incomplete'
    assert card['scoring_coverage']['calls'][-1]['status'] == 'unavailable'
