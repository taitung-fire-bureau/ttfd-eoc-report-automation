"""Separate EOC fallback; never overwrites or loads the production EMIC KB."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('QA_RERANK', 'off')
from backend.services.qa.eoc_collection import answer_eoc
from backend.utils.public_errors import UserFacingError, public_error


def main():
    try:
        request = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')
        question = request.get('question', '')
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
            raise UserFacingError('問題須為 1 至 500 字')
        print(json.dumps(answer_eoc(question.strip()), ensure_ascii=True))
        return 0
    except Exception as error:
        print(json.dumps({'ok': False, **public_error(error)}, ensure_ascii=True))
        return 1


if __name__ == '__main__':
    sys.exit(main())
