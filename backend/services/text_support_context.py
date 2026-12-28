"""Explain deterministic text using saved inputs, separately from source quotes.

No network, writes, fuzzy matching, live-source substitution or approval decisions.
"""
import math
import re

from backend.services import report_composer as composer
from backend.services.report_text_rules import RAIN_NOTE, WIND_NOTE, OLD_WIND_NOTE, RAIN_REFERENCE, WIND_REFERENCE, road_summary

RAIN_HEADERS = ('地區', '降雨標準定義（豪雨、大豪雨、超大豪雨）', '雨量(毫米)')
WIND_HEADERS = ('地區', '平均風力或陣風（級）')


def canonical(text):
    from backend.services.chapter_support import fold, presented
    return fold(presented(str(text).replace('|', '｜')))


def equal(left, right):
    return canonical(left) == canonical(right)


def note(kind, basis, inputs=None, reference=None):
    result = {'kind': kind, 'basis': basis, 'inputs': inputs or [],
              'limitation': '只核對保存資料與編排／推導規則；不代表現況已查證或已核准。'}
    if reference:
        result['reference'] = reference
    return result


def weather_rows(state, wind=False):
    result = []
    for ev in state.get('raw_evidence') or []:
        c = ev.get('content') or {}
        if not isinstance(c, dict) or 'category' in c:
            continue
        is_wind = 'wind_speed' in c or 'gust_speed' in c
        if is_wind != wind or (not wind and not any(k in c for k in ('rainfall_1hr', 'rainfall_3hr', 'rainfall_24hr'))):
            continue
        result.append((ev, c))
    return result


def weather_context(state, headers, cells):
    wind = tuple(headers) == WIND_HEADERS
    if tuple(headers) not in (RAIN_HEADERS, WIND_HEADERS):
        return {}
    rows = weather_rows(state, wind)
    selected = (composer.top_wind_rows if wind else composer.top_rainfall_rows)([c for _, c in rows])
    candidates = []
    for ev, c in rows:
        if not any(c is chosen for chosen in selected):
            continue
        values = [composer._station_label(c), composer.wind_text(c.get('wind_speed'), c.get('gust_speed'))] if wind else [
            composer._station_label(c), composer.rainfall_class(c.get('rainfall_1hr'), c.get('rainfall_3hr'), c.get('rainfall_24hr')) or '—', str(composer.rainfall_amount(c))]
        if len(cells) == len(values) and all(equal(a, b) for a, b in zip(cells, values)):
            candidates.append((ev, c))
    if len(candidates) != 1:
        return {}
    ev, c = candidates[0]
    source = ev.get('source') or {}
    record = source.get('source_record_id')
    # A measurement source field is not a station-name field. Refer explicitly
    # to the saved evidence's content fields, preserving both identities.
    if not record or not source.get('source_system') or not ev.get('evidence_id'):
        return {}
    if sum((item.get('source') or {}).get('source_record_id') == record for item, _ in rows) != 1:
        return {}
    if c.get('station_id') and str(c['station_id']) != str(record):
        return {}
    if composer._station_label(c) == '未知測站':
        return {}
    fields = ('wind_speed', 'gust_speed') if wind else ('rainfall_1hr', 'rainfall_3hr', 'rainfall_24hr')
    values = {key: c.get(key) for key in fields}
    inputs = [{'source_record_id': record, 'evidence_id': ev['evidence_id'],
               'source_system': source['source_system'],
               'source_field': '保存證據 content.station_id / township / station_name',
               'observation_time': ev.get('observation_time') or source.get('observation_time'),
               'values': {**{key: c.get(key) for key in ('station_id', 'township', 'station_name')}, **values}}]
    result = {0: note('derived_text', '依保存證據的鄉鎮與站名組合標籤，整列觀測值及前幾大篩選吻合；來源列 ID 不冒充站名欄位。', inputs)}
    valid = [v for v in values.values() if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0]
    if not wind and len(valid) == len(values):
        result[1] = note('derived_text', '依保存的 1、3、24 小時雨量重算分級；「—」表示本次提供的三種時距均未達大雨分級，不代表無降雨或無災情。', inputs, RAIN_REFERENCE)
    return result


