import hashlib
import json
import sqlite3

import pytest

from backend.scripts.review_source_candidates import inspect_saved


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / 'snapshot.sqlite'
    payload = json.dumps({'draft_report': {'body': 'saved report'}})
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE revision_contexts (run_id TEXT, payload TEXT, payload_hash TEXT)')
        conn.execute('INSERT INTO revision_contexts VALUES (?, ?, ?)',
                     ('RUN-1', payload, hashlib.sha256(payload.encode()).hexdigest()))
    return path


def test_saved_body_matches(snapshot):
    assert inspect_saved('RUN-1', 'saved report', snapshot)['findings'] == []


def test_missing_snapshot_is_not_empty_success(snapshot):
    with pytest.raises(ValueError, match='來源快照'):
        inspect_saved('missing', 'saved report', snapshot)


def test_other_version_body_rejected(snapshot):
    with pytest.raises(ValueError, match='正文與保存快照不一致'):
        inspect_saved('RUN-1', 'different report', snapshot)


def test_tampered_snapshot_rejected(snapshot):
    with sqlite3.connect(snapshot) as conn:
        conn.execute("UPDATE revision_contexts SET payload_hash='invalid'")
    with pytest.raises(ValueError, match='完整性'):
        inspect_saved('RUN-1', 'saved report', snapshot)


def test_chapter_alignment_is_version_bound_and_read_only(snapshot):
    original = '## 交通\n觀光發展處：今日全日停駛，影響12人。'
    revised = original.replace('12人', '13人')
    for run, body in [('RUN-2', original), ('REV-2', revised)]:
        payload = json.dumps({'draft_report': {'body': body}, 'raw_evidence': [{
            'evidence_id': 'E1', 'content': {'department': '觀光發展處',
                                            'content': '今日全日停駛，影響12人。'}}]})
        with sqlite3.connect(snapshot) as conn:
            conn.execute('INSERT INTO revision_contexts VALUES (?, ?, ?)',
                         (run, payload, hashlib.sha256(payload.encode()).hexdigest()))
    before = snapshot.read_bytes()
    assert inspect_saved('RUN-2', original, snapshot)['chapterSupport']['counts'] == {'narrative_match': 1}
    assert inspect_saved('REV-2', revised, snapshot)['chapterSupport']['counts'] == {'unmatched': 1}
    assert snapshot.read_bytes() == before
