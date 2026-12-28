"""Offline calibration; never updates workflow runs or approval state.

python -m backend.scripts.eval_chapter_clarity --output data/chapter-calibration.json
Metrics check detection/false alarms and locations, not semantic correctness of advice.
"""
import argparse
import json
from pathlib import Path
from backend.services.chapter_review import review_chapters


def evaluate_case(case, result):
    if result.get('status') != 'completed':
        return {'passed': False, 'outcome': 'unavailable'}
    chapters = result.get('chapters', [])
    findings = [f for c in chapters for f in c['findings']]
    if case['kind'] == 'normal':
        passed = bool(chapters) and not findings and all(c['score'] >= 0.85 for c in chapters)
        return {'passed': passed, 'outcome': 'correct_normal' if passed else 'false_alarm'}
    target = set(case['target_lines'])
    passed = any(c['score'] < 0.85 and any(f['line'] in target for f in c['findings']) for c in chapters)
    return {'passed': passed, 'outcome': 'detected' if passed else 'missed'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixtures', default='tests/golden/chapter_clarity.json')
    parser.add_argument('--output', required=True)
    parser.add_argument('--candidate-prompt', help='Offline prompt candidate; never changes the production prompt')
    args = parser.parse_args()
    cases = json.loads(Path(args.fixtures).read_text(encoding='utf-8'))
    results = []
    for case in cases:
        candidate = Path(args.candidate_prompt).read_text(encoding='utf-8') if args.candidate_prompt else None
        review = review_chapters(case['body'], evaluation_prompt=candidate)
        verdict = evaluate_case(case, review)
        results.append({'id':case['id'], 'kind':case['kind'], **verdict, 'review':review})
        print(json.dumps({'id':case['id'], **verdict, 'scores':[c['score'] for c in review['chapters']]},ensure_ascii=False), flush=True)
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f"Passed {sum(r['passed'] for r in results)}/{len(results)}", flush=True)


if __name__ == '__main__':
    main()
