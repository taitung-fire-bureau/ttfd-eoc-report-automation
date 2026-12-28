"""Quick-draft river selection: board -> WRA live -> saved WRA observations.

Board figures retain their original highest-water semantics. WRA observations
are assessed at draft creation time, never presented as a historical maximum.
Saved rows are revalidated from raw inputs; copying a snapshot cannot renew TTL.
"""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from backend.services import board_export, wra_river_levels as wra
from backend.services.taipower_outages import _cell, _display_time, _table

MAX_SNAPSHOTS = 200
BOARD_MAX_AGE_MINUTES = 360  # Relative to state data cutoff (current time for quick drafts).


def board_evidence(tables, state, event, meta):
    evidence = {'source_system': 'TTFD_BOARD_DB' if meta.get('source_used') == 'db' else 'TTFD_BOARD_TSV',
                'report_cutoff': state.get('compiled_time'), 'records': [], 'source_time': None,
                'status_text': [], 'reason': 'board_missing', 'usable': False}
    if not event:
        evidence['reason'] = 'no_board_event'
        return evidence
    if meta.get('source_used') == 'none':
        evidence['reason'] = 'board_unavailable'
        return evidence
    cutoff = wra._time(state.get('compiled_time'))
    if cutoff is None:
        evidence['reason'] = 'board_time_unknown'
        return evidence
    try:
        header_id = board_export.resolve_event(tables, event)
        sid = board_export._latest_snapshot_sid(tables, header_id, cutoff.strftime('%Y-%m-%d %H:%M:%S'), 'river')
        headers = [r for r in tables.get('statusheader', []) if str(r.get('id')) == sid]
        records = [copy.deepcopy(r) for r in tables.get('river', []) if str(r.get('statusheader_id')) == sid]
        evidence.update(event_id=header_id, statusheader_id=sid, records=records)
        when = wra._time(headers[0].get('indate')) if len(headers) == 1 else None
        evidence['source_time'] = when.isoformat() if when else None
        evidence['status_text'] = [str(r.get('name') or '') for r in records
                                   if '未達警戒' in str(r.get('name')) or '未發布' in str(r.get('name'))]
        rows = state.get('river_levels') or []
        if evidence['status_text'] and not rows:
            evidence['reason'] = 'board_status_only'
        elif not rows:
            evidence['reason'] = 'board_missing'
        elif not when or not 0 <= (cutoff - when).total_seconds() / 60 <= BOARD_MAX_AGE_MINUTES:
            evidence['reason'] = 'board_time_unusable'
        elif len(rows) != len(records) or not all(
                r.get('河川名稱') and r.get('水位站名稱') and
                wra._number(r.get('警戒值')) is not None and wra._number(r.get('最高水位')) is not None for r in rows):
            evidence['reason'] = 'board_incomplete'
        elif len({(r['河川名稱'], r['水位站名稱']) for r in rows}) != len(rows):
            evidence['reason'] = 'board_ambiguous'
        else:
            evidence.update(usable=True, reason='board_usable')
    except (ValueError, KeyError, TypeError, IndexError):
        evidence['reason'] = 'board_unavailable'
    return evidence


REASONS = {
    'board_missing': '看板未提供水位明細', 'board_status_only': '看板只有水位狀態文字，缺少測站數值',
    'board_unavailable': '所選看板資料及可用匯出備份未取得', 'board_time_unknown': '看板水位時間不明',
    'board_time_unusable': '看板水位版本不在本報可用時間內', 'board_incomplete': '看板水位明細有缺欄或無效值',
    'board_ambiguous': '看板水位測站重複，待確認', 'no_board_event': '未選看板事件，直接讀取水利署資料',
    'board_usable': '採用本次資料截止前的完整看板水位明細',
}

ROW_REASONS = {
    'observation_missing': '即時觀測缺漏', 'observation_ambiguous': '即時觀測重複',
    'observation_invalid': '即時觀測無效', 'observation_time_invalid': '觀測時間不明或在未來',
    'observation_stale': '觀測超過 60 分鐘', 'catalog_unavailable_or_changed': '站況缺漏或已變動',
    'threshold_missing': '警戒值缺漏', 'threshold_order_invalid': '警戒值級序異常',
    'threshold_invalid': '警戒值無效',
}


