import copy
import json
from datetime import datetime
from unittest.mock import Mock

import pytest

from backend.services import weather_store, layout_weather as weather
from backend.services.report_layout_preview import create_preview
from backend.services.report_composer import compose_markdown

NOW = datetime.fromisoformat('2026-10-23T21:05:00+08:00')
OBS = '2026-10-23T21:00:00+08:00'


def row(kind, n, **changes):
    return {'obs_type': kind, 'station_id': f'{kind}-{n}', 'station_name': f'站{n}',
            'township': '臺東市', 'obs_time': OBS, 'source': 'CWA_API', 'collected_at': NOW.isoformat(),
            'rainfall_24hr': n * 10, 'wind_speed': n, 'gust_speed': n * 2, **changes}


def snapshot():
    return {kind: {'resource': kind, 'fetched_at': NOW.isoformat(), 'rows': [row(kind, i) for i in range(7)]}
            for kind in ('rainfall', 'wind')}


def state():
    return {'run_id': '測試', 'report_seq': 1, 'compiled_time': '2026-10-23T12:00:00+08:00',
            'raw_evidence': [{'content': {'station_name': f'舊看板{i}', 'rainfall_24hr': 999}} for i in range(6)]}


def test_every_preview_fetches_even_with_five_board_rows_and_saves_time(monkeypatch, tmp_path):
    original = state()
    unchanged = copy.deepcopy(original)
    monkeypatch.setattr('backend.services.report_layout_preview.board_export.build_state', lambda *a, **k: original)
    fetch = Mock(side_effect=[snapshot(), snapshot()])
    monkeypatch.setattr(weather, 'fetch_weather', fetch)
    for _ in range(2):
        draft = create_preview({}, {'source_used': 'db'}, '測試', 1, storage_root=tmp_path, outages={}, rivers={}, now=NOW)
        assert '舊看板' not in draft['md'] and '2026/10/23 12:00' not in draft['md']
        assert draft['md'].count('2026/10/23 21:00') == 2
        assert '站6' in draft['md'] and '站0' not in draft['md']
        assert draft['md'].count('本次重新擷取') == 2
        assert '### 雨量（' in draft['md'] and '### 風速（' in draft['md']
        bundle = json.loads((tmp_path / draft['snapshot_id'] / 'source_snapshot.json').read_text(encoding='utf-8'))
        assert bundle['state']['layout_weather_selection']['rainfall']['board_count'] == 6
        assert [s['status'] for s in draft['refresh_status'] if '氣象署' in s['label']] == ['已重新擷取'] * 2
    assert fetch.call_count == 2 and original == unchanged


def test_preview_fetches_weather_without_board(monkeypatch, tmp_path):
    fetch = Mock(return_value=snapshot())
    monkeypatch.setattr(weather, 'fetch_weather', fetch)
    draft = create_preview({}, {'source_used': 'none'}, '', None, storage_root=tmp_path, outages={}, rivers={}, now=NOW)
    assert fetch.call_count == 1 and '站6' in draft['md']


def test_failed_api_uses_recent_saved_cohort_without_relabeling(monkeypatch):
    weather_store.insert_observations([row('rainfall', i, obs_time='2026-10-23T20:00:00+08:00') for i in range(7)])
    out = weather.select_weather(state(), 'TEST', now=NOW, snapshot={})
    rain = out['layout_weather_selection']['rainfall']
    assert rain['status'] == 'saved_observations' and rain['stale']
    assert rain['observation_time'] == '2026-10-23T20:00:00+08:00'
    assert out['layout_weather_selection']['wind']['status'] == 'unavailable'
    text = compose_markdown({**out, 'layout_preview': True})
    assert '保存觀測備援' in text and '2026/10/23 20:00' in text and '舊看板' not in text


@pytest.mark.parametrize('case', ['old', 'future', 'disabled', 'broken', 'empty'])
def test_failed_refresh_does_not_reuse_old_board_or_fill_zero(monkeypatch, case):
    if case in ('old', 'future', 'disabled'):
        when = '2026-10-23T12:00:00+08:00' if case == 'old' else '2026-10-23T22:00:00+08:00' if case == 'future' else OBS
        weather_store.insert_observations([row('rainfall', i, obs_time=when) for i in range(7)])
    if case == 'disabled':
        monkeypatch.setenv('EOC_CWA_FALLBACK', 'off')
    if case == 'broken':
        monkeypatch.setattr(weather_store, 'latest_per_station', Mock(side_effect=OSError('test')))
    out = weather.select_weather(state(), 'TEST', now=NOW, snapshot={})
    assert not out['raw_evidence']
    assert all(s['status'] == 'unavailable' for s in out['layout_weather_selection'].values())


def test_partial_latest_cohort_retains_zero_excludes_old_invalid_foreign():
    rows = [row('rainfall', 0), row('rainfall', 1), row('rainfall', 1),
            row('rainfall', 2, obs_time='2026-10-23T20:50:00+08:00'),
            row('rainfall', 3, township='花蓮市'), row('rainfall', 4, rainfall_24hr=-99),
            row('rainfall', 5, rainfall_24hr=float('inf')), row('rainfall', 6, obs_time='invalid'),
            row('rainfall', 7, rainfall_24hr=None, rainfall_1hr=100), row('rainfall', 8, source='other')]
    out = weather.select_weather(state(), 'TEST', now=NOW, snapshot={'rainfall': {'rows': rows}})
    assert [e['content']['rainfall_24hr'] for e in out['raw_evidence']] == [0, 10]
    assert out['layout_weather_selection']['rainfall']['selected_count'] == 2
    assert '不足前五名' in ' '.join(out['layout_weather_selection']['rainfall']['warnings'])


def test_failure_does_not_leak_secret_url(monkeypatch):
    monkeypatch.setattr(weather, '_call_cwa_api', Mock(side_effect=RuntimeError('Authorization=secret')))
    result = weather.fetch_weather()
    assert 'secret' not in json.dumps(result) and all(r['error'] == 'RuntimeError' for r in result.values())
