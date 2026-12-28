import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import A3aImportDialog from './A3aImportDialog';
import useA3aSelection from '../lib/useA3aSelection';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../lib/userMessages';

const dispatchGroups = ['消防', '義消', '民間', '警察', '義警', '民防', '國軍', '海巡'];
const dispatchHeaders = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)', ...dispatchGroups.flatMap(name => [`${name}(人)`, `${name}(車)`])];

function DispatchHeader() {
  return <thead>
    <tr>{['鄉鎮市', '受困人數（人）', '搶救災民人數（人）', '支援送水勤務（次）'].map(label => <th key={label} rowSpan={3} scope="col">{label}</th>)}<th colSpan={16} scope="colgroup">出動救災人員裝備（人次、輛次、艘次、架次）</th></tr>
    <tr>{dispatchGroups.map(name => <th key={name} colSpan={2} scope="colgroup">{name === '民間' ? '民間救難團體' : name === '海巡' ? '其他（海巡）' : name}</th>)}</tr>
    <tr>{dispatchGroups.flatMap(name => ['人', '車'].map(unit => <th key={`${name}-${unit}`} scope="col">{unit}</th>))}</tr>
  </thead>;
}

// React text nodes deliberately render source/user HTML and links as text.
function DraftPreview({ markdown }) {
  const lines = String(markdown || '').split('\n');
  const blocks = [];
  let chapter = 0;
  let section = 0;
  const chapters = ['壹', '貳', '參', '肆', '伍', '陸', '柒', '捌'];
  const sections = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十'];
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (!line.trim()) continue;
    if (line.trim().startsWith('|')) {
      const rows = [];
      const key = i;
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        const cells = lines[i].trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim());
        if (!cells.every(cell => /^:?-+:?$/.test(cell))) rows.push(cells);
        i += 1;
      }
      i -= 1;
      const dispatch = rows[0]?.join('|') === dispatchHeaders.join('|');
      blocks.push(<div className="draft-table" key={key}><table className={dispatch ? 'dispatch-report-table' : undefined}>{dispatch ? <DispatchHeader /> : <thead><tr>{(rows[0] || []).map((cell, j) => <th key={j}>{cell}</th>)}</tr></thead>}<tbody>{rows.slice(1).map((row, r) => <tr key={r}>{row.map((cell, c) => <td key={c}>{cell}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    const match = line.match(/^(#{1,6})\s+(.*)$/);
    if (match) {
      const level = match[1].length;
      let prefix = '';
      if (level === 2) { prefix = `${chapters[chapter++] || chapter}、`; section = 0; }
      if (level === 3) prefix = `${sections[section++] || section}、`;
      const Tag = `h${level}`;
      blocks.push(<Tag key={i}>{prefix}{match[2]}</Tag>);
    } else blocks.push(<p key={i}>{line}</p>);
  }
  return <article className="draft-paper">{blocks}</article>;
}

export default function QuickReportDraft({ event = '', seq = null, user }) {
  const [mounted, setMounted] = useState(false);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [downloadingCases, setDownloadingCases] = useState(false);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState(null);
  const [markdown, setMarkdown] = useState('');
  const [editing, setEditing] = useState(false);
  const allowed = user && ['admin', 'reviewer', 'editor'].includes(user.role);
  const a3a = useA3aSelection({ event, user, allowed });
  const a3aSelection = a3a.selection;
  const dialog = useRef(null);
  const trigger = useRef(null);
  const request = useRef(null);
  useEffect(() => { setMounted(true); return () => request.current?.abort(); }, []);
  useEffect(() => {
    if (!dialog.current) return;
    if (open && !dialog.current.open) dialog.current.showModal();
    if (!open && dialog.current.open) dialog.current.close();
  }, [open, mounted]);

  async function generate() {
    if (a3a.loading || a3a.error) return;
    setOpen(true);
    setBusy(true);
    setError('');
    setDraft(null);
    setMarkdown('');
    setEditing(false);
    request.current?.abort();
    request.current = new AbortController();
    try {
      const response = await fetch('/api/report-layout-preview', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ event, seq, ...(a3aSelection?.target_event === event ? { a3aImportId: a3aSelection.import_id } : {}) }), signal: request.current.signal,
      });
      const result = await response.json();
      if (!response.ok || !result.ok) { setError(serverErrorMessage(result, '草稿產生失敗。')); return; }
      setDraft(result);
      setMarkdown(result.md);
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(NETWORK_ERROR_MESSAGE);
    } finally { setBusy(false); }
  }

  async function download() {
    setDownloading(true);
    setError('');
    try {
      // Re-render the current editor contents and issue a fresh draft-only token.
      const response = await fetch('/api/report-draft-docx', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ md: markdown, event: draft.event, seq: draft.seq,
          statisticsCutoff: draft.statisticsCutoff, sources: draft.sources, draftType: 'layout' }),
      });
      const result = await response.json();
      if (!response.ok || !result.ok) { setError(serverErrorMessage(result, 'Word 草稿產生失敗。')); return; }
      const link = document.createElement('a');
      link.href = `/api/board/download?token=${encodeURIComponent(result.downloadToken)}`;
      link.click();
    } catch (failure) { setError(NETWORK_ERROR_MESSAGE); }
    finally { setDownloading(false); }
  }

  async function downloadCases() {
    setDownloadingCases(true);
    setError('');
    try {
      const response = await fetch('/api/report-open-cases', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshotId: draft.snapshotId }),
      });
      if (!response.ok) {
        const failure = await response.json();
        setError(serverErrorMessage(failure, '未結案件總表下載失敗。'));
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      const filename = response.headers.get('Content-Disposition')?.match(/filename\*=UTF-8''([^;]+)/)?.[1];
      link.download = filename ? decodeURIComponent(filename) : '未結案件總表.xlsx';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) { setError(NETWORK_ERROR_MESSAGE); }
    finally { setDownloadingCases(false); }
  }

  const close = () => { setOpen(false); trigger.current?.focus(); };
  return <>
    <section className="quick-report-card" aria-label="快速產報與人車資料">
      <div className="quick-report-heading">
        <div className="quick-report-intro">
          <span className="quick-report-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="M7 3h7l4 4v14H6V3h1Z"/><path d="M14 3v5h4M9 12h6M9 16h6"/></svg></span>
          <div><h2>快速產報<span>版型草稿</span></h2><p>直接產生可編輯的 Word，方便調整報告內容與版型。</p></div>
        </div>
        <button ref={trigger} type="button" onClick={generate} disabled={!allowed || busy || downloading || a3a.loading || Boolean(a3a.error)}
          className="quick-draft-trigger" title="直接套用資料產生 Word 版型草稿，不執行比對或 AI 評分">
          {busy ? '快速產報中…' : '快速產報（不比對）'}<span aria-hidden="true">→</span>
        </button>
      </div>
      <A3aImportDialog event={event} allowed={allowed} disabled={busy || downloading || a3a.loading} selection={a3aSelection} onSelect={a3a.select} />
      {a3a.loading && <p className="quick-report-note" role="status">正在確認先前選用的 A3a 版本…</p>}
      {a3a.note && <details className="quick-report-note"><summary>版本使用說明<span>僅記住本瀏覽器的選擇，來源未自動更新</span></summary><p>{a3a.note}</p></details>}
      {a3a.error && <p role="alert" className="draft-error">{a3a.error} <button type="button" onClick={() => a3a.select(null)}>取消先前引用，使用看板資料</button></p>}
      {allowed && event && !a3aSelection && !a3a.loading && !a3a.error && <p className="quick-report-note">柒章尚未選用 A3a：如需 EMIC 鄉鎮人車數，請先按「匯入／選擇 EMIC A3a」引用已保存版本。</p>}
    </section>
    {mounted && createPortal(<dialog ref={dialog} onCancel={close} aria-labelledby="quick-draft-title" className="quick-draft-dialog">
      <header><div><span className="draft-label">版型調整</span><h2 id="quick-draft-title">快速產報草稿</h2></div><button type="button" onClick={close}>關閉</button></header>
      <p className="draft-notice">不執行跨來源比對、跨報檢核或 AI 評分。可編輯內容、預覽及下載 Word 草稿；正式發布仍需完成原有流程。</p>
      <p>{draft ? `${draft.event}／${draft.boardAvailable === false ? '章節骨架（未取得看板報次）' : `第 ${draft.seq} 報`}` : event ? `${event}／${seq ? `第 ${seq} 報` : '最新看板報次'}` : '未選看板事件：產生章節骨架並加入水利署水位及台電停電資料。'}</p>
      <p className="draft-hint">水位主表列出所有取得的臺東測站，依一級、二級、三級警戒、未達警戒、無法判定排序；缺值或過期者保留站名與狀態，沒有固定九站名單。看板可用明細優先，不足時讀水利署及有效保存快照；各來源時間分列。</p>
      {busy && <p role="status">正在重新查詢看板、氣象署、台電、水利署及 EMIC 案件並套用 Word 範本，請稍候…</p>}
      {error && <p role="alert" className="draft-error">{error}</p>}
      {draft && <>
        {draft.refreshStatus?.length > 0 && <details className="draft-source" open>
          <summary>本次資料更新結果（來源更新時間可能早於產報時間）</summary>
          <ul>{draft.refreshStatus.map(source => <li key={source.label}>
            <strong>{source.label}：{source.status}</strong>
            {source.source_time && `；資料時間 ${source.source_time}`}。{source.detail}
          </li>)}</ul>
        </details>}
        {draft.dispatchImport && <p className="draft-notice">柒章採用 EMIC A3a：{draft.dispatchImport.metadata.source_event}／{draft.dispatchImport.metadata.report_no}；來源時間 {draft.dispatchImport.metadata.source_time}。引用已保存版本，未與其他來源比對。</p>}
        {draft.riverSelection && <p className="draft-notice" role="status">河川水位：{{ board: '採用看板明細', wra: '採用水利署資料', snapshot: '已啟動保存快照備援', unavailable: '無可用水位資料，待確認', disabled: '水利署備援已停用' }[draft.riverSelection.mode]}。{draft.riverSelection.reason_text}。{!['board', 'disabled'].includes(draft.riverSelection.mode) && `即時 ${draft.riverSelection.live_count} 站／快照備援 ${draft.riverSelection.cache_count} 站／無有效資料 ${draft.riverSelection.unavailable_count} 站；有效觀測達警戒 ${draft.riverSelection.alert_count ?? '待確認'} 站。${draft.riverSelection.scope_complete === false ? '目前測站名單未完整取得，涵蓋範圍待確認。' : ''}來源、時間與未採用原因詳見參、三。`}</p>}
        <div className="draft-controls"><button type="button" aria-pressed={!editing} onClick={() => setEditing(false)}>預覽</button><button type="button" aria-pressed={editing} onClick={() => setEditing(true)}>編輯內容</button><span>{markdown !== draft.md ? '已編輯，尚未檢核' : '原始版型草稿'}</span></div>
        {editing ? <label className="draft-editor">草稿內容（可修改標題、文字及表格）<textarea value={markdown} onChange={e => setMarkdown(e.target.value)} spellCheck={false} /></label> : <DraftPreview markdown={markdown} />}
        <details className="draft-source"><summary>資料紀錄與提醒</summary><p>看板來源：{draft.sourceUsed === 'db' ? '災情看板資料庫' : draft.sourceUsed === 'tsv' ? '看板備份快照' : '未載入看板資料'}。{draft.fallbackReason || ''}</p><p>採用快照：{draft.snapshotId}</p><ul>{draft.warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul><p>內容修改不會變更原始快照，編輯後的數值尚未重新核對。</p></details>
        <p className="draft-hint">未結案件總表採用這份草稿的原始 EMIC 資料（Excel），不受編輯區修改影響；要取得新資料請重新產生。{draft.caseSelection?.download_available ? '' : '本報未取得有效案件資料，暫不能下載總表。'}</p>
      </>}
      <footer><button type="button" onClick={generate} disabled={busy || downloading || downloadingCases || a3a.loading || Boolean(a3a.error)}>重新產生</button><button type="button" className="draft-download" onClick={download} disabled={!draft || busy || downloading || !markdown.trim()}>{downloading ? 'Word 產生中…' : '下載 Word 草稿'}</button><button type="button" onClick={downloadCases} disabled={!draft?.caseSelection?.download_available || busy || downloadingCases}>{downloadingCases ? '總表產生中…' : '下載未結案件總表'}</button></footer>
    </dialog>, document.body)}
    <style jsx global>{`
      .quick-report-card{box-sizing:border-box;flex:1 1 100%;min-width:0;width:100%;padding:22px 24px;border:1px solid #30475f;border-radius:14px;background:#132338;color:#edf4fb;line-height:1.6}
      .quick-report-heading{display:flex;align-items:center;justify-content:space-between;gap:20px;padding-bottom:20px;border-bottom:1px solid #30475f}
      .quick-report-intro{display:flex;align-items:center;gap:14px;min-width:0}.quick-report-icon{display:grid;place-items:center;flex:0 0 42px;height:46px;border:1px solid #31676a;border-radius:10px;color:#77d9cf;background:#164143}.quick-report-icon svg{width:24px;height:24px}
      .quick-report-card h2{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0;color:#f2f7fc;font-size:21px;line-height:1.5}.quick-report-card h2 span{font-size:12px;font-weight:500;color:#aac0d4;border:1px solid #41566d;border-radius:5px;padding:1px 7px}.quick-report-intro p{margin:4px 0 0;color:#b5c7d9;font-size:14px}
      .quick-report-card .quick-draft-trigger{display:inline-flex;align-items:center;justify-content:center;gap:18px;min-height:46px;flex-shrink:0;white-space:nowrap;background:#107e78!important;border-color:#3fbeb1!important;box-shadow:0 3px 8px #08121e40}.quick-report-card .quick-draft-trigger:hover:not(:disabled){background:#13958b!important}.quick-report-card .quick-draft-trigger span{font-size:20px}
      .quick-report-card .quick-report-note{margin:14px 0 0;padding-top:12px;border-top:1px solid #30475f;color:#b5c7d9;font-size:13px;line-height:1.65}.quick-report-note summary{cursor:pointer;color:#c6d5e3}.quick-report-note summary span{margin-left:12px;color:#a7bdd0}.quick-report-note p{margin:8px 0 0}
      .quick-report-card button:focus-visible,.quick-report-note summary:focus-visible{outline:3px solid #67e8f9;outline-offset:4px}
      @media(max-width:800px){.quick-report-card{padding:18px}.quick-report-heading{align-items:flex-start;flex-direction:column;gap:16px}.quick-report-card .quick-draft-trigger{align-self:flex-end}.quick-report-intro{align-items:flex-start}.quick-report-note summary span{display:block;margin-left:16px}}
      @media(max-width:480px){.quick-report-card{padding:16px}.quick-report-card .quick-draft-trigger{width:100%}.quick-report-intro{gap:10px}.quick-report-icon{display:none}.quick-report-card h2{font-size:19px}}
      .draft-table .dispatch-report-table th,.draft-table .dispatch-report-table td{padding:6px;min-width:34px;text-align:center;vertical-align:middle;border-color:#172b43;color:#172b43}.draft-table .dispatch-report-table th{background:#fff}
      .quick-draft-trigger{border:1px solid #21b7ae!important;border-radius:10px;padding:11px 16px;background:#115e59!important;color:#fff!important;font-weight:700;cursor:pointer}.quick-draft-trigger:disabled{opacity:.55;cursor:wait}
      .quick-draft-dialog{box-sizing:border-box;width:min(1200px,96vw);max-height:94vh;padding:24px;border:1px solid #94a3b8;border-radius:18px;background:#f1f5f9;color:#172b43;overflow:auto;font-family:Arial,sans-serif}.quick-draft-dialog::backdrop{background:#071426bd}.quick-draft-dialog header,.quick-draft-dialog footer,.draft-controls{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}.quick-draft-dialog h2{margin:6px 0 12px}.quick-draft-dialog p{line-height:1.7}.quick-draft-dialog button{border:1px solid #94a3b8;border-radius:8px;padding:10px 16px;background:white;color:#18344a;cursor:pointer;font:inherit}.quick-draft-dialog button:disabled{opacity:.5;cursor:wait}.quick-draft-dialog button:focus-visible,.quick-draft-trigger:focus-visible{outline:3px solid #0891b2;outline-offset:3px}.draft-label{color:#0f766e;font-weight:700}.draft-notice{background:#fff6d8;padding:12px 16px;border-radius:8px}.draft-hint{color:#52647a;font-size:14px}.draft-error{color:#991b1b;background:#fee2e2;padding:12px}.draft-controls{justify-content:flex-start;margin:16px 0}.draft-controls button[aria-pressed="true"]{background:#164e63;color:white}.draft-editor{display:block;font-weight:700}.draft-editor textarea{box-sizing:border-box;display:block;width:100%;height:58vh;padding:16px;border:1px solid #94a3b8;border-radius:8px;background:#fff;color:#172b43;font:15px/1.7 monospace;margin-top:8px}.draft-paper{background:#fff;padding:32px;border:1px solid #d5dce5;max-height:60vh;overflow:auto;font-family:serif}.draft-paper h1{font-size:24px}.draft-paper h2{font-size:22px;margin-top:24px}.draft-paper h3{font-size:19px;margin-top:18px}.draft-paper p{white-space:pre-wrap}.draft-table{overflow-x:auto;margin:12px 0}.draft-table table{border-collapse:collapse;width:100%;font-size:14px}.draft-table td,.draft-table th{border:1px solid #b0bac9;padding:9px;vertical-align:top;min-width:65px}.draft-table th{background:#edf4f6}.draft-source{margin-top:18px;line-height:1.8;overflow-wrap:anywhere}.draft-source summary{cursor:pointer;font-weight:700}.quick-draft-dialog footer{position:sticky;bottom:-24px;background:#f1f5f9;padding:18px 0;margin-top:12px;justify-content:flex-end;border-top:1px solid #cbd5e1}.quick-draft-dialog .draft-download{background:#0f766e;color:white;border-color:#0f766e}@media(max-width:600px){.quick-draft-dialog{padding:14px}.draft-paper{padding:16px}.quick-draft-dialog footer{bottom:-14px}.draft-editor textarea{height:50vh}}
    `}</style>
  </>;
}