def _rebuild(snapshot, now):
    """Only raw records can supply cached values; reject shape changes safely."""
    if snapshot.get('source_system') != 'WRA_OPEN_DATA':
        return []
    records = snapshot.get('rows')
    if not isinstance(records, list):
        return []
    stations, observations = [], []
    for row in records:
        if not isinstance(row, dict):
            return []
        for key, target in [('station_records', stations), ('observation_records', observations)]:
            values = row.get(key)
            if not isinstance(values, list) or not all(isinstance(r, dict) for r in values):
                return []
            target.extend(values)
    if 'catalog_records' in snapshot:
        stations = snapshot['catalog_records']
        if not isinstance(stations, list) or not all(isinstance(r, dict) for r in stations):
            return []
    return wra.build_rows(stations, observations, now)


def _usable(row, now):
    when = wra._time(row.get('observation_time'))
    return not row.get('unavailable_reason') and when is not None and 0 <= (now - when).total_seconds() / 60 <= wra.MAX_AGE_MINUTES


def _saved_rows(root, now):
    candidates, warnings, known_rows = {}, [], {}
    try:
        files = sorted(Path(root).glob('LAYOUT-*/source_snapshot.json'), key=lambda p: p.stat().st_mtime, reverse=True)
        if len(files) > MAX_SNAPSHOTS:
            warnings.append(f'水位備援只檢查最近 {MAX_SNAPSHOTS} 份草稿快照。')
        for path in files[:MAX_SNAPSHOTS]:
            try:
                if path.stat().st_size > 5_000_000:
                    continue
                bundle = json.loads(path.read_text(encoding='utf-8'))
                if bundle.get('mode') != 'layout_preview' or bundle.get('snapshot_id') != path.parent.name:
                    continue
                state = bundle.get('state') or {}
                # Do not resave a previously selected fallback as a new live observation.
                snapshot = state.get('wra_river_attempt', state.get('wra_river_levels')) or {}
                fetched = wra._time(snapshot.get('fetched_at'))
                if fetched is None or fetched > now:
                    continue
                for row in _rebuild(snapshot, now):
                    known_rows.setdefault(row['station_id'], row)
                    observed = wra._time(row.get('observation_time'))
                    if not _usable(row, now) or observed > fetched:
                        continue
                    rank = (observed, fetched, path.parent.name)
                    previous = candidates.get(row['station_id'])
                    if previous is None or rank > previous[0]:
                        row['provenance'] = {'access': 'snapshot', 'snapshot_id': path.parent.name,
                                             'fetched_at': fetched.isoformat(), 'requests': snapshot.get('requests', [])}
                        candidates[row['station_id']] = (rank, row)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                warnings.append('部分水位快照損壞或格式不符，已略過。')
    except OSError:
        warnings.append('水位快照目錄無法讀取。')
    return {key: value[1] for key, value in candidates.items()}, list(dict.fromkeys(warnings)), known_rows


def board_warning_rows(rows):
    return sorted((r for r in rows if wra._number(r.get('最高水位')) is not None and
                   wra._number(r.get('警戒值')) is not None and
                   Decimal(str(r['最高水位'])) >= Decimal(str(r['警戒值']))),
                  key=lambda r: (r['河川名稱'], r['水位站名稱']))


def _compatible_catalog(current, saved):
    if not current['station_records']:
        return True  # Entire catalog failed; coverage remains explicitly unknown.
    if not current['catalog_valid']:
        return False
    old, new = saved['station_records'][0], current['station_records'][0]
    fields = ('observatoryname', 'areacode', 'locationaddress', 'alertlevel1', 'alertlevel2', 'alertlevel3')
    return all(str(old.get(k) or '').strip() == str(new.get(k) or '').strip() for k in fields)


