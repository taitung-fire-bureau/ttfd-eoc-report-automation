"""Read public Taipower snapshots for the layout draft, never publish or compare reports."""
from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE = "https://service.taipower.com.tw/psvs1/"
URLS = {
    "county": BASE + "nj_psvs_attr/RangeInfo/Country",
    "version": BASE + "nj_psvs_attr/RangeInfo/typhoonVer",
    "event": BASE + "data/title.json",
    "villages": "https://service.taipower.com.tw/data/opendata/apply/file/d006012/001.xml",
}
TAIPEI = timezone(timedelta(hours=8))
REQUEST_TIMEOUT_SECONDS = 10
MAX_REQUEST_ATTEMPTS = 2
FETCH_BUDGET_SECONDS = 60


def _get(url: str, *, timeout=REQUEST_TIMEOUT_SECONDS) -> bytes:
    with urlopen(Request(url, headers={"User-Agent": "TTFD-EOC-LayoutPreview/1.0"}), timeout=timeout) as response:
        body = response.read(5_000_001)
    if len(body) > 5_000_000:
        raise ValueError("資料超過大小上限")
    return body


def _retryable(exc):
    if isinstance(exc, HTTPError):
        return exc.code in {408, 429, 500, 502, 503, 504}
    if isinstance(exc, URLError):
        return isinstance(exc.reason, (TimeoutError, ConnectionError))
    return isinstance(exc, (TimeoutError, ConnectionError))


def _request_label(name):
    return {'county': '縣市停電戶數', 'version': '戶數統計時間', 'version_after': '戶數版本確認',
            'event': '事件名稱', 'towns': '鄉鎮停電戶數', 'villages': '村里預計修復時間'}.get(
                name, name.replace('villages:', '') + '村里停電戶數')


def _failure_reason(meta):
    if meta.get('error_type') == 'TimeoutError' or meta.get('reason_type') == 'TimeoutError':
        return '連線逾時'
    if meta.get('http_status'):
        return f"伺服器回應 HTTP {meta['http_status']}"
    if meta.get('error_type') == 'InvalidSchema':
        return '回傳格式不符'
    return '連線或讀取失敗'


def _number(value):
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    return int(text) if re.fullmatch(r"\d{1,10}", text) else None


def _count_row(row: dict) -> dict:
    current, ever = _number(row.get("c0")), _number(row.get("c1"))
    return {"name": str(row.get("name") or "").strip(), "current": current, "ever": ever,
            "restored": ever - current if current is not None and ever is not None and ever >= current else None,
            "formula": "c1 - c0", "source_record": {k: row.get(k) for k in ("fcid", "gid", "name", "c0", "c1")}}


def parse_towns(payload, *, parent=None, limit=16) -> list[dict]:
    """Decode rangeFG children, using the same schema for towns and villages."""
    if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
        raise ValueError("行政區資料格式不符")
    if parent and any(str(payload[0].get(key)) != str(parent.get(key)) for key in ("gid", "fcid", "name")):
        raise ValueError("行政區回應與查詢地點不符")
    info = payload[0].get("info")
    if not info or info == "null":
        return []
    if not isinstance(info, str):
        raise ValueError("鄉鎮明細格式不符")
    rows = []
    for item in info.split(","):
        parts = [part.strip() for part in item.split(":")]
        if len(parts) != 5 or not parts[0]:
            raise ValueError("鄉鎮明細格式變動")
        rows.append(_count_row(dict(zip(("name", "fcid", "gid", "c0", "c1"), parts))))
    if len(rows) > limit or len({r["name"] for r in rows}) != len(rows):
        raise ValueError("行政區明細數量或識別不符")
    return rows


def parse_villages(body: bytes) -> list[dict]:
    # No external entity/DTD processing; accept namespaced and unnamespaced KML.
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("不支援的 XML 宣告")
    root = ET.fromstring(body)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    if root.tag != "kml":
        raise ValueError("XML 根節點不符")
    rows = []
    for index, placemark in enumerate(root.findall(".//Placemark")):
        fields = {node.get("name"): node.text for node in placemark.findall(".//SimpleData")}
        area = str(fields.get("行政區") or "").strip()
        if not area.startswith(("臺東縣", "台東縣")):
            continue
        rows.append({"town": area[3:].strip(), "village": str(fields.get("停電區域") or "未提供").strip(),
                     "source_record_id": f"Placemark[{index}]",
                     "affected": _number(fields.get("影響戶數")),
                     "repair_estimate": fields.get("預計修復時間") or "未提供",
                     "source_time": fields.get("資料更新時間") or "未提供"})
    return rows


