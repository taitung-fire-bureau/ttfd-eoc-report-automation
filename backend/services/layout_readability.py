"""Quick-report excerpts; never replace source selection or reconcile counts."""
from __future__ import annotations

from datetime import datetime
import re

from backend.utils.time_utils import TZ_TAIPEI


def has_notice(events):
    return any(str(event.get('content') or '').strip() for event in events or [])


def notice_heading(event, label='通報原文'):
    """Keep source registration time distinct from the incident/observation time."""
    source = event.get('_evidence_source') or {}
    origin = ('災情看板匯出備份' if source.get('source_mode') == 'fallback'
              else '災情看板' if source.get('source_system', '').startswith('TTFD_BOARD')
              else '已採集通報')
    raw_time = source.get('observation_time') or event.get('timestamp')
    when = '未提供'
    if raw_time:
        try:
            parsed = datetime.fromisoformat(str(raw_time).replace('Z', '+00:00'))
            if parsed.tzinfo:
                when = parsed.astimezone(TZ_TAIPEI).strftime('%Y/%m/%d %H:%M') + '（臺北時間）'
            else:
                when = str(raw_time) + '（時區未提供）'
        except ValueError:
            pass
    time_label = '來源登錄時間' if source.get('source_system', '').startswith('TTFD_BOARD') else '來源時間'
    return f"{label}／{event.get('department') or '單位未提供'}（{origin}；{time_label}：{when}）"


_ITEM = re.compile(r'^(?:[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十]+[、．]|\d+[.、:：](?!\d))\s*')
_TIME_LINE = re.compile(r'^(?:\d{2,4}[年/-])?\d{1,2}[月/-]\d{1,2}(?:日)?(?:\s*(?:上午|下午|晚間|凌晨|\d{1,2}時).*)?$')


def _lines(text):
    """Remove list markers only; keep dates, qualifications and entire clauses."""
    lines = [_ITEM.sub('', line.strip()) for line in str(text or '').splitlines() if line.strip()]
    # An ordinal immediately before an integer route is not a decimal measure.
    return [re.sub(r'^\d+\.(?=\d+(?:縣道|鄉道|省道))', '', line) for line in lines]


def _excerpts(text, pattern, *, limit=2, tail=False):
    """Extract complete matching lines with their preceding time/subject heading.

    A tail excerpt is explicitly an excerpt, never a declaration that the last
    sentence supersedes earlier information. No dates or quantities are inferred.
    """
    context, found = [], []
    lines = _lines(text)
    for line in lines:
        if _TIME_LINE.fullmatch(line):
            context = [line]
            continue
        if line.endswith(('：', ':')) and not re.search(r'\d', line):
            context = [part for part in context if _TIME_LINE.fullmatch(part)] + [line.rstrip('：:')]
            continue
        if re.search(pattern, line):
            found.append('／'.join(context + [line]))
    if not found:
        # Unknown prose remains available to the reader; do not replace it with
        # an empty pointer or manufacture a normal/zero state.
        return [line for line in lines if not _TIME_LINE.fullmatch(line)][:1]
    selected = found[-limit:] if tail else found[:limit]
    return list(dict.fromkeys(selected))


def _source_stamp(event):
    source = event.get('_evidence_source') or {}
    raw = source.get('observation_time') or event.get('timestamp')
    stamp = '時間未提供'
    try:
        dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        if dt.tzinfo:
            stamp = dt.astimezone(TZ_TAIPEI).strftime('%m/%d %H:%M') + '登錄'
        elif raw:
            stamp = str(raw) + '（時區未提供）'
    except ValueError:
        pass
    department = event.get('department') or '通報單位未提供'
    department = {
        '台灣電力股份有限公司臺東區營業處': '台電臺東區營業處',
        '台灣自來水股份有限公司第十區管理處': '自來水第十區管理處',
        '中華電信股份有限公司臺東營運處': '中華電信臺東營運處',
        '交通部公路局南區養護工程分局台東工務段': '公路局台東工務段',
    }.get(department, department)
    return f"{department}（{stamp}）"


