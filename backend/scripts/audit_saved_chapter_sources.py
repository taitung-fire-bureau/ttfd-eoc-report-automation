"""Read-only chapter inventory; source presence is not semantic support."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from backend.services.chapter_support import chapter_support


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--db', default='data/eoc.sqlite')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    with sqlite3.connect(Path(args.db).resolve().as_uri() + '?mode=ro', uri=True) as conn:
        rows = conn.execute('SELECT payload,payload_hash FROM revision_contexts WHERE run_id=?', (args.run_id,)).fetchall()
    if len(rows) != 1:
        raise ValueError('Expected one unambiguous snapshot')
    payload, digest = rows[0]
    if hashlib.sha256(payload.encode()).hexdigest() != digest:
        raise ValueError('Snapshot hash mismatch')
    state = json.loads(payload)
    lines = state['draft_report']['body'].splitlines()
    chapters = []
    for number, line in enumerate(lines, 1):
        if line.startswith('## '):
            chapters.append({'title': line[3:], 'start': number, 'end': len(lines)})
            if len(chapters) > 1:
                chapters[-2]['end'] = number - 1
    for chapter in chapters:
        records = [r for r in state.get('value_trace', [])
                   if chapter['start'] <= (r.get('line_no') or 0) <= chapter['end']]
        sources = []
        for record in records:
            for source in [record.get('source'), *(record.get('source_inputs') or [])]:
                if isinstance(source, dict) and source.get('source_system'):
                    key = {k: source.get(k) for k in ('source_system', 'source_record_id', 'source_field', 'observation_time')}
                    if key not in sources:
                        sources.append(key)
        chapter['numeric_trace_count'] = len(records)
        chapter['source_records'] = sources
        chapter['bare_none_claims'] = [i for i in range(chapter['start'], chapter['end'] + 1) if lines[i-1].strip() == '無']
        chapter['semantic_verification'] = '尚未逐項驗證；有來源不代表支持敘述'
    result = {'run_id': args.run_id, 'snapshot_sha256': digest,
              'scope': '八章來源盤點，不是語意正確率或核准結果', 'chapters': chapters,
              'text_alignment': chapter_support(state)}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    md = ['# 八章來源盤點', '', args.run_id, '', result['scope'], '',
          '| 章節 | 數值追溯紀錄 | 不重複來源欄位 | 單列「無」待查證 |', '|---|---:|---:|---:|']
    for chapter in chapters:
        md.append(f"| {chapter['title']} | {chapter['numeric_trace_count']} | {len(chapter['source_records'])} | {len(chapter['bare_none_claims'])} |")
    md += ['', '「無」列只列為待查證，不能由沒有數值或沒有來源推論沒有災情。',
           '後續須逐項確認來源是否明示無災情、是否缺資料，以及數量、地點、時間、狀態是否一致。']
    md += ['', '## 逐行／逐儲存格對照', '', result['text_alignment']['limitation'], '',
           '| 章節 | 相同原文 | 敘述全文一致 | 來源欄位文字一致 | 僅數值追溯 | 已標待確認 | 尚未對照 |', '|---|---:|---:|---:|---:|---:|---:|']
    for chapter in result['text_alignment']['chapters']:
        counts = chapter['counts']
        md.append('| ' + chapter['title'] + ' | ' + ' | '.join(str(counts.get(key, 0)) for key in
                  ('text_match', 'narrative_match', 'structured_text', 'numeric_only', 'missing_statement', 'unmatched')) + ' |')
    md += ['', '完整逐項位置、原文及來源代碼保存在同名 JSON；A6 的「逐章來源文字對照」也可查閱。']
    output.with_suffix('.md').write_text('\n'.join(md), encoding='utf-8')
    print(json.dumps({'chapters': len(chapters), 'bare_none_claims': sum(len(c['bare_none_claims']) for c in chapters)}))


if __name__ == '__main__':
    main()