def _confirmed_village_name(row: dict) -> dict:
    """Apply only the place-name correction confirmed by the user on 2026-10-24."""
    if (row['town'], row['village']) != ('綠島鄉', '公?村'):
        return row
    return {**row, 'village': '公館村', 'village_name_correction': {
        'original': '公?村', 'corrected': '公館村', 'town': '綠島鄉',
        'basis': '使用者確認', 'confirmed_on': '2026-10-24',
    }}


def merge_villages(counts: list[dict], estimates: list[dict]) -> list[dict]:
    """Attach XML estimates only to a unique, confirmed town/village pair.

    XML affected households never substitute for JSON current/ever counts.
    Apply the explicitly confirmed village alias before unique matching; preserve
    original inputs and the correction record. Other damaged names stay unknown.
    """
    counts = [_confirmed_village_name(row) for row in counts]
    estimates = [_confirmed_village_name(row) for row in estimates]
    count_places = Counter((row['town'], row['village']) for row in counts)
    by_place = {}
    for row in estimates:
        by_place.setdefault((row['town'], row['village']), []).append(row)
    result, places = [], set()
    for row in counts:
        key = (row['town'], row['village'])
        places.add(key)
        candidates = by_place.get(key, [])
        valid_place = all(part and part != '未提供' and not any(c in part for c in ('?', '\ufffd')) for part in key)
        match = candidates[0] if len(candidates) == 1 and count_places[key] == 1 and valid_place else None
        corrected = bool(match and (row.get('village_name_correction') or match.get('village_name_correction')))
        result.append({**row, "repair_match": "confirmed_alias" if corrected else "exact" if match else "ambiguous" if candidates else "missing",
                       "repair_estimate": match['repair_estimate'] if match else None,
                       "repair_source": match})
    for key, candidates in by_place.items():
        if key not in places:
            for row in candidates:
                result.append({"town": row['town'], "village": row['village'],
                               **({'village_name_correction': row['village_name_correction']}
                                  if row.get('village_name_correction') else {}),
                               "current": None, "ever": None, "restored": None,
                               "repair_estimate": row['repair_estimate'], "repair_source": row,
                               "repair_match": "xml_only"})
    return result