def _compact_transport(excerpts):
    """Share identical dated statuses within one mode; never drop qualifiers."""
    pattern = re.compile(
        r'^(?P<subject>.+?)(?P<status>(?:\d{1,2}月\d{1,2}日|\d{1,2}/\d{1,2})'
        r'(?:[（(][^）)]+[）)])?[ \t`]*(?:(?:全日|全面|全區間)(?:停駛|停航|取消)|列示航班取消))[。]?$')
    groups, output = {}, []
    for part in excerpts:
        # Omit only an explicit list of cancelled flight identifiers. Keep the
        # airline, route, date and any qualifications; full notices stay below.
        part = re.sub(r'(\d{1,2}月\d{1,2}日(?:[（(][^）)]+[）)])?)[ \t]*'
                      r'[A-Z]{1,2}\d?-?\d{3,4}(?:[、,，][ \t]*[A-Z]{1,2}\d?-?\d{3,4})*'
                      r'航班取消(?=[。]?$)', r'\1列示航班取消', part)
        match = pattern.fullmatch(part)
        if not match:
            output.append(part)
            continue
        status = re.sub(r'[ \t`]', '', match['status'])
        if status not in groups:
            groups[status] = []
            output.append((status, groups[status]))
        groups[status].append(match['subject'].rstrip('：: '))
    return [part if isinstance(part, str) else f'{part[0]}（{"；".join(part[1])}）'
            for part in output]


