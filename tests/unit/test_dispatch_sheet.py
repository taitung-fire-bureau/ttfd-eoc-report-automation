import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.models.evidence import SourceDescriptor
from backend.services.dispatch_sheet import MAIN, HEADERS, SELECTED_COLUMNS, parse_values, compose_dispatch, enrich_dispatch
from backend.services.report_composer import ValueTrace
from backend.services.report_value_contract import bind_report_locations, apply_contract
from backend.services.value_provenance import run_value_source_check

@pytest.fixture
def values():
    return json.loads((Path(__file__).parents[1] / 'fixtures/dispatch_sheet/source_values.json').read_text(encoding='utf-8'))

def test_live_fixture_every_number_has_exact_cell_source(values):
    data = parse_values(values)
    trace = ValueTrace()
    body = compose_dispatch(data, trace)
    records = apply_contract(bind_report_locations(body, trace.records), {})
    result = run_value_source_check({'draft_report': {'body': body}, 'value_trace': records})
    assert result['summary']['unsourced_count'] == 0
    # 民間人、車的 16 鄉鎮欄位未填，不能當成 32 個有來源的零。
    assert result['summary']['counts']['sourced'] == 291
    assert len(data['rows']) == 17
    first = next(r for r in records if r['row_label'] == '臺東市' and r['column'] == '警察(人)')
    assert first['value'] == 14
    assert first['source']['source_field'] == "'國軍'!U6"
    assert SourceDescriptor.model_validate(first['source'])
    assert '2025/09/24 12:00' in body
    assert HEADERS == ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)'] + [
        f'{unit}({kind})' for unit in ('消防', '義消', '民間', '警察', '義警', '民防', '國軍', '海巡')
        for kind in ('人', '車')]
    assert '船艇' not in body and '直昇機' not in body and '國軍(其他)' not in body
    for unit, source_cell in [('消防', 'H6'), ('義消', 'L6'), ('海巡', 'E6')]:
        record = next(r for r in records if r['row_label'] == '臺東市' and r['column'] == f'{unit}(人)')
        assert record['source']['source_field'] == f"'國軍'!{source_cell}"
    assert data['rows'][0]['numbers'][14] is None
    civilian_total = next(r for r in records if r['row_label'] == '來源總計' and r['column'] == '民間(人)')
    assert civilian_total['source']['source_field'] == "'國軍'!O5"
    # The retained fixture has inconsistent coast guard totals; expose, never rewrite.
    assert [d['field'] for d in data['conflicts']] == ['海巡(人)', '海巡(車)']
    assert data['rows'][-1]['numbers'][4] == 0

def test_blank_is_not_zero_and_shifted_headers_fail(values):
    values[5][20] = None
    assert parse_values(values)['rows'][0]['numbers'][20] is None
    values[5][20] = 0
    assert parse_values(values)['rows'][0]['numbers'][20] == 0
    values[2][20] = '國軍'
    with pytest.raises(ValueError, match='單位欄位'):
        parse_values(values)

def test_missing_duplicate_invalid_rows_fail(values):
    bad = copy.deepcopy(values); bad[5][1] = '-1'
    with pytest.raises(ValueError, match='非負整數'): parse_values(bad)
    bad = copy.deepcopy(values); bad[6][0] = '臺東市'
    with pytest.raises(ValueError, match='重複'): parse_values(bad)

def test_sheet_is_primary_and_failure_falls_back_to_board(values, monkeypatch):
    """Sheet 主 → 看板 DB 備援（業務單位 2026-09-20 裁示的來源順位）。

    ⚠ 舊版這個測試斷言的是「Sheet 失敗就把 `equipment_dispatch` 一起刪掉」，
    並以 `failures_dont_reuse_old_data` 命名。那個行為不是備援、是把備援砍掉：
    看板明明抓得到鄉鎮明細，Sheet 一斷線柒章就全 0
    （四個來源政策整合測試與兩個失敗注入情境長期紅燈都是同一個原因）。
    現在的契約是：**Sheet 讀不到就退回看板那層的結果，一個鍵都不要動。**

    `EOC_DISPATCH_SHEET` 在 `tests/conftest.py` 預設關閉（`fetch_dispatch` 會打
    真的 docs.google.com），所以要測這條路徑得自己打開。
    """
    monkeypatch.setenv('EOC_DISPATCH_SHEET', 'on')
    values[4][4], values[4][5] = 4, 2
    board_rows = [{'鄉鎮市': '臺東市', '消防人': 17}]
    state = {'event_name': '地震演練', 'equipment_dispatch': board_rows}
    meta = {'equipmentDispatchSource': 'board', 'equipmentDispatchEmpty': False}

    with patch('backend.services.dispatch_sheet.fetch_dispatch', return_value=parse_values(values)):
        enrich_dispatch(state, meta)
    assert state['dispatch_sheet']['source_title'] == '鳳凰颱風'
    assert meta['equipmentDispatchSource'] == 'google_sheet'
    assert not state.get('source_conflicts')
    assert state['active_errors']

    with patch('backend.services.dispatch_sheet.fetch_dispatch', side_effect=TimeoutError):
        enrich_dispatch(state, meta)
    assert 'dispatch_sheet' not in state          # Sheet 的資料要清掉
    assert state['equipment_dispatch'] == board_rows   # 看板那層的結果要留著
    assert meta['equipmentDispatchSource'] == 'board'
    assert meta['equipmentDispatchEmpty'] is False
    degradation = next(d for d in state['source_degradations'] if d['from'] == 'GOOGLE_SHEETS')
    assert degradation['status'] == 'fallback_used' and degradation['to'] == 'board'
    alarm = next(e for e in state['active_errors'] if e['code'] == 'SHEET-DISPATCH-UNAVAILABLE')
    assert alarm['severity'] == 'P3'              # 業務單位裁示：不擋發布


