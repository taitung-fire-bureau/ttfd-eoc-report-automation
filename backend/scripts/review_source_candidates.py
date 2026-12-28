"""Authenticated API bridge; reads a saved snapshot and does not mutate review state."""
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.utils.public_errors import UserFacingError, public_error
from backend.services.source_review_candidates import review_assessment
from backend.services.chapter_support import chapter_support


def inspect_saved(run_id, body, db):
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        rows = conn.execute('SELECT payload,payload_hash FROM revision_contexts WHERE run_id=?', (run_id,)).fetchall()
    if len(rows) != 1:
        raise UserFacingError('本版沒有唯一可讀取的來源快照，無法檢查。')
    payload, digest = rows[0]
    if hashlib.sha256(payload.encode()).hexdigest() != digest:
        raise UserFacingError('來源快照完整性檢查未通過，無法檢查。')
    state = json.loads(payload)
    saved = (state.get('draft_report') or {}).get('body')
    if not saved or saved != body:
        raise UserFacingError('目前卷宗正文與保存快照不一致，請確認審核版本。')
    return {'runId': run_id, 'snapshotHash': digest, **review_assessment(state),
            'chapterSupport': chapter_support(state)}


if __name__ == '__main__':
    try:
        request = json.loads(sys.stdin.buffer.read().decode('utf-8'))
        result = inspect_saved(request['runId'], request['body'], ROOT / 'data' / 'eoc.sqlite')
        output = {'success': True, **result}
    except ValueError as error:
        output = {'success': False, **public_error(error)}
    except Exception as error:
        output = {'success': False, **public_error(error)}
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode('utf-8'))
