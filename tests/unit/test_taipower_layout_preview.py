import json
import copy
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from backend.services import taipower_outages as power
from backend.services.report_layout_preview import create_preview, NOTICE
from backend.services.report_composer import compose_markdown
from backend.scripts import board_query, board_replay_generate


def public_fixture(url):
    if url == power.URLS['county']:
        value = [{'name': '臺東縣', 'gid': 19, 'fcid': 88, 'c0': '0', 'c1': '12'}]
    elif url == power.URLS['version']:
        value = [{'dts': '20261023.1500'}]
    elif url == power.URLS['event']:
        value = {'name': '測試事件'}
    elif url == power.URLS['villages']:
        return b'<kml><Folder/></kml>'
    elif 'gid=19&fcid=88' in url:  # must use parent IDs, not research-time IDs
        value = [{'name': '臺東縣', 'gid': 19, 'fcid': 88, 'info': '測試鄉:44:61:0:12'}]
    else:
        assert 'gid=61&fcid=44' in url
        value = [{'name': '測試鄉', 'gid': 61, 'fcid': 44, 'info': '測試村:72:93:0:12'}]
    return json.dumps(value, ensure_ascii=False).encode()


def test_real_zero_preserved_and_derived_value_has_inputs():
    result = power.fetch_outages(public_fixture)
    assert result['county']['current'] == 0
    assert result['county']['restored'] == 12
    assert result['county']['source_record']['c1'] == '12'
    assert result['towns'][0]['name'] == '測試鄉'
    village = result['villages'][0]
    assert (village['town'], village['village'], village['current'], village['ever'], village['restored']) == ('測試鄉', '測試村', 0, 12, 12)
    assert village['source_record'] == {'name': '測試村', 'fcid': '72', 'gid': '93', 'c0': '0', 'c1': '12'}
    assert village['count_source_request'] == 'villages:測試鄉'
    assert result['version_stable'] is True
    assert result['source_time'] == '2026-10-23T15:00:00+08:00'
    assert all(r['sha256'] for r in result['requests'])


def test_missing_not_zero_and_conflict_not_clamped():
    row = power._count_row({'name': '甲鄉', 'c0': None, 'c1': '3'})
    assert row['current'] is None and row['restored'] is None
    assert power._count_row({'c0': '9', 'c1': '3'})['restored'] is None
    result = power.fetch_outages(lambda url: b'[]')
    assert result['county'] is None and result['towns'] == []
    text = '\n'.join(power.outage_markdown(result))
    assert '未取得' in text and '| 臺東縣 | 0' not in text


def test_network_failure_returns_annotated_blank_section():
    def fail(url):
        raise TimeoutError('synthetic timeout')
    result = power.fetch_outages(fail)
    assert result['county'] is None and result['warnings']
    assert all(not r['ok'] for r in result['requests'])
    assert '未取得' in '\n'.join(power.outage_markdown(result))


@pytest.mark.parametrize('target', ['county', 'version', 'towns', 'village_counts'])
def test_transient_timeout_recovers_parent_chain_and_records_attempts(target):
    url = (power.URLS[target] if target in power.URLS else
           power.BASE + 'nj_psvs_attr/RangeInfo/rangeFG?' +
           ('gid=19&fcid=88' if target == 'towns' else 'gid=61&fcid=44'))
    calls = Counter()

    def fetch(address):
        calls[address] += 1
        if address == url and calls[address] == 1:
            raise URLError(TimeoutError('synthetic timeout'))
        return public_fixture(address)

    result = power.fetch_outages(fetch)
    assert result['county']['current'] == 0
    assert result['village_counts'][0]['ever'] == 12
    assert result['source_time'] == '2026-10-23T15:00:00+08:00'
    assert result['version_stable'] is True
    request = next(r for r in result['requests'] if r['url'] == url)
    assert request['ok'] is True
    assert request['attempts'] == [
        {'number': 1, 'ok': False, 'error_type': 'URLError', 'reason_type': 'TimeoutError'},
        {'number': 2, 'ok': True},
    ]


