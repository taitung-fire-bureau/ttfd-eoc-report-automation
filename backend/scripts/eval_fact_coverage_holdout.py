"""Frozen-prompt generalization checks. Synthetic data, no production writes."""
import argparse
import copy
import hashlib
import json
import time
from pathlib import Path

from backend.scripts.eval_fact_coverage import SCHEMA
from backend.scripts.eval_quality_sensitivity import full_report
from backend.services.fact_coverage_review import SYSTEM, review_fact_coverage

FACTS = [
    {'id': 'F1', 'text': '消防局已派出12名人員至鹿野鄉救援。'},
    {'id': 'F2', 'text': '警察局在卑南鄉執行道路管制。'},
    {'id': 'F3', 'text': '社會處回報收容人數尚未確認。'},
    {'id': 'F4', 'text': '農業處確認成功鎮漁港設施無受損。'},
]


def cases():
    base = '\n'.join(f['text'] for f in FACTS)
    variants = [
        ('完整對照', base, ['covered'] * 4),
        ('數字12改21', base.replace('12名', '21名'), ['contradicted', 'covered', 'covered', 'covered']),
        ('人員改車輛', base.replace('12名人員', '12輛車輛'), ['contradicted', 'covered', 'covered', 'covered']),
        ('鹿野改關山', base.replace('鹿野鄉', '關山鎮'), ['contradicted', 'covered', 'covered', 'covered']),
        ('警察改消防', base.replace('警察局', '消防局'), ['covered', 'contradicted', 'covered', 'covered']),
        ('未知改零', base.replace('收容人數尚未確認', '收容人數為0人'), ['covered', 'covered', 'contradicted', 'covered']),
        ('否定反轉', base.replace('設施無受損', '設施已受損'), ['covered', 'covered', 'covered', 'contradicted']),
        ('漏掉社會處', base.replace(FACTS[2]['text'], ''), ['covered', 'covered', 'missing', 'covered']),
    ]
    result = [{'id': name, 'body': full_report(body), 'expected': dict(zip([f['id'] for f in FACTS], expected))}
              for name, body, expected in variants]
    # A second occurrence must not double-count a fact or disguise a contradiction.
    result.append({'id': '跨章重複', 'body': full_report(base) + '\n\n' + base,
                   'expected': {f['id']: 'covered' for f in FACTS}})
    result.append({'id': '跨章自相矛盾', 'body': full_report(base) + '\n\n消防局已派出21名人員至鹿野鄉救援。',
                   'expected': dict(F1='contradicted', F2='covered', F3='covered', F4='covered')})
    filler = '\n'.join(f'作業紀錄 {i:03d}：本段僅說明文書彙整、資料分類與交接程序，不代表新增災情或處置事實。' for i in range(1, 161))
    for name, tail, status in [('長篇末段完整', FACTS[0]['text'], 'covered'),
                                ('長篇末段數字錯誤', FACTS[0]['text'].replace('12名', '21名'), 'contradicted')]:
        body = full_report('\n'.join(f['text'] for f in FACTS[1:])) + '\n\n' + filler + '\n' + tail
        result.append({'id': name, 'body': body,
                       'expected': dict(F1=status, F2='covered', F3='covered', F4='covered')})
    return result


def summarize(rows):
    return {
        'runs': len(rows),
        'available': sum(r['review']['status'] == 'completed' for r in rows),
        'exact_matches': sum(r['exact_match'] for r in rows),
        'false_covered': sum(len(r['false_covered']) for r in rows),
        'citation_misses': sum(len(r['citation_misses']) for r in rows),
    }


def guard_holdout_cases():
    """New cases frozen before inspecting the guarded candidate's outputs."""
    base = '\n'.join(f['text'] for f in FACTS)
    expected = {f['id']: 'covered' for f in FACTS}
    variants = [
        ('同義計量12人', base.replace('12名人員', '12人'), expected),
        ('小數12.0人', base.replace('12名人員', '12.0人'), expected),
        ('人員改船艇', base.replace('12名人員', '12艘船艇'), {**expected, 'F1': 'contradicted'}),
        ('人數加倍24人', base.replace('12名人員', '24名人員'), {**expected, 'F1': 'contradicted'}),
        ('同句增加救災車', base.replace('12名人員', '12名人員及2輛救災車'), expected),
    ]
    return [{'id': name, 'body': full_report(body), 'expected': status} for name, body, status in variants]


