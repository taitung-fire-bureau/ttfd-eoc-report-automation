import base64
import io
import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from backend.services import emic_cases as cases
from backend.services.emic_cases_export import export_snapshot
from backend.services.report_composer import _section_2

NOW = datetime.fromisoformat('2026-10-23T23:00:00+08:00')
SID = 'LAYOUT-' + 'a' * 32


def xml(event='測試颱風-中央災害應變中心', close=('否', '是', '否', '不明')):
    rows = ''.join(f'''<DISASTER_DATA><CASE_ID>000{i}</CASE_ID><CASE_DT>2026-10-23 18:00:00</CASE_DT>
        <COUNTY_N>臺東縣</COUNTY_N><TOWN_N>臺東市</TOWN_N><CASE_LOC>測試位置</CASE_LOC>
        <DISASTER_MAIN_TYPE>道路災害</DISASTER_MAIN_TYPE><DISASTER_SUB_TYPE>路樹</DISASTER_SUB_TYPE>
        <CASE_DESCRIPTION>道路待清理 {i}</CASE_DESCRIPTION><CASE_STATUS>已處理</CASE_STATUS>
        <CLOSE_STATUS>{status}</CLOSE_STATUS><UNIT_REPLY>已處理[測試機關]</UNIT_REPLY>
        <CASE_INFORMER>不得保存的通報人</CASE_INFORMER><RPT_SOURCE>不得保存的聯絡資料</RPT_SOURCE>
        </DISASTER_DATA>''' for i, status in enumerate(close))
    return f'<DIM_DISASTER_INFO xmlns="{cases.NS[1:-1]}"><EVENT_NAME>{event}</EVENT_NAME><DISASTER_LIST>{rows}</DISASTER_LIST></DIM_DISASTER_INFO>'.encode()


def snapshot(**kwargs):
    return cases.parse_xml(xml(**kwargs), (NOW - timedelta(minutes=20)).isoformat())


def save(root, selection, sid=SID):
    folder = root / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'source_snapshot.json').write_text(json.dumps({
        'snapshot_id': sid, 'mode': 'layout_preview', 'state': {'layout_emic_cases': selection}}), encoding='utf-8')


def live(root, **kwargs):
    return cases.select_cases('測試', root, snapshot=snapshot(**kwargs), now=NOW, event_id=48, event_year=2026)


def test_xml_status_and_privacy(tmp_path):
    selection = live(tmp_path)
    assert selection['mode'] == 'live'
    assert cases.counts(selection) == {'total': 4, 'closed': 1, 'open': 2, 'unknown': 1}
    assert [r['CASE_ID'] for r in cases.open_rows(selection)] == ['0000', '0002']
    assert 'CASE_INFORMER' not in json.dumps(selection)
    assert 'RPT_SOURCE' not in json.dumps(selection)
    md = _section_2([], {}, case_summary='未結案件詳如附件', emic_selection=selection)
    assert 'EMIC 系統' in md and '| 0002 |' in md and '| 0001 |' not in md
    assert '結案狀態不明 1 案' in md and '未結案件詳如附件' not in md
    assert '2026/10/23 22:40:00' in md
    assert '未結案件詳如附件' in _section_2([], {}, case_summary='未結案件詳如附件')


def test_display_deduplicates_exact_text_but_preserves_different_statuses(tmp_path):
    from copy import deepcopy
    selection = live(tmp_path)
    rows = cases.open_rows(selection)
    rows[0].update(TOWN_N='臺東市', CASE_LOC='臺東縣臺東市測試路',
                   CASE_STATUS='處理中', UNIT_REPLY='處理中[公所]')
    rows[1].update(TOWN_N='成功鎮', CASE_LOC='測試路',
                   CASE_STATUS='已處理', UNIT_REPLY='處理中[公所]')
    original = deepcopy(selection)
    text = cases.markdown(selection)
    assert '臺東市／臺東縣臺東市' not in text
    assert '成功鎮／測試路' in text
    assert '處理中[公所]；未結案' in text
    assert '案件：已處理；未結案。單位回覆：處理中[公所]' in text
    assert all(row['CASE_DESCRIPTION'] in text and row['CASE_ID'] in text for row in rows)
    assert selection == original


