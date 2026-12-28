import copy

from backend.services import board_export as be
from backend.services.chapter_support import chapter_support


CUTOFF = '2026-09-21T09:00:00'


def tables():
    return {'statusheader': [{'id': 's', 'eventheader_id': 1, 'indate': '2026-09-21 08:00:00'}],
            'unit': [{'id': 'u1', 'unit': '甲供水處'}, {'id': 'u2', 'unit': '乙供水處'}],
            'water': [dict(id='w'+str(i), statusheader_id='s', unit_id='u'+str(i), affect='176', repaired='176', forrepaire='0', remark='已修復') for i in (1, 2)],
            'evacuation': [dict(id='e1', statusheader_id='s', country='甲鄉', village='甲村', point='甲路', house='甲活動中心', predict='5', real='5', total='5')],
            'shelter': [dict(id='h1', statusheader_id='s', country='甲鄉', house='甲活動中心', accept_m='3', accept_w='2', accept_total='5')]}


def state_for(t):
    return {'water_facility': be.build_water_rows(t, 1, CUTOFF.replace('T', ' ')),
            'evacuation_rows': be.build_evacuation_rows(t, 1, CUTOFF.replace('T', ' ')),
            'shelter_rows': be.build_shelter_rows(t, 1, CUTOFF.replace('T', ' '))}


def test_equal_water_counts_do_not_borrow_another_units_source():
    t = tables()
    registry = be.build_value_source_registry(t, state_for(t), 1, CUTOFF)
    for index in range(2):
        assert registry[f'water_facility|{index}|影響戶數']['source_record_id'] == f'water#w{index+1}'
        unit = registry[f'water_facility|{index}|單位別']
        assert unit['source_record_id'] == f'unit#u{index+1}'
        assert unit['source_field'] == 'unit.unit'
        assert unit['joined_from']['source_field'] == 'water.unit_id'


def test_new_place_fields_reach_chapter_alignment():
    t = tables()
    state = state_for(t)
    state['_value_source_registry'] = be.build_value_source_registry(t, state, 1, CUTOFF)
    assert state['_value_source_registry']['evacuation_rows|0|村里']['source_field'] == 'evacuation.village'
    assert state['_value_source_registry']['shelter_rows|0|收容場所']['source_record_id'] == 'shelter#h1'
    state['draft_report'] = {'body': '## 收容\n| 鄉鎮市 | 收容場所 | 收容男 | 收容女 | 收容合計 | 聯絡人 | 聯絡電話 |\n|---|---|---|---|---|---|---|\n| 甲鄉 | 甲活動中心 | 3 | 2 | 5 | | |'}
    items = chapter_support(state)['chapters'][0]['items']
    assert items[0]['status'] == items[1]['status'] == 'structured_text'
    assert items[1]['structured_source']['source_field'] == 'shelter.house'


def test_ambiguous_water_row_has_no_invented_identity():
    t = tables()
    t['water'].append({**t['water'][0], 'id': 'duplicate'})
    registry = be.build_value_source_registry(t, state_for(t), 1, CUTOFF)
    assert 'water_facility|0|單位別' not in registry
    assert 'water_facility|0|影響戶數' not in registry


def test_cutoff_excludes_future_source_and_missing_unit_is_not_guessed():
    t = tables()
    t['statusheader'].append({'id': 'future', 'eventheader_id': 1, 'indate': '2026-09-22 08:00:00'})
    t['water'].append({**t['water'][0], 'id': 'future', 'statusheader_id': 'future'})
    state = state_for(t)
    registry = be.build_value_source_registry(t, state, 1, CUTOFF)
    assert registry['water_facility|0|影響戶數']['source_record_id'] == 'water#w1'
    old = copy.deepcopy(state)
    t['unit'] = []
    registry = be.build_value_source_registry(t, old, 1, CUTOFF)
    assert not any(key.startswith('water_facility|') for key in registry)
