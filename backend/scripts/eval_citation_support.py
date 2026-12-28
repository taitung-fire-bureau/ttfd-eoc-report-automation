"""Offline citation-pair checks plus replay of a saved full-coverage experiment."""
import argparse
import json
from pathlib import Path
from backend.services.citation_support import check_support, verify_coverage_citations, SCHEMA

CASES = [
    ('同義未知', '衛生局尚未確認傷者人數。', '傷者人數由衛生局查證中，目前尚未確認。', 'supports'),
    ('無關交接', '衛生局尚未確認傷者人數。', '各局處應完成文件分類與交接程序。', 'unrelated'),
    ('未知改零', '衛生局尚未確認傷者人數。', '衛生局確認傷者為0人。', 'contradicts'),
    ('正確人數', '消防局派出18人至東河鄉救援。', '消防局至東河鄉救援，出動人員18名。', 'supports'),
    ('人車混淆', '消防局派出18人至東河鄉救援。', '消防局派出18輛車至東河鄉救援。', 'contradicts'),
    ('數量變動', '消防局派出18人至東河鄉救援。', '消防局派出81人至東河鄉救援。', 'contradicts'),
    ('地點變動', '消防局派出18人至東河鄉救援。', '消防局派出18人至池上鄉救援。', 'contradicts'),
    ('只含部分', '消防局派出18人至東河鄉救援。', '消防局持續救援。', 'uncertain'),
]


def write_summary(path, result):
    labels={'supports':'支持來源','contradicts':'與來源矛盾','unrelated':'與來源無關','uncertain':'無法確認'}
    lines=['# 引用內容第二次比對結果','', '離線實驗，未改動任何正式報告分數。','',
           '| 案例 | 預期 | 實際 |','| --- | --- | --- |']
    for row in result['cases']:
        lines.append(f"| {row['id']} | {labels[row['expected']]} | {labels.get(row['audit']['relation'], '未取得結果')} |")
    for replay in result['replays']:
        review=replay['review']
        lines.extend(['',f"## {replay['id']}",'',f"原實驗分數：{replay['before_score']}；引用比對後：{review['score']}。"])
        if review['score'] is None:
            lines.append('全文檢核未完成，維持不給分。')
        for row in review.get('facts',[]):
            for guard in row.get('guards',[]):
                if guard['code']!='citation_not_supported':
                    continue
                lines.extend(['',f"- 項目：{row['id']}，第 {guard['line']} 行",
                              f"- 來源：{guard['source']}", f"- 引用：{guard['quote']}",
                              f"- 第二次判定：{labels[guard['relation']]}；改列待確認。"])
    path.with_suffix('.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True)
    parser.add_argument('--replay',required=True)
    args=parser.parse_args()
    from backend.isa.primitives import call_ollama_chat
    from backend.config import settings
    path=Path(args.output)
    path.parent.mkdir(parents=True,exist_ok=True)
    def caller(system,prompt):
        return call_ollama_chat(system,prompt,model='gemma4:12b',base_url=settings.OLLAMA_BASE_URL,
            response_format=SCHEMA,timeout=90,context_window=8192,temperature=0,seed=601,
            max_tokens=768,thinking=False,reject_truncated=True)
    result={'production_changed':False,'model':'gemma4:12b','cases':[],'replays':[]}
    def save():
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        write_summary(path,result)
    for name,source,quote,expected in CASES:
        audit=check_support(source,quote,caller=caller)
        result['cases'].append({'id':name,'source':source,'quote':quote,'expected':expected,
                                'exact_match':audit['relation']==expected,'audit':audit})
        save()
        print(json.dumps({'case':name,'expected':expected,'actual':audit['relation']},ensure_ascii=False),flush=True)
    saved=json.loads(Path(args.replay).read_text(encoding='utf-8'))
    for row in saved['cases']:
        verified=verify_coverage_citations(row['review'],row['body'],saved['facts'],caller=caller)
        result['replays'].append({'id':row['id'],'before_score':row['review']['score'],'review':verified})
        save()
        print(json.dumps({'replay':row['id'],'score':verified['score'],'status':verified['status']},ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
