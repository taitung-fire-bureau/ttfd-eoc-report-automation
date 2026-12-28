"""Application XLSX export of a saved quick-report selection (never re-fetch on download)."""
from __future__ import annotations

import base64
import io
import json
import math
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from backend.services import emic_cases
from backend.utils.time_utils import TZ_TAIPEI

HEADERS = ['案件編號', '鄉鎮市', '災情類別', '發生時間（臺北時間）', '地點', '災情描述', '處理情形', '是否結案', '處理單位回覆']
WIDTHS = [22, 12, 22, 22, 32, 65, 12, 12, 45]


def build_xlsx(selection, snapshot_id):
    # The deployed service uses its existing openpyxl runtime.
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = '未結案件總表'
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = '164E63'

    def write(row, col, value, *, bold=False, fill=None, size=11):
        cell = ws.cell(row, col, value)
        # Upstream text is data, even when it begins with '=' / '+' / '@'.
        if isinstance(value, str):
            cell.data_type = 's'
            cell.number_format = '@'
        cell.font = Font(name='Microsoft JhengHei', size=size, bold=bold, color='FFFFFF' if fill else '172B43')
        cell.alignment = Alignment(vertical='top', wrap_text=True)
        if fill:
            cell.fill = PatternFill('solid', fgColor=fill)
        return cell

    write(2, 1, '臺東縣 EMIC 未結案件總表', bold=True, size=18)
    ws.merge_cells('A2:I2')
    ws.row_dimensions[2].height = 30
    notes = emic_cases.description(selection)
    notes += ['本表採用快速產報的來源快照；報告編輯區的修改不會改動此表。未執行跨來源比對或人工核可。',
              '來源網址：' + emic_cases.URL, '報告快照：' + snapshot_id]
    for index, note in enumerate(notes, start=4):
        write(index, 1, note)
        ws.merge_cells(start_row=index, start_column=1, end_row=index, end_column=9)
        ws.row_dimensions[index].height = 32
    header = len(notes) + 5
    for col, (label, width) in enumerate(zip(HEADERS, WIDTHS), 1):
        write(header, col, label, bold=True, fill='164E63')
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[header].height = 32
    rows = emic_cases.open_rows(selection)
    thin = Side(style='thin', color='D8E2E9')
    for index, item in enumerate(rows, header + 1):
        values = [item['CASE_ID'], item['TOWN_N'], '／'.join(filter(None, [item['DISASTER_MAIN_TYPE'], item['DISASTER_SUB_TYPE']])),
                  item['CASE_DT'], item['CASE_LOC'], item['CASE_DESCRIPTION'], item['CASE_STATUS'], item['CLOSE_STATUS'], item['UNIT_REPLY']]
        line_counts = []
        for col, (value, width) in enumerate(zip(values, WIDTHS), 1):
            # Remove only control characters illegal in XML; keep all readable source text.
            value = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', value)
            cell = write(index, col, value)
            if col == 4:
                try:
                    cell.value = emic_cases._date(value).replace(tzinfo=None)
                    cell.number_format = 'yyyy/mm/dd hh:mm:ss'
                except ValueError:
                    pass
            cell.border = Border(bottom=thin)
            if (index - header) % 2 == 0:
                cell.fill = PatternFill('solid', fgColor='F0F6F8')
            length = lambda text: sum(2 if unicodedata.east_asian_width(char) in 'WF' else 1 for char in text)
            line_counts.append(sum(max(1, math.ceil(length(line) / (width - 2))) for line in value.split('\n')))
        ws.row_dimensions[index].height = min(409, max(38, max(line_counts) * 17 + 12))
    if not rows:
        write(header + 1, 1, '本次採用的公開資料中沒有明確標示為未結案的案件。')
        ws.merge_cells(start_row=header + 1, start_column=1, end_row=header + 1, end_column=9)
        ws.row_dimensions[header + 1].height = 30
    ws.auto_filter.ref = f'A{header}:I{header + len(rows)}'
    ws.freeze_panes = f'C{header + 1}'
    ws.print_title_rows = f'{header}:{header}'
    ws.print_options.horizontalCentered = True
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_area = f'A1:I{ws.max_row}'
    ws.oddFooter.center.text = '第 &P 頁／共 &N 頁'
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()


def export_snapshot(snapshot_id, *, storage_root=None):
    if not isinstance(snapshot_id, str) or not re.fullmatch(r'LAYOUT-[a-f0-9]{32}', snapshot_id):
        raise ValueError('請先快速產報，再下載該份報告的未結案件總表。')
    root = Path(storage_root) if storage_root else Path(__file__).resolve().parents[2] / 'data' / 'report_layout_previews'
    path = root / snapshot_id / 'source_snapshot.json'
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError('找不到這份快速產報的來源快照，請重新產報。')
    bundle = json.loads(path.read_text(encoding='utf-8'))
    selection = bundle.get('state', {}).get('layout_emic_cases', {})
    if bundle.get('mode') != 'layout_preview' or bundle.get('snapshot_id') != snapshot_id or selection.get('mode') not in {'live', 'snapshot'}:
        raise ValueError('這份報告沒有可下載的 EMIC 案件資料。')
    if not emic_cases._valid(selection.get('selected'), selection.get('target_key'), datetime.now(TZ_TAIPEI)):
        raise ValueError('這份報告沒有有效的 EMIC 案件來源快照。')
    stamp = emic_cases._date(selection['selected']['fetched_at']).strftime('%Y%m%d-%H%M%S')
    return {'ok': True, 'file_name': f'未結案件總表_取得{stamp}_{snapshot_id[-8:]}.xlsx',
            'file_base64': base64.b64encode(build_xlsx(selection, snapshot_id)).decode('ascii')}
