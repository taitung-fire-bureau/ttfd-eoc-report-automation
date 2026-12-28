"""事件驅動氣象採集閘門測試。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.scripts import weather_collect
from backend.services import board_export


NOW = datetime(2026, 7, 9, 12, 0, tzinfo=timezone(timedelta(hours=8)))


def _tables(*, city: str = '臺東市', indate: str = '2026-07-09 10:00:00'):
    return {
        'eventheader': [
            {'id': '1', 'title': '舊事件', 'addtime': '2026-07-01 08:00:00'},
            {'id': '2', 'title': '新事件', 'addtime': '2026-07-09 08:00:00'},
        ],
        'statusheader': [
            {'id': '20', 'eventheader_id': '2', 'indate': indate},
        ],
        'citycenter': [
            {
                'statusheader_id': '20',
                'level1_city': city,
                'level2_city': '',
                'level3_city': '',
            },
        ],
    }


def test_is_eoc_open_from_latest_event_snapshot(monkeypatch):
    monkeypatch.setattr(board_export, 'load_tables_from_db', lambda *a, **k: _tables())

    status = board_export.is_eoc_open(now=NOW)

    assert status.is_open is True
    assert status.event_id == 2
    assert status.event_title == '新事件'
    assert status.top_level == '一級'
    assert status.latest_report_iso == '2026-07-09T10:00:00+08:00'


@pytest.mark.parametrize(
    ('city', 'indate'),
    [
        ('', '2026-07-09 10:00:00'),
        ('臺東市', '2026-07-08 23:59:59'),
    ],
)
def test_is_eoc_open_returns_closed_for_empty_or_stale_snapshot(
    monkeypatch, city, indate
):
    monkeypatch.setattr(
        board_export,
        'load_tables_from_db',
        lambda *a, **k: _tables(city=city, indate=indate),
    )

    status = board_export.is_eoc_open(now=NOW)

    assert status.is_open is False
    assert status.event_id == 2


def test_is_eoc_open_falls_back_to_highest_event_id(monkeypatch):
    tables = _tables()
    for event in tables['eventheader']:
        event['addtime'] = ''
    monkeypatch.setattr(board_export, 'load_tables_from_db', lambda *a, **k: tables)

    status = board_export.is_eoc_open(now=NOW)

    assert status.event_id == 2
    assert status.is_open is True


def test_is_eoc_open_fails_closed(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise ConnectionError('DB unavailable')

    monkeypatch.setattr(board_export, 'load_tables_from_db', fail)

    status = board_export.is_eoc_open(now=NOW)

    assert status.is_open is False
    assert '安全略過採集' in capsys.readouterr().err


def _stub_collection(monkeypatch, calls):
    monkeypatch.setattr(weather_collect, 'now_taipei', lambda: NOW)
    monkeypatch.setattr(
        weather_collect,
        'fetch_with_retry',
        lambda operation, **kwargs: operation(),
    )

    def call_api(resource):
        calls['api'] += 1
        return []

    monkeypatch.setattr(weather_collect, '_call_cwa_api', call_api)
    monkeypatch.setattr(weather_collect, '_filter_taitung', lambda rows: rows)
    monkeypatch.setattr(
        weather_collect,
        'rows_from_stations',
        lambda *args: [{'station_id': 'S1'}],
    )

    def insert(rows, *, db_path=None):
        calls['insert'] += 1
        return len(rows)

    monkeypatch.setattr(weather_collect, 'insert_observations', insert)


def test_closed_gate_skips_cwa_and_store(monkeypatch):
    calls = {'api': 0, 'insert': 0}
    _stub_collection(monkeypatch, calls)
    monkeypatch.setattr(
        weather_collect,
        'is_eoc_open',
        lambda: board_export.EocOpenStatus(False),
    )
    monkeypatch.setattr(weather_collect.settings, 'EOC_WEATHER_BASELINE_MIN', 0)

    result = weather_collect._collect_once(gate='board')

    assert result == 0
    assert calls == {'api': 0, 'insert': 0}


def test_open_gate_collects_and_writes(monkeypatch):
    calls = {'api': 0, 'insert': 0}
    _stub_collection(monkeypatch, calls)
    monkeypatch.setattr(
        weather_collect,
        'is_eoc_open',
        lambda: board_export.EocOpenStatus(
            True, event_id=2, event_title='新事件', top_level='一級'
        ),
    )
    monkeypatch.setattr(weather_collect.settings, 'EOC_WEATHER_BASELINE_MIN', 0)

    result = weather_collect._collect_once(gate='board')

    assert result == 0
    assert calls == {'api': 2, 'insert': 1}


@pytest.mark.parametrize(('elapsed_minutes', 'should_collect'), [(30, False), (61, True)])
def test_closed_gate_baseline_interval(monkeypatch, elapsed_minutes, should_collect):
    calls = {'api': 0, 'insert': 0}
    _stub_collection(monkeypatch, calls)
    monkeypatch.setattr(
        weather_collect,
        'is_eoc_open',
        lambda: board_export.EocOpenStatus(False),
    )
    monkeypatch.setattr(weather_collect.settings, 'EOC_WEATHER_BASELINE_MIN', 60)
    collected_at = (NOW - timedelta(minutes=elapsed_minutes)).isoformat()
    monkeypatch.setattr(
        weather_collect,
        'latest_observations',
        lambda limit, *, db_path=None: [{'collected_at': collected_at}],
    )

    result = weather_collect._collect_once(gate='board')

    assert result == 0
    assert calls['api'] == (2 if should_collect else 0)
    assert calls['insert'] == (1 if should_collect else 0)


def test_always_gate_keeps_unconditional_collection(monkeypatch):
    calls = {'api': 0, 'insert': 0}
    _stub_collection(monkeypatch, calls)
    monkeypatch.setattr(
        weather_collect,
        'is_eoc_open',
        lambda: pytest.fail('board gate should not be queried'),
    )

    assert weather_collect._collect_once(gate='always') == 0
    assert calls == {'api': 2, 'insert': 1}

@pytest.mark.parametrize('hours', [6, 7, 12])
def test_open_snapshot_remains_active_through_twelve_hours(monkeypatch, hours):
    indate = (NOW - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M:%S')
    monkeypatch.setattr(board_export, 'load_tables_from_db', lambda *a, **k: _tables(indate=indate))
    assert board_export.is_eoc_open(now=NOW).is_open is True


def test_collection_resumes_after_fresh_open_snapshot(monkeypatch):
    calls = {'api': 0, 'insert': 0}
    _stub_collection(monkeypatch, calls)
    monkeypatch.setattr(weather_collect.settings, 'EOC_WEATHER_BASELINE_MIN', 0)
    snapshot = _tables(indate='2026-07-08 23:59:59')
    monkeypatch.setattr(board_export, 'load_tables_from_db', lambda *a, **k: snapshot)
    monkeypatch.setattr(weather_collect, 'is_eoc_open', lambda: board_export.is_eoc_open(now=NOW))
    weather_collect._collect_once(gate='board')
    assert calls == {'api': 0, 'insert': 0}
    snapshot['statusheader'][0]['indate'] = '2026-07-09 11:00:00'
    weather_collect._collect_once(gate='board')
    assert calls == {'api': 2, 'insert': 1}