def test_persistent_count_timeout_keeps_repair_time_without_inventing_counts(tmp_path):
    calls = Counter()

    def fetch(url):
        calls[url] += 1
        if url in (power.URLS['county'], power.URLS['version']):
            raise TimeoutError('synthetic timeout')
        if url == power.URLS['villages']:
            return '''<kml><Placemark><SimpleData name="行政區">臺東縣測試鄉</SimpleData>
            <SimpleData name="停電區域">測試村</SimpleData><SimpleData name="影響戶數">99</SimpleData>
            <SimpleData name="預計修復時間">2026/10/23 23:00</SimpleData>
            <SimpleData name="資料更新時間">2026/10/23 19:00</SimpleData></Placemark></kml>'''.encode()
        return public_fixture(url)

    result = power.fetch_outages(fetch)
    assert calls[power.URLS['county']] == calls[power.URLS['version']] == 2
    assert len(calls) == 4  # cannot fetch children without a valid parent
    assert result['county'] is None and not result['village_counts']
    assert result['source_time'] == '未取得'
    assert result['repair_estimates'][0]['affected'] == 99
    text = '\n'.join(power.outage_markdown(result))
    assert '台電停電戶數來源連線逾時' in text
    assert '重試後仍未取得' in text
    assert '本次僅取得另一來源的村里修復時間' in text
    assert '| 測試鄉 | 測試村 | 未提供 | 未提供 | 未提供 | 2026/10/23 23:00 |' in text
    draft = create_preview({}, {}, '', None, storage_root=tmp_path, outages=result, rivers={})
    saved = json.loads((tmp_path / draft['snapshot_id'] / 'source_snapshot.json').read_text(encoding='utf-8'))
    assert saved['state']['taipower_outages']['requests'] == result['requests']
    assert '台電停電戶數來源連線逾時' in draft['md']


@pytest.mark.parametrize('status,attempt_count', [(503, 2), (429, 2), (404, 1), (403, 1)])
def test_http_retries_only_transient_status_and_stops_at_limit(status, attempt_count):
    calls = Counter()

    def fetch(url):
        calls[url] += 1
        if url == power.URLS['county']:
            raise HTTPError(url, status, 'synthetic', {}, None)
        return public_fixture(url)

    result = power.fetch_outages(fetch)
    assert calls[power.URLS['county']] == attempt_count
    assert result['county'] is None
    request = next(r for r in result['requests'] if r['name'] == 'county')
    assert request['http_status'] == status and len(request['attempts']) == attempt_count
    assert f'HTTP {status}' in '\n'.join(power.outage_markdown(result))


def test_malformed_response_is_not_retried():
    calls = Counter()

    def fetch(url):
        calls[url] += 1
        return b'not-json' if url == power.URLS['county'] else public_fixture(url)

    result = power.fetch_outages(fetch)
    assert calls[power.URLS['county']] == 1
    assert '回傳格式不符' in '\n'.join(power.outage_markdown(result))


def test_shared_time_budget_skips_requests_after_expiration(monkeypatch):
    clock = Mock(side_effect=[0] + [61] * 30)
    monkeypatch.setattr(power.time, 'monotonic', clock)
    fetch = Mock(side_effect=public_fixture)
    result = power.fetch_outages(fetch)
    fetch.assert_not_called()
    assert result['county'] is None
    assert all(len(r['attempts']) == 1 and not r['ok'] for r in result['requests'])


def test_default_transport_timeout_uses_remaining_budget(monkeypatch):
    clock = Mock(side_effect=[0] + [55] * 30)
    monkeypatch.setattr(power.time, 'monotonic', clock)
    fetch = Mock(side_effect=lambda url, **kwargs: public_fixture(url))
    monkeypatch.setattr(power, '_get', fetch)
    result = power.fetch_outages()
    assert result['county']['current'] == 0
    assert all(call.kwargs['timeout'] == 5 for call in fetch.call_args_list)


