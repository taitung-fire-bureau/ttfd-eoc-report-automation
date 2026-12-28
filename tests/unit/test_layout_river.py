import json
from datetime import datetime, timedelta

import pytest

from backend.services import layout_river as river, wra_river_levels as wra
from backend.services.report_layout_preview import create_preview
from backend.services.report_composer import compose_markdown

NOW = datetime.fromisoformat('2026-10-23T12:30:00+08:00')
TEST_STATIONS = tuple(('2200H007' if i == 0 else f'TEST-{i}', f'測試站{i}') for i in range(9))


@pytest.mark.parametrize('field,value', [('observatoryname', '新站名'), ('areacode', '10014060'), ('alertlevel1', '11')])
def test_changed_catalog_does_not_reuse_old_warning(tmp_path, field, value):
    save(tmp_path, sample(NOW - timedelta(minutes=10), water='10'))
    fresh = sample(missing=('2200H007',))
    fresh['catalog_records'][0][field] = value
    result = select(tmp_path, fresh)
    assert result['cache_count'] == 0 and result['alert_count'] == 0
    assert result['unavailable_count'] == 1
    assert result['selected']['rows'][0]['provenance']['trigger'] == 'catalog_unavailable_or_changed'


def sample(now=NOW, water='5', missing=()):
    stations = [dict(basinidentifier=code, observatoryname=name, observationstatus='現存',
                     areacode='10014050', locationaddress='臺東縣鹿野鄉', rivername='測試河川',
                     alertlevel1='10', alertlevel2='8', alertlevel3='6') for code, name in TEST_STATIONS]
    readings = [dict(stationid=code, datetime=(now - timedelta(minutes=10)).isoformat(),
                     waterlevel=water, checkresult='true') for code, _ in TEST_STATIONS if code not in missing]
    return dict(source_system='WRA_OPEN_DATA', fetched_at=now.isoformat(),
                rows=wra.build_rows(stations, readings, now), catalog_records=stations, catalog_complete=True,
                requests=[], warnings=[])


def save(root, snapshot, name='LAYOUT-test', **state):
    folder = root / name
    folder.mkdir()
    path = folder / 'source_snapshot.json'
    path.write_text(json.dumps(dict(snapshot_id=name, mode='layout_preview',
                                  state=dict(wra_river_levels=snapshot, **state))), encoding='utf8')
    return path


def select(root, snapshot=None, **kwargs):
    return river.select_river({}, {}, '', {}, root, snapshot=snapshot or {}, now=kwargs.pop('now', NOW), **kwargs)


def board():
    tables = dict(eventheader=[dict(id=48, title='測試')],
                  statusheader=[dict(id=221, eventheader_id=48, indate='2026-10-23 12:00:00')],
                  river=[dict(id=850, statusheader_id=221, name='卑南溪', station='延平', low='10', height='0')])
    state = dict(compiled_time='2026-10-23T12:00:00+08:00',
                 river_levels=[{'河川名稱': '卑南溪', '水位站名稱': '延平', '警戒值': '10', '最高水位': '0'}])
    return tables, state


def test_complete_board_retains_highest_semantics_and_never_fetches(tmp_path, monkeypatch):
    tables, state = board()
    monkeypatch.setattr(wra, 'fetch_river_levels', lambda **kw: pytest.fail('must not fetch'))
    result = river.select_river(tables, state, '測試', {'source_used': 'db'}, tmp_path, now=NOW)
    assert result['mode'] == 'board' and result['attempt'] is None
    text = '\n'.join(river.markdown(result, state['river_levels']))
    assert '災情看板資料庫' in text and '最高水位' in text and '| 0 |' in text
    assert '未見達所填警戒值' in text
    assert '12:00' in text and '觀測時間未另提供' in text


def test_board_status_text_is_preserved_but_not_mistaken_for_station_readings(tmp_path):
    tables, state = board()
    tables['river'][0].update(name='河川水位未達警戒', station='', height='', low='')
    state['river_levels'] = []
    result = river.select_river(tables, state, '測試', {'source_used': 'db'}, tmp_path, snapshot=sample(water='8'), now=NOW)
    assert result['reason'] == 'board_status_only' and result['live_count'] == 9
    assert result['board']['records'][0]['id'] == 850
    text = '\n'.join(river.markdown(result, []))
    assert '看板原始狀態' in text and '河川水位未達警戒' in text and '12:20' in text


