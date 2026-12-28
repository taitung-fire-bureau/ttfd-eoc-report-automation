import json
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.services import wra_river_levels as wra
from backend.services.report_layout_preview import create_preview
from backend.services.report_composer import compose_markdown

NOW = datetime.fromisoformat('2026-10-23T12:30:00+08:00')


def station(**changes):
    return {'basinidentifier': '2200H007', 'observatoryname': '延平', 'observationstatus': '現存',
            'areacode': '10014050', 'locationaddress': '臺東縣鹿野鄉', 'rivername': '測試河川',
            'alertlevel1': '10', 'alertlevel2': '8', 'alertlevel3': '6', **changes}


def observation(**changes):
    return {'stationid': '2200H007', 'observatoryidentifier': '2200H007_4G',
            'datetime': '2026-10-23T12:10:00', 'waterlevel': '5.1234',
            'checkresult': 'true', 'checkdesc': None, **changes}


def fixture(url):
    name = next(name for name, resource in wra.RESOURCE_IDS.items() if resource in url)
    assert parse_qs(urlsplit(url).query)['size'] == ['1000']
    return json.dumps([station()] if name == 'stations' else [observation(waterlevel='8.1234')]).encode()


@pytest.mark.parametrize('level,status', [('0', '未達警戒'), ('-0.2', '未達警戒'), ('5.99999', '未達警戒'),
                                        ('6', '達三級警戒'), ('8', '達二級警戒'), ('10', '達一級警戒'), ('11', '達一級警戒')])
def test_threshold_boundary_uses_raw_value_and_highest_severity(level, status):
    result = wra.build_rows([station()], [observation(waterlevel=level)], NOW)[0]
    assert result['status'] == status
    assert result['water_level'] == level
    assert result['observation_records'][0]['waterlevel'] == level


@pytest.mark.parametrize('changes,status', [({'waterlevel': None}, '資料異常'), ({'waterlevel': 'NaN'}, '資料異常'),
    ({'waterlevel': '-9999'}, '資料異常'), ({'checkresult': 'false'}, '資料異常'), ({'checkresult': None}, '資料異常'),
    ({'datetime': '2026-10-23T11:20:00'}, '資料過舊'), ({'datetime': '2026-10-23T13:00:00'}, '時間待確認'),
    ({'datetime': None}, '時間待確認')])
def test_bad_or_stale_observation_never_claims_below_alert(changes, status):
    result = wra.build_rows([station()], [observation(**changes)], NOW)[0]
    assert result['status'] == status and result['unavailable_reason']


def test_optional_third_level_missing_vs_invalid_and_threshold_order():
    assert wra.build_rows([station(alertlevel3='')], [observation()], NOW)[0]['status'] == '未達警戒'
    for changes in ({'alertlevel1': ''}, {'alertlevel2': '12'}, {'alertlevel3': 'invalid'}):
        assert wra.build_rows([station(**changes)], [observation()], NOW)[0]['status'] in ('警戒值不全', '警戒值異常')


def test_join_by_station_id_never_names_or_similar_sensor_id():
    result = wra.build_rows([station()], [observation(stationid='2200H20A', name='延平')], NOW)
    assert len(result) == 1 and result[0]['status'] == '未提供'
    assert result[0]['station_id'] == '2200H007'
    for catalogs, readings in (([station(), station()], [observation()]),
                               ([station()], [observation(), observation(waterlevel='9')]),
                               ([station(observatoryname='')], [observation()])):
        row = wra.build_rows(catalogs, readings, NOW)[0]
        assert row['unavailable_reason'] and row['status'] != '未達警戒'


def test_fetch_saves_requests_inputs_and_own_time():
    result = wra.fetch_river_levels(fixture, now=NOW)
    assert len(result['requests']) == 2 and all(r['ok'] and r['sha256'] for r in result['requests'])
    assert result['rows'][0]['observation_time'] == '2026-10-23T12:10:00+08:00'
    assert result['rows'][0]['station_records'][0]['alertlevel1'] == '10'
    assert result['rows'][0]['status'] == '達二級警戒'
    assert result['official_warning_bulletin'] is False


@pytest.mark.parametrize('river_name', [None, '', '   '])
def test_missing_river_name_is_not_inferred_from_station_name(river_name):
    rows = wra.build_rows([station(observatoryname='測試溪橋', rivername=river_name)], [observation()], NOW)
    text = '\n'.join(wra.river_markdown(dict(rows=rows)))
    assert '| 未提供 | 測試溪橋 | 5.1234 |' in text


