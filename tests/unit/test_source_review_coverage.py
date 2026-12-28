from backend.services.source_review_candidates import review_assessment


def assess(text='', category='交通運輸(鐵路、公車、船班、航空)'):
    return review_assessment({'raw_evidence': [{'content': {'category': category, 'content': text}}]})


def test_empty_snapshot_is_not_checked_success():
    result = review_assessment({})
    assert not result['findings']
    assert all(item['status'] == 'no_data' for item in result['coverage'])


def test_supported_no_finding_is_distinct_from_unsupported():
    supported = assess('綠島航線：台東⇄綠島正常。')
    unknown = assess('綠島航線：另行公告。')
    assert supported['coverage'][0]['status'] == 'checked'
    assert supported['coverage'][0]['finding_count'] == 0
    assert unknown['coverage'][0]['status'] == 'undetermined'
    assert not unknown['findings']


def test_mixed_supported_and_unknown_is_partial():
    result = assess('綠島航線：台東⇄綠島正常。\n蘭嶼航線：另行公告。')
    assert result['coverage'][0]['status'] == 'partial'


def test_unsupported_date_and_water_are_not_verified():
    assert assess('1.海運：昨日停駛，今日恢復。')['coverage'][1]['status'] == 'undetermined'
    assert assess('昨日停水一百戶。', '維生管線(自來水)')['coverage'][2]['status'] == 'undetermined'
