import copy

import pytest

from backend.services import board_export as be
from backend.services.chapter_support import chapter_support
from backend.services.report_composer import compose_markdown_with_values

CUTOFF = '2026-09-21T09:00:00'


def fixture():
    tables = {
        'statusheader': [{'id': 'old', 'eventheader_id': 1, 'indate': '2026-09-20 08:00:00'},
                         {'id': 'new', 'eventheader_id': 1, 'indate': '2026-09-21 08:00:00'}],
        'casualties': [dict(id='c1', statusheader_id='old', country='甲鄉', death='1', missing='0', injured='2', remark=''),
                       dict(id='c2', statusheader_id='new', country='甲鄉', death='1', missing='0', injured='2', remark='')],
        'eventtype': [{'id': 'road', 'type': '交通運輸(道路)'}],
        'unit': [{'id': 'a', 'unit': '甲處'}, {'id': 'b', 'unit': '乙處'}],
        'eventdetail': [dict(id='r1', header_id=1, type_id='road', unit_id='a', addtime='2026-09-21 08:00:00', content='道路封閉，持續處理'),
                        dict(id='r2', header_id=1, type_id='road', unit_id='b', addtime='2026-09-21 08:01:00', content='道路封閉，持續處理')],
    }
    state = {'casualty_rows': be.build_casualty_rows(tables, 1, CUTOFF.replace('T', ' ')),
             'traffic_incidents': be.build_traffic_incidents(tables, 1, CUTOFF.replace('T', ' '))}
    return tables, state


def registry(tables, state):
    return be.build_value_source_registry(tables, state, 1, CUTOFF)


def test_current_snapshot_and_identical_road_content_keep_exact_identity():
    tables, state = fixture()
    sources = registry(tables, state)
    assert sources['casualty_rows|0|鄉鎮市別']['source_record_id'] == 'casualties#c2'
    for index, uid in enumerate(('a', 'b')):
        source = sources[f'traffic_incidents|{index}|來源單位']
        assert source['source_record_id'] == f'unit#{uid}'
        assert source['joined_from'] == {'source_record_id': f'eventdetail#r{index+1}', 'source_field': 'eventdetail.unit_id'}


@pytest.mark.parametrize('problem', ['duplicate', 'changed_count', 'future', 'other_event', 'missing_id'])
def test_casualty_identity_fails_closed(problem):
    tables, state = fixture()
    if problem == 'duplicate': tables['casualties'].append({**tables['casualties'][1], 'id': 'c3'})
    if problem == 'changed_count': state['casualty_rows'][0]['受傷'] = 99
    if problem in ('future', 'other_event'):
        tables['casualties'] = tables['casualties'][1:]
        if problem == 'future': tables['statusheader'][1]['indate'] = '2026-09-22 08:00:00'
        else: tables['statusheader'][1]['eventheader_id'] = 2
    if problem == 'missing_id': tables['casualties'][1].pop('id')
    assert 'casualty_rows|0|鄉鎮市別' not in registry(tables, state)


@pytest.mark.parametrize('problem', ['duplicate_row', 'duplicate_unit', 'missing_unit', 'changed_unit', 'changed_content', 'future', 'other_event'])
def test_traffic_join_fails_closed(problem):
    tables, state = fixture()
    if problem == 'duplicate_row': tables['eventdetail'].append(copy.deepcopy(tables['eventdetail'][0]))
    if problem == 'duplicate_unit': tables['unit'].append(copy.deepcopy(tables['unit'][0]))
    if problem == 'missing_unit': tables['unit'] = tables['unit'][1:]
    if problem == 'changed_unit': state['traffic_incidents'][0]['來源單位'] = '乙處'
    if problem == 'changed_content': state['traffic_incidents'][0]['內容'] = '已恢復通行'
    if problem == 'future': tables['eventdetail'][0]['addtime'] = '2026-09-22 08:00:00'
    if problem == 'other_event': tables['eventdetail'][0]['header_id'] = 2
    assert 'traffic_incidents|0|來源單位' not in registry(tables, state)


def test_production_render_save_read_and_revision_do_not_borrow_sources(tmp_path):
    from backend.services.revision_validation import save_context
    from backend.scripts.review_source_candidates import inspect_saved
    tables, state = fixture()
    state['_value_source_registry'] = registry(tables, state)
    body, trace = compose_markdown_with_values(state)
    state.update(draft_report={'body': body}, value_trace=trace)
    database = tmp_path / 'review.sqlite'
    save_context('TEST-TEXT', state, body, db_path=database)
    result = inspect_saved('TEST-TEXT', body, database)['chapterSupport']
    fields = [i['structured_source']['source_field'] for ch in result['chapters'] for i in ch['items'] if i.get('structured_source')]
    assert fields.count('casualties.country') == 1
    assert fields.count('unit.unit') == 2
    state['draft_report']['body'] = body.replace('甲鄉', '別鄉').replace('甲處', '別處')
    changed = chapter_support(state)
    for ch in changed['chapters']:
        for item in ch['items']:
            if item['text'] in ('別鄉', '別處'):
                assert item['status'] == 'unmatched'
                assert item['structured_source'] is None
