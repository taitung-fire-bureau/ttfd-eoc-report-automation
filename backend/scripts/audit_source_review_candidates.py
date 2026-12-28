"""Read a saved source snapshot; write a local review checklist without updating A6."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from backend.services.source_review_candidates import review_candidates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--db', default='data/eoc.sqlite')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    with sqlite3.connect(Path(args.db).resolve().as_uri() + '?mode=ro', uri=True) as conn:
        rows = conn.execute('SELECT payload,payload_hash FROM revision_contexts WHERE run_id=?', (args.run_id,)).fetchall()
    if len(rows) != 1:
        raise ValueError('Expected one unambiguous saved snapshot')
    payload, digest = rows[0]
    if hashlib.sha256(payload.encode()).hexdigest() != digest:
        raise ValueError('Snapshot hash mismatch')
    state = json.loads(payload)
    findings = review_candidates(state)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    result = {'run_id': args.run_id, 'snapshot_sha256': digest, 'production_changed': False,
              'scope': '僅檢查特定航線標題與分段多日期；不是八章全面查核，零項不代表內容正確。', 'findings': findings}
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 交通來源查證清單', '', f'報告：{args.run_id}', '', result['scope'], '',
             '**以下是查證問題，不是錯誤判定；不改寫原文、不改AI分數、不新增核准阻擋。**', '']
    for i, item in enumerate(findings, 1):
        lines += [f'## {i}. {item["department"]}｜待確認', '',
                  f'來源：{item["evidence_id"]}；通報時間：{item["observation_time"]}', '',
                  '本版報告行號：' + (str(item['report_lines']) if item['report_lines'] else item['report_location_note']), '',
                  '來源原文：', '', *(f'> {line}' for line in item['quote'].splitlines()), '',
                  '查證問題：' + item['question'], '',
                  '查證紀錄（承辦人實際確認後填寫）：對象＿＿；時間＿＿；結果＿＿；來源是否已訂正＿＿。', '']
    output.with_suffix('.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'run_id': args.run_id, 'candidates': len(findings),
                      'located': sum(bool(item['report_lines']) for item in findings)}))


if __name__ == '__main__':
    main()
