import copy
import json
import pytest
from backend.services.bounded_rewrite import apply_edits, run_bounded_rewrite, bind_edits


def test_source_ids_bind_to_exact_server_text_and_preserve_newlines():
    body = '# 報告\r\n仍未確認災情。\r\n仍未確認災情。\r\n'
    edits = bind_edits(body, [{'id': 'L3', 'after': '災情仍待確認。', 'reason': '措辭'}])
    assert edits[0]['before'] == '仍未確認災情。'
    assert apply_edits(body, edits) == '# 報告\r\n仍未確認災情。\r\n災情仍待確認。\r\n'


@pytest.mark.parametrize('edits', [
    [{'id':'L1','after':'改標題','reason':'x'}],
    [{'id':'L9','after':'不存在','reason':'x'}],
    [{'id':' L2','after':'錯誤識別','reason':'x'}],
    [{'id':'L2','after':'已出動 30 人','reason':'x'}],
    [{'id':'L2','after':'新文','reason':'x','before':'假原文'}],
    [{'id':'L2','after':'新文','reason':'x'}] * 2,
    [{'id': [], 'after':'新文','reason':'x'}],
])
def test_invalid_ids_and_protected_changes_are_rejected(edits):
    with pytest.raises(ValueError):
        bind_edits('# 標題\n持續查證。\n', edits)


def test_proposer_records_raw_response_and_binds_server_original(monkeypatch):
    from backend.services.bounded_rewrite import propose, digest
    monkeypatch.setenv('CHAPTER_REVIEW_LLM_PROVIDER', 'ollama')
    body = '# 報告\n農業處尚未確認是否受損。\n'
    raw = json.dumps({'edits': [{'id': 'L2', 'after': '農業處仍未確認是否受損。', 'reason': '措辭'}]})
    def model(system, prompt, **kwargs):
        assert json.loads(prompt)['editable_lines'] == [{'id': 'L2', 'text': body.splitlines()[1]}]
        return raw
    monkeypatch.setattr('backend.isa.primitives.call_ollama_chat', model)
    record = propose(body, '改善文字')
    assert record['source_sha256'] == digest(body)
    assert record['raw_response'] == raw
    assert record['edits'][0]['before'] == '農業處尚未確認是否受損。'
    assert record['version'] == 'bounded-text-rewrite-v2'

BODY = '# 報告\n## 重點處置作為\n持續協助現場處置。\n| 人數 |\n| 20 |\n'

def score(n, verdict='FAIL', redo=True):
    return dict(overall_weighted_score=n, verdict=verdict, redo_flag=redo, rubric_hash='frozen',
                faithfulness=.9, context_recall=.9, answer_relevancy=n, coherence=n)

def state():
    return {'draft_report': {'body': BODY}, 'scorecard': score(.8), 'value_trace': [],
            'numeric_validation': {'publicationAllowed': True}, 'active_errors': []}

def proposal(before, _):
    line = before.splitlines()[2]
    return {'edits': [{'line': 3, 'before': line, 'after': line.replace('。', '並持續協調。')}]}

def semantic(*a):
    return {'status': 'passed', 'issues': []}

def gate(s):
    return {'value_provenance_summary': {'status': 'ok', 'unsourced_count': 0}, 'value_provenance': []}

def run(s=None, **kw):
    defaults = dict(scorer=lambda s: {'scorecard': score(.9, 'PASS', False)},
                    proposer=proposal, semantic=semantic, gate=gate)
    return run_bounded_rewrite(s or state(), **{**defaults, **kw})

def test_accepts_improvement_without_mutating_original():
    original = state(); before = copy.deepcopy(original)
    result = run(original)
    assert original == before
    assert result['scorecard']['rewrite_history']['accepted_count'] == 1
    assert result['human_review_required'] is True
    assert result['draft_report']['body'].endswith('| 20 |\n')
    assert result['retry_count'] == 1

@pytest.mark.parametrize('line,before,after', [(4, '| 人數 |', '| 人員 |'),
    (5, '| 20 |', '| 21 |'), (2, '## 重點處置作為', '## 其他'),
    (3, '持續協助現場處置。', '已出動30人。'), (3, '錯誤的原文', '改善。')])
def test_rejects_protected_or_unbound_edits(line, before, after):
    with pytest.raises(ValueError):
        apply_edits(BODY, [{'line':line, 'before':before, 'after':after}])

def test_numeric_block_never_calls_writer():
    s = state(); s['numeric_validation']['publicationAllowed'] = False
    result = run(s, proposer=lambda *a: pytest.fail('must not rewrite blocked data'))
    assert result['retry_count'] == 0
    assert result['draft_report']['body'] == BODY

@pytest.mark.parametrize('verdict,redo', [('PASS', False), ('NOT_ASSESSED', False), ('FAIL', False)])
def test_no_retry_for_pass_unavailable_or_manual_escalation(verdict, redo):
    s = state(); s['scorecard'] = score(.8, verdict, redo)
    result = run(s, proposer=lambda *a: pytest.fail('must not call writer'))
    assert result['retry_count'] == 0

def test_changed_meaning_is_rejected_before_scoring():
    result = run(semantic=lambda *a: {'status':'blocked','issues':['事實不同']},
                 scorer=lambda *a: pytest.fail('must not score rejected facts'))
    assert result['draft_report']['body'] == BODY
    assert result['scorecard']['rewrite_history']['attempts'][0]['semantic']['status'] == 'blocked'

@pytest.mark.parametrize('new', [score(.79), {**score(.95), 'faithfulness': .7}, {**score(.95), 'rubric_hash': 'changed'}])
def test_regression_or_rubric_change_preserves_original(new):
    result = run(scorer=lambda *a: {'scorecard':new})
    assert result['draft_report']['body'] == BODY
    assert result['scorecard']['overall_weighted_score'] == .8

def test_never_exceeds_two_attempts_and_keeps_both_versions():
    result = run(max_attempts=99, scorer=lambda s: {'scorecard':score(.8+s['retry_count']*.01)})
    history = result['scorecard']['rewrite_history']
    assert len(history['attempts']) == 2
    assert history['accepted_count'] == 2
    assert history['attempts'][0]['after'] == history['attempts'][1]['before']
    assert result['human_review_required'] is True

def test_failed_second_attempt_keeps_first_improvement():
    def scorer(s):
        return {'scorecard': score(.81 if s['retry_count']==1 else .7)}
    result = run(scorer=scorer)
    history = result['scorecard']['rewrite_history']
    assert result['draft_report']['body'] == history['attempts'][0]['after']
    assert history['accepted_count'] == 1

def test_numeric_recheck_failure_preserves_original():
    result = run(gate=lambda s: {'value_provenance_summary':{'unsourced_count':1}},
                 scorer=lambda *a: pytest.fail('must not score'))
    assert result['draft_report']['body'] == BODY

def test_writer_outage_is_recorded_and_never_changes_draft():
    result = run(proposer=lambda *a: {'error':'模型無法回應'})
    assert result['draft_report']['body'] == BODY
    assert result['scorecard']['rewrite_history']['reason'] == '模型無法回應'
