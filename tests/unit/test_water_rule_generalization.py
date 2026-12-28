import json
from pathlib import Path
import pytest
from backend.services.water_period import assess_daily_total
from backend.services.source_review_candidates import review_candidates
from backend.services.report_composer import _section_3

CASES = json.loads((Path(__file__).parents[1] / 'golden/water_rule_generalization.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('case', CASES, ids=lambda case: case['id'])
def test_supported_arithmetic_and_explicit_abstention(case):
    result = assess_daily_total(case['text'])
    assert result['status'] == case['expected']
    if result['status'].startswith('arithmetic_'):
        assert '不證明期間完整或用戶未重複' in result['reason']


@pytest.mark.parametrize('a,b', [(1, 2), (100, 0), (999, 1001), (80000, 240000)])
def test_values_are_not_hardcoded(a, b):
    text = f'8/1停水{a:,}戶；8/2停水{b:,}戶。曾經停水{a+b:,}戶。'
    assert assess_daily_total(text)['status'] == 'arithmetic_equal'


def test_occurrences_do_not_trigger_household_comparison_in_either_surface():
    event = {'category': '維生管線(自來水)', 'department': '水公司', 'content': '曾經停水300戶次。'}
    rows = [{'單位別': '水公司', '影響戶數': '100'}]
    assert review_candidates({'water_facility': rows, 'raw_evidence': [{'content': event}]}) == []
    assert '供水統計期間待確認' not in _section_3([], [], water_facility=rows, water_events=[event])
