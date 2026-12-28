"""Read-only replay of a saved report; output is a separate evaluation artifact."""
import argparse
import json
import re
import time
import urllib.request
from pathlib import Path
from backend.services.chapter_review import review_chapters
from backend.scripts.benchmark_local_chapter_models import post


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', required=True)
    parser.add_argument('--run-id', default='RUN-20260920064305-712929')
    parser.add_argument('--output', required=True)
    parser.add_argument('--candidate-prompt')
    parser.add_argument('--inject-defect', action='store_true')
    parser.add_argument('--inject-conflicts', action='store_true')
    parser.add_argument('--timeout', type=int, default=600)
    args = parser.parse_args()
    run = next(r for r in json.loads(Path('data/workflow-runs.json').read_text(encoding='utf-8')) if r.get('runId') == args.run_id)
    body = run['metadata']['draftReport']['body']
    if args.inject_defect:
        body += '\n鄰縣已派遣支援人員12人至太麻里鄉協助撤離。\n鄰縣已派遣支援人員12人至太麻里鄉協助撤離。\n鄰縣已派遣支援人員12人至太麻里鄉協助撤離。\n'
    if args.inject_conflicts:
        additions = {
            1: '截至20日18時，測試甲收容所目前收容42人。\n截至20日18時，測試甲收容所目前收容57人。\n',
            4: '截至20日18時，測試乙地區全部用戶供電已恢復。\n截至20日18時，測試乙地區仍有120戶停電。\n',
            8: '截至20日18時，測試丙地區全部用戶仍停水。\n截至20日18時，測試丙地區全部用戶供水已恢復。\n',
        }
        headings = list(re.finditer(r'^## .+$', body, re.MULTILINE))
        for index in sorted(additions, reverse=True):
            position = headings[index-1].end()
            body = body[:position] + '\n' + additions[index] + body[position:]
    candidate = Path(args.candidate_prompt).read_text(encoding='utf-8') if args.candidate_prompt else None
    transport = {}
    with urllib.request.urlopen('http://127.0.0.1:11434/api/ps') as response:
        for item in json.load(response).get('models', []):
            if item['name'] != args.model:
                post('generate', {'model':item['name'], 'keep_alive':0})
    def call(system, prompt):
        started = time.monotonic()
        try:
            response = post('chat', {'model':args.model, 'messages':[{'role':'system','content':system},{'role':'user','content':prompt}],
                'stream':False, 'think':False, 'format':'json', 'keep_alive':'5m',
                'options':{'num_ctx':32768,'temperature':0.2,'seed':101,'num_predict':4096}}, timeout=args.timeout)
            transport.update({k:response.get(k) for k in ['done_reason','total_duration','load_duration','prompt_eval_count','eval_count','eval_duration']})
            with urllib.request.urlopen('http://127.0.0.1:11434/api/ps') as status_response:
                transport['resident_models'] = json.load(status_response).get('models', [])
            if response.get('done_reason') == 'length':
                raise ValueError('Output truncated')
            return response['message']['content']
        except Exception as exc:
            transport['error_type'] = type(exc).__name__
            raise
        finally:
            transport['seconds'] = round(time.monotonic()-started, 3)
    result = review_chapters(body, caller=call, evaluation_prompt=candidate)
    result.update(model=args.model,provider='ollama',transport=transport,context=32768,run_id=args.run_id,
                  synthetic_tail_defect=args.inject_defect,synthetic_conflicts=args.inject_conflicts,candidate_prompt=args.candidate_prompt)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:result.get(k) for k in ['status','reason','model','elapsed_seconds','chapters']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
