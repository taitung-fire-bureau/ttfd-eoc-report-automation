"""Official WRA open data for Taitung river warning observations.

This is an observation/threshold table, not an official warning bulletin or a
historical reconstruction at the selected board report's cutoff.
"""
from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TAIPEI = timezone(timedelta(hours=8))
RESOURCE_IDS = {
    'observations': '73c4c3de-4045-4765-abeb-89f9f9cd5ff0',  # data.gov.tw/25768
    'stations': 'c4acc691-7416-40ca-9464-292c0c00da92',  # data.gov.tw/22227
}
MAX_AGE_MINUTES = 60  # Local draft policy, not a WRA timeliness guarantee.
PAGE_SIZE = 1000
MAX_PAGES = 3
HEADERS = ['河川名稱', '水位站', '水位(公尺)', '一級警戒', '二級警戒', '三級警戒', '狀態']
CATALOG_FIELDS = ('basinidentifier', 'observatoryidentifier', 'observatoryname', 'observationstatus',
                  'rivername', 'locationaddress', 'areacode', 'alertlevel1', 'alertlevel2', 'alertlevel3')
OBSERVATION_FIELDS = ('stationid', 'observatoryidentifier', 'datetime', 'waterlevel', 'checkresult', 'checkdesc')


def _get(url: str) -> bytes:
    with urlopen(Request(url, headers={'User-Agent': 'TTFD-EOC-LayoutPreview/1.0'}), timeout=10) as response:
        body = response.read(5_000_001)
    if len(body) > 5_000_000:
        raise ValueError('水利署資料超過大小上限')
    return body


def _number(value) -> str | None:
    text = str(value).strip()
    if not re.fullmatch(r'-?\d{1,5}(?:\.\d{1,10})?', text):
        return None
    value = Decimal(text)
    if value in (Decimal('-999'), Decimal('-9999')):
        return None
    return '0' if value == 0 else format(value.normalize(), 'f')


