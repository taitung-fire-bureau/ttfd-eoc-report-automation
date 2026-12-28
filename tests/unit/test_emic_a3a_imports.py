import base64
import io
import json
import zipfile
from datetime import datetime
from html import escape

import pytest
from openpyxl import Workbook

from backend.services import emic_a3a_imports as imports
from backend.services import emic_a3a_parser as parser
from backend.services.report_composer import TAITUNG_TOWNSHIPS, compose_markdown

NOW = datetime.fromisoformat('2026-10-23T20:00:00+08:00')


def grid():
    labels = ['鄉鎮市區別', '受困人數(人)', '搶救災民人數(人)', '支援送水勤務(次)']
    rows = [['A3a 出動救災人員及裝備通報表'], ['專案名稱：測試颱風'], ['報別：第 3 報'],
            ['填報時間：115/10/23 18:00'], labels + ['出動救災人員裝備'] + [''] * 15,
            [''] * 4 + [label for group in ('消防', '義消', '民間救難團體', '警察', '義警', '民防', '國軍', '海巡署') for label in (group, '')],
            [''] * 4 + ['人員', '車輛'] * 8]
    for index, town in enumerate(TAITUNG_TOWNSHIPS):
        rows.append([town] + [index] * 19)
    rows.append(['合計'] + [sum(range(16))] * 19)
    merges = [(4, 7, c, c + 1) for c in range(4)] + [(4, 5, 4, 20)] + [(5, 6, c, c + 2) for c in range(4, 20, 2)]
    return rows, merges


def workbook(kind='xlsx', mutate=None, grid_factory=grid):
    rows, merges = grid_factory()
    if mutate:
        mutate(rows)
    output = io.BytesIO()
    if kind == 'xlsx':
        book = Workbook()
        sheet = book.active
        sheet.title = 'A3a'
        for row in rows:
            sheet.append(row)
        for r0, r1, c0, c1 in merges:
            sheet.merge_cells(start_row=r0 + 1, end_row=r1, start_column=c0 + 1, end_column=c1)
        book.save(output)
        return output.getvalue()
    if kind == 'ods':
        starts = {(r0, c0): (r1 - r0, c1 - c0) for r0, r1, c0, c1 in merges}
        covered = {(r, c) for r0, r1, c0, c1 in merges for r in range(r0, r1) for c in range(c0, c1)} - set(starts)
        xml = '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body><office:spreadsheet><table:table table:name="A3a">'
        for r, row in enumerate(rows):
            xml += '<table:table-row>'
            for c, value in enumerate(row):
                if (r, c) in covered:
                    xml += '<table:covered-table-cell/>'
                else:
                    rs, cs = starts.get((r, c), (1, 1))
                    xml += f'<table:table-cell table:number-rows-spanned="{rs}" table:number-columns-spanned="{cs}"><text:p>{escape(str(value))}</text:p></table:table-cell>'
            xml += '</table:table-row>'
        xml += '</table:table></office:spreadsheet></office:body></office:document-content>'
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('mimetype', 'application/vnd.oasis.opendocument.spreadsheet')
            archive.writestr('content.xml', xml)
        return output.getvalue()
    # Some Excel exports are HTML tables with an .xls suffix.
    starts = {(r0, c0): (r1 - r0, c1 - c0) for r0, r1, c0, c1 in merges}
    covered = {(r, c) for r0, r1, c0, c1 in merges for r in range(r0, r1) for c in range(c0, c1)} - set(starts)
    html = '<html><meta charset="utf-8"><table>'
    for r, row in enumerate(rows):
        html += '<tr>'
        for c in range(max(20, len(row))):
            if (r, c) in covered:
                continue
            rs, cs = starts.get((r, c), (1, 1))
            html += f'<td rowspan="{rs}" colspan="{cs}">{escape(str(row[c] if c < len(row) else ""))}</td>'
        html += '</tr>'
    return (html + '</table></html>').encode()