def table_context(state, headers, cells, section):
    signatures = (RAIN_HEADERS, WIND_HEADERS, ('類別', '成立數', '鄉鎮市名稱'),
                  ('案件編號', '災情類別', '內容', '處理情形'), ('項目', '件次', '人數'),
                  ('類別', '內容', '來源單位'),
                  ('項目', '影響數目', '搶修完成（戶、處）', '尚待修復（戶、處）', '備註'))
    for expected in signatures:
        if len(headers) == len(expected) and all(equal(a, b) for a, b in zip(headers, expected)):
            headers = expected
            break
    result = weather_context(state, headers, cells)
    signature = tuple(headers)
    if signature == ('類別', '成立數', '鄉鎮市名稱') and len(cells) == 3:
        matches = [(i, row) for i, row in enumerate(state.get('emergency_setup') or [])
                   if all(equal(row.get(h, ''), value) for h, value in zip(headers, cells))]
        if len(matches) == 1:
            index, row = matches[0]
            source = (state.get('_value_source_registry') or {}).get(f'emergency_setup|{index}|鄉鎮市名稱') or {}
            if source.get('input_values') is not None and source.get('derived_value') == row.get('鄉鎮市名稱'):
                from backend.services.board_export import _TAITUNG_TOWNSHIPS, _split_townships
                groups = [_split_townships(source['input_values'].get(f'level{i}_city')) for i in (1, 2, 3)]
                flat = [t for group in groups for t in group]
                expected = groups[index] if index < 3 else [t for t in _TAITUNG_TOWNSHIPS if t not in flat]
                if (len(flat) == len(set(flat)) and all(t in _TAITUNG_TOWNSHIPS for t in flat)
                        and equal('、'.join(expected), cells[2]) and str(len(expected)) == cells[1]
                        and source.get('source_record_id') and source.get('source_system')):
                    result[2] = note('derived_text', source['rule'], [{
                        **{key: source.get(key) for key in ('source_record_id', 'source_system', 'source_field', 'observation_time')},
                        'values': source['input_values']}])
        if cells[0] in ('一級開設', '二級開設', '三級常設', '未開設'):
            result[0] = note('report_rule', '應變中心表固定層級標籤；層級下的鄉鎮及數量須另外核對。')
    if signature == ('案件編號', '災情類別', '內容', '處理情形') and cells and re.fullmatch(r'[1-9]\d*', cells[0]):
        result[0] = note('report_rule', '本表編排流水號，不是來源系統案件 ID；不替同列災情內容背書。')
    if signature == ('項目', '件次', '人數') and cells and any(equal(cells[0], p[0]) for p in composer._CLIMBING_PAIRS):
        result[0] = note('report_rule', '登山聯繫表固定分類；件次、人數與處置現況須另外核對。')
    if signature == ('類別', '內容', '來源單位') and cells and cells[0] == '道路':
        result[0] = note('report_rule', '交通災情表固定道路分類，不代表道路暢通或封閉已查證。')
    if signature == ('項目', '影響數目', '搶修完成（戶、處）', '尚待修復（戶、處）', '備註') and cells and cells[0] in ('電力', '自來水', '電信', '電信（市話）'):
        result[0] = note('report_rule', '維生管線表分類標籤；各類數量、單位與備註須另外核對。')
    return result


def paragraph_context(state, text, section):
    if equal(text, OLD_WIND_NOTE):
        return note('rule_warning', '舊稿七級／十級說明與目前陸上強風燈號不同，請產生新草稿使用更新說明；不得據此推定已發布特報。', reference=WIND_REFERENCE)
    for value, reference in ((RAIN_NOTE, RAIN_REFERENCE), (WIND_NOTE, WIND_REFERENCE)):
        if equal(text, value):
            return note('report_rule', '氣象門檻說明（2026-09-21 核對氣象署）；觀測達門檻不等於已發布特報。', reference=reference)
    for wind, name in ((False, '雨量'), (True, '風速')):
        rows = weather_rows(state, wind)
        if name in section and len(rows) > composer.WEATHER_TOP_N and equal(text, composer._top_n_note(len(rows))):
            return note('report_rule', f'依本版保存的 {len(rows)} 筆觀測及前 {composer.WEATHER_TOP_N} 筆顯示規則產生省略說明；不是全地區無其他災情。')
    incidents = state.get('traffic_incidents') or []
    if incidents and equal(text, road_summary([row.get('來源單位') for row in incidents])):
        inputs = []
        registry = state.get('_value_source_registry') or {}
        for index, row in enumerate(incidents):
            source = registry.get(f'traffic_incidents|{index}|來源單位') or {}
            joined = source.get('joined_from') or {}
            content_source = registry.get(f'traffic_incidents|{index}|內容') or {}
            if (not source.get('source_record_id') or not source.get('source_system') or not row.get('內容')
                    or joined.get('source_record_id') != content_source.get('source_record_id')
                    or joined.get('source_field') != 'eventdetail.unit_id'):
                return None
            inputs.append({**{key: source.get(key) for key in ('source_record_id', 'source_system', 'source_field', 'observation_time')},
                           'values': {'來源單位': row['來源單位'], '通報紀錄': joined['source_record_id'], '內容': row['內容']}})
        return note('derived_text', '依保存道路通報依序列出不重複單位；僅證明有這些通報，不推論封路位置、通行狀況或是否已復原。', inputs)
    notices = (
        '> 資料時效提醒：部分災情為先前通報，現況待人工確認。請依審核警示逐項查證後核准；未確認前不得視為目前狀況。',
        '未提供表示來源空白，不代表無出動；僅採用指定的受困、搶救、送水及警察、義警、民防、國軍欄位。',
        '（資料來源：Google Sheet 人車裝備通報表；總計保留來源填報值）',
    )
    if any(equal(text, value) for value in notices):
        return note('report_rule', '報告資料範圍或時效提示，不是來源單位的災情通報；請依提示另行確認。')
    return None
