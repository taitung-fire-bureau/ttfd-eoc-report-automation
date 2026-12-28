"""Bounded local spreadsheet decoding and header-based A3a field mapping.

Never executes macros, formulas, external links or remote requests. Only counts,
table coordinates and explicitly labelled report metadata leave this adapter.
"""
from __future__ import annotations

import io
import math
import re
import unicodedata
import zipfile
from pathlib import Path

from lxml import etree

from backend.services.emic_a3a_imports import FIELDS, HEADERS
from backend.utils.public_errors import UserFacingError

MAX_ROWS, MAX_COLS = 500, 160
MAX_EXPANDED = 20 * 1024 * 1024


def _norm(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).replace('台', '臺')


def _coordinate(row, col):
    letters = ''
    while col >= 0:
        col, remainder = divmod(col, 26)
        letters = chr(65 + remainder) + letters
        col -= 1
    return f'{letters}{row + 1}'


def _expand(name, values, merges=()):
    if len(values) > MAX_ROWS or any(len(row) > MAX_COLS for row in values):
        raise UserFacingError('工作表超過 A3a 可接受的範圍（500 列、160 欄）')
    grid, coordinates = {}, {}
    for r, row in enumerate(values):
        for c, value in enumerate(row):
            if value not in (None, ''):
                grid[r, c], coordinates[r, c] = value, _coordinate(r, c)
    for r0, r1, c0, c1 in merges:
        if r1 > MAX_ROWS or c1 > MAX_COLS:
            raise UserFacingError('合併儲存格範圍過大')
        value = grid.get((r0, c0))
        for r in range(r0, r1):
            for c in range(c0, c1):
                if value not in (None, ''):
                    grid[r, c], coordinates[r, c] = value, _coordinate(r0, c0)
    return {'name': name, 'grid': grid, 'coordinates': coordinates}


def _zip(raw):
    archive = zipfile.ZipFile(io.BytesIO(raw))
    entries = archive.infolist()
    if len(entries) > 2000 or sum(item.file_size for item in entries) > MAX_EXPANDED:
        raise UserFacingError('壓縮檔展開後過大')
    if any(item.flag_bits & 1 for item in entries):
        raise UserFacingError('不支援加密工作簿')
    return archive