def select_river(tables, state, event, meta, root, *, snapshot=None, now=None, refresh=False):
    now = now or datetime.now(wra.TAIPEI)
    enabled = (os.getenv('EOC_LAYOUT_RIVER_FALLBACK') or 'on').strip().lower() != 'off'
    if refresh and enabled and snapshot is None:
        try:
            snapshot = wra.fetch_river_levels(now=now)
        except Exception as exc:
            snapshot = {'source_system': 'WRA_OPEN_DATA', 'fetched_at': now.isoformat(), 'rows': [],
                        'requests': [], 'warnings': [f'水利署取數未完成（{type(exc).__name__}）。']}
    board = board_evidence(tables, state, event, meta)
    decision = {'board': board, 'evaluated_at': now.isoformat(), 'reason': board['reason'],
                'reason_text': REASONS[board['reason']], 'mode': 'board', 'attempt': None,
                'selected': None, 'cache_count': 0, 'live_count': 0, 'unavailable_count': 0,
                'alert_count': 0, 'scope_complete': False,
                'warnings': [], 'summary': state.get('summary_river')}
    if board['usable']:
        decision['attempt'] = copy.deepcopy(snapshot)
        decision['warnings'] = list((snapshot or {}).get('warnings', []))
        hits = board_warning_rows(state.get('river_levels') or [])
        decision['alert_count'] = len(hits)
        decision['summary'] = ('、'.join(r['水位站名稱'] + '達看板所填警戒值' for r in hits) if hits else
                               '本報看板有效明細未見達所填警戒值的測站') + '（看板最高水位口徑；非全縣即時測站清單）。'
        return decision
    if not enabled:
        decision.update(mode='disabled', summary='水位明細不足，水利署備援已停用，待確認。')
        return decision
    try:
        attempt = snapshot if snapshot is not None else wra.fetch_river_levels(now=now)
        rows = _rebuild(attempt, now)
    except Exception as exc:
        attempt = {'source_system': 'WRA_OPEN_DATA', 'fetched_at': now.isoformat(), 'rows': [],
                   'requests': [], 'warnings': [f'水利署取數未完成（{type(exc).__name__}）。']}
        rows = []
    decision['attempt'] = copy.deepcopy(attempt)
    scope_complete = bool(attempt.get('catalog_complete') and 'catalog_records' in attempt)
    saved, cache_warnings, known = _saved_rows(root, now) if not rows or any(not _usable(r, now) for r in rows) else ({}, [], {})
    if not scope_complete:
        # A failed catalog cannot establish current county coverage. Use known IDs,
        # but retain the incomplete-scope warning, including when every saved row is fresh.
        ids = {r['station_id'] for r in rows}
        for station_id, previous in known.items():
            if station_id not in ids:
                row = copy.deepcopy(previous)
                row.update(water_level=None, status='未取得有效資料', unavailable_reason='catalog_unavailable_or_changed')
                row['station_records'] = []
                rows.append(row)
    selected = []
    for row in rows:
        trigger = row['unavailable_reason'] or 'observation_time_invalid'
        cached = saved.get(row['station_id'])
        compatible = cached is not None and _compatible_catalog(row, cached)
        if cached is not None and not compatible:
            trigger = 'catalog_unavailable_or_changed'
        if _usable(row, now):
            row['provenance'] = {'access': 'live', 'fetched_at': attempt.get('fetched_at'),
                                 'requests': attempt.get('requests', [])}
            decision['live_count'] += 1
        elif compatible:
            # An explicit changed/decommissioned station must not be resurrected from cache.
            row = copy.deepcopy(cached)
            row['provenance']['trigger'] = trigger
            decision['cache_count'] += 1
        else:
            row = copy.deepcopy(row)
            row['water_level'] = None
            row['status'] = '未取得有效資料'
            row['unavailable_reason'] = trigger
            row['provenance'] = {'access': 'unavailable', 'trigger': trigger}
            decision['unavailable_count'] += 1
        selected.append(row)
    decision['mode'] = 'snapshot' if decision['cache_count'] else 'wra'
    if not decision['live_count'] and not decision['cache_count']:
        decision['mode'] = 'unavailable'
    decision['warnings'] = list(attempt.get('warnings', [])) + cache_warnings
    decision['selected'] = {**copy.deepcopy(attempt), 'rows': selected, 'evaluated_at': now.isoformat(),
                            'catalog_complete': scope_complete,
                            'max_age_minutes': wra.MAX_AGE_MINUTES, 'warnings': decision['warnings']}
    decision['alert_count'] = len(wra.warning_rows(selected))
    decision['scope_complete'] = scope_complete
    summary = wra.warning_summary(selected, scope_complete)
    source = '水利署資料，含保存快照備援' if decision['cache_count'] else '水利署資料'
    decision['summary'] = summary + f'（{source}；各站來源與觀測時間詳見參、三，不代表本報截止時刻水位）。'
    return decision


