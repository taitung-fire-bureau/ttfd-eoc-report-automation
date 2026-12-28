import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('QA_RERANK', 'off')
from backend.services.qa.auto_collection import answer_auto
from backend.utils.public_errors import UserFacingError, public_error

if __name__ == '__main__':
    try:
        q = json.loads(sys.stdin.buffer.read().decode('utf-8')).get('question', '')
        if not isinstance(q, str) or not 1 <= len(q.strip()) <= 500:
            raise UserFacingError('問題須為 1 至 500 字')
        print(json.dumps(answer_auto(q.strip()), ensure_ascii=True))
    except Exception as error:
        print(json.dumps({'ok': False, **public_error(error)}, ensure_ascii=True))
        sys.exit(1)