def fetch_outages(fetcher=None) -> dict:
    deadline = time.monotonic() + FETCH_BUDGET_SECONDS
    snapshot = {"source_system": "TAIPOWER_PUBLIC", "fetched_at": datetime.now(TAIPEI).isoformat(),
                "event_name": "未取得", "source_time": "未取得", "county": None,
                "towns": [], "villages": [], "village_counts": [], "repair_estimates": [],
                "requests": [], "warnings": [],
                "usage": "layout_preview_only", "comparison_performed": False}

    def request(name, url):
        attempts = []
        for number in range(1, MAX_REQUEST_ATTEMPTS + 1):
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Taipower request budget exhausted')
                body = fetcher(url) if fetcher else _get(url, timeout=min(REQUEST_TIMEOUT_SECONDS, remaining))
                attempts.append({'number': number, 'ok': True})
                return name, body, {"name": name, "url": url, "ok": True, 'attempts': attempts,
                                    "sha256": hashlib.sha256(body).hexdigest()}
            except Exception as exc:
                failure = {'number': number, 'ok': False, 'error_type': type(exc).__name__}
                if isinstance(exc, HTTPError):
                    failure['http_status'] = exc.code
                elif isinstance(exc, URLError):
                    failure['reason_type'] = type(exc.reason).__name__
                attempts.append(failure)
                if not _retryable(exc) or time.monotonic() >= deadline:
                    break
        return name, None, {"name": name, "url": url, **failure, 'attempts': attempts}

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda item: request(*item), URLS.items()))
    parsed = {}
    for name, body, meta in responses:
        snapshot["requests"].append(meta)
        if body is None:
            retried = '，重試後仍未取得' if len(meta['attempts']) > 1 else '，未取得資料'
            snapshot["warnings"].append(f"台電{_request_label(name)}{_failure_reason(meta)}{retried}；未以 0 代替。")
            continue
        try:
            parsed[name] = parse_villages(body) if name == "villages" else json.loads(body)
        except (ValueError, TypeError, ET.ParseError):
            meta["ok"] = False
            meta["error_type"] = "InvalidSchema"
            snapshot["warnings"].append(f"台電{_request_label(name)}資料格式不符，未採用。")

    event = parsed.get("event")
    if isinstance(event, dict) and isinstance(event.get("name"), str):
        snapshot["event_name"] = event["name"]
    version = parsed.get("version")
    if isinstance(version, list) and version and isinstance(version[0], dict):
        dts = str(version[0].get("dts") or "")
        try:
            snapshot["source_time"] = datetime.strptime(dts, "%Y%m%d.%H%M").replace(tzinfo=TAIPEI).isoformat()
        except ValueError:
            snapshot["warnings"].append("網頁資料時間無法辨識。")
        snapshot["version_raw"] = dts

    county_rows = parsed.get("county")
    candidates = [r for r in county_rows if isinstance(r, dict) and r.get("name") in ("臺東縣", "台東縣")] if isinstance(county_rows, list) else []
    if len(candidates) == 1:
        county = candidates[0]
        snapshot["county"] = _count_row(county)
        if all(_number(county.get(key)) is not None for key in ("gid", "fcid")):
            url = BASE + "nj_psvs_attr/RangeInfo/rangeFG?" + urlencode({key: county[key] for key in ("gid", "fcid")})
            _, body, meta = request("towns", url)
            snapshot["requests"].append(meta)
            try:
                snapshot["towns"] = parse_towns(json.loads(body), parent=county) if body else []
            except (ValueError, TypeError):
                meta["ok"] = False
                meta["error_type"] = "InvalidSchema"
            if not snapshot["towns"]:
                snapshot["warnings"].append("鄉鎮明細未取得；未列出的地區不代表停電數為 0。")
    else:
        snapshot["warnings"].append("未取得唯一的臺東縣統計，不能判定全縣停電戶數。")
    town_requests = []
    for town in snapshot['towns']:
        record = town['source_record']
        if all(_number(record.get(key)) is not None for key in ('gid', 'fcid')):
            url = BASE + "nj_psvs_attr/RangeInfo/rangeFG?" + urlencode({key: record[key] for key in ('gid', 'fcid')})
            town_requests.append((town, url))
        else:
            snapshot['warnings'].append(f"{town['name']}村里識別碼無效，戶數未取得。")
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda item: request('villages:' + item[0]['name'], item[1]), town_requests))
    for (town, _), (name, body, meta) in zip(town_requests, responses):
        snapshot['requests'].append(meta)
        try:
            children = parse_towns(json.loads(body), parent=town['source_record'], limit=500) if body else []
        except (ValueError, TypeError):
            children = []
            meta.update(ok=False, error_type='InvalidSchema')
        snapshot['village_counts'].extend({**row, 'town': town['name'], 'village': row['name'],
                                          'count_source_request': name, 'count_source_time': snapshot['source_time']}
                                         for row in children)
        if not children:
            snapshot['warnings'].append(f"{town['name']}村里戶數未取得；空明細不代表停電為 0。")
    snapshot['repair_estimates'] = parsed.get('villages') or []
    snapshot['villages'] = merge_villages(snapshot['village_counts'], snapshot['repair_estimates'])
    if not snapshot['village_counts']:
        snapshot['warnings'].append('村里目前／曾經停電戶數未取得；未以 XML 影響戶數代替。')
    if not snapshot['repair_estimates']:
        snapshot['warnings'].append('村里預計修復資料未取得。')
    if any(r['repair_match'] in ('ambiguous', 'xml_only') for r in snapshot['villages']):
        snapshot['warnings'].append('部分 XML 地點無法唯一對應村里戶數，未合併；僅有 XML 的地點另列，三項戶數標為未提供。')
    if any("?" in r["village"] or '\ufffd' in r['village'] for r in snapshot["villages"]):
        snapshot["warnings"].append("部分村里名稱有缺字，已保留原文，待確認。")
    count_rows = ([snapshot['county']] if snapshot['county'] else []) + snapshot['towns'] + snapshot['village_counts']
    if any(row[key] is None for row in count_rows for key in ('current', 'ever', 'restored')):
        snapshot['warnings'].append('部分停電戶數有空值或數值矛盾，相關值標為未提供。')
    # rangeFG is a live service; detect version rollover during the multi-request read.
    if snapshot.get('version_raw'):
        _, body, meta = request('version_after', URLS['version'])
        snapshot['requests'].append(meta)
        if body is not None:
            try:
                snapshot['version_after_raw'] = json.loads(body)[0]['dts']
            except (ValueError, TypeError, KeyError, IndexError):
                meta.update(ok=False, error_type='InvalidSchema')
        snapshot['version_stable'] = (snapshot.get('version_after_raw') == snapshot['version_raw'])
        if not snapshot['version_stable']:
            snapshot['warnings'].append('擷取期間台電版本變動或無法確認，表列可能跨版本；請重新產生草稿。')
    return snapshot


