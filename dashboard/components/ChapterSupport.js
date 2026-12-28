import { useState } from 'react';

export default function ChapterSupport({ audit }) {
  const [query, setQuery] = useState('');
  if (!audit?.chapters) return null;
  const search = query.trim().toLowerCase();
  return <details className="chapter-support">
    <summary>逐章來源文字對照（{audit.chapters.length} 章，點選展開）</summary>
    <p>{audit.limitation}</p>
    <p>找不到文字對照不一定是錯誤；請比對本章來源的地點、時間、數量與處置狀態。數值追溯也不代表整句已查證。</p>
    <label>搜尋報告內容或來源單位<input value={query} onChange={e => setQuery(e.target.value)} placeholder="例如：河川、停水、觀光發展處" /></label>
    {audit.chapters.map((chapter, index) => {
      const items = chapter.items.filter(item => !search || `${item.text} ${item.label} ${item.structured_source?.source_record_id || ''} ${item.structured_source?.field_label || ''} ${(item.context?.inputs || []).map(m => `${m.source_record_id || ''} ${m.evidence_id || ''}`).join(' ')} ${(item.matches || []).map(m => `${m.department || ''} ${m.evidence_id || ''}`).join(' ')}`.toLowerCase().includes(search));
      return <details key={index}>
        <summary>{chapter.title}（顯示 {items.length} 項）</summary>
        <p>原文對照 {chapter.counts.text_match || 0} 項 · 敘述全文一致 {chapter.counts.narrative_match || 0} 項 · 來源欄位文字一致 {chapter.counts.structured_text || 0} 項 · 保存資料推導 {chapter.counts.derived_text || 0} 項 · 編排與規則 {chapter.counts.report_rule || 0} 項 · 舊規則待更新 {chapter.counts.rule_warning || 0} 項 · 僅數值追溯 {chapter.counts.numeric_only || 0} 項 · 已標待確認 {chapter.counts.missing_statement || 0} 項 · 尚未對照 {chapter.counts.unmatched || 0} 項</p>
        <div className="items">{items.map(item => <article key={`${item.line}-${item.column}`}>
          <strong>{item.label}</strong><p>正文第 {item.line} 行{item.column ? `，第 ${item.column} 欄` : ''}（不是 Word 頁碼）</p>
          <blockquote>{item.text}</blockquote>
          {item.context && <details><summary>查看編排或推導依據</summary>
            <p>{item.context.basis}</p><p>{item.context.limitation}</p>
            {['https://www.cwa.gov.tw/V8/C/P/Warning/W26.html', 'https://www.cwa.gov.tw/V8/C/P/Warning/W25.html'].includes(item.context.reference) && <a href={item.context.reference} target="_blank" rel="noreferrer">查看氣象署規則說明</a>}
            {(item.context.inputs || []).map((source, i) => <details key={i}><summary>{source.evidence_id || source.source_record_id} · {source.source_system}</summary>
              <p>來源紀錄：{source.source_record_id} · 欄位：{source.source_field}</p><p>來源時間：{source.observation_time || '未提供'}</p>
              <blockquote>{Object.entries(source.values || {}).map(([key, value]) => `${key}：${value ?? '未提供'}`).join('\n')}</blockquote>
            </details>)}
          </details>}
          {item.structured_source && <details><summary>查看來源欄位：{item.structured_source.field_label}</summary>
            <p>來源紀錄：{item.structured_source.source_record_id} · 欄位：{item.structured_source.source_field}</p>
            <p>來源系統：{item.structured_source.source_system} · 來源時間：{item.structured_source.observation_time || '未提供'}</p>
            <p>{item.structured_source.presentation_note}</p>
            <blockquote>{item.structured_source.quote}</blockquote><p>此文字與保存來源一致，不代表已向來源單位查證或已核准。</p>
          </details>}
          {(item.matches || []).map((source, i) => <details key={i}><summary>{source.department || '來源單位未提供'} · {source.evidence_id || '來源代碼未提供'}</summary>{source.match_note && <p>{source.match_note}</p>}<p>來源時間：{source.observation_time || '未提供'}</p><blockquote>{source.quote}</blockquote></details>)}
          {item.status === 'unmatched' && <p>請到「查看本次草稿的來源證據」搜尋這段內容；若來源不足，保留待確認，請填報單位補充，勿猜測改值。</p>}
        </article>)}</div>
      </details>;
    })}
    <style jsx>{`
      .chapter-support{margin:16px 0;padding:16px;border:1px solid #749ac6;border-radius:10px;background:#14253b;color:#e5eef9}
      summary{cursor:pointer;font-size:18px;font-weight:700}details{padding:12px 0}p{line-height:1.6}input{display:block;width:100%;box-sizing:border-box;padding:12px;margin:10px 0;background:#0c1626;color:white;border:1px solid #749ac6;border-radius:8px;font-size:16px}.items{max-height:480px;overflow:auto}article{padding:14px;border-top:1px solid #49617a}blockquote{margin:10px 0;padding:12px;background:#0c1626;white-space:pre-wrap;overflow-wrap:anywhere}
    `}</style>
  </details>;
}