def test_river_names_follow_unique_station_codes_and_keep_raw_inputs():
    catalogs = [station(rivername='甲溪'), station(basinidentifier='OTHER', rivername='乙溪')]
    rows = wra.build_rows(catalogs, [observation(), observation(stationid='OTHER')], NOW)
    original = json.dumps(rows)
    text = '\n'.join(wra.river_markdown(dict(rows=rows)))
    assert '| 甲溪 | 延平 |' in text and '| 乙溪 | 延平 |' in text
    assert json.dumps(rows) == original
    # Duplicate catalog rows or mismatched codes cannot supply a river name.
    rows[0]['station_records'].append(catalogs[1])
    assert wra._river_name(rows[0]) is None
    rows[0]['station_records'] = [catalogs[1]]
    assert wra._river_name(rows[0]) is None


def test_fetch_failure_has_unknown_scope_and_does_not_invent_station_roster():
    def fail(url):
        raise TimeoutError('synthetic')
    result = wra.fetch_river_levels(fail, now=NOW)
    assert result['rows'] == [] and result['catalog_complete'] is False
    assert all(not r['ok'] for r in result['requests'])
    assert '未達警戒' not in [r['status'] for r in result['rows']]


def test_pagination_completeness_and_repeated_page_rejection(monkeypatch):
    monkeypatch.setattr(wra, 'PAGE_SIZE', 1)
    def paged(url):
        page = int(parse_qs(urlsplit(url).query)['page'][0])
        data = station() if wra.RESOURCE_IDS['stations'] in url else observation()
        return json.dumps([data] if page == 1 else []).encode()
    result = wra.fetch_river_levels(paged, now=NOW)
    assert result['rows'][0]['status'] == '未達警戒'
    assert len(result['requests']) == 4
    broken = wra.fetch_river_levels(lambda url: json.dumps([station()] if wra.RESOURCE_IDS['stations'] in url else [observation()]).encode(), now=NOW)
    assert broken['rows'] == [] and broken['catalog_complete'] is False
    assert any(not r['ok'] for r in broken['requests'])


def test_quick_preview_saves_river_inputs_and_only_replaces_requested_section(tmp_path, monkeypatch):
    result = wra.fetch_river_levels(fixture, now=NOW)
    state = {'river_levels': [{'河川名稱': '看板原資料', '水位站名稱': '測試站', '警戒值': 20, '最高水位': 15}],
             'raw_evidence': [], 'compiled_time': '2026-10-23T10:00:00+08:00'}
    monkeypatch.setattr('backend.services.report_layout_preview.board_export.build_state', lambda *a, **k: state.copy())
    preview = create_preview({}, {}, '測試', 1, storage_root=tmp_path, outages={}, rivers=result, now=NOW)
    chapter = preview['md'].split('## 災害基本資料')[1].split('## 應變作為')[0]
    assert '| 河川名稱 | 水位站 | 水位(公尺) | 一級警戒 | 二級警戒 | 三級警戒 | 狀態 |' in chapter
    assert '| 測試河川 | 延平 |' in chapter
    assert '非本報彙整時刻或事件最高水位' in chapter
    assert '12:10' in chapter and chapter.count('### ') == 6
    assert '看板原資料' not in chapter
    bundle = json.loads((tmp_path / preview['snapshot_id'] / 'source_snapshot.json').read_text(encoding='utf8'))
    assert bundle['state']['river_levels'] == state['river_levels']
    assert bundle['state']['wra_river_attempt'] == result
    assert bundle['state']['wra_river_levels']['rows'][0]['provenance']['access'] == 'live'
    assert any(s['source_system'] == 'WRA_OPEN_DATA' for s in bundle['sources'])
    official = compose_markdown({**state, 'wra_river_levels': result})
    assert '看板原資料' in official and '水位(公尺)' not in official


def test_word_table_and_numbering(tmp_path, monkeypatch):
    from docx import Document
    from backend.scripts import board_query, board_replay_generate
    monkeypatch.setattr(board_replay_generate, 'EVENT_DIR', tmp_path)
    preview = create_preview({}, {}, '', 1, storage_root=tmp_path / 'snapshots', outages={},
                             rivers=wra.fetch_river_levels(fixture, now=NOW), now=NOW)
    result = board_query.handle({'action': 'render_draft_docx', 'md': preview['md'], 'draftType': 'layout'})
    document = Document(Path(result['docx_path']))
    table = next(t for t in document.tables if t.cell(0, 0).text == '河川名稱')
    assert [c.text for c in table.rows[0].cells] == wra.HEADERS
    assert len(table.rows) == 2 and table.rows[0]._tr.xpath('./w:trPr/w:tblHeader')
    assert table.cell(1, 0).text == '測試河川'
    assert table.cell(1, 1).text == '延平'
    assert table.cell(1, 2).text == '8.1234'


