"""Read-only coverage audit; repeated runs are not independent disaster events."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3

from backend.services.source_review_candidates import review_assessment


def evaluate_snapshot(run, payload, digest):
    if hashlib.sha256(payload.encode()).hexdigest() != digest:
        return {'run_id': run, 'status': 'invalid_snapshot'}
    state = json.loads(payload)
    relevant = []
    for evidence in state.get('raw_evidence') or []:
        content = evidence.get('content') or {}
        if isinstance(content, dict) and content.get('category') in ('交通運輸(鐵路、公車、船班、航空)', '維生管線(自來水)'):
            relevant.append({key: content.get(key) for key in ('category', 'department', 'content')})
    # Keep content and structural values; omit fetch times and generated IDs.
    fingerprint = hashlib.sha256(json.dumps({
        'evidence': sorted(relevant, key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False)),
        'water': state.get('water_facility') or [],
    }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    result = review_assessment(state)
    return {'run_id': run, 'status': 'evaluated', 'event_name': state.get('event_name') or '未標示',
            'input_fingerprint': fingerprint, 'relevant_records': len(relevant),
            'findings': dict(Counter(item['kind'] for item in result['findings'])),
            'coverage': result['coverage']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default='data/eoc.sqlite')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    with sqlite3.connect(Path(args.db).resolve().as_uri() + '?mode=ro', uri=True) as conn:
        rows = conn.execute('SELECT run_id,payload,payload_hash FROM revision_contexts ORDER BY created_at').fetchall()
    results = [evaluate_snapshot(*row) for row in rows]
    valid = [item for item in results if item['status'] == 'evaluated']
    events = sorted({item['event_name'] for item in valid if item['event_name'] != '未標示'})
    distinct = {}
    for item in valid:
        distinct.setdefault(item['input_fingerprint'], item)
    statuses = {rule: dict(Counter(next(row['status'] for row in item['coverage'] if row['rule'] == rule)
                                 for item in distinct.values())) for rule in ('route_heading', 'multiple_dates', 'water_count')}
    output = {'snapshot_count': len(rows), 'invalid_snapshot_count': len(rows) - len(valid),
              'named_events': events, 'unique_rule_input_groups': len(distinct),
              'unnamed_snapshot_count': sum(item['event_name'] == '未標示' for item in valid),
              'coverage_by_unique_group': statuses,
              'limitation': '統計是有限規則涵蓋範圍，不是正確率；同事件多次產報及未標示事件不算獨立災害驗證。',
              'results': results}
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in output.items() if key != 'results'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