def _time(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt.replace(tzinfo=TAIPEI) if dt.tzinfo is None else dt.astimezone(TAIPEI)
    except (ValueError, TypeError):
        return None


def taitung_region(station: dict) -> str:
    """County code, or explicit county address when code absent; conflicts fail closed."""
    code = str(station.get('areacode') or '').strip()
    address = str(station.get('locationaddress') or '').strip().replace('台', '臺')
    local_code = bool(re.fullmatch(r'10014(?:0[1-9]|1[0-6])0', code))
    local_address = address.startswith('臺東縣')
    other_address = bool(re.match(r'^.{2,3}[縣市]', address)) and not local_address and not address.startswith('臺東市')
    if code:
        if local_code:
            return 'conflict' if other_address else 'taitung'
        return 'conflict' if local_address else 'other'
    return 'taitung' if local_address else 'unknown'


def local_catalog(stations: list[dict]) -> list[dict]:
    local_ids = {r.get('basinidentifier') for r in stations if taitung_region(r) in ('taitung', 'conflict')}
    return [{k: r.get(k) for k in CATALOG_FIELDS} for r in stations
            if r.get('basinidentifier') in local_ids]


def build_rows(stations: list[dict], observations: list[dict], now: datetime) -> list[dict]:
    rows = []
    # IDs are discovered on every request. Separate sensor IDs are never merged by name.
    station_ids = sorted({str(r['basinidentifier']) for r in stations if r.get('basinidentifier') and
                          taitung_region(r) in ('taitung', 'conflict') and r.get('observationstatus') != '已廢'})
    for station_id in station_ids:
        catalogs = [r for r in stations if r.get('basinidentifier') == station_id]
        readings = [r for r in observations if r.get('stationid') == station_id]
        catalog = catalogs[0] if len(catalogs) == 1 else None
        reading = readings[0] if len(readings) == 1 else None
        label = (catalog or {}).get('observatoryname') or station_id
        catalog_valid = bool(catalog and catalog.get('observationstatus') == '現存' and
                             catalog.get('observatoryname') and taitung_region(catalog) == 'taitung')
        levels = [_number(catalog.get(f'alertlevel{i}')) if catalog_valid else None for i in (1, 2, 3)]
        quality_ok = bool(reading and str(reading.get('checkresult')).lower() == 'true')
        water = _number(reading.get('waterlevel')) if reading and quality_ok else None
        observed_at = _time(reading.get('datetime')) if reading else None
        age = (now - observed_at).total_seconds() / 60 if observed_at else None
        status, reason = '待確認', ''
        if not readings:
            status, reason = '未提供', 'observation_missing'
        elif len(readings) != 1:
            reason = 'observation_ambiguous'
        elif not quality_ok or water is None:
            status, reason = '資料異常', 'observation_invalid'
        elif observed_at is None or age < -5:
            status, reason = '時間待確認', 'observation_time_invalid'
        elif age > MAX_AGE_MINUTES:
            status, reason = '資料過舊', 'observation_stale'
        elif not catalog_valid:
            status, reason = '測站待確認', 'catalog_unavailable_or_changed'
        elif levels[0] is None or levels[1] is None:
            status, reason = '警戒值不全', 'threshold_missing'
        elif (Decimal(levels[0]) <= Decimal(levels[1]) or
              (levels[2] is not None and Decimal(levels[1]) <= Decimal(levels[2]))):
            status, reason = '警戒值異常', 'threshold_order_invalid'
        elif catalog.get('alertlevel3') not in (None, '') and levels[2] is None:
            status, reason = '警戒值異常', 'threshold_invalid'
        else:
            status = '未達警戒'
            for i, threshold in enumerate(levels, 1):
                if threshold is not None and Decimal(water) >= Decimal(threshold):
                    status = f'達{("一", "二", "三")[i - 1]}級警戒'
                    break
        rows.append({
            'station_id': station_id, 'name': label, 'water_level': water,
            'region': taitung_region(catalog) if catalog else 'conflict',
            'alert_levels': levels, 'catalog_valid': catalog_valid,
            'observation_time': observed_at.isoformat() if observed_at else None,
            'age_minutes': round(age, 2) if age is not None else None,
            'status': status, 'unavailable_reason': reason,
            'status_method': 'raw_waterlevel >= alertlevel1, then alertlevel2, then alertlevel3',
            'station_records': [{k: r.get(k) for k in CATALOG_FIELDS} for r in catalogs],
            'observation_records': [{k: r.get(k) for k in OBSERVATION_FIELDS} for r in readings],
        })
    return rows


def warning_rows(rows: list[dict]) -> list[dict]:
    severity = {'達一級警戒': 1, '達二級警戒': 2, '達三級警戒': 3}
    return sorted((r for r in rows if not r.get('unavailable_reason') and r.get('status') in severity),
                  key=lambda r: (severity[r['status']], r['station_id']))


def display_rows(rows: list[dict]) -> list[dict]:
    """Show all acquired stations: valid warnings, normal readings, then unknowns."""
    order = {'達一級警戒': 1, '達二級警戒': 2, '達三級警戒': 3, '未達警戒': 4}
    return sorted(rows, key=lambda r: (
        5 if r.get('unavailable_reason') else order.get(r.get('status'), 5), r['station_id']))


def warning_summary(rows: list[dict], scope_complete=False) -> str:
    hits = warning_rows(rows)
    valid = [r for r in rows if not r.get('unavailable_reason')]
    missing = len(rows) - len(valid)
    summary = '、'.join(r['name'] + r['status'] for r in hits) if hits else (
        '已取得的有效觀測未見達警戒測站' if valid else '未取得可判讀的河川水位，待確認')
    if missing:
        summary += f'；另 {missing} 站資料不足或過期，無法判定'
    if not scope_complete:
        summary += '；目前測站名單未完整取得，涵蓋範圍待確認'
    return summary


def fetch_river_levels(fetcher=None, *, now: datetime | None = None) -> dict:
    fetcher = fetcher or _get
    now = now or datetime.now(TAIPEI)
    if now.tzinfo is None:
        raise ValueError('擷取時間須含時區')
    requests, warnings = [], []

    def collect(kind):
        records, evidence, hashes = [], [], set()
        try:
            for page in range(1, MAX_PAGES + 1):
                url = 'https://opendata.wra.gov.tw/api/v2/' + RESOURCE_IDS[kind] + '?' + urlencode(
                    {'format': 'JSON', 'sort': '_importdate asc', 'size': PAGE_SIZE, 'page': page})
                meta = {'name': kind, 'url': url, 'page': page, 'ok': False}
                evidence.append(meta)
                body = fetcher(url)
                digest = hashlib.sha256(body).hexdigest()
                meta['sha256'] = digest
                payload = json.loads(body)
                if not isinstance(payload, list) or any(not isinstance(r, dict) for r in payload):
                    raise ValueError('水利署資料格式不符')
                if digest in hashes or len(payload) > PAGE_SIZE:
                    raise ValueError('水利署分頁回應不符')
                hashes.add(digest)
                meta.update(ok=True, count=len(payload))
                records.extend(payload)
                if len(payload) < PAGE_SIZE:
                    return records, evidence, None
            raise ValueError('水利署分頁超過上限，未採用不完整資料')
        except Exception as exc:
            evidence[-1].update(ok=False, error_type=type(exc).__name__)
            return [], evidence, f'水利署{kind}資料未完整取得；相關欄位待確認，未以 0 代替。'

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(collect, RESOURCE_IDS))
    inputs = {}
    for kind, (records, evidence, warning) in zip(RESOURCE_IDS, results):
        inputs[kind] = records
        requests.extend(evidence)
        if warning:
            warnings.append(warning)
    rows = build_rows(inputs['stations'], inputs['observations'], now)
    if any(row['unavailable_reason'] for row in rows):
        warnings.append('部分河川測站缺值、異常或資料過舊；請依狀態及各站觀測時間確認，未判作未達警戒。')
    return {'source_system': 'WRA_OPEN_DATA', 'fetched_at': now.isoformat(), 'rows': rows,
            'catalog_records': local_catalog(inputs['stations']),
            'catalog_complete': bool(inputs['stations']) and all(e['ok'] for e in results[1][1]),
            'requests': requests, 'warnings': warnings, 'max_age_minutes': MAX_AGE_MINUTES,
            'usage': 'layout_preview_only', 'official_warning_bulletin': False,
            'selection': 'taitung_active_stations',
            'join': 'observations.stationid = stations.basinidentifier'}


