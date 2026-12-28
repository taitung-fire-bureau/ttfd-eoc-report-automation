import copy

import pytest

from backend.services.chapter_support import chapter_support
from backend.services.text_support_context import table_context, paragraph_context, RAIN_HEADERS, WIND_HEADERS
from backend.services.report_text_rules import RAIN_NOTE, WIND_NOTE, OLD_WIND_NOTE, road_summary
from backend.services import board_export as be
from backend.services.report_composer import rainfall_class


def weather():
    return {'raw_evidence': [{'evidence_id': 'E1', 'source_type': 'CWA_API',
                             'source': {'source_record_id': 'S1', 'source_system': 'CWA_API'},
                             'content': {'station_id': 'S1', 'township': '甲鄉', 'station_name': '甲站',
                                         'rainfall_1hr': 0, 'rainfall_3hr': 1, 'rainfall_24hr': 2}}]}


def test_weather_label_and_classification_have_distinct_saved_inputs():
    state = weather()
    result = table_context(state, RAIN_HEADERS, ['甲鄉甲站', '—', '2'], '')
    assert set(result) == {0, 1}
    assert result[0]['inputs'][0]['source_record_id'] == 'S1'
    assert result[0]['inputs'][0]['values']['station_name'] == '甲站'
    assert '不代表無降雨' in result[1]['basis']


@pytest.mark.parametrize('problem', ['wrong_station', 'wrong_amount', 'duplicate', 'same_name', 'wrong_id', 'no_source', 'out_of_top'])
def test_weather_cannot_borrow_another_station_or_changed_row(problem):
    state = weather()
    cells = ['甲鄉甲站', '—', '2']
    if problem == 'wrong_station': cells[0] = '別站'
    if problem == 'wrong_amount': cells[2] = '3'
    if problem == 'duplicate': state['raw_evidence'] *= 2
    if problem == 'same_name':
        other = copy.deepcopy(state['raw_evidence'][0]); other['evidence_id'] = 'E2'
        other['source']['source_record_id'] = other['content']['station_id'] = 'S2'
        state['raw_evidence'].append(other)
    if problem == 'wrong_id': state['raw_evidence'][0]['source']['source_record_id'] = 'other'
    if problem == 'no_source': state['raw_evidence'][0].pop('source')
    if problem == 'out_of_top':
        for n in range(5):
            other = copy.deepcopy(state['raw_evidence'][0]); other['content']['rainfall_24hr'] = 10+n
            other['content']['station_name'] = f'其他{n}'; other['evidence_id'] = f'E{n+2}'
            other['source']['source_record_id'] = other['content']['station_id'] = f'S{n+2}'
            state['raw_evidence'].append(other)
    assert table_context(state, RAIN_HEADERS, cells, '') == {}


def test_missing_rain_period_is_not_classified_as_below_threshold():
    state = weather(); state['raw_evidence'][0]['content']['rainfall_1hr'] = None
    result = table_context(state, RAIN_HEADERS, ['甲鄉甲站', '—', '2'], '')
    assert set(result) == {0}


def test_wind_station_is_bound_to_complete_rendered_observation():
    state = weather(); c = state['raw_evidence'][0]['content']
    c.update(wind_speed=10.8, gust_speed=17.2)
    result = table_context(state, WIND_HEADERS, ['甲鄉甲站', '平均風6級、陣風8級'], '')
    assert result[0]['inputs'][0]['values']['gust_speed'] == 17.2
    assert not table_context(state, WIND_HEADERS, ['甲鄉甲站', '平均風7級、陣風8級'], '')


def city_fixture():
    tables = {'statusheader': [{'id': 's', 'eventheader_id': 1, 'indate': '2026-09-21 08:00:00'}],
              'citycenter': [{'id': 'c', 'statusheader_id': 's', 'level1_city': '臺東市、卑南鄉', 'level2_city': '', 'level3_city': '鹿野鄉'}]}
    state = {'emergency_setup': be.build_emergency_setup(tables, 1, '2026-09-21 09:00:00')}
    state['_value_source_registry'] = be.build_value_source_registry(tables, state, 1, '2026-09-21T09:00:00')
    return tables, state