def summary_overrides(state, routed):
    """Quick-only extractive summaries, with source fragments for numeric tracing.

    Keep excerpted units separate. Excerpts are not merged totals, statements
    of freshness, or replacements for the complete notices in the detail chapters.
    """
    fragments = {field: [] for field in ('summary_power', 'summary_shelter', 'warning_zone', 'traffic_summary')}

    def remember(field, text, source):
        fragments[field].append((text, source))
        return text

    def quote(event, excerpts, field, *, include_stamp=True):
        source = event.get('_evidence_source')
        stamp = _source_stamp(event)
        time_source = dict(source or {})
        if time_source.get('source_field') == 'eventdetail.content':
            time_source['source_field'] = 'eventdetail.addtime'
        if include_stamp:
            remember(field, stamp, time_source)
        body = '；'.join(part.rstrip('。；;') for part in excerpts if part)
        remember(field, body, source)
        caution = '（原文用語待確認）' if '正常停駛' in body else ''
        return f'{stamp + "：" if include_stamp else ""}{body}{caution}。'

    original = str(state.get('summary_power') or '')
    power_parts = []
    for number, label, key, structured, pattern in [
        ('一', '電力', 'power', state.get('electricity'), r'曾停|停電中|仍停電|復電|供電正常|已恢復供電'),
        ('二', '民生用水', 'water', state.get('water_facility'), r'供水|停水|復水'),
        ('三', '電信', 'telecom', None, r'基地[台臺]|障礙|恢復|失聯|中斷|修復'),
    ]:
        existing = re.search(r'\(' + number + r'\)(.*?)(?=\([一二三]\)|$)', original, re.S)
        if structured and existing:
            text = remember('summary_power', existing[1], {'origin': 'state', 'state_key': 'summary_power'})
            power_parts.append(f'({number}){text}')
            continue
        events = [e for e in routed.get(key, []) if str(e.get('content') or '').strip()]
        statements = []
        if structured:
            rows = [structured] if key == 'power' else structured
            for row in rows:
                fields = [('影響數目', '曾停電'), ('搶修完成', '修復'), ('尚待修復', '仍停電')] if key == 'power' else [('影響戶數', '影響戶數')]
                body = '、'.join(f'{name} {row.get(column) if row.get(column) not in (None, "") else "未提供"}' for column, name in fields)
                statements.append(remember('summary_power', body, {'origin': 'state', 'state_key': 'electricity' if key == 'power' else 'water_facility'}))
        else:
            for event in events:
                # A county-wide restoration statement is useful, but preserve any
                # qualification on that same line (including a later outage).
                county = [line for line in _lines(event.get('content')) if re.search(r'(全縣|本縣|轄區).*(全數復電|全部復電)', line)] if key == 'power' else []
                excerpts = county or _excerpts(event.get('content'), pattern, limit=2, tail=key == 'telecom')
                statements.append(quote(event, excerpts, 'summary_power'))
        if not statements:
            statements.append('未取得數量及文字通報，待確認。')
        power_parts.append(f'({number}){label}：' + '\n'.join(statements))

    shelter = str(state.get('summary_shelter') or '').strip()
    if shelter:
        remember('summary_shelter', shelter, {'origin': 'state', 'state_key': 'summary_shelter'})
    else:
        shelter_parts = []
        for key, label, rows, pattern in [
            ('evacuation', '撤離', state.get('evacuation_rows'), r'依親|撤離|疏散'),
            ('shelter', '收容', state.get('shelter_rows'), r'收容.{0,12}[\d,]+|容額|容量|安置.{0,8}[\d,]+'),
        ]:
            if rows:
                for row in rows:
                    columns = ['鄉鎮市', '村里', '實際撤離', '累計撤離'] if key == 'evacuation' else ['鄉鎮市', '收容場所', '收容合計']
                    body = '、'.join(f'{column}：{row.get(column) if row.get(column) not in (None, "") else "未提供"}' for column in columns)
                    shelter_parts.append(remember('summary_shelter', body, {'origin': 'state', 'state_key': key + '_rows'}))
            elif has_notice(routed.get(key)):
                for event in routed[key]:
                    shelter_parts.append(label + '：' + quote(event, _excerpts(event.get('content'), pattern), 'summary_shelter'))
                if key == 'shelter':
                    shelter_parts.append('容量及整備數不等於實際收容人數；未取得實際收容人數的結構化統計。')
            else:
                shelter_parts.append(f'未取得{label}人數，待確認。')
        shelter = '\n'.join(shelter_parts)

    warning = str(state.get('warning_zone') or '').strip()
    if warning:
        lines = _lines(warning)
        # Retain the effective time, complete geographic scope and access rule;
        # only omit the following activity examples when this exact form exists.
        warning = '\n'.join(re.sub(r'^茲為.*?需要，', '', line).split('，嚴禁從事', 1)[0] for line in lines)
        remember('warning_zone', warning, {'origin': 'state', 'state_key': 'warning_zone'})

    traffic_parts = []
    from backend.services.traffic_source import transport_sections
    events = routed.get('traffic') or [dict(department=r.get('來源單位'), content=r.get('內容'), category='交通運輸(道路)') for r in state.get('traffic_incidents') or []]
    transit = [event for event in events if event.get('category') != '交通運輸(道路)' and str(event.get('content') or '').strip()]
    # Select a representative excerpt by explicit registration time only. This
    # does not supersede the other units' notices, which remain intact in detail.
    dated = []
    for event in transit:
        try:
            dt = datetime.fromisoformat(str((event.get('_evidence_source') or {}).get('observation_time') or event.get('timestamp')).replace('Z', '+00:00'))
            if dt.tzinfo:
                dated.append((dt, event))
        except ValueError:
            pass
    if len(dated) == len(transit) and dated:
        latest = max(dt for dt, _ in dated)
        transit = [event for dt, event in dated if dt == latest]
    for event in events:
        if not str(event.get('content') or '').strip():
            continue
        if event.get('category') == '交通運輸(道路)':
            counts = [line for line in _lines(event['content']) if re.fullmatch(r'(?:預警性封閉路段|災阻路段|道路災情|交通管制)\s*[:：]\s*[\d,]+處[。]?', line)]
            active = [line for line in _lines(event['content']) if re.search(r'施工封閉|持續封閉|淹水封閉|封閉.{0,10}車道|尚未通車', line)]
            excerpts = counts or active[:2] or _excerpts(event['content'], r'封閉|管制|未通車|恢復.{0,4}通行', limit=2)
            traffic_parts.append('道路：' + quote(event, excerpts, 'traffic_summary'))
        elif event in transit:
            sections = transport_sections(event['content'])
            if sections:
                for index, (mode, body) in enumerate(sections):
                    parts = _excerpts(body, r'停駛|停航|取消|機動|正常|恢復', limit=4)
                    traffic_parts.append(mode + '：' + quote(event, _compact_transport(parts),
                                         'traffic_summary', include_stamp=index == 0))
                traffic_parts.append('上述運具同一來源及登錄時間；完整班次見陸、三交通災情。')
            else:
                traffic_parts.append('大眾運輸：' + quote(event, _lines(event['content'])[:1], 'traffic_summary'))

    return {'power': '\n'.join(power_parts), 'shelter': shelter, 'warning_zone': warning or None,
            'traffic': '\n'.join(traffic_parts) or '未取得交通狀況資料，待確認。', '_fragments': fragments}


def flooding_references(state):
    """Point to actually rendered related notices, without claiming current flooding."""
    words = ('淹水', '積水', '海水倒灌')
    refs = []
    cases = (state.get('layout_emic_cases') or {}).get('selected') or {}
    if any(row.get('CLOSE_STATUS') == '否' and any(
            word in str(row.get('CASE_DESCRIPTION') or '') + str(row.get('DISASTER_MAIN_TYPE') or '')
            for word in words) for row in cases.get('rows', [])):
        refs.append('貳、一案件管制')
    if any(any(word in str(row.get('content') or '') for word in words)
           for row in state.get('water_facility_notices') or []):
        refs.append('參、五水利設施通報')
    if any(any(word in str(row.get('內容') or '') for word in words)
           for row in state.get('traffic_incidents') or []):
        refs.append('陸、三交通災情')
    return refs