@pytest.mark.parametrize('change,reason', [('old', 'board_time_unusable'), ('missing', 'board_incomplete'),
                                        ('other_event', 'board_time_unusable')])
def test_board_unusable_rows_trigger_wra(tmp_path, change, reason):
    tables, state = board()
    if change == 'old':
        tables['statusheader'][0]['indate'] = '2026-10-23 01:00:00'
    elif change == 'missing':
        state['river_levels'][0]['警戒值'] = ''
    else:
        tables['statusheader'][0]['eventheader_id'] = 49
    result = river.select_river(tables, state, '測試', {}, tmp_path, snapshot=sample(), now=NOW)
    assert result['reason'] == reason and result['live_count'] == 9


def test_partial_live_uses_only_missing_cached_stations_and_original_time(tmp_path):
    old = sample(NOW - timedelta(minutes=10), water='8')
    save(tmp_path, old)
    fresh = sample(missing=('2200H007',))
    result = select(tmp_path, fresh)
    assert (result['live_count'], result['cache_count'], result['unavailable_count']) == (8, 1, 0)
    rows = result['selected']['rows']
    assert rows[0]['water_level'] == '8' and rows[1]['water_level'] == '5'
    assert rows[0]['provenance']['snapshot_id'] == 'LAYOUT-test'
    assert rows[0]['provenance']['fetched_at'] == old['fetched_at']
    text = '\n'.join(river.markdown(result, []))
    assert '保存快照備援（觀測 2026/10/23 12:10' in text and '原擷取 2026/10/23 12:20' in text


def test_timeout_uses_saved_raw_rows_and_newest_observation(tmp_path, monkeypatch):
    save(tmp_path, sample(NOW - timedelta(minutes=20), water='3'), 'LAYOUT-old')
    save(tmp_path, sample(NOW - timedelta(minutes=5), water='4'), 'LAYOUT-new')
    def fail(**kw):
        raise TimeoutError('synthetic')
    monkeypatch.setattr(wra, 'fetch_river_levels', fail)
    result = river.select_river({}, {}, '', {}, tmp_path, now=NOW)
    assert result['cache_count'] == 9 and result['mode'] == 'snapshot'
    assert result['selected']['rows'][0]['water_level'] == '4'
    assert result['attempt']['rows'] == []
    assert result['selected']['rows'][0]['provenance']['snapshot_id'] == 'LAYOUT-new'


@pytest.mark.parametrize('defect', ['stale', 'future', 'corrupt', 'no_raw', 'copied_fallback', 'wrong_bundle'])
def test_invalid_cache_never_claims_zero_or_all_clear(tmp_path, defect):
    data = sample(NOW - timedelta(minutes=70)) if defect == 'stale' else sample()
    if defect == 'future':
        data['fetched_at'] = (NOW + timedelta(minutes=1)).isoformat()
    if defect == 'no_raw':
        for row in data['rows']:
            row.pop('observation_records')
    # Forging derived freshness cannot renew original observation age.
    for row in data['rows']:
        row['age_minutes'] = 0
        row['status'] = '未達警戒'
    path = save(tmp_path, data, **({'wra_river_attempt': {}} if defect == 'copied_fallback' else {}))
    if defect == 'corrupt':
        path.write_text('{', encoding='utf8')
    if defect == 'wrong_bundle':
        bundle = json.loads(path.read_text(encoding='utf8'))
        bundle['snapshot_id'] = 'LAYOUT-other'
        path.write_text(json.dumps(bundle), encoding='utf8')
    result = select(tmp_path)
    assert result['mode'] == 'unavailable' and result['scope_complete'] is False
    assert result['unavailable_count'] == (9 if defect == 'stale' else 0)
    assert all(r['water_level'] is None for r in result['selected']['rows'])
    assert '均未達警戒' not in result['summary']