def upload(kind='xlsx', mutate=None):
    return {'fileName': f'A3a.{kind}', 'fileBase64': base64.b64encode(workbook(kind, mutate)).decode(),
            'targetEvent': '測試颱風應變中心', 'reviewConfirmed': True,
            'metadata': {'source_event': '測試颱風', 'report_no': '第 3 報', 'source_time': '2026/10/23 18:00'},
            'actor': {'id': 'test-editor', 'role': 'editor'}}


@pytest.mark.parametrize('kind', ['xlsx', 'ods', 'xls'])
def test_real_container_formats_preserve_merged_headers_zero_and_source_coordinates(kind):
    _, parsed = imports.inspect_upload(upload(kind))
    assert parsed['coverage']['town_count'] == 16
    assert parsed['coverage']['mapped_field_count'] == 19
    assert parsed['rows'][0]['values']['消防(人)'] == 0
    assert parsed['rows'][1]['values']['海巡(車)'] == 1
    assert parsed['rows'][0]['cells']['消防(人)'] == ("'Table1'!E8" if kind == 'xls' else "'A3a'!E8")
    assert parsed['metadata'] == {'source_event': '測試颱風', 'report_no': '第 3 報', 'source_time': '115/10/23 18:00'}


def test_blank_vs_zero_and_source_total_difference_remain_visible():
    def change(rows):
        rows[7][4] = ''
        rows[-1][5] = 999
    _, parsed = imports.inspect_upload(upload(mutate=change))
    assert parsed['rows'][0]['values']['消防(人)'] is None
    assert parsed['rows'][0]['values']['消防(車)'] == 0
    assert parsed['coverage']['missing_cell_count'] == 1
    assert parsed['rows'][-1]['values']['消防(車)'] == 999
    assert any('來源合計' in warning for warning in parsed['warnings'])


@pytest.mark.parametrize('value', ['-1', '1.5', '=HYPERLINK("https://example.test")', '1,2', '#REF!'])
def test_invalid_counts_or_uncached_formula_fail_closed(value):
    with pytest.raises(ValueError):
        imports.inspect_upload(upload(mutate=lambda rows: rows[7].__setitem__(4, value)))


def test_all_empty_table_is_not_an_effective_source():
    def change(rows):
        for row in rows[7:]:
            row[1:] = [''] * 19
    with pytest.raises(ValueError, match='全空'):
        imports.inspect_upload(upload(mutate=change))


def test_duplicate_town_or_multiple_versions_are_rejected():
    with pytest.raises(ValueError, match='重複'):
        imports.inspect_upload(upload(mutate=lambda rows: rows[8].__setitem__(0, rows[7][0])))


def test_missing_town_and_unmapped_units_do_not_get_fabricated():
    def change(rows):
        rows.pop(8)
        rows[5][18] = '其他'
    _, parsed = imports.inspect_upload(upload(mutate=change))
    assert parsed['coverage']['town_count'] == 15
    assert '成功鎮' in parsed['coverage']['missing_towns']
    assert all(row['values']['海巡(人)'] is None for row in parsed['rows'])


def test_save_is_immutable_deduplicated_and_event_bound(tmp_path):
    payload = upload()
    first = imports.save_import(payload, storage_root=tmp_path, now=NOW)
    second = imports.save_import(payload, storage_root=tmp_path, now=NOW)
    assert not first['reused'] and second['reused']
    import_id = first['record']['import_id']
    record = imports.load_import(import_id, payload['targetEvent'], storage_root=tmp_path, now=NOW)
    assert record['metadata']['report_no'] == '第 3 報'
    assert record['metadata']['source_time'] == '2026-10-23T18:00:00+08:00'
    assert record['imported_at'] == NOW.isoformat()
    assert record['metadata_origins']['source_time'] == 'file'
    assert len(imports.list_imports(payload['targetEvent'], storage_root=tmp_path)) == 1
    with pytest.raises(ValueError, match='目前事件'):
        imports.load_import(import_id, '別的颱風', storage_root=tmp_path, now=NOW)
    with pytest.raises(ValueError, match='識別碼'):
        imports.load_import('../outside', payload['targetEvent'], storage_root=tmp_path)
    (tmp_path / import_id / 'source.bin').write_bytes(b'changed')
    with pytest.raises(ValueError, match='原始檔案驗證失敗'):
        imports.load_import(import_id, payload['targetEvent'], storage_root=tmp_path, now=NOW)


