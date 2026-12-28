"""Offline, bounded review hints. These are questions, never factual verdicts."""
import re
from backend.services.traffic_source import transport_sections
from backend.services.water_period import consistent_daily_total, cumulative_households


def review_assessment(state):
    body_lines = (state.get("draft_report", {}).get("body") or "").splitlines()
    findings = []
    coverage = {key: {'rule': key, 'label': label, 'checked': 0, 'undetermined': 0, 'limits': limits}
                for key, label, limits in (
                    ('route_heading', '航線名稱', '僅比對綠島／蘭嶼標題與可辨識的航線端點，未涵蓋所有航線寫法。'),
                    ('multiple_dates', '交通日期', '僅檢查可分段運具中的「月／日中文字」日期，例如9月16日；不判定日期是否正確。'),
                    ('water_count', '供水統計期間', '需有同單位結構戶數與明示「曾經停水…戶」；不判斷去重用戶或當日／累計範圍。'))}
    for evidence in state.get("raw_evidence") or []:
        content = evidence.get("content") or {}
        if not isinstance(content, dict):
            continue
        raw = content.get("content") or ""

        def add(kind, quote, question):
            start = raw.index(quote)
            # Only the report's spelling/whitespace presentation differences; never change routes/dates.
            normalized = " ".join(quote.split()).replace("台東", "臺東")
            locations = [i for i, line in enumerate(body_lines, 1)
                         if normalized and normalized in " ".join(line.split()).replace("台東", "臺東")]
            findings.append({"kind": kind, "status": "待人工確認，非錯誤判定",
                "evidence_id": evidence.get("evidence_id"), "department": content.get("department"),
                "observation_time": evidence.get("observation_time") or content.get("timestamp"),
                "source": evidence.get("source"), "source_range": [start, start + len(quote)],
                "quote": quote, "report_lines": locations,
                "report_location_note": "引文可定位（僅統一台東／臺東字形及空白）" if locations else "未在本版正文找到完整引文，請先查看來源",
                "question": question})

        if content.get('category') == '維生管線(自來水)':
            counts = cumulative_households(raw)
            compared = False
            for index, row in enumerate(state.get('water_facility') or []):
                unit = str(row.get('單位別') or '').strip()
                value = str(row.get('影響戶數') or '').replace(',', '').strip()
                if not unit or unit != str(content.get('department') or '').strip() or not value.isdigit():
                    continue
                if counts:
                    compared = True
                if counts and any(number != int(value) for number in counts):
                    arithmetic = consistent_daily_total(raw)
                    explanation = (f"文字已列每日數字加總一致：{'＋'.join(format(n, ',') for n in arithmetic['values'])}＝{arithmetic['total']:,} 戶，不是加總錯誤；但不代表用戶未重複，也不證明統計期間完整。" if arithmetic else '不同期間的數字不能直接判定為錯誤。')
                    source = (state.get('_value_source_registry') or {}).get(f'water_facility|{index}|影響戶數') or {}
                    add('water_count', raw,
                        f"{explanation}供水結構表填報影響 {value} 戶，文字通報列出累計曾經停水 {'、'.join(map(str, counts))} 戶。結構表未在本報明示採當日或累計；請確認其統計期間及涵蓋範圍，不要求修改正確的每日加總。來源更新時間不等於統計期間；保留兩邊原值。")
                    findings[-1]['structured_source'] = {**source, 'value': value, 'unit': unit}
                    break
            coverage['water_count']['checked' if compared else 'undetermined'] += 1
            continue
        if content.get('category') != '交通運輸(鐵路、公車、船班、航空)':
            continue

        # Only explicit island headings and explicit endpoint pairs; not a general geography classifier.
        route_matches = list(re.finditer(r"(?m)^.*?(?P<island>綠島|蘭嶼)航線[：:](?P<body>[^\n]+)", raw))
        if not route_matches:
            coverage['route_heading']['undetermined'] += 1
        for match in route_matches:
            island = match.group("island")
            pairs = re.findall(r"(台東|臺東|綠島|蘭嶼)\s*(?:⇄|↔|－|-|至)\s*(台東|臺東|綠島|蘭嶼)", match.group("body"))
            coverage['route_heading']['checked' if pairs else 'undetermined'] += 1
            if pairs and all(island not in pair for pair in pairs):
                context = '來源已提到替代或轉乘安排，可能是合理說明。' if re.search(r'替代|轉乘|接駁', match.group('body')) else ''
                add("route_heading", match.group(),
                    f"{context}標題為「{island}航線」，內文航線端點未包含{island}。請向填報單位確認是否為替代航線、說明其他航線，或文字誤植；勿直接猜改。")
        sections = transport_sections(raw)
        if not sections:
            coverage['multiple_dates']['undetermined'] += 1
        for mode, excerpt in sections:
            dates = list(dict.fromkeys(re.findall(r"\d{1,2}月\d{1,2}日", excerpt)))
            coverage['multiple_dates']['checked' if dates else 'undetermined'] += 1
            if len(dates) > 1:
                context = '來源已提到歷史或分日安排，可能是合理說明。' if re.search(r'歷史|回顧|分日|恢復|復駛|另於', excerpt) else ''
                add("multiple_dates", excerpt,
                    f"{context}同一{mode}段落出現{'、'.join(dates)}。請確認是歷史回顧、分日安排，還是未更新的日期；多個日期本身不代表錯誤。")
    for item in coverage.values():
        item['finding_count'] = sum(finding['kind'] == item['rule'] for finding in findings)
        item['status'] = ('partial' if item['undetermined'] and item['checked'] else
                          'undetermined' if item['undetermined'] else
                          'checked' if item['checked'] else 'no_data')
    return {'findings': findings, 'coverage': list(coverage.values())}


def review_candidates(state):
    return review_assessment(state)['findings']