def _xml(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise UserFacingError('檔案包含不支援的 XML 宣告')
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def _xlsx(raw):
    from openpyxl import load_workbook
    with _zip(raw) as archive:
        if any('vbaproject' in name.lower() for name in archive.namelist()):
            raise UserFacingError('不支援含巨集的工作簿')
        # Bound worksheet dimensions before openpyxl materializes cells.
        for name in archive.namelist():
            if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', name):
                root = _xml(archive.read(name))
                cells = root.xpath('//*[local-name()="c"]')
                if len(cells) > MAX_ROWS * MAX_COLS:
                    raise UserFacingError('工作表儲存格數量過大')
                for cell in cells:
                    match = re.fullmatch(r'([A-Z]+)(\d+)', cell.get('r', ''))
                    if not match or int(match[2]) > MAX_ROWS:
                        raise UserFacingError('工作表列數過大或座標無效')
                    column = 0
                    for letter in match[1]:
                        column = column * 26 + ord(letter) - 64
                    if column > MAX_COLS:
                        raise UserFacingError('工作表欄數過大')
    book = load_workbook(io.BytesIO(raw), data_only=False, keep_links=False)
    cached = load_workbook(io.BytesIO(raw), data_only=True, keep_links=False)
    try:
        if len(book.worksheets) > 12:
            raise UserFacingError('請匯出單一報別，工作表過多')
        result = []
        for sheet in book.worksheets:
            if sheet.max_row > MAX_ROWS or sheet.max_column > MAX_COLS:
                raise UserFacingError('工作表範圍過大')
            values = [[({'formula': cell.value, 'cached': cached[sheet.title].cell(cell.row, cell.column).value}
                        if cell.data_type == 'f' else cell.value) for cell in row] for row in sheet.iter_rows()]
            merges = [(r.min_row - 1, r.max_row, r.min_col - 1, r.max_col) for r in sheet.merged_cells.ranges]
            result.append(_expand(sheet.title, values, merges))
        return result
    finally:
        book.close()
        cached.close()


def _xls(raw):
    import xlrd
    book = xlrd.open_workbook(file_contents=raw, formatting_info=True, on_demand=True)
    try:
        if book.nsheets > 12:
            raise UserFacingError('請匯出單一報別，工作表過多')
        result = []
        for sheet in book.sheets():
            if sheet.nrows > MAX_ROWS or sheet.ncols > MAX_COLS:
                raise UserFacingError('工作表範圍過大')
            values = []
            for r in range(sheet.nrows):
                row = []
                for c in range(sheet.ncols):
                    cell = sheet.cell(r, c)
                    if cell.ctype == xlrd.XL_CELL_ERROR:
                        row.append('#CELL_ERROR')
                    elif cell.ctype == xlrd.XL_CELL_DATE:
                        row.append(xlrd.xldate_as_datetime(cell.value, book.datemode).isoformat())
                    else:
                        row.append(cell.value)
                values.append(row)
            result.append(_expand(sheet.name, values, sheet.merged_cells))
        return result
    finally:
        book.release_resources()


def _ods(raw):
    ns = {'table': 'urn:oasis:names:tc:opendocument:xmlns:table:1.0',
          'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0',
          'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0'}
    attr = lambda node, prefix, key, default=None: node.get('{' + ns[prefix] + '}' + key, default)
    with _zip(raw) as archive:
        root = _xml(archive.read('content.xml'))
    tables = root.findall('.//table:table', ns)
    if len(tables) > 12:
        raise UserFacingError('請匯出單一報別，工作表過多')
    result = []
    for table in tables:
        values, merges = [], []
        table_rows = table.findall('table:table-row', ns)
        for row_index, row in enumerate(table_rows):
            repeat = int(attr(row, 'table', 'number-rows-repeated', '1'))
            cells = list(row)
            # ODS may encode huge trailing empty ranges: discard only truly empty ones.
            if not any(''.join(cell.itertext()).strip() or attr(cell, 'office', 'value') or attr(cell, 'table', 'formula') for cell in cells):
                if len(values) + repeat > MAX_ROWS and row_index == len(table_rows) - 1:
                    continue
            if repeat < 1 or len(values) + repeat > MAX_ROWS:
                raise UserFacingError('ODS 重複列範圍過大')
            row_values, row_merges = [], []
            for cell_index, cell in enumerate(cells):
                covered = etree.QName(cell).localname == 'covered-table-cell'
                texts = [''.join(part.itertext()) for part in cell.findall('text:p', ns)]
                value = None if covered else '\n'.join(texts) or attr(cell, 'office', 'value') or attr(cell, 'office', 'date-value')
                if attr(cell, 'table', 'formula'):
                    value = {'formula': attr(cell, 'table', 'formula'), 'cached': value}
                count = int(attr(cell, 'table', 'number-columns-repeated', '1'))
                if value in (None, '') and len(row_values) + count > MAX_COLS and cell_index == len(cells) - 1:
                    continue
                if count < 1 or len(row_values) + count > MAX_COLS:
                    raise UserFacingError('ODS 重複欄範圍過大')
                rspan, cspan = int(attr(cell, 'table', 'number-rows-spanned', '1')), int(attr(cell, 'table', 'number-columns-spanned', '1'))
                if rspan > 1 or cspan > 1:
                    row_merges.append((len(row_values), rspan, cspan))
                row_values.extend([value] * count)
            for _ in range(repeat):
                r = len(values)
                merges.extend((r, r + rs, c, c + cs) for c, rs, cs in row_merges)
                values.append(row_values[:])
        result.append(_expand(attr(table, 'table', 'name', 'Sheet'), values, merges))
    return result


def _html(raw):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw, 'html.parser')
    result = []
    for number, table in enumerate(soup.find_all('table')):
        if table.find('table'):
            continue
        values, merges, occupied = [], [], set()
        for r, row in enumerate(table.find_all('tr')):
            if r >= MAX_ROWS:
                raise UserFacingError('HTML 工作表列數過大')
            line, c = [], 0
            for cell in row.find_all(['td', 'th'], recursive=False):
                while (r, c) in occupied:
                    line.append(None); c += 1
                rs, cs = int(cell.get('rowspan', 1)), int(cell.get('colspan', 1))
                if min(rs, cs) < 1 or r + rs > MAX_ROWS or c + cs > MAX_COLS:
                    raise UserFacingError('HTML 合併範圍無效')
                line.extend([cell.get_text(' ', strip=True)] + [None] * (cs - 1))
                merges.append((r, r + rs, c, c + cs))
                occupied.update((rr, cc) for rr in range(r + 1, r + rs) for cc in range(c, c + cs))
                c += cs
            values.append(line)
        result.append(_expand(f'Table{number + 1}', values, merges))
    return result


TOWN_HEADERS = {'鄉鎮市區別', '鄉鎮市區', '鄉鎮市', '鄉鎮', '行政區', '鄉(鎮、市、區)'}
BASE_FIELDS = {'受困人數(人)': '受困(人)', '受困人數': '受困(人)',
               '搶救災民人數(人)': '搶救(人)', '搶救災民人數': '搶救(人)',
               '支援送水勤務(次)': '送水(次)', '支援送水勤務': '送水(次)'}
