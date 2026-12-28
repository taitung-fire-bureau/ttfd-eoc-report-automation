"""Local retrieval acceptance: realistic UI questions, no cloud/LLM calls."""
import json
import hashlib
import os
from pathlib import Path

os.environ.setdefault('HF_HUB_OFFLINE', '1')
os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
from backend.config import settings
from backend.services.qa.retrieval import hybrid_retrieve, is_confident_hit
from backend.services.qa.auto_collection import choose_scope
from backend.services.qa.kb import load_kb_payload
from sentence_transformers import SentenceTransformer

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'docs/manuals/eoc-qa-20260921/介面詞彙'
CASES = [
    ('D-State 是什麼意思，我要看什麼？', 'A4'),
    ('completed 就是核准了嗎？', 'running'),
    ('已登錄查證紀錄代表疑點排除了嗎？', '已登錄'),
    ('來源涵蓋程度估計是什麼？', 'context_recall'),
    ('rubric 是什麼，標準漂移要怎麼處理？', 'rubric'),
    ('MTTR 是什麼意思？', 'SLA'),
    ('自動放行率表示都不用人工審核嗎？', '自動放行率'),
    ('偽陰性率代表什麼，要怎麼處理？', '偽陽性率'),
    ('僅數值追溯是不是整句都正確？', '僅數值追溯'),
    ('無法判斷是通過嗎？', '本次檢查範圍與限制'),
    ('Hard Gate 未觸發就可以發布嗎？', 'Hard Gate'),
    ('AI 沒有評分是不是零分？', '未評分'),
    ('第一報跨報檢核不適用是什麼意思？', 'NV-B001'),
    ('checkpointId 是什麼？', 'checkpointId'),
    ('3hr buckets 是每三小時自動產報嗎？', '每 3hr 批次成功率'),
    ('FIRE-023 是固定哪個欄位？', '證據 ID'),
    ('缺資料占位值是不是零災情？', 'E016'),
    ('逐章表達清楚度等於整體品質分數嗎？', '逐章表達品質與改善建議'),
    ('查證說明快速填寫會自動打電話嗎？', '帶入核准說明'),
    ('原文對照代表來源已經確認嗎？', '逐章來源文字對照'),
    ('保存提案之後是不是已核准？', '保存提案（待重新檢核）'),
    ('即時看板資料庫的資料都一定最新嗎？', '即時看板資料庫'),
    ('相關度是回答的正確率嗎？', '教材名稱'),
    ('知識圖譜和這個 RAG 有什麼不同？', 'RAG'),
]

def main():
    payload = json.loads((OUT/'qa_eoc_candidate.json').read_text(encoding='utf-8'))
    units = json.loads((OUT/'units.json').read_text(encoding='utf-8'))
    model = SentenceTransformer(settings.EMBEDDING_MODEL)
    encoded = model.encode([q for q,_ in CASES], show_progress_bar=False)
    results = []
    emic = load_kb_payload()
    for (q,name), vector in zip(CASES, encoded):
        expected = next(u['page'] for u in units if u['aliases'][0] == name)
        hits = hybrid_retrieve(q, payload['chunks'], encode_fn=lambda text: vector.tolist())
        pages = [h['chunk']['slide'] for h in hits]
        results.append(dict(question=q, expected=expected, retrieved=pages,
            confident=bool(hits and is_confident_hit(hits[0])),
            passed=bool(expected in pages and hits and is_confident_hit(hits[0]))))
        print(f'{len(results)}/{len(CASES)} expected={expected} found={pages} pass={results[-1]["passed"]}', flush=True)
    routing = []
    for index in [0, 2, 5, 6, 13, 14, 22, 23]:
        q, _ = CASES[index]
        selected = choose_scope(q, {'eoc':payload, 'emic':emic}, encode_fn=lambda text: encoded[index].tolist())
        routing.append(dict(question=q, selected=selected, passed=selected == 'eoc'))
        print(f'Auto routing {index}: {selected}', flush=True)
    (OUT/'routing-validation.json').write_text(json.dumps(routing, ensure_ascii=False, indent=2), encoding='utf-8')
    (OUT/'retrieval-validation.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'Passed {sum(r["passed"] for r in results)}/{len(results)}', flush=True)
    (OUT/'acceptance.json').write_text(json.dumps(dict(
        candidate_sha256=hashlib.sha256((OUT/'qa_eoc_candidate.json').read_bytes()).hexdigest(),
        passed=all(r['passed'] for r in results + routing),
        retrieval_passed=sum(r['passed'] for r in results), retrieval_total=len(results),
        routing_passed=sum(r['passed'] for r in routing), routing_total=len(routing)), indent=2), encoding='utf-8')

if __name__ == '__main__':
    main()