def test_changed_metadata_cannot_override_source_or_claim_future_time(tmp_path):
    payload = upload()
    payload['metadata']['source_event'] = '別的颱風'
    with pytest.raises(ValueError, match='與檔案內容不同'):
        imports.save_import(payload, storage_root=tmp_path, now=NOW)
    with pytest.raises(ValueError, match='晚於目前'):
        imports.save_import(upload(), storage_root=tmp_path, now=datetime.fromisoformat('2026-10-23T12:00:00+08:00'))
    payload = upload()
    payload['reviewConfirmed'] = False
    with pytest.raises(ValueError, match='已審核'):
        imports.save_import(payload, storage_root=tmp_path, now=NOW)


def test_missing_metadata_requires_operator_entry_with_recorded_origin(tmp_path):
    payload = upload(mutate=lambda rows: rows.__setitem__(slice(1, 4), [[''], [''], ['']]))
    result = imports.save_import(payload, storage_root=tmp_path, now=NOW)
    assert set(result['record']['metadata_origins'].values()) == {'operator_entered'}
    payload['metadata']['report_no'] = ''
    with pytest.raises(ValueError, match='來源報別'):
        imports.save_import(payload, storage_root=tmp_path, now=NOW)


def test_layout_only_reference_and_two_reports_preserve_source_report_number(tmp_path):
    from backend.services.report_layout_preview import create_preview
    from backend.services.wra_river_levels import build_rows
    payload = upload()
    record = imports.save_import(payload, storage_root=tmp_path / 'imports', now=NOW)['record']
    state = imports.load_import(record['import_id'], payload['targetEvent'], storage_root=tmp_path / 'imports', now=NOW)
    normal = compose_markdown({'emic_a3a_import': state})
    assert '來源報別：第 3 報' not in normal
    options = dict(storage_root=tmp_path / 'drafts', outages={'warnings': []},
                   rivers={'rows': build_rows([], [], NOW), 'catalog_records': [], 'catalog_complete': True,
                           'fetched_at': NOW.isoformat(), 'warnings': []}, now=NOW,
                   a3a_import_id=record['import_id'], a3a_storage_root=tmp_path / 'imports')
    one = create_preview({}, {'source_used': 'none'}, payload['targetEvent'], 1, **options)
    two = create_preview({}, {'source_used': 'none'}, payload['targetEvent'], 2, **options)
    assert one['snapshot_id'] != two['snapshot_id']
    for result in (one, two):
        assert '來源報別：第 3 報' in result['md']
        assert '| 臺東市 | 0 | 0 | 0 |' in result['md']
        assert result['comparison_status'] == 'not_run'
        source = next(s for s in result['sources'] if s['source_system'] == 'EMIC_A3A_IMPORT')
        assert source['source_report_no'] == '第 3 報'
        assert source['source_time_label'] == '填報時間'
        stored = json.loads((tmp_path / 'drafts' / result['snapshot_id'] / 'source_snapshot.json').read_text('utf-8'))
        assert stored['state']['emic_a3a_import']['file_sha256'] == record['file_sha256']


def test_wrong_file_type_and_oversized_upload_are_rejected():
    for payload in ({'fileName': '../A3a.xlsx', 'fileBase64': 'AAAA'},
                    {'fileName': 'A3a.xlsx', 'fileBase64': '%%%bad'},
                    {'fileName': 'A3a.xlsx', 'fileBase64': 'A' * (imports.MAX_BYTES * 2)}):
        with pytest.raises(ValueError):
            imports.inspect_upload(payload)
    with pytest.raises(ValueError):
        parser.parse_file(b'not a workbook', 'A3a.xlsx')