GROUP_ALIASES = {'消防': '消防', '消防人員': '消防', '義消': '義消',
                 '民間救難團體': '民間', '警察': '警察', '義警': '義警', '民防': '民防',
                 '國軍': '國軍', '海巡署': '海巡', '海巡': '海巡', '東部分署': '海巡', '其他(海巡)': '海巡'}
UNITS = {'人員': '人', '人': '人', '人次': '人', '車輛': '車', '車': '車', '輛次': '車'}


def _count(value):
    if isinstance(value, dict):
        value = value['cached']
        if value is None:
            raise UserFacingError('數值欄有未保存計算結果的公式，請由 EMIC 重新匯出')
    if value is None or str(value).strip() in ('', '-', '—', '－', '未提供'):
        return None
    if isinstance(value, bool):
        raise UserFacingError('數值欄不可使用布林值')
    text = unicodedata.normalize('NFKC', str(value)).strip()
    if not re.fullmatch(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.0+)?', text):
        raise UserFacingError('人車欄須為非負整數或空白，請確認原始資料')
    number = float(text.replace(',', ''))
    if not math.isfinite(number) or number > 1_000_000_000:
        raise UserFacingError('人車數值超出可接受範圍')
    return int(number)


def parse_sheet(sheet):
    from backend.services.report_composer import TAITUNG_TOWNSHIPS
    grid, coords, name = sheet['grid'], sheet['coordinates'], sheet['name']
    anchors = [(r, c) for (r, c), value in grid.items() if _norm(value) in TOWN_HEADERS
               and coords[r, c] == _coordinate(r, c)]
    if len(anchors) != 1:
        return None
    header_row, town_col = anchors[0]
    towns = {_norm(town): town for town in TAITUNG_TOWNSHIPS}
    # Official exports include the county in the same cell. Do not strip
    # arbitrary county names: another county's identically named town is invalid.
    towns.update({_norm('臺東縣-' + town): town for town in TAITUNG_TOWNSHIPS})
    towns.update({'合計': '合計', '總計': '合計', '全縣合計': '合計', '臺東縣合計': '合計'})
    data_rows = [(r, towns[_norm(value)]) for (r, c), value in grid.items()
                 if c == town_col and r > header_row and _norm(value) in towns]
    if not data_rows:
        return None
    first = min(r for r, _ in data_rows)
    if first - header_row > 8:
        raise UserFacingError('A3a 表頭層級無法辨識')
    mapping, ignored = {}, []
    for c in range(town_col + 1, max(col for _, col in grid) + 1):
        path = list(dict.fromkeys(_norm(grid.get((r, c))) for r in range(header_row, first) if grid.get((r, c)) not in (None, '')))
        key = next((BASE_FIELDS[label] for label in path if label in BASE_FIELDS), None)
        if key is None:
            group = {GROUP_ALIASES[label] for label in path if label in GROUP_ALIASES}
            unit = {UNITS[label] for label in path if label in UNITS}
            if len(group) == 1 and len(unit) == 1:
                key = f'{next(iter(group))}({next(iter(unit))})'
        if key:
            if key in mapping:
                raise UserFacingError(f'欄位重複或表頭有歧義：{key}')
            mapping[key] = c
        elif path:
            ignored.append('／'.join(path))
    # A shifted/unrelated form must not turn into a mostly-empty plausible report.
    if not all(field in mapping for field in FIELDS[:3]) or len(mapping) < 7:
        raise UserFacingError('無法辨識 A3a 必要表頭，請使用原始 Excel／ODS 匯出檔')
    rows, seen, warnings = [], set(), []
    for r in range(first, max(index for index, _ in data_rows) + 1):
        label = _norm(grid.get((r, town_col)))
        if label and label not in towns and any(grid.get((r, c)) not in (None, '') for c in mapping.values()):
            raise UserFacingError('鄉鎮表含無法辨識或非臺東的行政區列，請確認匯出範圍')
    for r, town in sorted(data_rows):
        if town in seen:
            raise UserFacingError(f'同一工作表有重複鄉鎮／合計列：{town}；請匯出單一報別')
        seen.add(town)
        values, cells = {}, {}
        for field in FIELDS:
            c = mapping.get(field)
            values[field] = _count(grid.get((r, c))) if c is not None else None
            if c is not None and values[field] is not None and coords.get((r, c), _coordinate(r, c)) != _coordinate(r, c):
                raise UserFacingError('數值欄有跨列或跨欄合併，不能重複分配人車數值')
            if c is not None:
                cells[field] = f"'{name}'!{coords.get((r, c), _coordinate(r, c))}"
        rows.append({'town': town, 'source_label': str(grid[r, town_col]), 'values': values, 'cells': cells})
    numeric = sum(value is not None for row in rows if row['town'] != '合計' for value in row['values'].values())
    if not numeric:
        raise UserFacingError('A3a 鄉鎮數值全空，不能選作有效人車明細；明確填寫的 0 可以匯入')
    missing_towns = [town for town in TAITUNG_TOWNSHIPS if town not in seen]
    if missing_towns:
        warnings.append('缺少鄉鎮列：' + '、'.join(missing_towns) + '；報告保留未提供。')
    missing_fields = [field for field in FIELDS if field not in mapping]
    if missing_fields:
        warnings.append('原檔未辨識欄位：' + '、'.join(missing_fields) + '；不以其他單位代填。')
    total = next((row for row in rows if row['town'] == '合計'), None)
    if total is None:
        warnings.append('原檔未提供合計列；不推算為完整縣級合計。')
    elif not missing_towns:
        for field in FIELDS:
            counts = [row['values'][field] for row in rows if row['town'] != '合計']
            if total['values'][field] is not None and all(value is not None for value in counts) and sum(counts) != total['values'][field]:
                warnings.append(field + '的來源合計與同檔鄉鎮加總不同，保留來源合計，請洽填報單位確認。')
    missing_cells = 16 * len(FIELDS) - numeric
    if missing_cells:
        warnings.append(f'鄉鎮明細共 {missing_cells} 格未提供，不代表無出動。')
    metadata, metadata_evidence = {}, {}
    labels = {'來源事件': 'source_event', '專案名稱': 'source_event', '災害名稱': 'source_event',
              '報別': 'report_no', '通報別': 'report_no', '填報時間': 'source_time', '資料時間': 'source_time', '統計時間': 'source_time', '通報時間': 'source_time'}
    # Read only explicitly labelled metadata; never infer report numbers from filenames.
    for (r, c), value in grid.items():
        if coords[r, c] != _coordinate(r, c):
            continue
        if header_row <= r <= max(row for row, _ in data_rows):
            continue
        text = str(value).strip()
        for label, key in labels.items():
            match = re.fullmatch(re.escape(label) + r'\s*[:：]\s*(.+)', text)
            candidate = match[1].strip() if match else str(grid.get((r, c + 1), '')).strip() if _norm(text).rstrip(':：') == label else ''
            if candidate:
                original = candidate
                if key == 'report_no' and any(symbol in candidate for symbol in '□■☑☐'):
                    checked = re.findall(r'[■☑]\s*(初報|續報)\s*(?:[（(]\s*(\d+)\s*[）)])?', candidate)
                    if len(checked) != 1 or (checked[0][0] == '續報' and not checked[0][1]):
                        raise UserFacingError('通報別勾選無法辨識，請使用單一報別的原始匯出檔')
                    number = checked[0][1] or '1'
                    if int(number) < 1:
                        raise UserFacingError('來源報別必須大於零')
                    candidate = f'第 {int(number)} 報'
                if key in metadata and metadata[key] != candidate:
                    raise UserFacingError('檔案有多組來源事件／報別／時間，請匯出單一報別')
                metadata[key] = candidate
                metadata_evidence[key] = {'label': label, 'raw': original,
                                          'cell': f"'{name}'!{coords[r, c]}"}
    return {'headers': HEADERS, 'rows': rows, 'metadata': metadata, 'sheet_name': name,
            'metadata_evidence': metadata_evidence,
            'coverage': {'town_count': len(seen - {'合計'}), 'mapped_field_count': len(mapping),
                         'missing_cell_count': missing_cells, 'missing_towns': missing_towns,
                         'missing_fields': missing_fields},
            'ignored_headers': sorted(set(ignored)), 'warnings': warnings}


def parse_file(raw, filename):
    suffix = Path(filename).suffix.lower()
    if suffix not in ('.xlsx', '.xls', '.ods'):
        raise UserFacingError('僅支援 Excel（xlsx／xls）或 ODS')
    try:
        if raw.startswith(b'PK'):
            sheets = _ods(raw) if suffix == '.ods' else _xlsx(raw)
        elif raw.startswith(b'\xd0\xcf\x11\xe0') and suffix == '.xls':
            sheets = _xls(raw)
        elif suffix == '.xls' and b'<table' in raw[:10000].lower():
            sheets = _html(raw)
        else:
            raise UserFacingError('副檔名與內容不符，請使用 EMIC 原始匯出檔')
        parsed = [result for sheet in sheets if (result := parse_sheet(sheet)) is not None]
        if len(parsed) != 1:
            raise UserFacingError('需且只能辨識一份 A3a 鄉鎮表；請匯出單一報別')
        return {'parser_version': 'a3a-v1', **parsed[0]}
    except ValueError:
        raise
    except Exception:
        raise UserFacingError('無法解析此檔案，請重新匯出未加密的 A3a Excel／ODS') from None
