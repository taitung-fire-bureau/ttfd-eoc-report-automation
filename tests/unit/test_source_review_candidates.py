import pytest
from backend.services.source_review_candidates import review_candidates


def state(text, body=None):
    return {'draft_report': {'body': text if body is None else body}, 'raw_evidence': [
        {'evidence_id': 'EVD-test', 'content': {'category': '交通運輸(鐵路、公車、船班、航空)',
          'department': '測試處', 'content': text}}]}


@pytest.mark.parametrize('text,expected', [
    ('(2)綠島航線：台東⇄蘭嶼全日停駛。', 1),
    ('(2)綠島航線：台東⇄綠島全日停駛。', 0),
    ('蘭嶼航線：臺東至綠島停駛。', 1),
    ('綠島航線：台東⇄綠島停駛；台東⇄蘭嶼亦停駛。', 0),
    ('綠島航線：尚待確認。', 0),
])
def test_route_scope_and_exact_quote(text, expected):
    results = review_candidates(state(text))
    assert len(results) == expected
    for item in results:
        start, end = item['source_range']
        assert text[start:end] == item['quote']
        assert item['report_lines'] == [1]


def test_multiple_dates_are_questions_not_errors():
    text = '4.鐵路行駛概況\n7月10日部分停駛，9月16日恢復。\n二、活動資訊：8月1日開展'
    results = review_candidates(state(text))
    assert len(results) == 1
    assert '歷史回顧' in results[0]['question']
    assert '8月1日' not in results[0]['quote']
    assert results[0]['status'] == '待人工確認，非錯誤判定'


def test_repeated_date_is_not_multiple_dates_and_missing_quote_not_fabricated():
    assert not review_candidates(state('1.海運：9月16日停駛，9月16日更新。'))
    results = review_candidates(state('綠島航線：台東⇄蘭嶼停駛。', body='來源未引用'))
    assert results[0]['report_lines'] == []


def test_report_spelling_normalization_does_not_change_route_or_date():
    text = '綠島航線：9月16日台東⇄蘭嶼停駛。'
    assert review_candidates(state(text, text.replace('台東', '臺東')))[0]['report_lines'] == [1]
    assert not review_candidates(state(text, text.replace('蘭嶼', '綠島')))[0]['report_lines']
    assert not review_candidates(state(text, text.replace('9月16日', '9月18日')))[0]['report_lines']


@pytest.mark.parametrize('text', [
    '綠島航線：替代航線台東⇄蘭嶼另行安排。',
    '1.鐵路：歷史回顧：9月16日停駛，9月18日恢復。',
    '1.海運：分日安排：9月16日停駛，9月18日正常。',
])
def test_explained_context_is_not_presented_as_a_mistake(text):
    before = state(text)
    results = review_candidates(before)
    assert len(results) == 1
    assert '可能是合理說明' in results[0]['question']
    assert results[0]['status'] == '待人工確認，非錯誤判定'
    assert before == state(text)


def test_dates_in_separate_modes_do_not_create_false_date_hint():
    text = '1.海運：9月16日停駛。\n2.空運：9月18日正常。'
    assert review_candidates(state(text)) == []


def test_mixed_route_status_does_not_erase_other_question():
    text = '綠島航線：台東⇄綠島正常，台東⇄蘭嶼停駛。\n蘭嶼航線：台東⇄綠島停駛。'
    results = review_candidates(state(text))
    assert len(results) == 1
    assert results[0]['quote'] == text.splitlines()[1]


@pytest.mark.parametrize('department,text,value,expected', [
    ('自來水單位', '截至9/18曾經停水12,176戶。', '176', 1),
    ('自來水單位', '截至9/18曾經停水176戶。', '176', 0),
    ('其他單位', '截至9/18曾經停水12,176戶。', '176', 0),
    ('自來水單位', '9/16停水176戶；9/17停水12,000戶。', '176', 0),
    ('自來水單位', '曾經停水12,176戶。', '', 0),
])
def test_water_comparison_requires_same_unit_and_explicit_cumulative_count(department, text, value, expected):
    s = state(text)
    s['raw_evidence'][0]['content'].update(category='維生管線(自來水)', department=department)
    s['water_facility'] = [{'單位別': '自來水單位', '影響戶數': value}]
    s['_value_source_registry'] = {'water_facility|0|影響戶數': {'source_record_id': 'water#136', 'source_field': 'water.affect'}}
    findings = review_candidates(s)
    assert len(findings) == expected
    if expected:
        assert findings[0]['kind'] == 'water_count'
        assert findings[0]['structured_source']['source_record_id'] == 'water#136'
        assert findings[0]['quote'] == text
        assert findings[0]['report_lines'] == [1]
        assert '12176' in findings[0]['question']
