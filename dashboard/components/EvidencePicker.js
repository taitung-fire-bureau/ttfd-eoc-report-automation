import { useState } from 'react';

export default function EvidencePicker({ sources, value, onChange, disabled = false, required = false }) {
  const [query, setQuery] = useState('');
  const [selectedOnly, setSelectedOnly] = useState(false);
  const seen = new Set();
  const unique = (sources || []).filter(source => {
    if (!source?.evidenceId || seen.has(source.evidenceId)) return false;
    seen.add(source.evidenceId);
    return true;
  });
  const filtered = unique.filter(source => (!selectedOnly || value.includes(source.evidenceId)) &&
    [source.label, source.evidenceId, source.summary].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  return <fieldset className="evidence-picker" disabled={disabled}>
    <legend>{required ? '查證來源（可複選，至少一筆）' : '參考來源（可複選；純文字排版可不選）'}</legend>
    <div className="picker-tools">
      <label className="search">搜尋查證來源<input type="search" value={query} onChange={event => setQuery(event.target.value)} onKeyDown={event => { if (event.key === 'Enter' && !event.nativeEvent?.isComposing) event.preventDefault(); }} placeholder="輸入局處、地點、來源編號或關鍵字" /></label>
      <button type="button" aria-pressed={selectedOnly} onClick={() => setSelectedOnly(!selectedOnly)}>{selectedOnly ? '顯示全部來源' : '只看已選來源'}</button>
    </div>
    <p className="count" role="status">已選 {value.length} 筆 · 顯示 {filtered.length}／{unique.length} 筆</p>
    <div className="choices">
      {filtered.map(source => <label key={source.evidenceId} className={`choice ${value.includes(source.evidenceId) ? 'selected' : ''}`}>
        <input type="checkbox" checked={value.includes(source.evidenceId)} onChange={event => onChange(event.target.checked ? [...value, source.evidenceId] : value.filter(id => id !== source.evidenceId))} />
        <span className="copy"><strong>{source.label}</strong><span className="description">{source.summary || '此筆未提供摘要'}</span><span className="identifier">來源編號：{source.evidenceId}</span></span>
      </label>)}
      {!filtered.length && <p className="empty">{selectedOnly ? '沒有符合條件的已選來源。' : '沒有符合條件的來源，請更換關鍵字。'}</p>}
    </div>
    <style jsx>{`
      .evidence-picker{min-width:0;margin:22px 0;padding:18px;border:1px solid #436281;border-radius:14px;background:#101e32;color:#dbeafe}
      legend{padding:0 8px;font-size:18px;font-weight:700}.picker-tools{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap}.search{flex:1;min-width:200px;font-size:15px;color:#bed2e9}
      input[type=search]{display:block;width:100%;box-sizing:border-box;margin-top:8px;padding:12px;border:1px solid #57789a;border-radius:8px;background:#0b1423;color:#f0f6ff;font:inherit}
      button{padding:12px 16px;border:1px solid #57789a;border-radius:9px;background:#1c3554;color:#dbeafe;font:inherit;cursor:pointer}button[aria-pressed=true]{border-color:#6ee7b7;color:#6ee7b7}
      .count{margin:14px 0;color:#9cddcf;font-size:15px}.choices{max-height:380px;overflow:auto;scrollbar-gutter:stable;display:flex;flex-direction:column;gap:12px;padding:2px}
      .choice{display:flex;align-items:flex-start;gap:14px;padding:16px;margin:0;border:1px solid #30445f;border-radius:12px;background:#0b1525;cursor:pointer}.choice:hover{border-color:#83b9eb}.choice.selected{border-color:#3ca88c;background:#11332e}
      .choice input{flex:0 0 auto;width:20px;height:20px;margin:4px 0 0;accent-color:#34d399}.copy{display:flex;flex-direction:column;gap:8px;min-width:0;overflow-wrap:anywhere}.copy strong{font-size:18px;color:#ecf4ff}.description{font-size:16px;line-height:1.8;color:#d0dfef}.identifier{font-size:14px;line-height:1.6;color:#a5bcd6;font-family:Consolas,monospace}
      .empty{padding:16px;line-height:1.7}input:focus-visible,button:focus-visible{outline:2px solid #7dd3fc;outline-offset:3px}
      @media(max-width:600px){.evidence-picker{padding:12px}.choice{padding:12px}.picker-tools button{width:100%}}
    `}</style>
  </fieldset>;
}
