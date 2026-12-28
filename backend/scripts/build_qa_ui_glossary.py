"""Build a reviewed UI glossary and candidate EOC RAG corpus; publish separately."""
import argparse
import hashlib
import html
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault('HF_HUB_OFFLINE', '1')
os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'docs/manuals/eoc-qa-20260921/介面詞彙'
LIVE = ROOT / 'docs/manuals/eoc-qa-20260921/完整版/qa_eoc_integrated.json'
SOURCES = {
    'home': ['dashboard/components/PipelineHomeTemplate.js', 'dashboard/pages/index.js'],
    'flow': ['dashboard/lib/pipelineCards.js', 'dashboard/components/FlowStatusPanel.js'],
    'numeric': ['dashboard/lib/pipelineCards.js', 'dashboard/lib/alertPresentation.js'],
    'alert': ['dashboard/components/AlertGroup.js', 'dashboard/lib/alertPresentation.js'],
    'sources': ['dashboard/lib/boardSourceBadge.js', 'dashboard/lib/cwaSourceBadge.js', 'dashboard/components/ReportSourcesPanel.js', 'dashboard/components/PipelineHomeTemplate.js'],
    'score': ['dashboard/components/ReviewScoreScope.js', 'dashboard/components/ChapterReviewPanel.js', 'dashboard/components/ScoreTrajectoryView.js', 'dashboard/components/RewriteHistoryPanel.js', 'dashboard/lib/alertPresentation.js'],
    'review': ['dashboard/components/SourceReviewCandidates.js', 'dashboard/components/SourceConfirmationPanel.js', 'dashboard/components/ChapterSupport.js', 'dashboard/components/TextRevisionPanel.js', 'dashboard/components/ApprovalNotesHelper.js', 'dashboard/components/ReviewTab.js', 'dashboard/components/RevisionFailureGuide.js'],
    'history': ['dashboard/pages/history.js', 'dashboard/components/admin/UsersTab.js', 'dashboard/components/admin/ActionLogsTab.js', 'dashboard/lib/auth.js'],
    'kpi': ['dashboard/components/admin/KpiTab.js', 'dashboard/lib/auditLedger.js'],
    'ticket': ['dashboard/pages/tickets.js', 'dashboard/components/ui/StatusPill.js', 'dashboard/components/admin/KpiTab.js'],
    'qa': ['dashboard/features/qa/QaWidget.js', 'dashboard/features/qa/sources.js', 'dashboard/components/admin/QaKbCard.js', 'dashboard/components/admin/QaFeedbackCard.js', 'backend/services/qa/auto_collection.py'],
    'common': ['dashboard/components/ui/DataTable.js', 'dashboard/pages/guide.js', 'dashboard/pages/flow-preview.js'],
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')


def entries():
    result = []
    for line in (OUT / 'entries.txt').read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        fields = line.split('|')
        if len(fields) != 6:
            raise ValueError(f'Expected six fields: {line[:50]}')
        group, names, meaning, interpretation, action, limit = fields
        assert group in SOURCES
        result.append(dict(group=group, aliases=names.split(';'), meaning=meaning,
                           interpretation=interpretation, action=action, limit=limit,
                           sources=SOURCES[group]))
    return result


def build():
    from backend.config import settings
    from backend.services.qa.retrieval import _tokenize
    from sentence_transformers import SentenceTransformer

    base = json.loads(LIVE.read_text(encoding='utf-8'))
    if base.get('ui_glossary_version'):
        raise ValueError('Already published: use the preserved base and an explicit version migration.')
    live_hash = digest(LIVE)
    units = entries()
    last_page = max(c['slide'] for c in base['chunks'])
    new_chunks = []
    for index, unit in enumerate(units, last_page + 1):
        unit['page'] = index
        unit['title'] = unit['aliases'][0] + '：意思、判讀與處理'
        body = '\n'.join([
            '畫面詞彙：' + '、'.join(unit['aliases']),
            '意思與作用：' + unit['meaning'],
            '如何判讀：' + unit['interpretation'],
            '承辦人下一步：' + unit['action'],
            '不要誤讀：' + unit['limit'],
        ])
        new_chunks.append(dict(slide=index, title=unit['title'], text=body,
            enriched_text='', aliases=unit['aliases'], question_variants=[],
            content_hash=hashlib.sha256(body.encode()).hexdigest(),
            tokens=sorted(_tokenize(body)), ui_glossary=True))
    print(f'Encoding {len(new_chunks)} glossary units', flush=True)
    model = SentenceTransformer(settings.EMBEDDING_MODEL)
    vectors = model.encode([c['text'] for c in new_chunks], batch_size=16, show_progress_bar=False)
    for c, v in zip(new_chunks, vectors):
        c['vector'] = v.tolist()
    # Keep original pages stable. Amend the obsolete manual selector instruction
    # in the new electronic edition, leaving original PPTX and JSON backup intact.
    amendments = []
    for c in base['chunks']:
        if c['slide'] == 40 and ('教材' in c['text'] or 'QA' in c['title']):
            amendments.append(c['slide'])
            qa = next(c for c in new_chunks if c['title'].startswith('QA：'))
            c.update(title='QA 單一入口與提問', text=qa['text'], enriched_text='',
                     content_hash=qa['content_hash'], tokens=qa['tokens'], vector=qa['vector'],
                     aliases=['QA 單一入口'], question_variants=[])
    all_chunks = base['chunks'] + new_chunks
    doc_title = 'EOC 系統操作與介面詞彙手冊'
    sections = []
    for c in all_chunks:
        sections.append(f'<section class="page" id="page-{c["slide"]}"><p class="page-no">第 {c["slide"]} 頁</p><h2>{html.escape(c["title"])}</h2><pre>{html.escape(c["text"])}</pre></section>')
    electronic = '<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><title>' + doc_title + '</title><style>body{font:18px/1.8 system-ui;background:#eef2f7;color:#172337;margin:0}header,.page{max-width:900px;margin:24px auto;padding:32px;background:white;border-radius:12px}.page-no{color:#436183}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}h2{line-height:1.4}@media print{body{background:white}.page{break-before:page;margin:0;border-radius:0;max-width:none}header{display:none}}</style><header><h1>' + doc_title + '</h1><p>電子教材頁碼以各主題標示為準；列印紙張分頁可能不同。原有操作主題加上介面詞彙。不是即時災情資料。</p></header>' + ''.join(sections) + '</html>'
    doc_path = OUT / 'EOC系統操作與介面詞彙手冊.html'
    doc_path.write_text(electronic, encoding='utf-8')
    md = ['# 前端介面詞彙與承辦判讀手冊', '',
          '每項說明包含意思、作用、判讀與下一步；依 2026-09-21 工作目錄盤點。',
          '涵蓋首頁、流程、審核、來源、歷史、管理 KPI、Ticket、QA 與展示頁。動態災情內容、局處名稱及個人資料不是固定操作詞彙，不作即時事實收入教材。',
          '本文件的頁碼對應同目錄電子教材，不冒用原 PPTX 頁碼。', '']
    for u in units:
        md.extend([f'## 第 {u["page"]} 頁｜{u["title"]}', '',
            '**畫面名稱與別名：** ' + '、'.join(u['aliases']), '',
            '**意思與作用：** ' + u['meaning'], '', '**如何判讀：** ' + u['interpretation'], '',
            '**承辦人下一步：** ' + u['action'], '', '**不要誤讀：** ' + u['limit'], '',
            '程式依據：' + '、'.join('`'+s+'`' for s in u['sources']), ''])
    (OUT / '前端介面詞彙與承辦判讀手冊.md').write_text('\n'.join(md), encoding='utf-8')
    result = {**base, 'source': doc_path.name, 'source_file_hash': digest(doc_path),
              'built_at': datetime.now(timezone.utc).isoformat(),
              'model': settings.EMBEDDING_MODEL, 'embedding_model': settings.EMBEDDING_MODEL,
              'ui_glossary_version': 1, 'chunks': all_chunks}
    write_json(OUT / 'qa_eoc_candidate.json', result)
    write_json(OUT / 'units.json', units)
    write_json(OUT / 'manifest.json', dict(base_file_sha256=live_hash, base_source_hash=base['source_file_hash'],
        source_hash=result['source_file_hash'], glossary_count=len(units), total_pages=len(all_chunks),
        term_count=sum(len(u['aliases']) for u in units), amended_pages=amendments,
        source_files={p:digest(ROOT/p) for p in sorted({p for u in units for p in u['sources']})}))
    print(f'Candidate complete: {len(all_chunks)} pages; original EMIC untouched', flush=True)


def publish():
    manifest = json.loads((OUT / 'manifest.json').read_text(encoding='utf-8'))
    validation = json.loads((OUT / 'acceptance.json').read_text(encoding='utf-8'))
    if validation.get('candidate_sha256') != digest(OUT / 'qa_eoc_candidate.json') or not validation.get('passed'):
        raise ValueError('Candidate requires passing retrieval and auto-routing acceptance before publish.')
    if digest(LIVE) != manifest['base_file_sha256']:
        raise ValueError('Live corpus changed since build; do not overwrite concurrent work.')
    candidate = json.loads((OUT / 'qa_eoc_candidate.json').read_text(encoding='utf-8'))
    assert candidate['source_file_hash'] == digest(OUT / candidate['source'])
    pages = [c['slide'] for c in candidate['chunks']]
    assert len(pages) == len(set(pages)) and all(c.get('vector') for c in candidate['chunks'])
    backup = OUT / 'qa_eoc_before_glossary.json'
    if backup.exists():
        raise ValueError('Backup exists; refusing to overwrite original corpus backup.')
    backup.write_bytes(LIVE.read_bytes())
    staging = LIVE.with_suffix('.glossary.tmp')
    staging.write_bytes((OUT / 'qa_eoc_candidate.json').read_bytes())
    staging.replace(LIVE)
    print('Published EOC glossary; mtime-based loader picks it up on the next request.', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    publish() if args.publish else build()
