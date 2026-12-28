"""Server-owned, draft-bound confirmations for old disaster reports."""
import json

from backend.services import approved_artifacts
from backend.services.draft_manifest import DraftMismatch


def assert_confirmed(conn, run_id, content, notes):
    rows = conn.execute(
        "SELECT content_sha256, warnings FROM draft_freshness_reviews WHERE run_id=?",
        (run_id,),
    ).fetchall()
    digest = approved_artifacts.content_sha256(content) if content is not None else None
    warnings = [w for row in rows if digest is None or row["content_sha256"] == digest
                for w in json.loads(row["warnings"])]
    if warnings and not (isinstance(notes, str) and notes.strip().startswith("已查證")
                         and len(notes.strip()) > 3):
        raise DraftMismatch("STALE_DISASTER_UNCONFIRMED",
                            "本報有災情時效警示。請查證各項現況，在審核備註以「已查證」開頭，"
                            "填寫查證方式與確認結果；資料有變動請回來源訂正後重產。")
    return warnings