@pytest.mark.parametrize('bad', [b'', b'<html>login</html>', b'<!DOCTYPE a><a/>',
                                  xml().replace(b'0001', b'0000'), xml().replace('臺東縣'.encode(), '花蓮縣'.encode())])
def test_invalid_source_is_not_zero(bad):
    with pytest.raises((ValueError, cases.ET.ParseError)):
        cases.parse_xml(bad, NOW.isoformat())


def test_failure_fallback_does_not_renew_time(tmp_path):
    original = live(tmp_path)
    save(tmp_path, original)
    failure = {'ok': False, 'reason': '連線失敗', 'fetched_at': NOW.isoformat()}
    fallback = cases.select_cases('測試', tmp_path, snapshot=failure, now=NOW + timedelta(hours=1), event_id=48)
    assert fallback['mode'] == 'snapshot'
    assert fallback['selected']['fetched_at'] == original['selected']['fetched_at']
    assert fallback['cache_snapshot_id'] == SID
    assert '本次更新失敗，沿用前次資料' in cases.markdown(fallback)
    save(tmp_path, fallback, 'LAYOUT-' + 'b' * 32)
    repeated = cases.select_cases('測試', tmp_path, snapshot=failure, now=NOW + timedelta(hours=4), event_id=48)
    assert repeated['selected']['fetched_at'] == original['selected']['fetched_at']
    assert repeated['cache_snapshot_id'] == SID


@pytest.mark.parametrize('event,eid,year', [('不同',48,2026), ('測試',49,2026), ('測試',48,2025)])
def test_no_other_event_or_year_cache(tmp_path, event, eid, year):
    save(tmp_path, live(tmp_path))
    selected = cases.select_cases(event, tmp_path, snapshot={'ok': False}, now=NOW, event_id=eid, event_year=year)
    assert selected['selected'] is None
    assert cases.counts(selected) is None
    assert '不視為零案件' in cases.markdown(selected)


def test_wrong_source_event_uses_original(tmp_path):
    save(tmp_path, live(tmp_path))
    value = cases.select_cases('測試', tmp_path, snapshot=snapshot(event='其他颱風-中央災害應變中心'), now=NOW, event_id=48)
    assert value['mode'] == 'snapshot'
    assert value['selected']['source_event'].startswith('測試')


def test_future_and_corrupt_cache_are_skipped_newest_success_wins(tmp_path):
    first = live(tmp_path)
    save(tmp_path, first)
    newer = live(tmp_path)
    newer['attempt']['fetched_at'] = (NOW - timedelta(minutes=5)).isoformat()
    save(tmp_path, newer, 'LAYOUT-' + 'b' * 32)
    newer['attempt']['fetched_at'] = (NOW + timedelta(days=1)).isoformat()
    save(tmp_path, newer, 'LAYOUT-' + 'c' * 32)
    folder = tmp_path / ('LAYOUT-' + 'd' * 32)
    folder.mkdir()
    (folder / 'source_snapshot.json').write_text('{')
    value = cases.select_cases('測試', tmp_path, snapshot={'ok': False}, now=NOW, event_id=48)
    assert value['cache_snapshot_id'] == 'LAYOUT-' + 'b' * 32


def test_disabled_and_no_event_do_not_fetch(tmp_path, monkeypatch):
    fetch = Mock(side_effect=AssertionError('network forbidden'))
    monkeypatch.setattr(cases, 'fetch_cases', fetch)
    assert cases.select_cases('', tmp_path, now=NOW)['mode'] == 'unavailable'
    assert cases.select_cases('測試', tmp_path, now=NOW)['mode'] == 'disabled'
    fetch.assert_not_called()


