import hashlib
import json
from backend.scripts.audit_rule_coverage import evaluate_snapshot


def evaluate(state, run='test'):
    payload = json.dumps(state, ensure_ascii=False)
    return evaluate_snapshot(run, payload, hashlib.sha256(payload.encode()).hexdigest())


def test_repeated_run_and_fetch_time_do_not_fake_diversity():
    content = {'category': '維生管線(自來水)', 'department': '測試單位', 'content': '曾經停水100戶。'}
    first = evaluate({'event_name': '演練', 'raw_evidence': [{'evidence_id': 'E1', 'content': content}]})
    second = evaluate({'event_name': '演練', 'raw_evidence': [{'evidence_id': 'E2', 'fetched_at': 'later', 'content': content}]}, 'second')
    assert first['input_fingerprint'] == second['input_fingerprint']
    different = evaluate({'raw_evidence': [{'content': {**content, 'content': '曾經停水200戶。'}}]})
    assert different['input_fingerprint'] != first['input_fingerprint']


def test_invalid_snapshot_and_missing_input_are_not_passed():
    assert evaluate_snapshot('run', '{}', 'invalid')['status'] == 'invalid_snapshot'
    result = evaluate({})
    assert result['event_name'] == '未標示'
    assert all(item['status'] == 'no_data' for item in result['coverage'])
