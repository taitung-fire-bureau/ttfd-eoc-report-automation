"""Conservative report/source alignment, never a factual approval verdict."""
import re
from collections import Counter
from functools import lru_cache


LABELS = {
    'narrative_match': '敘述與來源全文一致（含單位前綴或字形轉換，仍須查證）',
    'structured_text': '文字與保存的來源欄位一致（仍須確認時效與語意）',
    'text_match': '找到相同來源原文（仍須確認時效與語意）',
    'numeric_only': '僅有數值追溯，敘述仍待確認',
    'missing_statement': '報告已標示資料待確認',
    'unmatched': '尚未找到文字對照，請人工比對',
    'derived_text': '保存資料與明示推導一致（仍須查證）',
    'report_rule': '報告編排或規則說明（不是來源事實查證）',
    'rule_warning': '舊版規則說明待更新',
}

# Only direct, unaggregated tables emitted by report_composer. Matching a whole
# unique row prevents a common town name from borrowing another row's source.
TABLES = {
    ('單位別', '影響戶數', '已修復', '待修復', '說明'): 'water_facility',
    ('鄉鎮市', '村里', '地點', '預計撤離', '實際撤離', '累計撤離', '撤離時間', '收容處所', '備註'): 'evacuation_rows',
    ('鄉鎮市', '收容場所', '收容男', '收容女', '收容合計', '聯絡人', '聯絡電話'): 'shelter_rows',
    ('類別', '成立數', '鄉鎮市名稱'): 'emergency_setup',
    ('鄉鎮市別', '死亡（人）', '失蹤（人）', '受傷（人）', '備註'): 'casualty_rows',
    ('類別', '內容', '來源單位'): 'traffic_incidents',
}

STATE_COLUMNS = {'casualty_rows': {'死亡（人）': '死亡', '失蹤（人）': '失蹤', '受傷（人）': '受傷'}}


def table_cells(text):
    return [cell.strip() for cell in re.split(r'(?<!\\)\|', text)[1:-1]]


@lru_cache(maxsize=1)
def presentation_converter():
    try:
        import opencc
        return opencc.OpenCC('s2twp')  # Same display conversion as A5.
    except (ImportError, RuntimeError):
        return None


def presented(text):
    converter = presentation_converter()
    return converter.convert(text) if converter else text


def structured_matches(state, headers, cells):
    signatures = [(signature, key) for signature, key in TABLES.items()
                  if tuple(headers) in (signature, tuple(presented(h) for h in signature))]
    if len(signatures) != 1:
        return {}
    headers, key = signatures[0]
    candidates = []
    for index, row in enumerate(state.get(key) or []):
        if not isinstance(row, dict):
            continue
        values = [row.get(STATE_COLUMNS.get(key, {}).get(h, h)) for h in headers]
        rendered = ['' if value is None else str(value).strip().replace('|', '｜').replace('\n', ' ') for value in values]
        if (list(map(fold, rendered)) == list(map(fold, cells)) or
                [fold(presented(value)) for value in rendered] == list(map(fold, cells))):
            candidates.append((index, row))
    if len(candidates) != 1:
        return {}  # Duplicate or edited rows need manual verification.
    index, row = candidates[0]
    matches = {}
    for column, header in enumerate(headers):
        if key == 'casualty_rows' and header != '鄉鎮市別':
            continue
        if key == 'traffic_incidents' and header != '來源單位':
            continue
        value = cells[column]
        if not value or re.fullmatch(r'[\d\s.,:+%/\-]+', value):
            continue  # Keep numeric values in the numeric-trace category.
        source = (state.get('_value_source_registry') or {}).get(f'{key}|{index}|{header}')
        if isinstance(source, dict) and 'derived_value' in source:
            continue  # Collection derivations have their own visible inputs/rule.
        if not isinstance(source, dict) or not all(source.get(k) for k in ('source_system', 'source_record_id', 'source_field')):
            continue
        matches[column] = {k: source.get(k) for k in ('source_system', 'source_record_id', 'source_field', 'observation_time')}
        matches[column].update({'quote': str(row[STATE_COLUMNS.get(key, {}).get(header, header)]), 'field_label': header})
        matches[column]['presentation_note'] = '比對包含 A5 使用的 s2twp 字形轉換；下方保留來源原值。'
    return matches


def fold(text):
    # Do not remove punctuation, normalize numbers, or substitute place names.
    return re.sub(r'\s+', '', text)


def narrative_forms(raw, department):
    """Only whole-source presentation variants; never strip arbitrary prefixes."""
    body = raw.strip()
    variants = [body]
    if department and not body.startswith(department):
        variants.append(f'{department}：{body}')
    return {fold(candidate) for variant in variants
            for rendered in (variant, variant.replace('|', '｜'))
            for candidate in (rendered, presented(rendered))}