def test_dynamic_region_includes_new_codes_and_excludes_other_county_and_retired():
    catalogs = [station(), station(basinidentifier='NEW-A', observatoryname='新測站'),
                station(basinidentifier='OUT', areacode='10015010', locationaddress='花蓮縣花蓮市'),
                station(basinidentifier='OLD', observationstatus='已廢')]
    rows = wra.build_rows(catalogs, [observation(stationid=r['basinidentifier'], waterlevel='11') for r in catalogs], NOW)
    assert {r['station_id'] for r in rows} == {'2200H007', 'NEW-A'}
    assert len(wra.warning_rows(rows)) == 2


@pytest.mark.parametrize('code,address,region', [('', '台東縣長濱鄉', 'taitung'),
    ('10014010', '', 'taitung'), ('10014010', '臺中市西區', 'conflict'),
    ('10015010', '臺東縣鹿野鄉', 'conflict'), ('', '不明', 'unknown')])
def test_county_mapping_and_conflicts(code, address, region):
    assert wra.taitung_region(station(areacode=code, locationaddress=address)) == region


def test_warning_table_orders_by_severity_not_absolute_elevation_and_has_no_top_n_limit():
    catalogs, readings = [], []
    for index in range(12):
        code = f'NEW-{index:02}'
        catalogs.append(station(basinidentifier=code, observatoryname=code,
                                alertlevel1='1000' if index == 0 else '10',
                                alertlevel2='900' if index == 0 else '8',
                                alertlevel3='800' if index == 0 else '6'))
        readings.append(observation(stationid=code, waterlevel='800' if index == 0 else '10'))
    rows = wra.build_rows(catalogs, readings, NOW)
    hits = wra.warning_rows(rows)
    assert len(hits) == 12 and hits[-1]['station_id'] == 'NEW-00'
    assert hits[0]['water_level'] == '10'
    assert all(r['status'] == '達一級警戒' for r in hits[:-1])


def test_normal_and_missing_observations_remain_visible_without_becoming_warnings():
    rows = wra.build_rows([station(), station(basinidentifier='NEW', observatoryname='缺值站')], [observation()], NOW)
    text = '\n'.join(wra.river_markdown(dict(rows=rows, catalog_complete=True)))
    assert '| 水位站 |' in text
    assert '| 延平 | 5.1234 | 10 | 8 | 6 | 未達警戒 |' in text
    assert '| 缺值站 | 未提供 | 10 | 8 | 6 | 未提供 |' in text
    assert '有效觀測未見達警戒測站' in text and '1 站資料不足或過期' in text
    assert '全縣均未達警戒' not in text


def test_all_stations_sort_warnings_first_then_normal_then_unknown_without_mutating_inputs():
    cases = [('Z-FIRST', '10'), ('Y-SECOND', '8'), ('X-THIRD', '6'),
             ('B-NORMAL', '0'), ('A-NORMAL', '-0.2'), ('C-STALE', '99')]
    catalogs = [station(basinidentifier=code, observatoryname=code) for code, _ in cases]
    readings = [observation(stationid=code, waterlevel=water,
                            datetime='2026-10-23T10:00:00' if code == 'C-STALE' else '2026-10-23T12:10:00')
                for code, water in cases]
    rows = wra.build_rows(catalogs, readings, NOW)
    original = json.dumps(rows)
    text = '\n'.join(wra.river_markdown(dict(rows=rows, catalog_complete=True)))
    body = [line for line in text.splitlines() if line.startswith('| ')][2:]
    assert [line.split('|')[2].strip() for line in body] == [
        'Z-FIRST', 'Y-SECOND', 'X-THIRD', 'A-NORMAL', 'B-NORMAL', 'C-STALE']
    assert '| B-NORMAL | 0 |' in text and '| A-NORMAL | -0.2 |' in text
    assert '| C-STALE | 未提供 | 10 | 8 | 6 | 資料過舊 |' in text
    assert len(wra.warning_rows(rows)) == 3 and json.dumps(rows) == original


def test_no_station_roster_keeps_seven_columns_with_unknown_result():
    text = '\n'.join(wra.river_markdown(dict(rows=[], catalog_complete=False)))
    assert '| ' + ' | '.join(wra.HEADERS) + ' |' in text
    assert '| 未提供 | 未取得測站名單 | 未提供 | 未提供 | 未提供 | 未提供 | 無法判定 |' in text
    assert '涵蓋範圍待確認' in text and '全縣均未達警戒' not in text


@pytest.fixture(autouse=True)
def no_live_weather_in_fixture_tests(monkeypatch):
    monkeypatch.setattr("backend.services.layout_weather.fetch_weather", lambda: {})
