"""Board facility fallback uses complete, as-of notices; all cases are synthetic."""
import json
from datetime import datetime

import pytest

from backend.services import board_export as board
from backend.services.report_composer import ValueTrace, compose_markdown

NOTICE = ('1.測試區域排水出口阻塞，已通知廠商視天候搶通。\n'
          '2.測試路段 123 號前有積水。\n3.縣管河川水位正常。\n'
          '4.測試步道樹木傾倒，安排清理。\n5.在建工程已通知防風。')
NOW = datetime.fromisoformat('2026-10-23T22:00:00+08:00')


@pytest.fixture
def tables():
    data = {name: [] for name in board._TABLES}
    data.update(
        eventheader=[{'id': '1', 'title': '測試颱風災害應變中心'}],
        statusheader=[{'id': '10', 'eventheader_id': '1', 'title': '測試(第一報-12時)',
                       'indate': '2026-10-23 12:00:00'}],
        eventtype=[{'id': '7', 'type': '建築物毀損件數及情形'}, {'id': '8', 'type': '其他'}],
        unit=[{'id': '3', 'unit': '測試建設單位'}],
        eventdetail=[{'id': '20', 'header_id': '1', 'type_id': '7', 'unit_id': '3',
                      'addtime': '2026-10-23 17:03:00', 'content': NOTICE.replace('\n', '<br>')},
                     {'id': '21', 'header_id': '1', 'type_id': '7', 'unit_id': '3',
                      'addtime': '2026-10-23 21:44:22', 'content': NOTICE}],
    )
    return data


def state(tables, **kwargs):
    return board.build_state(tables, '測試', 1, compare_sources=False, data_cutoff=NOW,
                             source_system='TTFD_BOARD_DB', source_mode='primary', **kwargs)


def section(state, trace=None):
    text = compose_markdown(state, trace=trace)
    return text.split('### 水利設施損害搶修情形', 1)[1].split('## 應變作為', 1)[0]


def test_latest_full_notice_and_original_time_with_exact_provenance(tables):
    built = state(tables)
    notice, = built['water_facility_notices']
    assert notice['content'] == NOTICE
    assert notice['source_record']['id'] == '21'
    assert notice['reported_at'] == '2026-10-23T21:44:22+08:00'
    trace = ValueTrace()
    text = section(built, trace)
    assert NOTICE in text and '(一)來源：災情看板資料庫／測試建設單位' in text
    assert '原分類：建築物毀損件數及情形' in text and '21:44:22' in text
    assert '未提供水利設施損害資料，待確認' not in text
    assert '已修復' not in text
    sourced = [r for r in trace.records if r.get('field') == 'water_facility_notice']
    assert sourced and all(r['source']['source_record_id'] == 'eventdetail#21' for r in sourced)
    assert all(r['source']['source_field'] == 'eventdetail.content' for r in sourced)
    assert any(r['value'] == 123 for r in sourced)
    # A saved/reopened state retains original content, source coordinates and time.
    assert section(json.loads(json.dumps(built, ensure_ascii=False))) == text


def test_as_of_cutoff_other_event_and_future_rows_do_not_leak(tables):
    for ident, event, when, category in [('22', '2', '2026-10-23 21:59:00', '7'),
                                        ('23', '1', '2026-10-23 22:01:00', '7'),
                                        ('24', '1', '2026-10-23 21:59:00', '8')]:
        tables['eventdetail'].append(dict(tables['eventdetail'][-1], id=ident, header_id=event,
                                         addtime=when, type_id=category, content='區域排水不應引用'))
    assert state(tables)['water_facility_notices'][0]['content'] == NOTICE
    historical = board.build_state(tables, '測試', 1)
    assert not historical['water_facility_notices']


@pytest.mark.parametrize('replacement', ['', '建物玻璃破損，已通知處理。'])
def test_replaced_latest_notice_never_resurrects_old_water_text(tables, replacement):
    tables['eventdetail'][-1]['content'] = replacement
    assert not state(tables)['water_facility_notices']
    assert '未提供水利設施損害資料，待確認' in section(state(tables))


def test_missing_or_malformed_time_cannot_be_latest(tables):
    for ident, when in [('22', ''), ('23', '2026-00-23 21:59:00')]:
        tables['eventdetail'].append(dict(tables['eventdetail'][-1], id=ident, addtime=when))
    assert state(tables)['water_facility_notices'][0]['source_record']['id'] == '21'


def test_tsv_access_is_labelled_and_keeps_original_notice_time(tables):
    built = board.build_state(tables, '測試', 1, data_cutoff=NOW)
    assert '災情看板匯出備份' in section(built)
    notice = built['water_facility_notices'][0]
    assert notice['source']['source_mode'] == 'fallback'
    assert notice['source']['observation_time'].endswith('21:44:22+08:00')


def test_existing_structured_rows_keep_precedence(tables):
    tables['water'] = [{'id': '3', 'statusheader_id': '10', 'unit_id': '3',
                        'affect': '5', 'repaired': '1', 'forrepaire': '4', 'remark': '供水資料'}]
    built = state(tables)
    assert built['water_facility'] and not built['water_facility_notices']
    assert NOTICE not in section(built)
    # Direct states with true facility details also retain their table.
    built['water_facility_notices'] = state({**tables, 'water': []})['water_facility_notices']
    built['water_facility'] = [{'單位別': '測試', '設施名稱': '護岸', '設施地點': '測試點',
                                '損壞情形': '待勘查'}]
    assert '護岸' in section(built) and NOTICE not in section(built)


def test_multiple_reporting_units_are_not_merged(tables):
    tables['unit'].append({'id': '4', 'unit': '測試河川單位'})
    tables['eventdetail'].append(dict(tables['eventdetail'][-1], id='22', unit_id='4',
                                     content='堤防已完成巡查，無損壞。'))
    built = state(tables)
    assert len(built['water_facility_notices']) == 2
    assert '(二)來源：災情看板資料庫／測試河川單位' in section(built)
