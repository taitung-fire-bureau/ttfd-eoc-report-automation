"""Offline full-scan candidate: bounded chunks and conservative quantity guards."""
import hashlib
import re
from collections import Counter
from decimal import Decimal

from backend.utils.public_errors import UserFacingError, public_reason
from backend.services.fact_coverage_review import SYSTEM, review_fact_coverage

VERSION = 'fact-coverage-full-scan-v3'
SEGMENT_SYSTEM = SYSTEM + '''
本次 report_lines 只是完整報告的一段；只判斷本段是否表達各項來源事實。
沒有提到該事實時是 missing，不是 uncertain；其他段落會另外檢核。
來源本身為「未知、尚未確認」而本段同樣表達未知狀態時，仍是 covered。
uncertain 僅指本段有相關文字但語意有歧義，必須引用造成歧義的本段行號。
通用交接程序、彙整說明不能支持任何具體機關災情。逐項核對 id 對應的來源原文，不按段落順序猜測 id。
'''
UNITS = {'名': 'person', '人': 'person', '員': 'person', '輛': 'vehicle',
         '台': 'machine', '臺': 'machine', '艘': 'vessel', '架': 'aircraft',
         '戶': 'household', '處': 'site', '座': 'structure', '件': 'case'}
QUANTITY = re.compile(r'(?<![\d.,])([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*(' + '|'.join(UNITS) + ')')


def quantities(text):
    return Counter((str(Decimal(n.replace(',', '')).normalize()), UNITS[u]) for n, u in QUANTITY.findall(text))


def chunks(body, max_lines=45, max_bytes=12000):
    """Keep every original line; oversized single lines fail rather than truncate."""
    batch, size, start = [], 0, 1
    for number, line in enumerate(body.splitlines(), 1):
        cost = len(line.encode('utf-8')) + 50
        if cost > max_bytes:
            raise UserFacingError('單行超過分段容量；未截斷資料')
        if batch and (len(batch) >= max_lines or size + cost > max_bytes):
            yield start, '\n'.join(batch) + '\n'
            batch, size, start = [], 0, number
        batch.append(line)
        size += cost
    if batch:
        yield start, '\n'.join(batch) + '\n'


def review_guarded_coverage(body, facts, *, caller):
    result = {'version': VERSION, 'status': 'unavailable', 'advisory_only': True,
              'score': None, 'facts': [], 'chunks': [], 'attempts': [],
              'body_sha256': hashlib.sha256(body.encode()).hexdigest()}
    try:
        parts = list(chunks(body))
        if not parts or len(parts) > 20:
            raise UserFacingError('報告為空或超過本次完整掃描上限；未提供部分評分')
        def scan(start, text, depth=0):
            if len(result['attempts']) >= 40:
                raise UserFacingError('已達40次呼叫上限；本次不給總分')
            review = review_fact_coverage(text, facts, caller=caller, evaluation_prompt=SEGMENT_SYSTEM)
            if review['status'] == 'completed' and any(
                    row['status'] == 'uncertain' and not row['citations'] for row in review['facts']):
                review.update(status='unavailable', score=None, reason='段落不確定判定未引用歧義位置')
            attempt = {'start_line': start, 'line_count': len(text.splitlines()), 'depth': depth, 'review': review}
            result['attempts'].append(attempt)
            if review['status'] != 'completed':
                lines = text.splitlines()
                if depth >= 1 or len(lines) < 2:
                    raise UserFacingError('段落重試後仍未完成有效檢核；本次不給總分')
                middle = len(lines) // 2
                scan(start, '\n'.join(lines[:middle]) + '\n', depth + 1)
                scan(start + middle, '\n'.join(lines[middle:]) + '\n', depth + 1)
                return
            result['chunks'].append(attempt)
        for start, text in parts:
            scan(start, text)
        merged = []
        for fact in facts:
            findings = []
            for part in result['chunks']:
                row = next(r for r in part['review']['facts'] if r['id'] == fact['id'])
                citations = [{**c, 'line': c['line'] + part['start_line'] - 1} for c in row['citations']]
                findings.append({**row, 'citations': citations})
            # Never let a matching passage hide a contradiction elsewhere.
            status = next(s for s in ('contradicted', 'uncertain', 'covered', 'missing')
                          if any(f['status'] == s for f in findings))
            relevant = [f for f in findings if f['status'] == status]
            citations = [c for f in relevant for c in f['citations']]
            guards = []
            expected = quantities(fact['text'])
            if status == 'covered' and expected:
                # Each occurrence must preserve the quantities, not merely one of several quotes.
                for cite in citations:
                    actual = quantities(cite['quote'])
                    expected_units = {unit for _, unit in expected}
                    comparable = Counter({pair: count for pair, count in actual.items() if pair[1] in expected_units})
                    # Extra quantities of another category do not invalidate this source fact.
                    # Multiple quantities in the same category remain ambiguous and require review.
                    if expected - comparable or comparable - expected:
                        guards.append({'code': 'quantity_or_unit_mismatch', 'line': cite['line'],
                                       'source': fact['text'], 'quote': cite['quote']})
                if guards:
                    status = 'uncertain'  # A mismatch needs review; do not invent a contradiction.
            merged.append({'id': fact['id'], 'status': status, 'citations': citations,
                           'reason': '；'.join(dict.fromkeys(f['reason'] for f in relevant)),
                           'guards': guards, 'chunk_findings': findings})
        counts = {s: sum(r['status'] == s for r in merged) for s in ('covered', 'missing', 'contradicted', 'uncertain')}
        result.update(status='completed', facts=merged, counts=counts, score=counts['covered']/len(facts),
                      scanned_lines=sum(len(text.splitlines()) for _, text in parts))
    except (ValueError, TypeError, KeyError, StopIteration) as exc:
        result['reason'] = public_reason(exc)
    return result