def test_sheet_failure_without_any_board_data_reports_no_source(values, monkeypatch):
    """三層都沒有 → `no_source_available`，與 `fallback_used` 分開（KPI 的分界）。"""
    monkeypatch.setenv('EOC_DISPATCH_SHEET', 'on')
    state = {'event_name': '地震演練'}
    meta = {'equipmentDispatchSource': 'none', 'equipmentDispatchEmpty': True}
    with patch('backend.services.dispatch_sheet.fetch_dispatch', side_effect=TimeoutError):
        enrich_dispatch(state, meta)
    assert meta['equipmentDispatchSource'] == 'none'
    assert meta['equipmentDispatchEmpty'] is True
    degradation = next(d for d in state['source_degradations'] if d['from'] == 'GOOGLE_SHEETS')
    assert degradation['status'] == 'no_source_available'


def test_sheet_disabled_by_flag_leaves_board_layer_untouched(values, monkeypatch):
    """`EOC_DISPATCH_SHEET=off` → 完全不介入，看板那層的判定原樣保留。"""
    monkeypatch.setenv('EOC_DISPATCH_SHEET', 'off')
    state = {'equipment_dispatch': [{'鄉鎮市': '臺東市'}]}
    meta = {'equipmentDispatchSource': 'board'}
    enrich_dispatch(state, meta)
    assert 'dispatch_sheet' not in state
    assert state['equipment_dispatch'] == [{'鄉鎮市': '臺東市'}]
    assert meta == {'equipmentDispatchSource': 'board'}

def test_saved_snapshot_json_roundtrip_preserves_provenance(values):
    data = json.loads(json.dumps(parse_values(values)))
    trace = ValueTrace()
    compose_dispatch(data, trace)
    assert all(r['source']['source_field'].startswith("'國軍'!") for r in trace.records)

def test_docx_header_merges_and_keeps_data(values, tmp_path):
    from backend.services.report_renderer import render_markdown_to_docx
    from docx import Document
    path = tmp_path / 'dispatch.docx'
    render_markdown_to_docx(compose_dispatch(parse_values(values)), str(path))
    table = Document(str(path)).tables[0]
    assert len(table.rows) == 20
    assert '出動救災人員裝備' in table.cell(0, 4).text
    assert len(table.columns) == 20
    assert table.cell(1, 4).text == '消防'
    assert table.cell(2, 4).text == '人'
    assert table.cell(3, 0).text == '臺東市'
    assert table.cell(3, 10).text == '14'
    assert table.cell(1, 18).text == '其他\n（海巡）'
    assert [table.cell(2, c).text for c in range(4, 20)] == ['人', '車'] * 8
    assert table.cell(3, 18).text == str(values[5][4])

def test_ignored_columns_do_not_affect_snapshot_or_checks(values):
    before = parse_values(values)
    for row in values[:21]:
        for col in range(4, min(32, len(row))):
            if col not in SELECTED_COLUMNS:
                row[col] = '#REF!'
    after = parse_values(values)
    assert before['sha256'] == after['sha256']
    assert [r['numbers'] for r in before['rows']] == [r['numbers'] for r in after['rows']]
    assert all(v is None for row in after['values'][:21]
               for col, v in enumerate(row) if col not in SELECTED_COLUMNS)
    assert before['conflicts'] == after['conflicts']


def test_legacy_snapshot_keeps_missing_new_columns_without_relabeling(values):
    data = parse_values(values)
    legacy_columns = {1, 2, 3, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31}
    for row in data['rows']:
        row['numbers'] = {k: v for k, v in row['numbers'].items() if k in legacy_columns}
        row['sources'] = {k: v for k, v in row['sources'].items() if k in legacy_columns}
    data = json.loads(json.dumps(data))
    trace = ValueTrace()
    body = compose_dispatch(data, trace)
    assert '| 臺東市 |' in body and '未提供' in body
    assert len(trace.records) == 187
    assert not any(r['column'].startswith(('消防', '義消', '民間', '海巡')) for r in trace.records)
    assert all(r['source'] for r in trace.records)

def test_selected_column_discrepancy_is_still_reported(values):
    values[4][20] = '999'
    assert any(d['field'] == '警察(人)' for d in parse_values(values)['conflicts'])
