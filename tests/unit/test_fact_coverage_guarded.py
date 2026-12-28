import json
from backend.services.fact_coverage_guarded import chunks, quantities, review_guarded_coverage


def caller_for(status='covered'):
    def call(_system, prompt):
        data = json.loads(prompt)
        return json.dumps({'facts': [{'id': f['id'], 'status': status,
            'citations': [{'line': 1}] if status != 'missing' else [], 'reason': 'test'} for f in data['facts']]})
    return call


def test_unit_alias_and_numeric_normalization():
    assert quantities('1,200名人員') == quantities('1200.0人')
    assert quantities('12人') != quantities('12輛')


def test_chunking_preserves_blank_lines_and_positions():
    body = '正文\n\n另一段\n\n末段'
    parts = list(chunks(body, max_lines=2))
    assert [n for n, _ in parts] == [1, 3, 5]
    assert ''.join(text for _, text in parts).splitlines() == body.splitlines()


def test_wrong_unit_cannot_remain_covered():
    r = review_guarded_coverage('已派12輛車輛', [{'id': 'F1', 'text': '已派12名人員'}], caller=caller_for())
    assert r['facts'][0]['status'] == 'uncertain'
    assert r['score'] == 0
    assert r['facts'][0]['guards'][0]['code'] == 'quantity_or_unit_mismatch'


def test_matching_quantity_stays_covered():
    r = review_guarded_coverage('已派12人', [{'id': 'F1', 'text': '已派12名人員'}], caller=caller_for())
    assert r['score'] == 1


def test_every_line_is_scanned_and_global_citation_is_bound():
    body = '\n'.join('正文' for _ in range(91))
    calls = []
    def call(system, prompt):
        calls.append(prompt)
        return caller_for('contradicted' if len(calls) == 3 else 'covered')(system, prompt)
    result = review_guarded_coverage(body, [{'id': 'F1', 'text': '正文'}], caller=call)
    assert result['scanned_lines'] == 91
    assert result['facts'][0]['status'] == 'contradicted'
    assert result['facts'][0]['citations'][0]['line'] == 91
    assert [start for start, _ in chunks(body)] == [1, 46, 91]


def test_failed_chunk_cannot_produce_partial_score():
    calls = []
    def call(system, prompt):
        calls.append(prompt)
        return caller_for()(system, prompt) if len(calls) == 1 else '{}'
    r = review_guarded_coverage('\n'.join(['正文'] * 46), [{'id': 'F1', 'text': '正文'}], caller=call)
    assert r['score'] is None
    assert len(r['chunks']) == 1
    assert len(r['attempts']) == 2


def test_extra_vehicle_does_not_change_person_count():
    r = review_guarded_coverage('已派12人及2輛車輛', [{'id': 'F1', 'text': '已派12名人員'}], caller=caller_for())
    assert r['score'] == 1


def test_same_unit_multiple_entities_still_needs_review():
    r = review_guarded_coverage('消防12人及警察8人', [{'id': 'F1', 'text': '消防12人'}], caller=caller_for())
    assert r['facts'][0]['status'] == 'uncertain'


def test_split_retry_keeps_audit_and_complete_line_coverage():
    calls = []
    def call(system, prompt):
        calls.append(prompt)
        return '{}' if len(calls) == 1 else caller_for()(system, prompt)
    r = review_guarded_coverage('\n'.join(['正文'] * 10), [{'id': 'F1', 'text': '正文'}], caller=call)
    assert r['scanned_lines'] == 10
    assert len(r['attempts']) == 3
    assert [c['start_line'] for c in r['chunks']] == [1, 6]
    assert r['attempts'][0]['review']['status'] == 'unavailable'


def test_retry_limit_stops_without_score():
    r = review_guarded_coverage('\n'.join(['正文'] * 10), [{'id': 'F1', 'text': '正文'}], caller=lambda *_: '{}')
    assert r['score'] is None
    assert len(r['attempts']) == 2


def test_global_call_budget_never_silently_skips_remaining_chunks():
    calls = []
    def call(system, prompt):
        calls.append(prompt)
        if len(json.loads(prompt)['report_lines']) == 45:
            return '{}'
        return caller_for()(system, prompt)
    r = review_guarded_coverage('\n'.join(['正文'] * 900), [{'id': 'F1', 'text': '正文'}], caller=call)
    assert len(calls) == 40
    assert r['score'] is None
    assert '40' in r['reason']


def test_segment_prompt_is_recorded_exactly_as_sent():
    from backend.services.fact_coverage_guarded import SEGMENT_SYSTEM
    sent = []
    def call(system, prompt):
        sent.append(system)
        return caller_for()(system, prompt)
    r = review_guarded_coverage('來源未知', [{'id':'F1', 'text':'來源未知'}], caller=call)
    assert sent == [SEGMENT_SYSTEM]
    assert r['attempts'][0]['review']['system_prompt'] == SEGMENT_SYSTEM


def test_unlocated_uncertainty_is_invalid_not_silently_covered():
    r = review_guarded_coverage('來源未知', [{'id':'F1', 'text':'來源未知'}],
        caller=lambda *_: json.dumps({'facts':[{'id':'F1','status':'uncertain','citations':[], 'reason':'不確定'}]}))
    assert r['score'] is None
    assert r['attempts'][0]['review']['reason'] == '段落不確定判定未引用歧義位置'
