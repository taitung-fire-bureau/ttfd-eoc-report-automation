"""Public EMIC case snapshots for layout drafts; no login, LLM or cross-source comparison."""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from backend.utils.public_errors import public_reason
from backend.utils.time_utils import TZ_TAIPEI

URL = 'https://portal2.emic.gov.tw/Pub/DIM2/OpenData/Disaster.xml'
NS = '{http://emic.eoc.gov.tw/disaster_info}'
MAX_BYTES = 16 * 1024 * 1024
FIELDS = ('CASE_ID', 'CASE_DT', 'COUNTY_N', 'TOWN_N', 'CASE_LOC',
          'DISASTER_MAIN_TYPE', 'DISASTER_SUB_TYPE', 'CASE_DESCRIPTION',
          'CASE_STATUS', 'CLOSE_STATUS', 'UNIT_REPLY')


def _date(value):
    dt = datetime.fromisoformat(str(value))
    return dt.replace(tzinfo=TZ_TAIPEI) if dt.tzinfo is None else dt.astimezone(TZ_TAIPEI)


def event_key(value):
    """Only known title decorations; never arbitrary substring matching."""
    value = re.sub(r'[\s\-－—_]', '', str(value or '')).replace('台', '臺')
    value = re.sub(r'(?:中央|臺東縣)?災害應變中心$', '', value)
    return re.sub(r'颱風$', '', value)


def parse_xml(raw, fetched_at):
    if not raw or len(raw) > MAX_BYTES or re.search(br'<!\s*(?:DOCTYPE|ENTITY)', raw, re.I):
        raise ValueError('案件 XML 為空、過大或格式不支援')
    root = ET.fromstring(raw)
    if root.tag != NS + 'DIM_DISASTER_INFO':
        raise ValueError('案件 XML 根節點不符')
    name = (root.findtext('.//' + NS + 'EVENT_NAME') or '').strip()
    if not name:
        raise ValueError('案件來源缺少事件名稱')
    rows, ids = [], set()
    for node in root.iter(NS + 'DISASTER_DATA'):
        row = {field: (node.findtext(NS + field) or '').strip() for field in FIELDS}
        if row['COUNTY_N'].replace('台', '臺') != '臺東縣':
            continue
        if not row['CASE_ID'] or row['CASE_ID'] in ids or not row['CASE_DESCRIPTION']:
            raise ValueError('臺東案件缺少案號、內容或有重複案號')
        if any(len(value) > 30000 for value in row.values()):
            raise ValueError('案件欄位超過支援長度')
        ids.add(row['CASE_ID'])
        rows.append(row)
    # An absent county is not an explicit zero-case declaration from the provider.
    if not rows:
        raise ValueError('公開案件來源未取得臺東明細，不能判定為零案件')
    return {'schema': 1, 'ok': True, 'url': URL, 'source_event': name,
            'fetched_at': _date(fetched_at).isoformat(),
            'payload_sha256': hashlib.sha256(raw).hexdigest(), 'rows': rows}


def fetch_cases():
    try:
        # urllib uses the Windows system trust store; TLS verification remains enabled.
        with urllib.request.urlopen(URL, timeout=18) as response:
            raw = response.read(MAX_BYTES + 1)
        return parse_xml(raw, datetime.now(TZ_TAIPEI).isoformat())
    except (OSError, ValueError, ET.ParseError) as exc:
        # Do not expose raw responses, case descriptions or credentials in diagnostics.
        reason = public_reason(exc)
        return {'ok': False, 'fetched_at': datetime.now(TZ_TAIPEI).isoformat(), 'reason': reason}


def _valid(snapshot, target, now):
    if not isinstance(snapshot, dict) or snapshot.get('ok') is not True or snapshot.get('schema') != 1:
        return False
    if snapshot.get('url') != URL or event_key(snapshot.get('source_event')) != target:
        return False
    try:
        if _date(snapshot['fetched_at']) > now:
            return False
    except (KeyError, ValueError, TypeError):
        return False
    rows = snapshot.get('rows')
    if not isinstance(rows, list) or not rows or len(rows) > 100000:
        return False
    ids = []
    for row in rows:
        if not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in FIELDS):
            return False
        if row['COUNTY_N'].replace('台', '臺') != '臺東縣' or not row['CASE_ID'] or not row['CASE_DESCRIPTION']:
            return False
        ids.append(row['CASE_ID'])
    return len(set(ids)) == len(ids)


