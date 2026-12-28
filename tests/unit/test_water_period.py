import pytest
from backend.services.water_period import consistent_daily_total
from backend.services.source_review_candidates import review_candidates


def test_daily_arithmetic_explains_period_hint_without_changing_values():
    text = '1.9/16 停水176戶，復水176戶。2.9/17 停水12,000戶，復水12,000戶。3.截至9/18 0900 曾經停水12,176戶，復水12,176戶。'
    assert consistent_daily_total(text)['total'] == 12176
    state = {'water_facility': [{'單位別': '水公司', '影響戶數': '176'}], 'raw_evidence': [{'evidence_id': 'water', 'content': {'category': '維生管線(自來水)', 'department': '水公司', 'content': text}}]}
    result = review_candidates(state)[0]
    assert '176＋12,000＝12,176' in result['question']
    assert '不是加總錯誤' in result['question']
    assert result['kind'] == 'water_count'  # preserve existing saved-record links
    assert state['water_facility'][0]['影響戶數'] == '176'


@pytest.mark.parametrize('text', [
    '9/16停水176戶，9/17停水12,000戶。曾經停水13,000戶。',
    '9/16停水176戶，9/16停水176戶。曾經停水352戶。',
    '9/16停水176戶。曾經停水176戶。',
    '9/16停水176戶，9/17停水12,000戶。曾經停水12,176戶；曾經停水13,000戶。',
])
def test_ambiguous_or_inconsistent_text_does_not_claim_correct_sum(text):
    assert consistent_daily_total(text) is None
