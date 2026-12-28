import { useEffect, useRef, useState } from 'react';
import ReviewProgressTimer from './ReviewProgressTimer';
import RevisionFailureGuide from './RevisionFailureGuide';
import EvidencePicker from './EvidencePicker';
import ReportDiffView from './ReportDiffView';
import { renderReportHtml } from '../lib/reportMarkdown';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../lib/userMessages';

export default function TextRevisionPanel({ sessionId, refreshKey, sources = [], originalContent = '', onValidatedRevision }) {
  const [data, setData] = useState(null);
  const [editing, setEditing] = useState(false);
  const [view, setView] = useState('original');
  const [content, setContent] = useState('');
  const [reason, setReason] = useState('');
  const [evidenceIds, setEvidenceIds] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [success, setSuccess] = useState('');
  const [historyOpen, setHistoryOpen] = useState(false);
  const [checking, setChecking] = useState(false);
  const [validatedSession, setValidatedSession] = useState(null);
  const saving = useRef(false);
  const feedback = useRef(null);
  useEffect(() => {
    const controller = new AbortController();
    setData(null); setEditing(false); setView('original'); setError(''); setSuccess(''); setValidatedSession(null);
    fetch(`/api/hitl/text-revisions?id=${encodeURIComponent(sessionId)}`, { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        const result = await response.json();
        if (!response.ok || !result.success) {
          if (!controller.signal.aborted) setError(serverErrorMessage(result, '讀取修訂失敗。'));
          return;
        }
        if (!controller.signal.aborted) { setData(result); setContent(result.content); }
      }).catch(() => { if (!controller.signal.aborted) setError(NETWORK_ERROR_MESSAGE); });
    return () => controller.abort();
  }, [sessionId, refreshKey]);
  const save = async () => {
    if (saving.current) return;
    setError(''); setSuccess('');
    if (!reason.trim() || content === data.content) {
      setError(!reason.trim() ? '請先填寫本次文字修改說明，再保存提案。' : '內容尚未變更，不需要保存新版本。');
      return;
    }
    saving.current = true;
    setBusy(true);
    try {
      const response = await fetch('/api/hitl/text-revisions', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sessionId, baseHash: data.baseHash, content, reason, evidenceIds }) });
      const result = await response.json();
      if (!response.ok || !result.success) { setError(serverErrorMessage(result, '儲存失敗。')); return; }
      if (!result.revision?.contentHash) { setError('伺服器未回傳保存版本，請重新整理確認紀錄後再試。'); return; }
      setData(previous => ({ ...previous, content: result.revision.content, baseHash: result.revision.contentHash,
        revisions: [...previous.revisions, result.revision] }));
      setSuccess(`已保存修訂提案 V${result.revision.version}，下方版本紀錄已更新；目前仍待重新檢核。`);
      setReason(''); setEvidenceIds([]); setHistoryOpen(true);
      setValidatedSession(null);
    } catch (error) { setError(NETWORK_ERROR_MESSAGE); } finally {
      saving.current = false; setBusy(false);
      requestAnimationFrame(() => feedback.current?.scrollIntoView({ block: 'nearest' }));
    }
  };
  const revalidate = async () => {
    if (saving.current) return;
    saving.current = true; setBusy(true); setChecking(true); setError(''); setSuccess(''); setValidatedSession(null);
    try {
      const revision = data.revisions.at(-1);
      const response = await fetch('/api/hitl/revalidate-revision', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sessionId, revisionId: revision.id }) });
      const result = await response.json();
      if (!response.ok || !result.success) { setError(serverErrorMessage(result, '重新檢核失敗。')); return; }
      setData(previous => ({ ...previous, revisions: previous.revisions.map(item => item.id === revision.id ? result.revision : item) }));
      setValidatedSession(result.session || null); setHistoryOpen(true);
      setSuccess(result.session ? '修訂版已重新檢核並建立獨立審核卷宗。請開啟修訂版確認內容，再核准；尚未發布。' : '檢核已完成，仍有待處理事項，請查看下方檢核結果。');
    } catch (error) { setError(NETWORK_ERROR_MESSAGE); }
    finally { saving.current = false; setBusy(false); setChecking(false); }
  };
  const openSavedReview = async id => {
    if (saving.current) return;
    saving.current = true; setBusy(true); setError('');
    try {
      const response = await fetch(`/api/hitl/sessions?id=${encodeURIComponent(id)}`, { cache: 'no-store' });
      const result = await response.json();
      if (!response.ok || !result.success || !result.session) { setError(serverErrorMessage(result, '無法讀取修訂卷宗，請稍後再試。')); return; }
      onValidatedRevision(result.session);
    } catch (error) { setError(NETWORK_ERROR_MESSAGE); }
    finally { saving.current = false; setBusy(false); }
  };
  const displayedRevisions = [...(data?.originRevision ? [{...data.originRevision, inherited: true}] : []), ...(data?.revisions || [])];
  const comparisonOriginal = data?.originRevision?.before ?? originalContent;
  const latestRevision = data?.revisions?.at(-1);
  const latestAttempt = latestRevision?.validations?.at(-1);
  const latestReview = latestAttempt?.status === 'ready_for_review' && latestAttempt.sessionId ? latestAttempt : null;
  const blockedAttempt = latestAttempt && !latestReview && !validatedSession;
  return <section className="revisions">
    <h4>報告工作區</h4>
    <p>{data?.originRevision ? `目前審核第 ${data.originRevision.version} 版修訂；下方保留建立此版的原提案。新增修改仍須另存並重新檢核。` : "目前審核本卷宗草稿；保存新的修訂提案後，須重新檢核才能進入修訂版審核。"}</p>
    <details><summary>文字修訂使用說明</summary><ol>
      <li>修改後按保存，才會留下改前、改後、修改人、理由與依據。</li>
      <li>保存後按「重新檢核最新修訂」；來源、格式與語意檢核通過後，另建修訂版審核卷宗，不覆蓋原稿。核准修訂版後才可正式下載。</li>
      <li>人數、數量、地點、時間與處置狀態請回來源訂正。數字相同不代表事實沒有改變。</li>
      <li>改寫含數字的句子可能使來源位置失效，需回來源重新產報；舊報告若未保存檢核快照也須重新產報。</li>
    </ol></details>
    {error && view !== 'edit' && <p role="alert">{error}</p>}
    <nav className="views" aria-label="報告檢視模式">
      <button type="button" disabled={busy} aria-pressed={view === 'original'} onClick={() => setView('original')}>原始草稿</button>
      {(editing || displayedRevisions.length > 0) && <button type="button" disabled={busy} aria-pressed={view === 'proposal'} onClick={() => setView('proposal')}>修訂預覽{editing && content !== data?.content ? '（未儲存）' : ''}</button>}
      {data?.canEdit && <button type="button" disabled={busy} aria-pressed={view === 'edit'} onClick={() => { if (!editing) setContent(data.content); setEditing(true); setView('edit'); }}>編輯修訂提案</button>}
      {(editing || displayedRevisions.length > 0) && <button type="button" disabled={busy} aria-pressed={view === 'diff'} onClick={() => setView('diff')}>與原稿比較</button>}
    </nav>
    {view === 'original' && <div className="document" aria-label="原始草稿內容" dangerouslySetInnerHTML={{ __html: renderReportHtml(originalContent || '尚無報告內容。') }} />}
    {view === 'proposal' && <div className="document" aria-label="修訂提案預覽" dangerouslySetInnerHTML={{ __html: renderReportHtml(content, { preserveBlankLines: true }) }} />}
    {view === 'diff' && <div className="document"><ReportDiffView before={comparisonOriginal} after={content} /></div>}
    {editing && <div hidden={view !== 'edit'}>
      <label>修訂內容<textarea value={content} onChange={event => setContent(event.target.value)} disabled={busy} /></label>
      <label>本次文字修改說明（必填）<textarea className="reason" placeholder="說明這次改了哪些文字及原因，例如：將冗長句子拆分，方便閱讀。" value={reason} onChange={event => setReason(event.target.value)} disabled={busy} /></label>
      {sources.length > 0 && <EvidencePicker sources={sources} value={evidenceIds} onChange={setEvidenceIds} disabled={busy} />}
      <div className="actions"><button type="button" onClick={save} disabled={busy}>{busy && !checking ? '儲存中…' : '保存提案（待重新檢核）'}</button>
        <button type="button" onClick={() => { setEditing(false); setContent(data.content); setView('original'); }} disabled={busy}>取消未儲存修改</button></div>
      <div ref={feedback} aria-live="polite">{busy && !checking && <p role="status">正在保存文字修訂，請稍候…</p>}{error && <p role="alert" className="save-error">操作未完成：{error}</p>}{success && <p role="status" className={blockedAttempt ? 'save-warning' : 'save-success'}>{success}</p>}</div>
    </div>}
    {data?.canEdit && data?.revisions?.length > 0 && <div className="recheck">
      <button type="button" disabled={busy || content !== data.content} onClick={revalidate}>{checking ? '重新檢核中…' : '重新檢核最新修訂'}</button>
      {content !== data.content && <p>請先保存目前的修改，再重新檢核。</p>}
      {checking && <ReviewProgressTimer />}
      {checking && <p role="status" className="checking">正在比對來源、格式、修訂語意及品質評分，請稍候。完成前請保持視窗開啟。</p>}
      {view !== 'edit' && success && <p role="status">{success}</p>}
      {!checking && blockedAttempt && <div className="save-warning" role="status">
        <strong>第 {latestRevision.version} 版修訂尚未取得可開啟的審核卷宗</strong>
        <p>因此目前不顯示「開啟修訂版進行人工審核」按鈕。最新檢核結果如下：</p>
        <RevisionFailureGuide reasons={latestAttempt.reasons} />
        <p>請依原因處理後，再按「重新檢核最新修訂」。若需要修改文字，請先保存新的提案；事實資料有變動則須回來源訂正後重新產報。</p>
      </div>}
      {!validatedSession && latestReview && onValidatedRevision && <button type="button" disabled={busy} onClick={() => openSavedReview(latestReview.sessionId)}>開啟修訂版進行人工審核</button>}
      {validatedSession && onValidatedRevision && <button type="button" disabled={busy} onClick={() => onValidatedRevision(validatedSession)}>開啟修訂版進行人工審核</button>}
    </div>}
    <p>版本數只計算已按「保存提案」的文字修改；「標記需修正」記在上方審核歷程，不會新增文字版本。</p>
    <details open={historyOpen} onToggle={event => setHistoryOpen(event.currentTarget.open)}><summary>已保存的修訂提案（{data ? `${displayedRevisions.length} 版` : error ? '讀取失敗' : '讀取中…'}）</summary>
    {displayedRevisions.map(revision => <details key={revision.id} className="version">
      <summary>修訂提案 V{revision.version} · {revision.validations?.length ? '已有檢核紀錄' : '待重新檢核'} · <span className="actor-chip">{revision.actor?.displayName || revision.actor?.username || "未記錄修改人"}</span> · {new Date(revision.createdAt).toLocaleString('zh-TW')}</summary>
      {revision.inherited && <p>此提案來自上一版卷宗，是目前修訂版的建立依據；不是本卷宗新增的修改。</p>}
      {(revision.validations || []).map(attempt => <div key={attempt.id} className="validation">
        <strong>{attempt.status === 'ready_for_review' ? '檢核通過，待人工審核' : '檢核未通過'} · {new Date(attempt.completedAt).toLocaleString('zh-TW')}</strong>
        <p className="hash">修訂產報：{attempt.runId || attempt.id}</p>
        {!revision.inherited && attempt.status === 'ready_for_review' && attempt.sessionId && onValidatedRevision &&
          <button type="button" disabled={busy} onClick={() => openSavedReview(attempt.sessionId)}>開啟第 {revision.version} 版修訂 的人工審核與逐章建議</button>}
        {attempt.status !== 'ready_for_review' ? <RevisionFailureGuide reasons={attempt.reasons} />
          : <ol>{(attempt.reasons || []).map((message, index) => <li key={index}>{message}</li>)}</ol>}
        {attempt.scorecard && <p>本次 AI 品質評分：{attempt.scorecard.verdict || '未評分'}（沿用現有評分範圍；不代表已核准）</p>}
        {attempt.freshnessWarnings?.length > 0 && <p>資料時效待確認：{attempt.freshnessWarnings.length} 筆，核准前仍須查證。</p>}
      </div>)}
      <p>文字修改說明：{revision.reason}</p><p>依據：{revision.evidenceIds.map(id => { const source = sources.find(item => item.evidenceId === id); return source ? `${source.label}：${source.summary || id}` : id; }).join('；') || '未指定來源；請依文字修改說明審查'}</p>
      <ReportDiffView before={revision.before} after={revision.content} />
      <p className="hash">內容指紋：{revision.contentHash}</p>
    </details>)}
    </details>
    <style jsx>{`
      .actor-chip{display:inline-block;color:#fde68a;background:rgba(245,158,11,.15);border:1px solid #d99c32;border-radius:999px;padding:3px 10px;font-size:.9em;font-weight:700;margin:0 4px}
      .revisions{margin-top:18px;border-top:1px solid #415779;padding-top:12px}h4{font-size:17px;margin:8px 0}p{line-height:1.6}label{display:block;margin:14px 0}
      .recheck,.validation{margin:16px 0;padding:14px;border:1px solid #6085b8;border-radius:8px}.recheck button{margin-right:12px}.checking{border-left:4px solid #60a5fa;padding:12px;animation:pulse 1s ease-in-out infinite alternate}@keyframes pulse{to{opacity:.55}}@media(prefers-reduced-motion:reduce){.checking{animation:none}}
      .save-error{padding:12px;border:1px solid #ef4444;border-radius:8px;color:#fecaca}.save-success{padding:12px;border:1px solid #22c55e;border-radius:8px;color:#bbf7d0}.save-warning{padding:14px;border:1px solid #d99c32;border-radius:8px;background:#302b20;color:#fde68a;margin-top:12px}
      .views{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}.views button[aria-pressed=true]{background:#32639a;border-color:#93c5fd}.document{height:60vh;min-height:300px;overflow:auto;background:#0b1220;padding:20px;border:1px solid #415779;border-radius:10px;line-height:1.8;overflow-wrap:anywhere;margin:12px 0}.document :global(table){border-collapse:collapse;min-width:100%}.document :global(td),.document :global(th){border:1px solid #415779;padding:8px;text-align:left}.document :global(p){white-space:pre-wrap}ol{padding-left:2.8em}li{margin:8px 0}@media(max-width:720px){.document{padding:12px;min-height:220px}.actions{flex-wrap:wrap}}
      textarea,select{display:block;width:100%;box-sizing:border-box;background:#0b1220;color:#e2edfb;border:1px solid #6085b8;border-radius:8px;padding:12px;margin-top:8px}textarea{height:320px;resize:vertical}.reason{height:80px}select{min-height:90px}
      button{background:#24466e;color:white;border:1px solid #6085b8;border-radius:8px;padding:10px;cursor:pointer}button:disabled{opacity:.5;cursor:not-allowed}.actions{display:flex;gap:12px;margin:12px 0}.version{margin:14px 0;padding:12px;border:1px solid #a7792f;border-radius:8px}summary{cursor:pointer}.hash{font-size:12px;overflow-wrap:anywhere;color:#9bb2cf}
    `}</style>
  </section>;
}