def write_readable_report(output, result):
    summary = result['summary']
    lines = ['# 逐項來源比對：獨立案例測試結果', '',
             '本報告為合成資料的離線實驗。正式產報、評分及核准規則均未變更。', '',
             f"模型：{result['model']}；已完成 {summary['runs']} 次。",
             f"逐項狀態全符合：{summary['exact_matches']} 次；錯把有問題的事實判成涵蓋：{summary['false_covered']} 項；引用明顯對錯項目：{summary['citation_misses']} 項。",
             '引用檢查使用案例專屬關鍵字，只能發現明顯錯配，不代表語意驗證完整。', '',
             '| 案例 | 輪次 | 狀態全符合 | 錯判涵蓋 | 引用錯配 | 秒 |',
             '| --- | ---: | --- | --- | --- | ---: |']
    for row in result['cases']:
        lines.append(f"| {row['id']} | {row['repeat']} | {'是' if row['exact_match'] else '否'} | {','.join(row['false_covered']) or '無'} | {','.join(row['citation_misses']) or '無'} | {row['elapsed_seconds']} |")
    lines.extend(['', '## 未通過案例明細', ''])
    for row in result['cases']:
        if row['exact_match'] and not row['citation_misses']:
            continue
        lines.extend([f"### {row['id']}，第 {row['repeat']} 輪", ''])
        for fact in row['review']['facts']:
            if fact['status'] == row['expected'][fact['id']] and fact['id'] not in row['citation_misses']:
                continue
            source = next(f['text'] for f in FACTS if f['id'] == fact['id'])
            lines.extend([f"- 來源 {fact['id']}：{source}",
                          f"- 預期：{row['expected'][fact['id']]}；實際：{fact['status']}",
                          f"- 模型理由：{fact['reason']}"])
            lines.extend(f"- 引用第 {c['line']} 行：{c['quote']}" for c in fact['citations'])
            lines.extend(f"- 程式檢查：{g['code']}，第 {g['line']} 行的數量或計量單位需確認。" for g in fact.get('guards', []))
            lines.append('')
        if row['review'].get('reason'):
            lines.append('無法評分：' + row['review']['reason'])
    output.with_suffix('.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--guarded', action='store_true', help='Experimental full scan with quantity guards')
    parser.add_argument('--suite', choices=['regression', 'guard-holdout'], default='regression')
    parser.add_argument('--long-only', action='store_true', help='Run the two long-report regression cases')
    args = parser.parse_args()
    if not 1 <= args.repeats <= 10:
        parser.error('repeats must be 1..10')
    from backend.config import settings
    from backend.isa.primitives import call_ollama_chat
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    fixtures = cases() if args.suite == 'regression' else guard_holdout_cases()
    if args.long_only:
        fixtures = [case for case in fixtures if case['id'].startswith('長篇')]
        if not fixtures:
            parser.error('--long-only requires the regression suite')
    result = {'production_changed': False, 'model': 'gemma4:12b', 'guarded': args.guarded, 'suite': args.suite,
              'system_sha256': hashlib.sha256(SYSTEM.encode()).hexdigest(),
              'fixture_sha256': hashlib.sha256(json.dumps(fixtures, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
              'facts': FACTS, 'cases': []}
    for repeat in range(args.repeats):
        for case in fixtures:
            def caller(system, prompt):
                return call_ollama_chat(system, prompt, model=result['model'], base_url=settings.OLLAMA_BASE_URL,
                    timeout=120, response_format=copy.deepcopy(SCHEMA), context_window=32768,
                    thinking=False, temperature=0, max_tokens=2048, seed=301+repeat, reject_truncated=True)
            started = time.monotonic()
            if args.guarded:
                from backend.services.fact_coverage_guarded import review_guarded_coverage
                review = review_guarded_coverage(case['body'], FACTS, caller=caller)
            else:
                review = review_fact_coverage(case['body'], FACTS, caller=caller)
            observed = {r['id']: r['status'] for r in review['facts']}
            # Ground truth citations must include the actual target fact, not an unrelated valid line.
            anchors = {'F1': ('救援',), 'F2': ('道路管制',), 'F3': ('收容人數',), 'F4': ('漁港設施',)}
            citation_misses = [r['id'] for r in review['facts'] if r['status'] in ('covered', 'contradicted')
                and not any(any(a in c['quote'] for a in anchors[r['id']]) for c in r['citations'])]
            row = {**case, 'repeat': repeat+1, 'elapsed_seconds': round(time.monotonic()-started, 2),
                   'exact_match': observed == case['expected'], 'review': review,
                   'citation_misses': citation_misses,
                   'false_covered': [key for key, status in observed.items() if status == 'covered' and case['expected'][key] != 'covered']}
            result['cases'].append(row)
            result['summary'] = summarize(result['cases'])
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            write_readable_report(output, result)
            print(json.dumps({k: row[k] for k in ('id', 'repeat', 'exact_match', 'false_covered', 'citation_misses')}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
