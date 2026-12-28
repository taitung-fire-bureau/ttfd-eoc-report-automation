"""Private stdin bridge. The API supplies the saved proposal, never browser evidence."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("OLLAMA_MODEL", "gemma4:12b")

from backend.utils.public_errors import public_error
from backend.services.revision_validation import revalidate

if __name__ == "__main__":
    from backend.utils.logging_config import configure_logging
    configure_logging()
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        result = revalidate(payload["runId"], payload["revision"], payload["original"], payload["actor"],
                            previous_chapter_review=payload.get("previousChapterReview"))
        output = {"success": True, "result": result}
    except Exception as exc:
        output = {"success": False, **public_error(exc)}
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8"))
