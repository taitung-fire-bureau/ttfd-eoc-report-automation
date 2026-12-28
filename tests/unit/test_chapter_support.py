from backend.services.chapter_support import chapter_support
import copy
import pytest


def audit(body, raw='航線今日全日停止行駛。', traces=None):
    return chapter_support({'draft_report': {'body': body}, 'raw_evidence': [
        {'evidence_id': 'E1', 'content': {'content': raw}}], 'value_trace': traces or []})


def test_exact_text_is_not_semantic_pass():
    result = audit('## 交通\n航線今日全日停止行駛。\n航線今日全日正常行駛。')
    assert result['counts'] == {'text_match': 1, 'unmatched': 1}
    assert result['chapters'][0]['items'][0]['matches'][0]['evidence_id'] == 'E1'
    assert '不是逐句語意驗證' in result['limitation']


def test_table_header_excluded_and_trace_not_borrowed_from_other_cell():
    result = audit('## 資料\n| 地點 | 人數 |\n|---|---|\n| 甲鄉 | 12 |', traces=[{'line_no': 4, 'column_index': 1}])
    items = result['chapters'][0]['items']
    assert [i['status'] for i in items] == ['unmatched', 'numeric_only']
    assert [i['column'] for i in items] == [1, 2]


def test_number_or_short_common_word_is_not_text_support():
    result = audit('## 資料\n176\n正常', raw='今日停水176戶，其他地區正常。')
    assert result['counts'] == {'unmatched': 2}


def test_missing_statement_does_not_hide_other_claims():
    result = audit('## 資料\n未提供，待確認\n死亡0人；其他資料未提供待確認')
    assert result['counts'] == {'missing_statement': 1, 'unmatched': 1}


def test_all_chapters_and_whitespace_preserved_in_quote():
    raw = '航線今日 全日停止行駛。'
    result = audit('## 一\n航線今日全日停止行駛。\n## 二\n不同內容。', raw)
    assert len(result['chapters']) == 2
    assert result['chapters'][0]['items'][0]['matches'][0]['quote'] == raw


def water_state():
    return {'draft_report': {'body': '## 災害基本資料\n| 單位別 | 影響戶數 | 已修復 | 待修復 | 說明 |\n|---|---|---|---|---|\n| 供水處 | 176 | 176 | 0 | 已完成搶修。 |'},
            'water_facility': [{'單位別': '供水處', '影響戶數': '176', '已修復': '176', '待修復': '0', '說明': '已完成搶修。'}],
            '_value_source_registry': {'water_facility|0|說明': {'source_system': 'DB', 'source_record_id': 'water#1', 'source_field': 'water.remark'}}}


def test_structured_text_requires_exact_row_and_real_field_provenance():
    result = chapter_support(water_state())
    items = result['chapters'][0]['items']
    assert items[-1]['status'] == 'structured_text'
    assert items[-1]['structured_source']['source_field'] == 'water.remark'
    assert items[0]['status'] == 'unmatched'  # Never borrow another column's source.


def test_a5_presentation_conversion_keeps_original_source_value():
    pytest.importorskip('opencc')
    state = water_state()
    state['water_facility'][0]['單位別'] = '台灣供水處'
    state['draft_report']['body'] = state['draft_report']['body'].replace('供水處', '臺灣供水處')
    assert chapter_support(state)['counts']['structured_text'] == 1


@pytest.mark.parametrize('change', ['edited', 'duplicate', 'no_source', 'wrong_header', 'missing_field'])
def test_ambiguous_or_unverified_structured_text_stays_unmatched(change):
    state = water_state()
    if change == 'edited':
        state['draft_report']['body'] = state['draft_report']['body'].replace('176', '177')
    elif change == 'duplicate':
        state['water_facility'].append(copy.deepcopy(state['water_facility'][0]))
    elif change == 'no_source':
        state['_value_source_registry'] = {}
    elif change == 'wrong_header':
        state['draft_report']['body'] = state['draft_report']['body'].replace('說明', '預測')
    else:
        del state['_value_source_registry']['water_facility|0|說明']['source_field']
    assert chapter_support(state)['counts'].get('structured_text', 0) == 0