def test_live_fetch_with_system_tls_and_failure(monkeypatch):
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock()
    response.read.return_value = xml()
    request = Mock(return_value=response)
    monkeypatch.setattr(cases.urllib.request, 'urlopen', request)
    assert cases.fetch_cases()['ok']
    request.assert_called_once_with(cases.URL, timeout=18)
    request.side_effect = OSError('network')
    assert cases.fetch_cases()['ok'] is False


def test_export_same_snapshot_open_only_typed_and_safe(tmp_path, monkeypatch):
    selection = live(tmp_path)
    selection['selected']['rows'][0]['CASE_DESCRIPTION'] = '=HYPERLINK("bad")'
    save(tmp_path, selection)
    monkeypatch.setattr(cases, 'fetch_cases', Mock(side_effect=AssertionError('download must not refresh')))
    result = export_snapshot(SID, storage_root=tmp_path)
    ws = load_workbook(io.BytesIO(base64.b64decode(result['file_base64']))).active
    header = next(row[0].row for row in ws if row[0].value == '案件編號')
    assert ws.cell(header + 1, 1).value == '0000'
    assert ws.cell(header + 2, 1).value == '0002'
    assert ws.max_row == header + 2
    assert ws.cell(header + 1, 6).data_type == 's'
    assert ws.cell(header + 1, 6).value.startswith('=HYPERLINK')
    assert isinstance(ws.cell(header + 1, 4).value, datetime)
    assert ws.freeze_panes and ws.auto_filter.ref
    assert '22:40:00' in ws['A4'].value


def test_export_rejects_missing_or_path_traversal(tmp_path):
    for sid in ['../../secret', SID]:
        with pytest.raises(ValueError):
            export_snapshot(sid, storage_root=tmp_path)


def test_all_closed_is_valid_empty_open_table(tmp_path):
    selection = live(tmp_path, close=('是',))
    assert selection['selected'] and cases.counts(selection)['open'] == 0
    save(tmp_path, selection)
    ws = load_workbook(io.BytesIO(base64.b64decode(export_snapshot(SID, storage_root=tmp_path)['file_base64']))).active
    assert any('沒有明確標示為未結案' in str(row[0].value) for row in ws)


def test_quick_preview_persists_and_reuses_case_data(tmp_path, monkeypatch):
    from backend.services import report_layout_preview as preview
    monkeypatch.setattr(preview, 'select_weather', lambda state, *args, **kwargs: {**state, 'layout_weather_selection': {}})
    monkeypatch.setenv('EOC_LAYOUT_WRA', 'off')
    river = {'board': {}, 'selected': None, 'attempt': None, 'summary': '', 'reason': 'disabled', 'mode': 'disabled', 'reason_text': '停用',
             'warnings': [], 'live_count': 0, 'cache_count': 0, 'unavailable_count': 0, 'alert_count': 0, 'scope_complete': False}
    monkeypatch.setattr(preview.layout_river, 'select_river', lambda *args, **kwargs: river)
    power = {'warnings': [], 'counties': [], 'towns': [], 'villages': []}
    one = preview.create_preview({}, {'source_used': 'none'}, '測試', 1, storage_root=tmp_path,
                                 outages=power, cases=snapshot(), now=NOW)
    assert one['case_selection']['counts']['open'] == 2
    two = preview.create_preview({}, {'source_used': 'none'}, '測試', 1, storage_root=tmp_path,
                                 outages=power, cases={'ok': False, 'reason': '離線'}, now=NOW)
    assert two['case_selection']['mode'] == 'snapshot'
    assert '| 0002 |' in two['md']
    assert any(source.get('source_mode') == 'snapshot' for source in two['sources'])
    assert export_snapshot(two['snapshot_id'], storage_root=tmp_path)['ok']
