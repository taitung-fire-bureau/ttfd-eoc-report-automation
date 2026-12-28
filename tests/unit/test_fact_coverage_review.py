import json
import pytest
from backend.services.fact_coverage_review import review_fact_coverage

FACTS = [{'id': 'F1', 'text': '消防局持續救援。'}, {'id': 'F2', 'text': '收容人數未知。'}]
BODY = '消防局持續救援。\n收容人數未知。'


def row(key='F1', status='covered', citations=None):
    return dict(id=key, status=status, reason='比對結果', citations=citations if citations is not None else [{'line': 1}])


def run(rows):
    return review_fact_coverage(BODY, FACTS, caller=lambda *_: json.dumps({'facts': rows}))


def test_deterministic_count_and_raw_audit():
    result = run([row(), row('F2', 'missing', [])])
    assert result['score'] == .5
    assert result['counts']['missing'] == 1
    assert result['raw_response'] and result['prompt_sha256']
    assert result['facts'][0]['citations'][0]['quote'] == '消防局持續救援。'


@pytest.mark.parametrize('rows', [
    [row()], [row(), row()], [row(), row('F9')],
    [row(citations=[]), row('F2', 'missing', [])],
    [row(citations=[{'line': 1, 'quote': '捏造原文'}]), row('F2', 'missing', [])],
    [row(citations=[{'line': True, 'quote': '消防局持續救援。'}]), row('F2', 'missing', [])],
    [row(citations=[{'line': 999}]), row('F2', 'missing', [])],
    [row(status='pass'), row('F2', 'missing', [])],
])
def test_invalid_results_never_become_scores(rows):
    result = run(rows)
    assert result['status'] == 'unavailable'
    assert result['score'] is None


def test_uncertainty_not_covered():
    assert run([row('F1', 'uncertain', []), row('F2', 'missing', [])])['score'] == 0


def test_outage_does_not_pass():
    def fail(*_):
        raise RuntimeError('offline')
    assert review_fact_coverage(BODY, FACTS, caller=fail)['score'] is None


def test_over_capacity_does_not_silently_truncate_or_call_model():
    def forbidden(*_):
        pytest.fail('oversized report must not reach model')
    result = review_fact_coverage('長篇報告' * 10000, FACTS, caller=forbidden)
    assert result['score'] is None
    assert '容量' in result['reason']


@pytest.mark.parametrize('line', [2, 3])
def test_blank_or_heading_cannot_be_supporting_evidence(line):
    response = json.dumps({'facts': [row(citations=[{'line': line}]), row('F2', 'missing', [])]})
    result = review_fact_coverage('正文\n\n## 標題', FACTS, caller=lambda *_: response)
    assert result['status'] == 'unavailable'
    assert result['score'] is None