def test_current_decommissioned_station_blocks_cached_row(tmp_path):
    save(tmp_path, sample())
    current = sample()
    current['catalog_records'][0]['observationstatus'] = '已廢'
    result = select(tmp_path, current)
    assert result['live_count'] == 8 and result['cache_count'] == 0
    assert '2200H007' not in {r['station_id'] for r in result['selected']['rows']}


def test_switch_off_prevents_live_and_cache_use(tmp_path, monkeypatch):
    save(tmp_path, sample())
    monkeypatch.setenv('EOC_LAYOUT_RIVER_FALLBACK', 'off')
    monkeypatch.setattr(wra, 'fetch_river_levels', lambda **kw: pytest.fail('disabled'))
    result = river.select_river({}, {}, '', {}, tmp_path, now=NOW)
    assert result['mode'] == 'disabled' and result['selected'] is None


def test_two_drafts_keep_independent_attempts_and_do_not_renew_ttl(tmp_path):
    first = create_preview({}, {}, '', None, storage_root=tmp_path, outages={}, rivers=sample(), now=NOW)
    original = (tmp_path / first['snapshot_id'] / 'source_snapshot.json').read_bytes()
    second = create_preview({}, {}, '', None, storage_root=tmp_path, outages={}, rivers={}, now=NOW + timedelta(minutes=10))
    assert second['river_selection']['cache_count'] == 9
    bundle = json.loads((tmp_path / second['snapshot_id'] / 'source_snapshot.json').read_text(encoding='utf8'))
    assert bundle['state']['wra_river_attempt'] == {}
    assert bundle['state']['wra_river_levels']['rows'][0]['provenance']['snapshot_id'] == first['snapshot_id']
    assert (tmp_path / first['snapshot_id'] / 'source_snapshot.json').read_bytes() == original
    third = select(tmp_path, now=NOW + timedelta(minutes=51))
    assert third['cache_count'] == 0


def test_board_load_failure_reaches_backup_without_invented_report_number(tmp_path, monkeypatch):
    from backend.scripts import board_query
    from backend.services import report_layout_preview
    def fail():
        raise OSError('synthetic')
    monkeypatch.setattr(board_query, '_load_tables', fail)
    monkeypatch.setattr(report_layout_preview, 'create_preview', lambda tables, meta, event, seq, **kwargs:
                        create_preview(tables, meta, event, seq, storage_root=tmp_path, outages={}, rivers=sample(), now=NOW))
    monkeypatch.setattr(board_query, '_render_draft_docx', lambda payload: {'ok': True})
    result = board_query.handle({'action': 'layout_preview', 'event': '測試', 'seq': None})
    assert result['ok'] and result['board_available'] is False and result['seq'] is None
    assert result['river_selection']['live_count'] == 9
    assert '看板報次未取得' in result['md'] and '第一報' not in result['md']
    assert result['statistics_cutoff'] == NOW.isoformat()
    assert '本次彙整時間：115/10/23 12：30' in result['md']
    assert result['warnings']  # Source failure remains explicit, separate from the header clock.


def test_formal_composer_does_not_activate_quick_selection(tmp_path):
    _, state = board()
    state['layout_river_selection'] = select(tmp_path, sample())
    state['wra_river_levels'] = state['layout_river_selection']['selected']
    text = compose_markdown(state)
    assert '最高水位' in text and '水利署即時 API' not in text


def test_valid_normal_live_reading_does_not_reuse_old_warning(tmp_path):
    save(tmp_path, sample(NOW - timedelta(minutes=10), water='11'))
    result = select(tmp_path, sample(water='5'))
    assert result['alert_count'] == 0 and result['cache_count'] == 0
    text = '\n'.join(river.markdown(result, []))
    assert '| 水位站 |' in text and text.count('| 未達警戒 |') == 9
    assert '水利署即時 API（觀測 2026/10/23 12:20' in text
    assert len(result['selected']['rows']) == 9