def test_collection_and_complement_show_original_inputs_not_direct_quote():
    _, state = city_fixture()
    for row in state['emergency_setup']:
        result = table_context(state, ['類別', '成立數', '鄉鎮市名稱'], list(row.values()), '')
        assert result[2]['kind'] == 'derived_text'
        assert result[2]['inputs'][0]['values']['level1_city'] == '臺東市、卑南鄉'
    row = state['emergency_setup'][0]
    assert 2 not in table_context(state, ['類別', '成立數', '鄉鎮市名稱'], ['一級開設', '2', '臺東市、成功鎮'], '')


@pytest.mark.parametrize('value', ['臺東市', '臺東市、臺東市', '不存在鄉'])
def test_conflicting_duplicate_or_unknown_towns_have_no_derived_link(value):
    tables, state = city_fixture(); tables['citycenter'][0]['level2_city'] = value
    state['emergency_setup'] = be.build_emergency_setup(tables, 1, '2026-09-21 09:00:00')
    registry = be.build_value_source_registry(tables, state, 1, '2026-09-21T09:00:00')
    assert not any('鄉鎮市名稱' in key for key in registry)


def test_road_summary_requires_all_source_joins_and_exact_scope():
    state = {'traffic_incidents': [{'來源單位': '甲處', '內容': '道路受阻'}], '_value_source_registry': {
        'traffic_incidents|0|來源單位': {'source_record_id': 'unit#1', 'source_system': 'DB',
                                       'joined_from': {'source_record_id': 'eventdetail#1', 'source_field': 'eventdetail.unit_id'}},
        'traffic_incidents|0|內容': {'source_record_id': 'eventdetail#1'}}}
    text = road_summary(['甲處'])
    assert paragraph_context(state, text, '')['kind'] == 'derived_text'
    assert paragraph_context(state, text+'全部已恢復通行。', '') is None
    assert paragraph_context(state, road_summary(['乙處']), '') is None
    state['_value_source_registry'].pop('traffic_incidents|0|內容')
    assert paragraph_context(state, text, '') is None


def test_rules_are_separate_from_fact_support_and_old_wind_is_warning():
    state = {'draft_report': {'body': f'## 災害基本資料\n{RAIN_NOTE}\n{WIND_NOTE}\n{OLD_WIND_NOTE}'}}
    items = chapter_support(state)['chapters'][0]['items']
    assert [i['status'] for i in items] == ['report_rule', 'report_rule', 'rule_warning']
    assert all(not i['structured_source'] and not i['matches'] for i in items)
    assert paragraph_context({}, WIND_NOTE+'已發布。', '') is None


@pytest.mark.parametrize('hours,expected', [((40, 0, 0), '大雨'), ((0, 100, 0), '豪雨'), ((0, 200, 0), '大豪雨'), ((0, 0, 500), '超大豪雨'), ((0, 0, 199), '大雨')])
def test_rain_boundary_matches_reviewed_cwa_thresholds(hours, expected):
    assert rainfall_class(*hours) == expected


def test_top_count_is_recomputed_and_section_bound():
    state = weather(); state['raw_evidence'] *= 6
    assert paragraph_context(state, '（僅列前5大測站，其餘1站略）', '一、雨量')['kind'] == 'report_rule'
    assert paragraph_context(state, '（僅列前5大測站，其餘2站略）', '一、雨量') is None
    assert paragraph_context(state, '（僅列前5大測站，其餘1站略）', '二、風速') is None


def test_presented_table_headers_keep_fixed_labels_separate_from_facts():
    result = table_context({}, ['專案', '影響數目', '搶修完成（戶、處）', '尚待修復（戶、處）', '備註'],
                           ['電力', '2', '1', '1', ''], '')
    assert result[0]['kind'] == 'report_rule'
    assert set(result) == {0}
