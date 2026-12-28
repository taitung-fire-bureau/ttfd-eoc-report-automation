"""Immutable, explicitly selected A3a imports for layout drafts only (no LLM)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from backend.utils.safe_path import safe_path
from backend.utils.time_utils import TZ_TAIPEI
from backend.utils.public_errors import UserFacingError

MAX_BYTES = 4 * 1024 * 1024
GROUPS = ('消防', '義消', '民間', '警察', '義警', '民防', '國軍', '海巡')
HEADERS = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)',
           *[f'{group}({unit})' for group in GROUPS for unit in ('人', '車')]]
FIELDS = HEADERS[1:]
ID_PATTERN = re.compile(r'A3A-[a-f0-9]{64}')


def _root(storage_root=None):
    # 參數或 EOC_A3A_IMPORT_ROOT 都是外部設定值：先過 safe_path 的字元白名單。
    configured = storage_root or os.getenv('EOC_A3A_IMPORT_ROOT')
    if configured:
        return safe_path(configured, 'A3a 匯入保存目錄')
    return Path(__file__).resolve().parents[2] / 'data' / 'emic_a3a_imports'


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _text(value, label, limit=160, required=True):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise UserFacingError(f'{label}格式不正確')
    result = value.strip()
    if required and not result:
        raise UserFacingError(f'請填寫{label}')
    return result


def source_datetime(value):
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        match = re.fullmatch(r'(\d{3,4})[年/.-]\s*(\d{1,2})[月/.-]\s*(\d{1,2})日?\s+(\d{1,2})[:時]\s*(\d{2})(?::(\d{2})|分)?', text)
        if not match:
            raise UserFacingError('來源時間須含年月日、時與分（臺北時間）') from None
        year, month, day, hour, minute, second = (int(value or 0) for value in match.groups())
        parsed = datetime(year + 1911 if year < 1911 else year, month, day, hour, minute, second)
    if 'T' not in text and not re.search(r'\d[:時]\s*\d', text):
        raise UserFacingError('來源時間必須包含時與分')
    return (parsed.replace(tzinfo=TZ_TAIPEI) if parsed.tzinfo is None else parsed.astimezone(TZ_TAIPEI))


def inspect_upload(payload):
    from backend.services.emic_a3a_parser import parse_file
    name = _text(payload.get('fileName'), '檔名', 180)
    if '/' in name or '\\' in name:
        raise UserFacingError('檔名不得包含路徑')
    encoded = payload.get('fileBase64')
    if not isinstance(encoded, str) or not encoded or len(encoded) > (MAX_BYTES + 2) // 3 * 4:
        raise UserFacingError('A3a 檔案不得超過 4 MB')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise UserFacingError('檔案編碼不正確') from None
    if not raw or len(raw) > MAX_BYTES:
        raise UserFacingError('A3a 檔案為空或超過 4 MB')
    parsed = parse_file(raw, name)
    return raw, {'file_name': name, 'file_sha256': hashlib.sha256(raw).hexdigest(), **parsed}


def _summary(record):
    return {key: record[key] for key in ('import_id', 'file_name', 'file_sha256', 'target_event',
            'metadata', 'metadata_origins', 'imported_at', 'coverage', 'warnings')}


def save_import(payload, *, storage_root=None, now=None):
    raw, parsed = inspect_upload(payload)
    event = _text(payload.get('targetEvent'), '本系統事件')
    if payload.get('reviewConfirmed') is not True:
        raise UserFacingError('請確認檔案為同一事件的 EMIC 已審核版本')
    inputs = payload.get('metadata')
    if not isinstance(inputs, dict):
        raise UserFacingError('缺少來源事件、報別及時間')
    metadata, origins = {}, {}
    for key, label in (('source_event', '來源事件'), ('report_no', '來源報別'), ('source_time', '來源時間')):
        value = _text(inputs.get(key), label)
        original = parsed.get('metadata', {}).get(key)
        if original:
            equal = source_datetime(value) == source_datetime(original) if key == 'source_time' else value == original
            if not equal:
                raise UserFacingError(f'{label}與檔案內容不同，請使用原檔值')
        metadata[key] = source_datetime(value).isoformat() if key == 'source_time' else value
        origins[key] = 'file' if original else 'operator_entered'
    now = now or datetime.now(TZ_TAIPEI)
    if source_datetime(metadata['source_time']) > now:
        raise UserFacingError('來源時間晚於目前時間，請確認')
    metadata['project_id'] = _text(inputs.get('project_id', ''), '來源專案代碼', 80, False)
    metadata['review_status'] = 'operator_attested_approved'
    metadata['source_time_label'] = parsed.get('metadata_evidence', {}).get('source_time', {}).get('label', '來源時間（人工補登）')
    # Source report number is deliberately not the local report sequence.
    identity = {'file_sha256': parsed['file_sha256'], 'target_event': event, 'metadata': metadata,
                'parser_version': parsed['parser_version']}
    import_id = 'A3A-' + hashlib.sha256(_json(identity)).hexdigest()
    root = _root(storage_root)
    destination = root / import_id
    if destination.exists():
        return {'ok': True, 'reused': True, 'record': _summary(load_import(import_id, event, storage_root=root, now=now))}
    actor = payload.get('actor') or {}
    record = {**parsed, 'import_id': import_id, 'schema_version': 1,
              'target_event': event, 'metadata': metadata, 'metadata_origins': origins,
              'event_binding': 'operator_confirmed', 'imported_at': now.isoformat(),
              'imported_by': {'id': str(actor.get('id') or ''), 'role': str(actor.get('role') or '')}}
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / ('.pending-' + uuid.uuid4().hex)
    temporary.mkdir()
    # No source filename is used as a path, and the archive is outside public/.
    (temporary / 'source.bin').write_bytes(raw)
    serialized = _json(record)
    (temporary / 'record.json').write_bytes(serialized)
    (temporary / 'record.sha256').write_text(hashlib.sha256(serialized).hexdigest(), encoding='ascii')
    try:
        temporary.rename(destination)
    except OSError:
        if not destination.exists():
            raise
        # Concurrent identical import: validate the winner before reusing it.
        existing = load_import(import_id, event, storage_root=root, now=now)
        for filename in ('source.bin', 'record.json', 'record.sha256'):
            (temporary / filename).unlink()
        temporary.rmdir()
        return {'ok': True, 'reused': True, 'record': _summary(existing)}
    return {'ok': True, 'reused': False, 'record': _summary(record)}


def load_import(import_id, event, *, storage_root=None, now=None):
    if not isinstance(import_id, str) or not ID_PATTERN.fullmatch(import_id):
        raise UserFacingError('A3a 匯入識別碼不正確')
    folder = _root(storage_root) / import_id
    try:
        data = (folder / 'record.json').read_bytes()
        if len(data) > 2 * MAX_BYTES or hashlib.sha256(data).hexdigest() != (folder / 'record.sha256').read_text('ascii'):
            raise UserFacingError('A3a 保存內容驗證失敗，請重新匯入原始檔案')
        record = json.loads(data)
        raw = (folder / 'source.bin').read_bytes()
        if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != record['file_sha256']:
            raise UserFacingError('A3a 原始檔案驗證失敗，請重新匯入')
    except (OSError, KeyError, json.JSONDecodeError):
        raise UserFacingError('A3a 匯入紀錄不存在或不完整，請重新選擇') from None
    identity = {'file_sha256': record['file_sha256'], 'target_event': record.get('target_event'),
                'metadata': record.get('metadata'), 'parser_version': record.get('parser_version')}
    if 'A3A-' + hashlib.sha256(_json(identity)).hexdigest() != import_id:
        raise UserFacingError('A3a 來源版本識別驗證失敗，請重新匯入')
    if record.get('import_id') != import_id or record.get('target_event') != event:
        raise UserFacingError('所選 A3a 不屬於目前事件，請重新選擇')
    if source_datetime(record['metadata']['source_time']) > (now or datetime.now(TZ_TAIPEI)):
        raise UserFacingError('A3a 來源時間晚於本次產報時間，不能引用')
    return record


def list_imports(event, *, storage_root=None):
    event = _text(event, '本系統事件')
    root = _root(storage_root)
    result = []
    for folder in sorted(root.glob('A3A-*'), key=lambda p: p.stat().st_mtime, reverse=True)[:200]:
        try:
            record = load_import(folder.name, event, storage_root=root)
            result.append(_summary(record))
        except ValueError:
            continue
    return result[:50]


def handle(payload):
    operation = payload.get('operation')
    if operation == 'list':
        return {'ok': True, 'records': list_imports(payload.get('targetEvent'))}
    if operation == 'preview':
        _, parsed = inspect_upload(payload)
        return {'ok': True, 'preview': parsed}
    if operation == 'save':
        return save_import(payload)
    raise UserFacingError('不支援的 A3a 操作')


def compose_a3a(record, *, trace=None):
    from backend.services.report_composer import TAITUNG_TOWNSHIPS, _pipe_table
    data = {row['town']: row for row in record['rows']}
    labels = [*TAITUNG_TOWNSHIPS, '合計']
    rows = [[town, *[data.get(town, {}).get('values', {}).get(field) for field in FIELDS]] for town in labels]
    cells = [[row[0], *['未提供' if v is None else str(v) for v in row[1:]]] for row in rows]
    if trace is not None:
        start = len(trace.records)
        trace.record_table(HEADERS, cells, chapter='柒、出動救災人員及裝備情形', table_id='equipment_dispatch_a3a')
        for item in trace.records[start:]:
            town, field = labels[item['row_index']], HEADERS[item['column_index']]
            coordinate = data.get(town, {}).get('cells', {}).get(field)
            if coordinate:
                item['source'] = {'source_system': 'EMIC_A3A_IMPORT', 'source_record_id': record['import_id'],
                                  'source_locator': coordinate, 'content_sha256': record['file_sha256'],
                                  **record['metadata']}
    metadata = record['metadata']
    safe = lambda value: re.sub(r'[\r\n|]+', ' ', str(value))
    time = source_datetime(metadata['source_time']).strftime('%Y/%m/%d %H:%M')
    imported = source_datetime(record['imported_at']).strftime('%Y/%m/%d %H:%M')
    lines = ['## 柒、出動救災人員及裝備情形', '（資料來源：EMIC A3a 出動救災人員及裝備通報表）', '',
             f"(一)來源事件：{safe(metadata['source_event'])}；來源報別：{safe(metadata['report_no'])}；{safe(metadata.get('source_time_label', '來源時間'))}：{time}（臺北時間）。",
             f'(二)匯入時間：{imported}（臺北時間）；本次採用人工選定的已保存檔案，未重新查詢 EMIC。來源報別與本系統報次分開記錄。', '',
             *_pipe_table(HEADERS, cells), '',
             '(三)未提供表示原檔空白、缺欄或缺鄉鎮，不代表零；合計保留原檔數值，不與其他來源或不同報別相加。']
    if any(origin == 'operator_entered' for origin in record['metadata_origins'].values()):
        lines.append('(四)部分來源識別資訊由匯入者依 EMIC 補登，審核狀態由匯入者確認。')
    else:
        lines.append('(四)審核狀態由匯入者確認。')
    lines.extend('提醒：' + safe(warning) for warning in record['warnings'])
    return '\n'.join(lines) + '\n'