def test_xml_namespaces_and_contacts_not_saved():
    body = '''<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><ExtendedData><SchemaData>
    <SimpleData name="行政區">臺東縣測試鄉</SimpleData><SimpleData name="停電區域">測?村</SimpleData>
    <SimpleData name="影響戶數">0</SimpleData><SimpleData name="資料更新時間">2026/10/23 14:00:00</SimpleData>
    <SimpleData name="預計修復時間">待確認</SimpleData><SimpleData name="聯絡人(姓名)">do-not-store</SimpleData>
    </SchemaData></ExtendedData></Placemark></kml>'''.encode()
    rows = power.parse_villages(body)
    assert rows[0]['affected'] == 0 and rows[0]['village'] == '測?村'
    assert 'do-not-store' not in json.dumps(rows)
    with pytest.raises(ValueError):
        power.parse_villages(b'<!DOCTYPE kml><kml/>')
    with pytest.raises(ValueError):
        power.parse_towns([{'info': 'unexpected-format'}])


def test_preview_appends_sixth_section_and_saves_separate_snapshots(tmp_path):
    outage = power.fetch_outages(public_fixture)
    first = create_preview({}, {}, '', None, storage_root=tmp_path, outages=outage, rivers={})
    second = create_preview({}, {}, '', None, storage_root=tmp_path, outages=outage, rivers={})
    md = first['md']
    chapter = md.split('## 災害基本資料')[1].split('## 應變作為')[0]
    headers = [line for line in chapter.splitlines() if line.startswith('### ')]
    assert len(headers) == 6
    assert '水利設施' in headers[4] and '停電資訊' in headers[5]
    assert md.startswith(NOTICE)
    assert first['snapshot_id'] != second['snapshot_id']
    bundle = json.loads((tmp_path / first['snapshot_id'] / 'source_snapshot.json').read_text(encoding='utf-8'))
    assert bundle['publication_allowed'] is False and bundle['comparison_status'] == 'not_run'
    assert bundle['state']['taipower_outages']['county']['current'] == 0
    saved_power = bundle['state']['taipower_outages']
    assert saved_power['village_counts'] == outage['village_counts']
    assert saved_power['villages'][0]['source_record']['gid'] == '93'
    assert saved_power['villages'][0]['count_source_time'] == outage['source_time']
    assert '停電資訊' not in compose_markdown({})  # existing official route unchanged


def test_selected_board_preview_requests_no_comparison(tmp_path, monkeypatch):
    builder = Mock(return_value={'raw_evidence': [], 'run_id': '測試', 'report_seq': 2})
    monkeypatch.setattr('backend.services.report_layout_preview.board_export.build_state', builder)
    create_preview({}, {'source_used': 'db'}, '測試', 2, storage_root=tmp_path,
                   outages=power.fetch_outages(public_fixture), rivers={})
    assert builder.call_args.kwargs['compare_sources'] is False


@pytest.mark.parametrize('board_available', [True, False])
def test_preview_header_uses_current_taipei_time_without_relabeling_sources(tmp_path, monkeypatch, board_available):
    source_time = '2026-10-23T12:00:00+08:00'
    state = {'raw_evidence': [], 'run_id': 'RUN-20261023120000-TEST', 'report_seq': 2,
             'compiled_time': source_time, 'd_state_vector': {'timestamp': source_time}}
    original = copy.deepcopy(state)
    monkeypatch.setattr('backend.services.report_layout_preview.board_export.build_state', lambda *a, **k: state)
    draft = create_preview({}, {'source_used': 'db' if board_available else 'none'}, '測試', 2,
                           storage_root=tmp_path, outages=power.fetch_outages(public_fixture), rivers={},
                           now=datetime.fromisoformat('2026-10-23T16:05:42+00:00'))
    expected = '2026-10-24T00:05:42+08:00'
    assert draft['statistics_cutoff'] == expected
    header = next(line for line in draft['md'].splitlines() if line.startswith('本次彙整時間'))
    assert header.count('115/10/24 00：05') == 1
    assert '看板資料未取得' not in header
    assert state == original
    if board_available:
        assert '第二報-00時' in draft['md']
        board_source = next(s for s in draft['sources'] if s['source_system'] == 'TTFD_BOARD_DB')
        assert board_source['source_time'] == source_time
    else:
        assert draft['seq'] is None and '看板報次未取得' in draft['md']
    bundle = json.loads((tmp_path / draft['snapshot_id'] / 'source_snapshot.json').read_text(encoding='utf-8'))
    assert bundle['generated_at'] == bundle['state']['layout_generated_at'] == expected
    assert bundle['state']['taipower_outages']['source_time'] == '2026-10-23T15:00:00+08:00'
    if board_available:
        assert bundle['state']['compiled_time'] == source_time
        assert bundle['state']['d_state_vector']['timestamp'] == source_time
        # The layout-only clock must not alter formal/replay reports.
        official = compose_markdown({**bundle['state'], 'layout_preview': False})
        official_header = next(line for line in official.splitlines() if line.startswith('統計截止時間'))
        assert official_header.count('115/10/23 12：00') == 2