def markdown(decision, board_rows):
    board = decision['board']
    if decision['mode'] == 'board':
        label = '災情看板資料庫' if board['source_system'] == 'TTFD_BOARD_DB' else '災情看板匯出備份'
        hits = board_warning_rows(board_rows)
        rows = hits + sorted((r for r in board_rows if r not in hits),
                             key=lambda r: (r['河川名稱'], r['水位站名稱']))
        return ['### 三、河川水位（資料來源：水利署第八河川分署、建設處／災情看板）', '',
                f"(一)採用來源：{label}；看板登錄時間：{_display_time(board['source_time'])}，觀測時間未另提供。列出所有取得的看板水位明細，達所填警戒值者優先；不換成即時水位或推定警戒級別。", '',
                *(_table(['河川名稱', '水位站名稱', '警戒值', '最高水位'],
                         [[r.get(k) for k in ('河川名稱', '水位站名稱', '警戒值', '最高水位')] for r in rows])
                  if rows else []), '', decision['summary'], '']
    if decision['mode'] == 'disabled':
        return ['### 三、河川水位（資料來源：災情看板）', '', '(一)' + decision['summary'], '']
    snapshot = decision['selected']
    lines = wra.river_markdown(snapshot)
    lines[2] = ('(一)' + decision['reason_text'] + '。表列本次取得的臺東測站，依警戒級別、未達警戒、無法判定排序；'
                '非本報彙整時刻或事件最高水位。')
    lines[3] = f"(二)本次取數時間：{_display_time(decision['evaluated_at'])}。有效即時資料 {decision['live_count']} 站、保存快照備援 {decision['cache_count']} 站、未取得有效資料 {decision['unavailable_count']} 站；其中達警戒 {decision['alert_count']} 站。水位及警戒值單位均為公尺；無法判讀者另記，不當成未達警戒。"
    groups = {}
    for row in wra.display_rows(snapshot['rows']):
        origin = row['provenance']
        if origin['access'] == 'unavailable':
            continue
        key = (origin['access'], row['observation_time'], origin.get('fetched_at'))
        groups.setdefault(key, []).append(row['name'])
    descriptions = [f"{'保存快照備援' if access == 'snapshot' else '水利署即時 API'}（觀測 {_display_time(observed)}；原擷取 {_display_time(fetched)}）：{'、'.join(names)}"
                    for (access, observed, fetched), names in groups.items()]
    lines = [('(三)表列測站採用來源與時間：' + '；'.join(descriptions) + '。' if descriptions else
              '(三)表列測站均未取得有效觀測，來源與觀測時間待確認。' if snapshot['rows'] else
              '(三)未取得可列示的測站名單，來源與觀測時間待確認。')
             if line.startswith('(三)') else line for line in lines]
    lines = ['(五)本草稿僅採距產稿 60 分鐘內的觀測；時間不明或過期不採用，保存備援同樣依原觀測時間檢查。'
             if line.startswith('(五)') else line for line in lines]
    notes = []
    if board['status_text']:
        notes.append(f"看板原始狀態（登錄 {_display_time(board['source_time'])}）：" + '、'.join(_cell(t) for t in board['status_text']) + '；原文保留，不視為全縣測站數值。')
    if not decision['scope_complete']:
        notes.append('目前臺東測站名單未完整取得；已知站資料不能代表全縣均未達警戒。')
    for row in snapshot['rows']:
        origin = row['provenance']
        if origin['access'] != 'live':
            notes.append(f"{row['name']}：{ROW_REASONS.get(origin['trigger'], '本次資料不可用')}；"
                         + ('已採有效保存快照。' if origin['access'] == 'snapshot' else
                            f"未採觀測時間 {_display_time(row.get('observation_time'))}，無有效備援。"))
    # Replace upstream warning text: some failed live rows may now have usable backups.
    lines = [line for line in lines if not line.startswith('(六)')]
    notes += ['本次即時取數／備援查找紀錄：' + t for t in decision['warnings']]
    if notes:
        lines += ['(六)資料紀錄：' + ' '.join(_cell(t) for t in dict.fromkeys(notes)), '']
    return lines