def case_category_source(headers, cells, sources):
    if headers != ['案件編號', '災情類別', '內容', '處理情形'] or len(cells) != 4:
        return {}
    candidates = [source for _, forms, source in sources
                  if len(fold(cells[2])) >= 8 and fold(cells[2]) in forms]
    if len(candidates) != 1:
        return {}
    source = candidates[0]
    category = source.get('category')
    if not category or not source.get('evidence_id') or fold(cells[1]) not in (fold(category), fold(presented(category))):
        return {}
    return {1: {'source_system': source.get('source_system') or '保存通報',
                'source_record_id': source['evidence_id'], 'source_field': 'content.category',
                'observation_time': source.get('observation_time'), 'field_label': '災情類別',
                'quote': category, 'presentation_note': '同列完整通報已與唯一來源一致，再比對該筆災情類別；不代表處理狀態已查證。'}}


def is_missing_statement(text):
    return text in ('未提供', '資料未齊', '詳見通報內容，狀態待確認') or bool(
        re.fullmatch(r'(?:未提供|資料未提供|未取得)(?:[，、；]?[^。]*)?待確認[。]?', text))


def chapter_support(state):
    from backend.services.text_support_context import table_context, paragraph_context
    lines = ((state.get('draft_report') or {}).get('body') or '').splitlines()
    sources = []
    for item in state.get('raw_evidence') or []:
        content = item.get('content') or {}
        raw = content.get('content') if isinstance(content, dict) else None
        if isinstance(raw, str) and raw.strip():
            department = str(content.get('department') or '').strip()
            sources.append((fold(raw), narrative_forms(raw, department), {
                'evidence_id': item.get('evidence_id'),
                'department': content.get('department'),
                'observation_time': item.get('observation_time') or content.get('timestamp'),
                'quote': raw,
                'category': content.get('category'),
                'source_system': item.get('source_type'),
            }))
    traces = {}
    for trace in state.get('value_trace') or []:
        traces.setdefault(trace.get('line_no'), []).append(trace)
    chapters = []
    chapter = None
    headers = []
    section = ''
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if text.startswith('## '):
            headers = []
            section = text[3:]
            chapter = {'title': text[3:], 'items': []}
            chapters.append(chapter)
            continue
        if chapter is None or not text or text.startswith('#'):
            headers = []
            if text.startswith('### '):
                section = text[4:]
            continue
        is_table = text.startswith('|') and text.endswith('|')
        if is_table and number < len(lines) and re.fullmatch(r'[|\s:\-]+', lines[number].strip()):
            headers = table_cells(text)
            continue
        if is_table and re.fullmatch(r'[|\s:\-]+', text):
            continue
        # Escaped pipes remain part of their cell.
        cells = table_cells(text) if is_table else [text]
        structured = structured_matches(state, headers, cells) if is_table else {}
        contexts = table_context(state, headers, cells, section) if is_table else {}
        if not is_table:
            context = paragraph_context(state, text, section)
            if context:
                contexts[0] = context
        if is_table:
            structured.update(case_category_source(headers, cells, sources))
        if not is_table:
            headers = []
        for column, cell in enumerate(cells):
            cell = cell.strip()
            if not cell:
                continue
            normalized = fold(cell)
            matches = [source for raw, _, source in sources if len(normalized) >= 8 and normalized in raw]
            narrative = [] if matches else [
                {**source, 'match_note': '完整敘述與同筆來源一致；僅容許來源單位前綴、空白、表格直線符號及 A5 字形轉換。下方為未改動的來源原文。'}
                for _, forms, source in sources if len(normalized) >= 8 and normalized in forms]
            line_traces = traces.get(number, [])
            cell_traces = [t for t in line_traces if not is_table or t.get('column_index') == column]
            status = (contexts[column]['kind'] if column in contexts else 'missing_statement' if is_missing_statement(cell) else
                      'structured_text' if column in structured else 'text_match' if matches else 'narrative_match' if narrative else
                      'numeric_only' if cell_traces else 'unmatched')
            chapter['items'].append({
                'line': number, 'column': column + 1 if is_table else None,
                'text': cell, 'status': status, 'label': LABELS[status],
                'matches': matches or narrative,
                'structured_source': structured.get(column),
                'numeric_trace_count': len(cell_traces),
                'context': contexts.get(column),
            })
    for chapter in chapters:
        chapter['counts'] = dict(Counter(item['status'] for item in chapter['items']))
    return {'chapters': chapters,
            'counts': dict(Counter(item['status'] for chapter in chapters for item in chapter['items'])),
            'limitation': '逐行／逐儲存格文字對照，不是逐句語意驗證。結構表文字限已支援表格、唯一整列吻合且有來源欄位紀錄；摘要改寫及跨來源推論可能無法直接對照。不改變核准條件。'}