def test_failed_catalog_does_not_claim_complete_county_even_with_fresh_cache(tmp_path):
    save(tmp_path, sample(water='11'))
    result = select(tmp_path)
    assert result['cache_count'] == 9 and result['alert_count'] == 9 and not result['scope_complete']
    assert '涵蓋範圍待確認' in result['summary']
    assert '目前臺東測站名單未完整取得' in '\n'.join(river.markdown(result, []))


def test_current_catalog_removal_or_region_conflict_does_not_revive_old_warning(tmp_path):
    save(tmp_path, sample(water='11'))
    current = sample(missing=('2200H007',))
    current['catalog_records'] = current['catalog_records'][1:]
    result = select(tmp_path, current)
    assert result['cache_count'] == 0 and result['alert_count'] == 0
    assert len(result['selected']['rows']) == 8
    conflict = sample(missing=('2200H007',))
    conflict['catalog_records'][0]['locationaddress'] = '臺中市西區'
    result = select(tmp_path, conflict)
    assert result['cache_count'] == 0 and result['unavailable_count'] == 1


def test_legacy_snapshot_remains_readable_but_is_not_a_fixed_roster(tmp_path):
    old = sample(water='8')
    old.pop('catalog_records')
    old.pop('catalog_complete')
    save(tmp_path, old)
    current = sample(missing=('2200H007',))
    result = select(tmp_path, current)
    assert result['cache_count'] == 1 and result['alert_count'] == 1
    assert result['selected']['rows'][0]['provenance']['snapshot_id'] == 'LAYOUT-test'


def test_board_table_shows_normal_stations_after_warning_stations(tmp_path):
    tables, state = board()
    state['river_levels'][0]['最高水位'] = '10'
    tables['river'][0]['height'] = '10'
    tables['river'].append(dict(id=851, statusheader_id=221, name='卑南溪', station='另一站', low='10', height='3'))
    state['river_levels'].insert(0, {'河川名稱': '卑南溪', '水位站名稱': '另一站', '警戒值': '10', '最高水位': '3'})
    result = river.select_river(tables, state, '測試', {'source_used': 'db'}, tmp_path, now=NOW)
    assert result['alert_count'] == 1 and '達看板所填警戒值' in result['summary']
    text = '\n'.join(river.markdown(result, state['river_levels']))
    assert '| 10 | 10 |' in text and '| 10 | 3 |' in text
    assert text.index('| 卑南溪 | 延平 |') < text.index('| 卑南溪 | 另一站 |')
    assert result['board']['records'][0]['height'] == '10'


def test_normal_cached_station_time_is_shown_and_unknown_station_keeps_its_row(tmp_path):
    save(tmp_path, sample(NOW - timedelta(minutes=10), missing=('TEST-1',)))
    result = select(tmp_path, sample(missing=('2200H007', 'TEST-1')))
    text = '\n'.join(river.markdown(result, []))
    assert (result['cache_count'], result['unavailable_count'], result['alert_count']) == (1, 1, 0)
    assert '| 測試河川 | 測試站0 | 5 | 10 | 8 | 6 | 未達警戒 |' in text
    assert '| 測試河川 | 測試站1 | 未提供 | 10 | 8 | 6 | 未取得有效資料 |' in text
    assert '保存快照備援（觀測 2026/10/23 12:10' in text
    assert '原擷取 2026/10/23 12:20' in text and '測試站0：' in text
    assert text.index('| 測試站8 |') < text.index('| 測試站1 |')


@pytest.fixture(autouse=True)
def no_live_weather_in_fixture_tests(monkeypatch):
    monkeypatch.setattr("backend.services.layout_weather.fetch_weather", lambda: {})


def test_refresh_fetches_wra_even_when_board_is_usable(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(wra, 'fetch_river_levels', lambda **k: calls.append(1) or sample())
    monkeypatch.setattr(river, 'board_evidence', lambda *a: {'usable': True, 'reason': 'board_usable'})
    result = river.select_river({}, {'river_levels': []}, '測試', {}, tmp_path, now=NOW, refresh=True)
    assert calls == [1] and result['attempt']['source_system'] == 'WRA_OPEN_DATA'
    assert result['mode'] == 'board'