def narrative_audit(body, raw='台東航線9月16日全日停駛，預計影響12人。', department='觀光發展處'):
    return chapter_support({'draft_report': {'body': '## 交通\n' + body}, 'raw_evidence': [
        {'evidence_id': 'E1', 'content': {'content': raw, 'department': department}}]})


def test_narrative_prefix_and_a5_conversion_preserve_raw_quote():
    pytest.importorskip('opencc')
    result = narrative_audit('觀光發展處：臺東航線9月16日全日停駛，預計影響12人。')
    item = result['chapters'][0]['items'][0]
    assert item['status'] == 'narrative_match'
    assert item['matches'][0]['quote'].startswith('台東')
    assert item['matches'][0]['evidence_id'] == 'E1'


@pytest.mark.parametrize('body', [
    '其他單位：台東航線9月16日全日停駛，預計影響12人。',
    '觀光發展處：台東航線9月17日全日停駛，預計影響12人。',
    '觀光發展處：台東航線9月16日全日停駛，預計影響13人。',
    '觀光發展處：台東航線9月16日正常行駛，預計影響12人。',
    '觀光發展處：台東航線9月16日全日停駛，預計影響12人。已恢復通車。',
])
def test_narrative_changed_claims_or_wrong_department_do_not_match(body):
    assert narrative_audit(body)['counts'] == {'unmatched': 1}


def test_narrative_table_pipe_and_multiline_presentation():
    result = narrative_audit('觀光發展處：第一航線停止行駛。 第二航線｜改走陸路。',
                             raw='第一航線停止行駛。\n第二航線|改走陸路。')
    assert result['counts'] == {'narrative_match': 1}


def test_duplicate_sources_remain_visible_without_selecting_one_arbitrarily():
    source = {'content': {'department': '觀光發展處', 'content': '第一航線今日全日停止行駛。'}}
    result = chapter_support({'draft_report': {'body': '## 交通\n觀光發展處：第一航線今日全日停止行駛。'},
                              'raw_evidence': [{**source, 'evidence_id': 'E1'}, {**source, 'evidence_id': 'E2'}]})
    assert len(result['chapters'][0]['items'][0]['matches']) == 2


@pytest.mark.parametrize('text', ['未提供', '資料未齊', '詳見通報內容，狀態待確認'])
def test_explicit_missing_markers_are_not_failed_matches(text):
    assert audit('## 資料\n'+text)['counts'] == {'missing_statement': 1}


@pytest.mark.parametrize('text', ['—', '無', '0', '無災情；未提供'])
def test_ambiguous_or_factual_text_is_not_reclassified_as_missing(text):
    assert audit('## 資料\n'+text)['counts'] == {'unmatched': 1}


@pytest.mark.parametrize('change', ['none', 'wrong_category', 'changed_body', 'duplicate', 'missing_id'])
def test_case_category_is_bound_to_unique_full_narrative(change):
    body = '本日已派遣救援人員12人。'
    source = {'evidence_id': 'E1', 'content': {'department': '消防局', 'category': '消防救災', 'content': body}}
    state = {'draft_report': {'body': '## 重點處置\n| 案件編號 | 災情類別 | 內容 | 處理情形 |\n|---|---|---|---|\n| 1 | 消防救災 | 消防局：'+body+' | 詳見通報內容，狀態待確認 |'}, 'raw_evidence': [source]}
    if change == 'wrong_category':
        source['content']['category'] = '交通'
    elif change == 'changed_body':
        source['content']['content'] = body.replace('12', '13')
    elif change == 'duplicate':
        state['raw_evidence'].append(copy.deepcopy(source))
    elif change == 'missing_id':
        del source['evidence_id']
    item = chapter_support(state)['chapters'][0]['items'][1]
    assert item['status'] == ('structured_text' if change == 'none' else 'unmatched')