def _river_name(row: dict) -> str | None:
    """Read the selected station's raw catalog, including older saved snapshots."""
    records = row.get('station_records') or []
    if len(records) != 1 or records[0].get('basinidentifier') != row.get('station_id'):
        return None
    name = records[0].get('rivername')
    return (name.strip() or None) if isinstance(name, str) else None


def river_markdown(snapshot: dict) -> list[str]:
    from backend.services.taipower_outages import _cell, _display_time, _table

    all_rows = snapshot.get('rows', [])
    rows = display_rows(all_rows)
    lines = ['### 三、河川水位（資料來源：水利署第八河川分署、建設處／經濟部水利署即時水位）', '',
             '(一)列出本次取得的臺東測站，依一級、二級、三級警戒、未達警戒、無法判定排序，同類依站碼；缺值或過期者保留站名，不當成未達警戒。名單依官方站況動態選取，不以不同測站的水位高程排名。非本報截止時刻或事件期間最高水位。',
             f"(二)擷取時間：{_display_time(snapshot.get('fetched_at'))}。水位及各級警戒值單位均為公尺。", '']
    table_rows = []
    for row in rows:
        catalog_usable = row['catalog_valid'] and row.get('unavailable_reason') != 'catalog_unavailable_or_changed'
        levels = [level if level is not None else '—' for level in row['alert_levels']] if catalog_usable else ['未提供'] * 3
        table_rows.append([_river_name(row), row['name'], None if row.get('unavailable_reason') else row['water_level'],
                           *levels, row['status']])
    lines += _table(HEADERS, table_rows or [['未提供', '未取得測站名單', '未提供', '未提供', '未提供', '未提供', '無法判定']])
    lines += ['', warning_summary(all_rows, snapshot.get('catalog_complete', False)) + '。']
    times = {}
    for row in rows:
        times.setdefault(None if row.get('unavailable_reason') else row.get('observation_time'), []).append(row['name'])
    lines += ['', '(三)觀測時間（臺北時間）：' + '；'.join(
        f"{_display_time(time) if time else '無有效觀測'}：{'、'.join(names)}" for time, names in times.items()) + '。'
        if rows else '(三)未取得測站名單，觀測時間待確認。',
        '(四)「—」表示來源未提供該級警戒值，不是 0。狀態依原始水位與各級警戒值判讀，達多級時列最高警戒等級；不等同官方警戒發布。',
        f"(五)觀測距擷取超過 {snapshot.get('max_age_minutes', MAX_AGE_MINUTES)} 分鐘標為資料過舊，不判為未達警戒；此為本草稿的時效規則。", '']
    if snapshot.get('warnings'):
        lines += ['(六)資料提醒：' + ' '.join(_cell(w) for w in snapshot['warnings']), '']
    return lines