def _cell(value) -> str:
    if value is None:
        return "未提供"
    return str(value).replace("|", "／").replace("\r", " ").replace("\n", " ").replace("<", "＜").replace(">", "＞")


def _table(headers, rows):
    return ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"] + [
        "| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows]


def _display_time(value):
    try:
        return datetime.fromisoformat(value).astimezone(TAIPEI).strftime("%Y/%m/%d %H:%M（臺北時間）")
    except (ValueError, TypeError):
        return _cell(value)


def outage_markdown(snapshot: dict) -> list[str]:
    from backend.services.report_composer import _int_to_cn

    lines = ["### 六、停電資訊（資料來源：台灣電力公司/天然災害停復電查詢）", "",
             f"台電資料事件：{_cell(snapshot.get('event_name'))}。擷取時間：{_display_time(snapshot.get('fetched_at'))}。",
             "本節使用擷取當時的台電公開資料，供版型調整；未與看板事件、其他來源或前報比對。", "",
             f"縣市及鄉鎮統計時間：{_display_time(snapshot.get('source_time'))}。單位：戶。", ""]
    count_rows = ([snapshot['county']] if snapshot.get('county') else []) + snapshot.get('towns', [])
    if count_rows:
        lines += _table(["行政區", "目前停電", "曾經停電", "已復電（推算）"],
                        [[r['name'], r['current'], r['ever'], r['restored']] for r in count_rows])
        lines += ["", "已復電＝同筆曾經停電－目前停電；縣級與鄉鎮列不可相加，未列地區不等於 0。", ""]
    else:
        failed = next((r for r in snapshot.get('requests', []) if r.get('name') == 'county' and not r.get('ok')), None)
        reason = f"台電停電戶數來源{_failure_reason(failed)}，" if failed else ''
        lines += [reason + "未取得臺東縣及鄉鎮停電統計，待確認；不代表停電戶數為 0。", ""]
    lines += ["村里停電與預計修復時間：", ""]
    villages = snapshot.get('villages', [])
    if villages:
        if not snapshot.get('village_counts'):
            lines += ['本次僅取得另一來源的村里修復時間；停電戶數未取得，三項戶數標示「未提供」，不是 0。', '']
        estimates = snapshot.get('repair_estimates', villages)  # older saved XML-only snapshots
        times = list(dict.fromkeys(str(r.get('source_time', '未提供')) for r in estimates))
        lines += [f"村里戶數統計時間：{_display_time(snapshot.get('source_time'))}（台電停電網頁）。",
                  "預計修復時間來源：台電「電力維生管線災情資訊」XML；資料更新時間：" +
                  ("、".join(_cell(t) for t in times) or "未取得") + "。", ""]
        lines += _table(["鄉鎮", "村里", "目前停電", "曾經停電", "已復電（推算）", "預計修復時間"],
                        [[r['town'], r['village'], r.get('current'), r.get('ever'), r.get('restored'),
                          '—' if r.get('current') == 0 else r.get('repair_estimate') or '待確認'] for r in villages])
        lines += ["", "村里已復電＝同筆曾經停電－目前停電。預計修復時間為台電提供，依鄉鎮及村里名稱唯一對應；各地時間不代表全縣復電時間。",
                  "目前停電為 0 的列，預計修復時間顯示「—」；戶數未取得不視為 0，時間未對應則顯示待確認。兩路資料可能有時間差。", ""]
    else:
        lines += ["未取得村里停電及預計修復資料，待確認。", ""]
    lines += ["資料提醒：" + _cell(warning) for warning in snapshot.get('warnings', [])]
    numbered = []
    item = 0
    for line in lines:
        if line and not line.startswith(("#", "|")):
            item += 1
            line = f"({_int_to_cn(item)}){line}"
        numbered.append(line)
    return numbered + [""]
