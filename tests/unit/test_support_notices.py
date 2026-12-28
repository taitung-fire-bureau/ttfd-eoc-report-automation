"""Chapter 8 uses the three requested board narratives, never inferred totals."""
import json
from datetime import datetime

import pytest

from backend.services import board_export as board
from backend.services.report_composer import ValueTrace, compose_markdown, compose_markdown_with_values

NOW = datetime.fromisoformat('2026-10-23T22:00:00+08:00')
ARMY = '測試整備：<br>預置兵力 190 員；視災情投入，不代表已出動。'


@pytest.fixture
def tables():
    data = {name: [] for name in board._TABLES}
    data.update(
        eventheader=[{'id': '1', 'title': '測試颱風災害應變中心'}],
        statusheader=[{'id': '10', 'eventheader_id': '1', 'title': '測試(第一報-12時)',
                       'indate': '2026-10-23 12:00:00'}],
        eventtype=[{'id': '7', 'type': '兵力支援'}, {'id': '8', 'type': '環境管理'}],
        unit=[{'id': '3', 'unit': '陸軍臺東地區指揮部'},
              {'id': '4', 'unit': '臺東縣後備指揮部'},
              {'id': '5', 'unit': '臺東縣環境保護局'}, {'id': '6', 'unit': '其他單位'}],
        eventdetail=[{'id': str(20 + i), 'header_id': '1', 'type_id': category, 'unit_id': unit,
                      'addtime': f'2026-10-23 {time}', 'content': content}
                     for i, (category, unit, time, content) in enumerate([
                         ('7', '4', '21:45:00', '測試聯絡官 1 員進駐。'),
                         ('8', '5', '09:20:00', '無請求支援事項，持續整備。'),
                         ('7', '3', '21:30:00', '舊版，不得重現。'),
                         ('7', '3', '21:45:00', ARMY),
                     ])],
    )
    return data


def state(tables, **kwargs):
    return board.build_state(tables, '測試', 1, compare_sources=False, data_cutoff=NOW,
                             source_system='TTFD_BOARD_DB', source_mode='primary', **kwargs)


def section(built, trace=None):
    return compose_markdown(built, trace=trace).split('## 支援縣市應變處理情形', 1)[1]


def test_three_notices_in_requested_order_full_text_time_and_saved_provenance(tables):
    built = state(tables)
    notices = built['support_notices']
    assert [r['source_record']['id'] for r in notices] == ['23', '20', '21']
    assert notices[0]['content'] == '測試整備：\n預置兵力 190 員；視災情投入，不代表已出動。'
    trace = ValueTrace()
    text = section(built, trace)
    titles = ['【兵力支援／陸軍臺東地區指揮部】', '【兵力支援／臺東縣後備指揮部】',
              '【環境管理／臺東縣環境保護局】']
    assert sorted(titles, key=text.index) == titles
    assert all(notice['content'] in text for notice in notices)
    assert '2026/10/23 09:20:00' in text and '2026/10/23 21:45:00' in text
    assert '未提供支援縣市' not in text and '舊版' not in text
    records = [r for r in trace.records if r.get('field') == 'support_notice' and r['value'] == 190]
    assert len(records) == 1
    assert records[0]['source']['source_record_id'] == 'eventdetail#23'
    assert records[0]['source']['source_field'] == 'eventdetail.content'
    assert all(r['source']['source_field'] == 'eventdetail.addtime' for r in trace.records
               if r.get('field') == 'support_notice_time')
    assert section(json.loads(json.dumps(built, ensure_ascii=False))) == text
    _, bound = compose_markdown_with_values(built)
    bound = [r for r in bound if r.get('field') in ('support_notice', 'support_notice_time')]
    assert bound and all(r['location_bound'] and r['docx_bookmark'] for r in bound)
    assert all(r['source_table'] == 'eventdetail' and r['field_class'] == 'text' for r in bound)


@pytest.mark.parametrize('replacement', [dict(header_id='2'), dict(type_id='8'), dict(unit_id='6'),
                                        dict(addtime='2026-10-23 22:01:00'), dict(addtime=''),
                                        dict(addtime='2026-00-23 21:59:00')])
def test_other_event_pair_future_or_invalid_date_excluded(tables, replacement):
    tables['eventdetail'].append(dict(tables['eventdetail'][-1], id='24', content='不應採用', **replacement))
    assert state(tables)['support_notices'][0]['source_record']['id'] == '23'


def test_latest_empty_does_not_revive_old_and_partial_missing_is_visible(tables):
    tables['eventdetail'][-1]['content'] = '<br> '
    built = state(tables)
    assert built['support_notices'][0]['source_record']['id'] == '23'
    text = section(built)
    assert '舊版' not in text and '未取得此單位的文字通報，待確認。' in text
    assert '測試聯絡官 1 員進駐。' in text


def test_asof_replay_does_not_use_latest_live_notices(tables):
    built = board.build_state(tables, '測試', 1)
    assert [bool(n['content']) for n in built['support_notices']] == [False, False, True]
    assert section(built).count('未取得此單位的文字通報') == 2
    assert '災情看板匯出備份' in section(built)


def test_tai_alias_and_equal_time_newest_id(tables):
    tables['unit'][0]['unit'] = '陸軍台東地區指揮部'
    tables['eventdetail'].insert(0, dict(tables['eventdetail'][-1], id='100', content='同時刻訂正'))
    assert state(tables)['support_notices'][0]['source_record']['id'] == '100'


def test_missing_board_state_stays_unknown():
    assert '未提供支援縣市應變處理資料，待確認。' in section({})