def official_export_grid():
    """Public column structure observed in EMIC export; all values are synthetic."""
    rows = [[''] * 37 for _ in range(26)]
    rows[0][0] = '表A3a 出動救災人員及裝備通報表'
    rows[1][11] = '災害名稱：匯入測試災害應變中心'
    rows[2][11] = '通報時間：2026年 10月 23日 17時 19分'
    rows[4][11] = '通報別： □初報  ■續報(3)'
    rows[6][:4] = ['鄉鎮市區別', '受困人數(人)', '搶救災民人數(人)', '支援送水勤務(次)']
    merges = [(0, 1, 0, 37)] + [(r, r + 1, 11, 37) for r in (1, 2, 4)]
    merges += [(6, 9, c, c + 1) for c in range(4)]
    col = 4
    for group, units in [('消防', 4), ('義消', 3), ('民間救難團體', 3), ('義勇特搜隊', 3),
                         ('警察', 3), ('義警', 2), ('民防', 2), ('國軍', 4), ('海巡', 3),
                         ('TCERT', 2), ('韌性社區', 2), ('防災士', 1), ('其他', 1)]:
        rows[7][col] = group
        rows[8][col:col + units] = ['人員', '車輛', '船艇', '直昇機'][:units]
        merges.append((7, 8, col, col + units))
        col += units
    rows[9] = ['合計'] + [16 * c for c in range(1, 37)]
    for r, town in enumerate(TAITUNG_TOWNSHIPS, 10):
        rows[r] = ['臺東縣-' + town] + list(range(1, 37))
    return rows, merges


@pytest.mark.parametrize('kind', ['xlsx', 'ods'])
def test_official_37_column_layout_skips_unused_groups_and_preserves_metadata(kind, tmp_path):
    raw = workbook(kind, grid_factory=official_export_grid)
    parsed = parser.parse_file(raw, 'A3a.' + kind)
    assert parsed['coverage'] == {'town_count': 16, 'mapped_field_count': 19,
                                  'missing_cell_count': 0, 'missing_towns': [], 'missing_fields': []}
    assert parsed['metadata']['report_no'] == '第 3 報'
    assert parsed['metadata_evidence']['source_time'] == {
        'cell': "'A3a'!L3", 'label': '通報時間', 'raw': '2026年 10月 23日 17時 19分'}
    town = parsed['rows'][1]
    assert town['town'] == '臺東市'
    assert town['values']['警察(人)'] == 17
    assert town['values']['民間(人)'] == 11
    assert town['values']['海巡(車)'] == 29
    assert town['cells']['警察(人)'] == "'A3a'!R11"
    assert any('義勇特搜隊' in label for label in parsed['ignored_headers'])
    payload = {'fileName': 'A3a.' + kind, 'fileBase64': base64.b64encode(raw).decode(),
               'targetEvent': '測試', 'reviewConfirmed': True, 'metadata': parsed['metadata']}
    summary = imports.save_import(payload, storage_root=tmp_path, now=NOW)['record']
    assert summary['metadata']['source_time'] == '2026-10-23T17:19:00+08:00'
    assert summary['metadata']['source_time_label'] == '通報時間'


def test_initial_report_checkbox_and_ambiguous_report_selection():
    raw = workbook(mutate=lambda rows: rows[2].__setitem__(0, '通報別：■初報 □續報(9)'))
    assert parser.parse_file(raw, 'A3a.xlsx')['metadata']['report_no'] == '第 1 報'
    raw = workbook(mutate=lambda rows: rows[2].__setitem__(0, '通報別：■初報 ■續報(9)'))
    with pytest.raises(ValueError, match='勾選'):
        parser.parse_file(raw, 'A3a.xlsx')


def test_source_time_preserves_seconds_and_rejects_date_only():
    assert imports.source_datetime('115/10/23 17:19:31').second == 31
    with pytest.raises(ValueError, match='時與分'):
        imports.source_datetime('2026-10-23')


@pytest.fixture(autouse=True)
def no_live_weather_in_fixture_tests(monkeypatch):
    monkeypatch.setattr("backend.services.layout_weather.fetch_weather", lambda: {})