def test_edited_layout_word_stays_draft_and_has_requested_section(tmp_path, monkeypatch):
    from docx import Document
    monkeypatch.setattr(board_replay_generate, 'EVENT_DIR', tmp_path)
    draft = create_preview({}, {}, '', None, storage_root=tmp_path / 'snapshots', outages=power.fetch_outages(public_fixture), rivers={},
                           now=datetime.fromisoformat('2026-10-24T00:05:42+08:00'))
    edited = draft['md'] + '\n版型修改測試。\n'
    result = board_query.handle({'action': 'render_draft_docx', 'md': edited, 'draftType': 'layout',
                                'statisticsCutoff': draft['statistics_cutoff']})
    assert result['ok'] is True
    path = Path(result['docx_path'])
    assert path.name.startswith('未核可草稿_') and '_未核可草稿' in str(path)
    assert '版型草稿' in path.name and 'AI草稿' not in path.name
    assert '20261024-0005' in path.name
    document = Document(path)
    content = '\n'.join(p.text for p in document.paragraphs)
    assert '版型修改測試' in content and '停電資訊' in content
    assert content.count('115/10/24 00：05') == 1
    assert '本次彙整時間：' in content
    assert content.count('【版型草稿・未核可】') == 1
    assert 'AI 草稿' not in content
    table = next(t for t in document.tables if len(t.columns) == 6 and t.cell(0, 0).text == '鄉鎮')
    assert [c.text for c in table.rows[0].cells] == ['鄉鎮', '村里', '目前停電', '曾經停電', '已復電（推算）', '預計修復時間']
    assert table.rows[0]._tr.xpath('./w:trPr/w:tblHeader')
    assert [c.text for c in table.rows[1].cells] == ['測試鄉', '測試村', '0', '12', '12', '—']


def test_village_parser_allows_more_than_sixteen_but_validates_parent():
    parent = {'name': '測試鄉', 'gid': '61', 'fcid': '44'}
    payload = [{**parent, 'info': ','.join(f'村{i}:72:{i}:0:1' for i in range(20))}]
    assert len(power.parse_towns(payload, parent=parent, limit=500)) == 20
    with pytest.raises(ValueError):
        power.parse_towns(payload, parent={**parent, 'gid': '62'}, limit=500)
    with pytest.raises(ValueError):
        power.parse_towns([{**parent, 'info': '同名村:72:1:0:1,同名村:72:2:0:2'}], parent=parent, limit=500)


@pytest.mark.parametrize('response', [None, [], [{'name': '他鄉', 'gid': 61, 'fcid': 44, 'info': '錯誤村:72:93:9:9'}]])
def test_failed_or_wrong_parent_village_counts_do_not_become_zero(response):
    def fetch(url):
        if 'gid=61&fcid=44' in url:
            if response is None:
                raise TimeoutError('synthetic')
            return json.dumps(response).encode()
        return public_fixture(url)
    result = power.fetch_outages(fetch)
    assert result['county'] and result['towns']
    assert not result['village_counts']
    assert '村里戶數未取得' in ' '.join(result['warnings'])


