"""Read-only spot checks against a saved report and its own captured sources."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from backend.services.citation_support import check_support, SCHEMA


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id',required=True)
    p.add_argument('--db',default='data/eoc.sqlite')
    p.add_argument('--output',required=True)
    args=p.parse_args()
    with sqlite3.connect(Path(args.db).resolve().as_uri()+'?mode=ro',uri=True) as conn:
        rows=conn.execute('select payload,payload_hash from revision_contexts where run_id=?',(args.run_id,)).fetchall()
    if len(rows)!=1:
        raise ValueError('Expected one unambiguous source snapshot')
    payload,stored_hash=rows[0]
    if hashlib.sha256(payload.encode()).hexdigest()!=stored_hash:
        raise ValueError('Snapshot hash mismatch')
    state=json.loads(payload)
    body=state['draft_report']['body']
    evidence={r['evidence_id']:r for r in state['raw_evidence']}
    # Deliberately selected spot checks, not full-report coverage or measured accuracy.
    specs=[
        ('停班停課','FIRE-018','本(9/18)日全縣停止上班、停止上課。','人事處：本(9/18)',None,'supports'),
        ('藝文取消','FIRE-011','1、藝文活動全面取消：各項藝文展演活動暫停／取消，後續辦理方式另行公告。','| 6 | 縣府文化活動',None,'supports'),
        ('港區巡查','FIRE-023','一、港區設施及設備巡查：經檢查碼頭堤防未有裂開、沈陷及公共設施、設備等未有損壞之情形。','| 10 | 港口及漁船災害',None,'supports'),
        ('通訊明細','FIRE-006','全縣故障基地台：286座、目前已修復：205座、目前仍故障：81座。','| 電信（市話）',None,'supports'),
        ('通訊摘要','FIRE-006','全縣故障基地台：286座、目前已修復：205座、目前仍故障：81座。','(一)電力：','(三)電信：','contradicts'),
    ]
    from backend.config import settings
    from backend.isa.primitives import call_ollama_chat
    def caller(system,prompt):
        return call_ollama_chat(system,prompt,model='gemma4:12b',base_url=settings.OLLAMA_BASE_URL,
            response_format=SCHEMA,timeout=90,context_window=8192,temperature=0,seed=701,
            max_tokens=768,thinking=False,reject_truncated=True)
    output=Path(args.output)
    output.parent.mkdir(parents=True,exist_ok=True)
    result={'run_id':args.run_id,'snapshot_sha256':stored_hash,
            'body_sha256':hashlib.sha256(body.encode()).hexdigest(),'model':'gemma4:12b',
            'scope':'手動選取五組真實保存快照對照，非全篇驗證、非最新災情查證', 'production_changed':False,'cases':[]}
    for name,suffix,source_text,anchor,quote_start,expected in specs:
        records=[e for key,e in evidence.items() if key.endswith(suffix)]
        if len(records)!=1:
            raise ValueError('Source record ambiguous')
        source=records[0]
        raw=source['content']['content']
        start=raw.index(source_text)
        matches=[(i,l) for i,l in enumerate(body.splitlines(),1) if anchor in l]
        if not matches:
            raise ValueError('Report citation missing')
        line_number,line=matches[0]
        quote=line[line.index(quote_start):] if quote_start else line
        audit=check_support(source_text,quote,caller=caller)
        result['cases'].append({'name':name,'source_id':source['evidence_id'],
            'source_observation_time':source.get('observation_time'),'source_raw':raw,
            'source_range':[start,start+len(source_text)],'source_quote':source_text,
            'report_line':line_number,'report_line_text':line,'report_quote':quote,
            'expected_by_manual_reading':expected,'audit':audit})
        output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'name':name,'relation':audit['relation']},ensure_ascii=False),flush=True)
    labels={'supports':'支持來源','contradicts':'與來源矛盾','unrelated':'無關','uncertain':'待確認'}
    lines=['# 保存來源與報告引用對照','',f'報告：{args.run_id}',result['scope'],'',
           '檢查來源文字是否支持報告，並非證明來源本身正確或仍具時效。正式分數及審核未更動。','']
    for row in result['cases']:
        lines.extend([f"## {row['name']}",f"來源：{row['source_id']}；報告第 {row['report_line']} 行。",
            f"來源文字：{row['source_quote']}", f"報告引用：{row['report_quote']}",
            f"模型判斷：{labels.get(row['audit']['relation'],'未完成')}。",f"理由：{row['audit'].get('reason','')}",''])
    output.with_suffix('.md').write_text('\n\n'.join(lines),encoding='utf-8')


if __name__=='__main__':
    main()