def select_cases(event, root, *, snapshot=None, now=None, event_id=None, event_year=None):
    now = now or datetime.now(TZ_TAIPEI)
    key = event_key(event)
    year = str(event_year) if re.fullmatch(r'20\d{2}', str(event_year or '')) else str(now.year)
    result = {'mode': 'unavailable', 'target_event': event, 'target_key': key,
              'target_event_id': event_id, 'target_year': year,
              'checked_at': now.isoformat(), 'attempt': None, 'selected': None,
              'cache_snapshot_id': None, 'reason': ''}
    if not key:
        result['reason'] = '未選定事件，未採用 EMIC 案件資料。'
        return result
    if snapshot is None and os.getenv('EOC_LAYOUT_EMIC_CASES', 'on').lower() == 'off':
        result.update(mode='disabled', reason='EMIC 案件自動取數已停用。')
        return result
    attempt = snapshot if snapshot is not None else fetch_cases()
    # Fetch completes after the report's start time. Capture a separate check time.
    checked = max(now, datetime.now(TZ_TAIPEI)) if snapshot is None else now
    result.update(attempt=attempt, checked_at=checked.isoformat())
    def matches(candidate):
        return _valid(candidate, key, checked) and all(r['CASE_DT'].startswith(year) for r in candidate['rows'])

    if matches(attempt):
        result.update(mode='live', selected=attempt, reason='本次成功取得 EMIC 公開案件資料。')
        return result
    reason = attempt.get('reason') or '來源事件、時間或案件內容不符本次報告，未採用本次回應。'
    result['reason'] = reason
    candidates = []
    for path in Path(root).glob('LAYOUT-*/source_snapshot.json'):
        try:
            if path.stat().st_size > 32 * 1024 * 1024:
                continue
            bundle = json.loads(path.read_text(encoding='utf-8'))
            if bundle.get('mode') != 'layout_preview' or bundle.get('snapshot_id') != path.parent.name:
                continue
            previous = bundle.get('state', {}).get('layout_emic_cases', {})
            # Only original successful acquisitions, never a re-saved fallback.
            candidate = previous.get('attempt')
            if previous.get('mode') != 'live' or previous.get('target_key') != key:
                continue
            if previous.get('target_year') != year or (event_id is not None and previous.get('target_event_id') != event_id):
                continue
            if matches(candidate):
                candidates.append((_date(candidate['fetched_at']), path.parent.name, candidate))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    if candidates:
        _, snapshot_id, previous = max(candidates, key=lambda item: (item[0], item[1]))
        result.update(mode='snapshot', selected=previous, cache_snapshot_id=snapshot_id,
                      reason=f'本次更新失敗，沿用前次資料；原因：{reason}')
    return result


def counts(selection):
    selected = selection.get('selected')
    if not selected:
        return None
    rows = selected['rows']
    return {'total': len(rows), 'closed': sum(r['CLOSE_STATUS'] == '是' for r in rows),
            'open': sum(r['CLOSE_STATUS'] == '否' for r in rows),
            'unknown': sum(r['CLOSE_STATUS'] not in {'是', '否'} for r in rows)}


def open_rows(selection):
    return sorted((r for r in (selection.get('selected') or {}).get('rows', []) if r['CLOSE_STATUS'] == '否'),
                  key=lambda r: (r['TOWN_N'], r['CASE_DT'], r['CASE_ID']))


def _display(value):
    return re.sub(r'\s+', ' ', str(value or '')).replace('|', '｜').replace('<', '＜').replace('>', '＞').strip()


def time_label(value):
    return _date(value).strftime('%Y/%m/%d %H:%M:%S') + '（臺北時間）'


def description(selection):
    selected = selection.get('selected')
    if not selected:
        return [selection['reason'] + ' 未取得有效案件資料，待確認；不視為零案件。']
    c = counts(selection)
    text = [f"來源事件：{_display(selected['source_event'])}；取得時間：{time_label(selected['fetched_at'])}。",
            selection['reason'],
            f"本次採用的公開資料中，臺東共 {c['total']} 案；已結 {c['closed']} 案、未結 {c['open']} 案、結案狀態不明 {c['unknown']} 案。以下僅列未結案件。",
            '以來源「是否結案」判定；「已處理」不等於「已結案」。公開資料限中央災害應變中心開設期間近 7 日，不代表事件歷次全部案件；發生時間不等於更新時間。']
    if selection['mode'] == 'snapshot':
        text.insert(2, f"本次查詢時間：{time_label(selection['checked_at'])}；沿用原取得時間，不視為本次即時資料。")
    if c['unknown']:
        text.append(f"另有 {c['unknown']} 案結案狀態不明，未列入未結總表，請回 EMIC 確認。")
    return text


def markdown(selection):
    lines = ['### 一、案件管制（資料來源：EMIC 系統）', '']
    lines += ['　　' + text for text in description(selection)]
    rows = open_rows(selection)
    if rows:
        lines += ['', '| 案件編號 | 災情類別 | 內容 | 處理情形 |', '|---|---|---|---|']
        for row in rows:
            location = row['CASE_LOC']
            if row['TOWN_N'] and row['TOWN_N'] not in location:
                location = row['TOWN_N'] + '／' + location
            status = row['CASE_STATUS'] or '未提供'
            reply = row['UNIT_REPLY'] or '未提供處理單位回覆'
            # Collapse only an exact duplicated status followed by a unit name.
            handling = (reply + '；未結案' if re.fullmatch(re.escape(status) + r'\[[^\[\]]+\]', reply)
                        else f'案件：{status}；未結案。單位回覆：{reply}')
            values = [row['CASE_ID'], '／'.join(filter(None, [row['DISASTER_MAIN_TYPE'], row['DISASTER_SUB_TYPE']])),
                      f"{location}；發生時間：{row['CASE_DT']}。{row['CASE_DESCRIPTION']}", handling]
            lines.append('| ' + ' | '.join(_display(v) for v in values) + ' |')
    elif selection.get('selected'):
        lines += ['', '本次採用的公開資料中沒有明確標示為未結案的案件。']
    return '\n'.join(lines)