def test_confirmed_green_island_alias_matches_without_rewriting_raw_sources():
    counts = [{**power._count_row({'name': '公館村', 'c0': '50', 'c1': '70'}),
               'town': '綠島鄉', 'village': '公館村'}]
    estimates = [{'town': '綠島鄉', 'village': '公?村', 'affected': 99,
                  'repair_estimate': '測試修復時間', 'source_time': '測試來源時間'}]
    original = copy.deepcopy((counts, estimates))
    row, = power.merge_villages(counts, estimates)
    assert row['village'] == '公館村' and row['repair_match'] == 'confirmed_alias'
    assert (row['current'], row['ever'], row['restored']) == (50, 70, 20)
    assert row['repair_estimate'] == '測試修復時間'
    assert row['repair_source']['village_name_correction']['original'] == '公?村'
    assert (counts, estimates) == original
    xml_only, = power.merge_villages([], estimates)
    assert xml_only['village'] == '公館村' and xml_only['current'] is None
    assert xml_only['village_name_correction']['basis'] == '使用者確認'
    # Both sides must still identify exactly one row after applying the alias.
    assert power.merge_villages(counts, estimates * 2)[0]['repair_estimate'] is None
    duplicated_counts = counts + [{**counts[0], 'village': '公?村'}]
    assert all(r['repair_estimate'] is None for r in power.merge_villages(duplicated_counts, estimates))
    for town, village in [('其他鄉', '公?村'), ('綠島鄉', '南?村')]:
        other, = power.merge_villages([], [{**estimates[0], 'town': town, 'village': village}])
        assert other['village'] == village and 'village_name_correction' not in other


def test_estimates_match_exact_unique_town_and_village_and_keep_original_inputs():
    counts = [{**power._count_row({'name': '同名村', 'c0': '3', 'c1': '10'}), 'town': '甲鄉', 'village': '同名村'}]
    estimate = {'town': '甲鄉', 'village': '同名村', 'affected': 8,
                'repair_estimate': '2026/10/23 下午11:00:00', 'source_time': '2026/10/23 14:00:00'}
    result = power.merge_villages(counts, [estimate])
    assert (result[0]['current'], result[0]['ever'], result[0]['restored']) == (3, 10, 7)
    assert result[0]['repair_estimate'] == estimate['repair_estimate']
    assert result[0]['repair_source'] == estimate and result[0]['repair_match'] == 'exact'
    assert power.merge_villages(counts, [estimate, estimate])[0]['repair_estimate'] is None
    for changed in ({'town': '乙鄉'}, {'village': '同?村'}):
        unmatched = power.merge_villages(counts, [{**estimate, **changed}])
        assert unmatched[0]['repair_estimate'] is None
        assert unmatched[1]['repair_match'] == 'xml_only'
        assert all(unmatched[1][key] is None for key in ('current', 'ever', 'restored'))
    assert power.merge_villages([], [estimate])[0]['current'] is None  # no invented XML count fallback
    damaged = [{**counts[0], 'village': '未?村'}]
    assert power.merge_villages(damaged, [{**estimate, 'village': '未?村'}])[0]['repair_estimate'] is None


def test_version_rollover_warns_without_claiming_coherent_snapshot():
    calls = 0
    def fetch(url):
        nonlocal calls
        if url == power.URLS['version']:
            calls += 1
            return json.dumps([{'dts': '20261023.1500' if calls == 1 else '20261023.1600'}]).encode()
        return public_fixture(url)
    result = power.fetch_outages(fetch)
    assert result['version_stable'] is False
    assert result['version_after_raw'] == '20261023.1600'
    assert '可能跨版本' in '\n'.join(power.outage_markdown(result))


def test_old_xml_only_snapshot_does_not_relabel_affected_as_current():
    old = {'villages': [{'town': '甲鄉', 'village': '乙村', 'affected': 99,
                        'repair_estimate': '明日', 'source_time': '2026/10/23 14:00:00'}]}
    md = '\n'.join(power.outage_markdown(old))
    assert '| 甲鄉 | 乙村 | 未提供 | 未提供 | 未提供 | 明日 |' in md
    assert '2026/10/23 14:00:00' in md


@pytest.fixture(autouse=True)
def no_live_weather_in_fixture_tests(monkeypatch):
    monkeypatch.setattr("backend.services.layout_weather.fetch_weather", lambda: {})
