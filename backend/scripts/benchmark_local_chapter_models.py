"""Synthetic local-model comparison; does not change production settings or runs."""
import argparse
import hashlib
import json
import time
import urllib.request
from pathlib import Path
from backend.services.chapter_review import review_chapters
from backend.scripts.eval_chapter_clarity import evaluate_case


def post(path, payload, timeout=180):
    req=urllib.request.Request('http://127.0.0.1:11434/api/'+path,
        data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=timeout) as response:
        return json.load(response)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--repeat',type=int,default=3)
    parser.add_argument('--candidate-prompt')
    parser.add_argument('--fixtures', nargs='+', help='Optional independent evaluation cases')
    parser.add_argument('--timeout', type=int, default=180)
    args=parser.parse_args()
    cases=[]
    fixture_paths = args.fixtures or ['tests/golden/chapter_clarity.json','tests/golden/chapter_clarity_holdout.json']
    for name in fixture_paths:
        cases.extend(json.loads(Path(name).read_text(encoding='utf-8')))
    candidate=Path(args.candidate_prompt).read_text(encoding='utf-8') if args.candidate_prompt else None
    out=Path(args.output);out.parent.mkdir(parents=True,exist_ok=True)
    results=[]
    # Explicitly unload other resident models to compare on the same GPU budget.
    with urllib.request.urlopen('http://127.0.0.1:11434/api/ps') as response:
        resident=json.load(response)
    for item in resident.get('models',[]):
        if item['name'] != args.model:
            post('generate',{'model':item['name'],'keep_alive':0})
    for repeat in range(args.repeat):
        for case in cases:
            transport={}
            def caller(system,prompt):
                payload={'model':args.model,'messages':[{'role':'system','content':system},{'role':'user','content':prompt}],
                         'stream':False,'format':'json','keep_alive':'5m',
                         'options':{'num_ctx':8192,'temperature':0.2,'seed':101+repeat,'num_predict':2048}}
                if args.model.startswith('gemma4'): payload['think']=False
                started=time.monotonic()
                try:
                    response=post('chat',payload,timeout=args.timeout)
                    transport.update({k:response.get(k) for k in ['done_reason','total_duration','load_duration','prompt_eval_count','eval_count','eval_duration']})
                    transport['seconds']=round(time.monotonic()-started,3)
                    try:
                        with urllib.request.urlopen('http://127.0.0.1:11434/api/ps',timeout=10) as status_response:
                            transport['resident_models'] = json.load(status_response).get('models', [])
                    except Exception:
                        transport['resident_models'] = None
                    if response.get('done_reason')=='length': raise ValueError('Output token limit reached')
                    return response.get('message',{}).get('content')
                except Exception as exc:
                    transport.update(error_type=type(exc).__name__,seconds=round(time.monotonic()-started,3))
                    raise
            result=review_chapters(case['body'],caller=caller,evaluation_prompt=candidate)
            result.update(provider='ollama',model=args.model)
            verdict=evaluate_case(case,result)
            row={'id':case['id'],'kind':case['kind'],'repeat':repeat+1,**verdict,'transport':transport,'review':result}
            results.append(row)
            out.write_text(json.dumps({'model':args.model,'context':8192,'temperature':0.2,'thinking':False if args.model.startswith('gemma4') else 'not_supported',
                                       'fixtures': fixture_paths, 'candidate_prompt': args.candidate_prompt,
                                       'candidate_prompt_sha256': hashlib.sha256(candidate.encode()).hexdigest() if candidate else None,
                                       'results':results},ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'model':args.model,'case':case['id'],'repeat':repeat+1,**verdict,'seconds':transport.get('seconds'),'reason':result.get('reason')},ensure_ascii=False),flush=True)
    print(f"DONE {args.model}: {sum(r['passed'] for r in results)}/{len(results)}",flush=True)


if __name__=='__main__': main()
