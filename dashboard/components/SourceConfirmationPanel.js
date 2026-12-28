import { useEffect, useRef, useState } from 'react';
import { sourceCandidateKey } from '../lib/sourceCandidateKey';
import ReportSourcesPanel from './ReportSourcesPanel';
import EvidencePicker from './EvidencePicker';
import { extractReportSources } from '../lib/reportSources';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../lib/userMessages';

export default function SourceConfirmationPanel({ session, canRecord, onSaved, candidateRequest }) {
  const container = useRef(null);
  const editor = useRef(null);
  const manuallyEdited = useRef(false);
  const [editingRecord, setEditingRecord] = useState(null);
  const [activeCandidate, setActiveCandidate] = useState(null);
  const [department, setDepartment] = useState('');
  const [contact, setContact] = useState('');
  const [result, setResult] = useState('');
  const [evidenceIds, setEvidenceIds] = useState([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const sources = extractReportSources(session.draftReport).filter(source => source.evidenceId);
  useEffect(() => {
    if (!candidateRequest || candidateRequest.sessionId !== session.id) return;
    if (editor.current) editor.current.open = true;
    container.current?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
    container.current?.focus({ preventScroll: true });
    if (!canRecord) { setMessage('您可查看此疑點，但沒有新增查證紀錄的權限。'); return; }
    if (manuallyEdited.current || busy) {
      setMessage('已定位新疑點；原本未保存的填寫內容已保留，請先處理原紀錄，再點選新疑點帶入。');
      return;
    }
    setActiveCandidate(candidateRequest);
    const existing = candidateRequest.confirmation || null;
    setEditingRecord(existing);
    setContact(existing?.contact || '');
    setResult(existing?.result || '');
    setDepartment(existing?.department || candidateRequest.department || '');
    const linked = sources.some(source => source.evidenceId === candidateRequest.evidence_id);
    setEvidenceIds(existing?.evidenceIds || (linked ? [candidateRequest.evidence_id] : []));
    setMessage(existing ? '已載入保存紀錄；修改後請按更新查證紀錄。' : linked ? '已帶入局處與來源；尚未保存，請實際查證後填寫聯繫對象及結果。' : '此疑點的來源不在本版可選證據中，未自動連結；請先核對來源。');
  }, [candidateRequest]);
  const save = async event => {
    event.preventDefault();
    if (sources.length && !evidenceIds.length) { setMessage('請至少勾選一筆查證來源，再保存紀錄。'); return; }
    setBusy(true); setMessage('');
    try {
      const response = await fetch('/api/hitl/source-confirmations', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sessionId: session.id, department, contact, result, evidenceIds, candidateKey: activeCandidate ? sourceCandidateKey(activeCandidate) : editingRecord?.candidateKey, recordId: editingRecord?.id, recordVersion: editingRecord?.version || 1 }) });
      const data = await response.json();
      if (!response.ok || !data.success) { setMessage(serverErrorMessage(data, '儲存失敗，請重試。')); return; }
      manuallyEdited.current = false;
      setEditingRecord(data.confirmation);
      setActiveCandidate(current => current ? { ...current, confirmation: data.confirmation } : null);
      setDepartment(data.confirmation.department); setContact(data.confirmation.contact); setResult(data.confirmation.result); setEvidenceIds(data.confirmation.evidenceIds);
      setMessage('查證紀錄已保存。'); onSaved(data.confirmation);
    } catch (error) { setMessage(NETWORK_ERROR_MESSAGE); } finally { setBusy(false); }
  };
  return <section className="confirmation" ref={container} tabIndex={-1} aria-label="局處查證紀錄">
    <h4>局處查證紀錄</h4>
    <p>目前卷宗：{session.id} · {session.metadata?.revisionVersion ? `第 ${session.metadata.revisionVersion} 版修訂` : '原始草稿'} · 已保存 {session.sourceConfirmations?.length || 0} 筆查證紀錄</p>
    {session.metadata?.parentSessionId && <p>這是修訂版的獨立紀錄；上一版的查證紀錄不會自動算入本版。要查看上一版，請使用「返回上一版報告審核」。</p>}
    <p>聯繫對象是協助確認資料的承辦人，不代表看板修改者。查證紀錄不會自行修改報告或解除數值檢核；資料有變動仍須回來源訂正後重新產報。</p>
    {activeCandidate?.sessionId === session.id && <aside><strong>{activeCandidate.confirmation ? "本次問題（已登錄查證紀錄）" : "本次問題（尚未登錄查證紀錄）"}</strong><p>{activeCandidate.department} · {activeCandidate.evidence_id}</p><p>{activeCandidate.quote}</p><p>{activeCandidate.question}</p></aside>}
    {canRecord && <details ref={editor}><summary>新增查證紀錄</summary><form onSubmit={save}>
      <fieldset disabled={busy}>
        <label>確認局處<input required maxLength={100} value={department} onChange={event => { manuallyEdited.current = true; setDepartment(event.target.value); }} placeholder="例如：社會處" /></label>
        <label>聯繫對象<input required maxLength={100} value={contact} onChange={event => { manuallyEdited.current = true; setContact(event.target.value); }} placeholder="姓名或值勤職稱，例如：社會處進駐承辦人" /></label>
        {sources.length ? <EvidencePicker required sources={sources} value={evidenceIds} onChange={ids => { manuallyEdited.current = true; setEvidenceIds(ids); }} /> : <p>此卷宗未保存可選的來源證據；紀錄會標示「來源未連結」，請在說明中寫明查證依據。</p>}
        <label>確認結果／更正原因<textarea required maxLength={4000} value={result} onChange={event => { manuallyEdited.current = true; setResult(event.target.value); }} placeholder="例如：已向社會處進駐承辦人確認，人數增加原因為新增收容；已請來源局處更新看板。" /></label>
        <button type="submit">{busy ? '保存中…' : editingRecord ? '更新查證紀錄' : '保存查證紀錄'}</button>
      </fieldset>
    </form></details>}
    {message && <p role="status">{message}</p>}
    {!session.sourceConfirmations?.length && <p>尚無已保存的查證紀錄。</p>}
    {(session.sourceConfirmations || []).map(record => <article key={record.id}>
      <strong>{record.department} · 聯繫對象：{record.contact}</strong>
      <p className="hash">保存於卷宗：{record.sessionId || '舊紀錄未標示'} · 報告：{record.runId || '未標示'}。此紀錄對應保存當時的草稿，不代表其他版本已完成查證。</p>
      <p>登錄者：{record.recordedBy.displayName || record.recordedBy.username} · 登錄時間：{new Date(record.recordedAt).toLocaleString('zh-TW')}</p>
      <p>{record.result}</p>
      {canRecord && <button type="button" disabled={busy} onClick={() => {
        if (manuallyEdited.current) { setMessage('請先保存目前的修改，再開啟其他紀錄。'); return; }
        setEditingRecord(record); setDepartment(record.department); setContact(record.contact); setResult(record.result); setEvidenceIds(record.evidenceIds || []);
        if (!activeCandidate || !record.evidenceIds?.includes(activeCandidate.evidence_id)) setActiveCandidate(null);
        if (editor.current) editor.current.open = true;
        container.current?.scrollIntoView?.({block:'start',behavior:'smooth'});
        setMessage(activeCandidate && record.evidenceIds?.includes(activeCandidate.evidence_id) ? '已載入既有紀錄；更新後將連結目前疑點，請確認內容對應。' : '已載入既有紀錄；修改後按更新查證紀錄。');
      }}>修改此筆紀錄</button>}
      {!record.candidateKey && <p>舊紀錄尚未連結個別疑點。先從黃色清單選擇對應疑點，再按此筆的「修改此筆紀錄」並更新，即可連結。</p>}
      {record.history?.length > 0 && <details><summary>查看修改歷程（{record.history.length} 次）</summary>{record.history.map((old, index) => <p key={index}>第 {old.version || 1} 版 · {old.recordedAt} · {old.recordedBy?.displayName || old.recordedBy?.username}：{old.department}／{old.contact}／{old.result}</p>)}</details>}
      <details><summary>查看此次綁定的來源證據</summary>
        {record.sourceStatus === 'unavailable' ? <p>來源未連結，請依查證說明審查。</p> : <ReportSourcesPanel sources={extractReportSources({ sources: record.sourceSnapshots })} />}
        <p className="hash">查證對應草稿指紋：{record.draftHash}</p>
      </details>
    </article>)}
    <style jsx>{`
      .confirmation{border-top:1px solid #415779;margin-top:18px;padding-top:12px}h4{font-size:17px;margin:8px 0}p{line-height:1.6;white-space:pre-wrap}summary{color:#93c5fd;cursor:pointer}
      fieldset{border:0;padding:0}label{display:block;margin:12px 0}input,textarea,select{display:block;width:100%;box-sizing:border-box;margin-top:6px;padding:10px;border:1px solid #6085b8;border-radius:8px;background:#0b1220;color:#e2edfb}textarea{min-height:100px;resize:vertical}select{min-height:110px}
      button{padding:10px 16px;border:1px solid #6085b8;border-radius:8px;color:white;background:#24466e;cursor:pointer}article{border:1px solid #415779;border-radius:10px;margin:14px 0;padding:14px}.hash{font-size:12px;overflow-wrap:anywhere;color:#9bb2cf}
      aside{border:1px solid #d69e28;background:#302718;color:#fef3c7;border-radius:10px;padding:14px;margin:12px 0;overflow-wrap:anywhere}.confirmation{scroll-margin-top:20px}
    `}</style>
  </section>;
}
