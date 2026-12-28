import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../lib/userMessages';

const EMPTY_METADATA = { source_event: '', report_no: '', source_time: '', project_id: '' };
const displayTime = value => value ? value.replace('T', ' ').replace(/\+08:00$/, '（臺北時間）') : '未提供';
async function requestImport(body, signal) {
  const response = await fetch('/api/emic-a3a-import', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal });
  const result = await response.json();
  if (!response.ok || !result.ok) return { failed: true, message: serverErrorMessage(result, 'A3a 處理失敗') };
  return { failed: false, result };
}
function fileContents(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1]);
    reader.onerror = () => resolve(null);
    reader.readAsDataURL(file);
  });
}

export default function A3aImportDialog({ event, allowed, disabled, selection, onSelect }) {
  const [mounted, setMounted] = useState(false);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [records, setRecords] = useState([]);
  const [upload, setUpload] = useState(null);
  const [preview, setPreview] = useState(null);
  const [metadata, setMetadata] = useState(EMPTY_METADATA);
  const [confirmed, setConfirmed] = useState(false);
  const dialog = useRef(null);
  const request = useRef(null);
  const trigger = useRef(null);
  useEffect(() => { setMounted(true); return () => request.current?.abort(); }, []);
  useEffect(() => {
    request.current?.abort(); setOpen(false); setPreview(null); setUpload(null); setRecords([]);
    setMetadata(EMPTY_METADATA); setConfirmed(false); setError(''); setBusy(false);
  }, [event]);
  useEffect(() => {
    if (!dialog.current) return;
    if (open && !dialog.current.open) dialog.current.showModal();
    if (!open && dialog.current.open) dialog.current.close();
  }, [open, mounted]);
  const close = () => { request.current?.abort(); setOpen(false); setBusy(false); trigger.current?.focus(); };
  const startRequest = () => {
    request.current?.abort(); const controller = new AbortController(); request.current = controller;
    setBusy(true); setError(''); return controller;
  };
  async function show() {
    setOpen(true); const controller = startRequest();
    try {
      const outcome = await requestImport({ operation: 'list', targetEvent: event }, controller.signal);
      if (outcome.failed) setError(outcome.message); else setRecords(outcome.result.records);
    }
    catch (failure) { if (failure.name !== 'AbortError') setError(NETWORK_ERROR_MESSAGE); }
    finally { if (request.current === controller) setBusy(false); }
  }
  async function inspect(file) {
    setPreview(null); setUpload(null); setConfirmed(false); setMetadata(EMPTY_METADATA);
    if (!file) return;
    if (file.size > 4 * 1024 * 1024 || !/\.(xlsx|xls|ods)$/i.test(file.name)) { setError('請選擇不超過 4 MB 的 Excel 或 ODS 檔案。'); return; }
    const controller = startRequest();
    try {
      const fileBase64 = await fileContents(file);
      if (controller.signal.aborted) return;
      if (fileBase64 === null) { setError('檔案讀取失敗'); return; }
      const data = { fileName: file.name, fileBase64 };
      const outcome = await requestImport({ operation: 'preview', ...data }, controller.signal);
      if (outcome.failed) { setError(outcome.message); return; }
      const result = outcome.result;
      setUpload(data); setPreview(result.preview); setMetadata({ ...EMPTY_METADATA, ...result.preview.metadata });
    } catch (failure) { if (failure.name !== 'AbortError') setError(NETWORK_ERROR_MESSAGE); }
    finally { if (request.current === controller) setBusy(false); }
  }
  async function save() {
    const controller = startRequest();
    try {
      const outcome = await requestImport({ operation: 'save', ...upload, metadata,
        targetEvent: event, reviewConfirmed: confirmed }, controller.signal);
      if (outcome.failed) { setError(outcome.message); return; }
      onSelect(outcome.result.record); close();
    } catch (failure) { if (failure.name !== 'AbortError') setError(NETWORK_ERROR_MESSAGE); }
    finally { if (request.current === controller) setBusy(false); }
  }
  return <div className="a3a-import">
    <div className="a3a-source-info">
      <div className="a3a-source-label"><span>人車裝備資料 · 柒章</span><span className={`a3a-source-badge${selection ? ' is-selected' : ''}`}>{selection ? '已選用 EMIC A3a' : '尚未選用 A3a'}</span></div>
      {selection ? <div className="a3a-selected"><strong>{selection.metadata.source_event}<span className="a3a-report-number">{selection.metadata.report_no}</span></strong><span className="a3a-source-time">來源時間：{displayTime(selection.metadata.source_time)}</span></div>
        : <p className="a3a-empty">{event ? '可引用主機已保存的版本，或匯入新的 Excel／ODS。' : '先選擇看板事件，再匯入人車明細。'}</p>}
    </div>
    <div className="a3a-source-actions">
      <button ref={trigger} type="button" onClick={show} disabled={!allowed || disabled || !event} className="a3a-open">匯入／選擇 EMIC A3a</button>
      {selection && <button type="button" className="a3a-clear" disabled={disabled} onClick={() => onSelect(null)}>取消引用，使用看板資料</button>}
    </div>
    {mounted && createPortal(<dialog ref={dialog} className="a3a-dialog" onCancel={close} aria-labelledby="a3a-title">
      <header><h2 id="a3a-title">匯入 EMIC A3a 人車明細</h2><button type="button" onClick={close}>關閉</button></header>
      <p>本系統事件：<strong>{event}</strong></p>
      <p>選定一份已審核 A3a，供快速產報的柒章直接引用。來源報別獨立保存；不做跨來源比對，不與看板或其他報別加總。</p>
      {error && <p role="alert" className="a3a-error">{error}</p>}
      {busy && <p role="status">正在處理 A3a 資料…</p>}
      <section aria-label="已保存的 A3a 版本"><h3>使用已匯入版本</h3>
        {!records.length && !busy && <p>此事件尚無已保存的匯入版本。</p>}
        {records.map(record => <div key={record.import_id} className="a3a-record"><div><strong>{record.metadata.source_event}／{record.metadata.report_no}</strong><p>來源：{displayTime(record.metadata.source_time)}；匯入：{displayTime(record.imported_at)}<br />{record.file_name}；{record.coverage.town_count} 個鄉鎮有列</p></div><button type="button" disabled={busy} onClick={() => { onSelect(record); close(); }}>引用此版本</button></div>)}
      </section>
      <section aria-label="匯入新檔"><h3>匯入新檔案</h3>
        <label className="a3a-file">A3a Excel／ODS 檔案（最多 4 MB）<input type="file" accept=".xlsx,.xls,.ods" disabled={busy} onChange={e => inspect(e.target.files?.[0])} /></label>
        {preview && <>
          <p role="status">已辨識 {preview.coverage.town_count} 個鄉鎮、{preview.coverage.mapped_field_count} 個數值欄；{preview.coverage.missing_cell_count} 格未提供。</p>
          <div className="a3a-fields">{[['source_event', '來源事件'], ['report_no', '來源報別'], ['source_time', '來源時間（臺北時間）'], ['project_id', '來源專案代碼（選填）']].map(([key, label]) => <label key={key}>{label}<input aria-label={label} value={metadata[key] || ''} disabled={busy} readOnly={Boolean(preview.metadata?.[key])} onChange={e => setMetadata({ ...metadata, [key]: e.target.value })} placeholder={key === 'source_time' ? '2026/10/23 18:00' : ''} /><small>{preview.metadata?.[key] ? '由原檔讀取' : '原檔未辨識，請依 EMIC 補登'}</small></label>)}</div>
          <div className="a3a-table"><table><caption>將引用的柒章數值（合計保留原檔）</caption><thead><tr>{preview.headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead><tbody>{preview.rows.map(row => <tr key={row.town}><th scope="row">{row.town}</th>{preview.headers.slice(1).map(field => <td key={field}>{row.values[field] ?? '未提供'}</td>)}</tr>)}</tbody></table></div>
          {preview.warnings.length > 0 && <ul className="a3a-warnings">{preview.warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul>}
          <label className="a3a-confirm"><input type="checkbox" checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />我已確認這份來源與「{event}」為同一事件，且為 EMIC 已審核版本。</label>
          <p className="a3a-hint">確認內容會連同檔案雜湊、原始儲存格、來源時間及匯入時間保存。空白不補零，未使用的單位不併入民間或海巡。</p>
          <button type="button" className="a3a-save" onClick={save} disabled={busy || !confirmed || !['source_event', 'report_no', 'source_time'].every(key => metadata[key]?.trim())}>保存並選用此版本</button>
        </>}
      </section>
    </dialog>, document.body)}
    <style jsx global>{`
      .quick-report-card .a3a-import{display:flex;flex-direction:row;align-items:center;justify-content:space-between;gap:24px;margin:0;padding-top:20px;width:100%;min-width:0}.quick-report-card .a3a-source-info{flex:1;min-width:0}.a3a-source-label{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px;color:#b5c7d9;font-size:13px}.a3a-source-badge{padding:2px 8px;border:1px solid #52667b;border-radius:5px;color:#cfdae7;font-size:12px}.a3a-source-badge.is-selected{border-color:#316d68;color:#94e0d3;background:#153d3e}
      .quick-report-card .a3a-selected{max-width:none;gap:5px}.a3a-selected strong{display:flex;align-items:center;gap:10px;flex-wrap:wrap;overflow-wrap:anywhere;font-size:16px;color:#f0f5fb}.a3a-report-number{white-space:nowrap;border-left:1px solid #566d82;padding-left:10px;color:#c7dbea;font-size:14px;font-weight:500}.a3a-source-time{color:#bacbdb;font-size:13px;font-variant-numeric:tabular-nums}.a3a-empty{margin:0;color:#c6d5e3;font-size:14px}
      .a3a-source-actions{display:flex;flex-direction:column;align-items:flex-end;gap:6px;flex-shrink:0}.quick-report-card .a3a-open{min-height:42px;padding:8px 14px;background:#1c344d;color:#e3eef9;border:1px solid #52708c;font-size:14px!important;font-weight:500}.quick-report-card .a3a-open:hover:not(:disabled){background:#274663}.quick-report-card .a3a-clear{min-height:32px;padding:4px 0;background:transparent;color:#b4c8da;border:0;border-radius:4px;font-size:13px!important}.quick-report-card .a3a-clear:hover:not(:disabled){color:#fff;text-decoration:underline}
      @media(max-width:800px){.quick-report-card .a3a-import{align-items:flex-start;flex-direction:column;gap:14px}.a3a-source-actions{flex-direction:row;flex-wrap:wrap;align-items:center;gap:14px}.quick-report-card .a3a-clear{min-height:42px}}@media(max-width:480px){.a3a-source-actions{width:100%}.quick-report-card .a3a-open{width:100%}.quick-report-card .a3a-clear{margin-left:auto}}
      .a3a-import{display:inline-flex;flex-direction:column;gap:8px;vertical-align:top;margin-left:10px}.a3a-open,.a3a-import button,.a3a-dialog button{font:inherit;padding:10px 14px;border:1px solid #608398;border-radius:8px;background:#fff;color:#18344a;cursor:pointer}.a3a-import button:disabled,.a3a-dialog button:disabled{opacity:.55;cursor:not-allowed}.a3a-selected{display:flex;gap:6px;flex-direction:column;font-size:13px;max-width:420px}.a3a-hint{font-size:13px;color:#52647a}.a3a-dialog{box-sizing:border-box;width:min(1180px,95vw);max-height:92vh;overflow:auto;padding:24px;border:1px solid #94a3b8;border-radius:16px;background:#f8fafc;color:#172b43;font-family:Arial,sans-serif}.a3a-dialog::backdrop{background:#071426bd}.a3a-dialog header,.a3a-record{display:flex;justify-content:space-between;align-items:center;gap:14px}.a3a-dialog h2{margin:0}.a3a-dialog p{line-height:1.65}.a3a-dialog section{border-top:1px solid #cbd5e1;margin-top:20px;padding-top:10px}.a3a-record{padding:12px;border:1px solid #cbd5e1;border-radius:8px;margin:8px 0;background:#fff}.a3a-record p{font-size:13px;margin-bottom:0}.a3a-file,.a3a-fields label{display:flex;flex-direction:column;gap:6px}.a3a-file input{margin:8px 0}.a3a-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:16px 0}.a3a-fields input{font:inherit;padding:10px;color:#172b43;background:white;border:1px solid #94a3b8;border-radius:6px}.a3a-fields input[readonly]{background:#e8eef3}.a3a-fields small{color:#52647a}.a3a-table{overflow:auto;max-height:360px;background:white;margin:18px 0}.a3a-table table{border-collapse:collapse;font-size:13px;width:100%}.a3a-table th,.a3a-table td{border:1px solid #94a3b8;padding:8px;min-width:58px;text-align:center;white-space:nowrap}.a3a-table th{background:#e8f2f4}.a3a-table caption{text-align:left;font-weight:700;padding:10px}.a3a-error{background:#fee2e2;color:#991b1b;padding:12px}.a3a-warnings{background:#fff6d8;padding:16px 32px;line-height:1.6}.a3a-confirm{display:flex;gap:10px;align-items:flex-start;line-height:1.7}.a3a-confirm input{margin-top:7px}.a3a-dialog .a3a-save{background:#0f766e;color:white;margin-top:10px}.a3a-dialog :focus-visible{outline:3px solid #0891b2;outline-offset:3px}@media(max-width:650px){.a3a-import{margin:10px 0}.a3a-fields{grid-template-columns:1fr}.a3a-dialog{padding:16px}.a3a-record{align-items:flex-start;flex-direction:column}}
    `}</style>
  </div>;
}
