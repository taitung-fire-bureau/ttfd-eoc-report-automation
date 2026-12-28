import { useEffect, useState } from 'react';
import ReportDiffView from './ReportDiffView';
import ReportSourcesPanel from './ReportSourcesPanel';
import TextRevisionPanel from './TextRevisionPanel';
import SourceConfirmationPanel from './SourceConfirmationPanel';
import ChapterReviewPanel from './ChapterReviewPanel';
import RewriteHistoryPanel from './RewriteHistoryPanel';
import ReviewScoreScope from './ReviewScoreScope';
import { extractReportSources } from '../lib/reportSources';
import { reportText, reviewHistory, reviewDecisionLabel } from '../lib/reviewHistory';
import { NETWORK_ERROR_MESSAGE } from '../lib/userMessages';

const timeLabel = value => value ? new Date(value).toLocaleString('zh-TW') : '未記錄';

export default function ReviewEvidenceHistory({ sessionId, refreshKey, onValidatedRevision, candidateRequest, onConfirmationSaved }) {
  const [session, setSession] = useState(null);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [canRecord, setCanRecord] = useState(false);
  useEffect(() => {
    setSession(null);
    setCanRecord(false);
    setError('');
    if (!sessionId) return undefined;
    const controller = new AbortController();
    fetch(`/api/hitl/sessions?id=${encodeURIComponent(sessionId)}`, { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        const data = await response.json();
        if (!response.ok || !data.success) {
          if (!controller.signal.aborted) setError(response.status === 403 ? '您沒有查看此卷宗的權限。' : '無法讀取審核卷宗，請重試。');
          return;
        }
        if (data.session?.id !== sessionId) {
          if (!controller.signal.aborted) setError('回傳卷宗與目前版本不一致，請重新整理。');
          return;
        }
        if (!controller.signal.aborted) { setSession(data.session); setCanRecord(data.canRecordSourceConfirmation === true); }
      }).catch(() => { if (!controller.signal.aborted) setError(NETWORK_ERROR_MESSAGE); });
    return () => controller.abort();
  }, [sessionId, refreshKey, refresh]);
  const history = reviewHistory(session);
  const original = history[0]?.originalDraft || session?.draftReport;
  return <section className="evidence-history">
    <header><h3>修訂與證據歷程</h3><button type="button" onClick={() => setRefresh(value => value + 1)} disabled={!sessionId}>重新整理</button></header>
    {!sessionId ? <p>尚未建立審核卷宗，無可讀取的歷程。</p>
      : error ? <p role="alert">{error}</p> : !session || session.id !== sessionId ? <p>讀取伺服器紀錄中…</p> : <>
        <p>本次產報：{session.runId} · 審核卷宗：{session.id}</p>
        <div className="review-insights">
        <ReviewScoreScope scorecard={session.scorecard} revisionVersion={session.metadata?.revisionVersion} />
        <RewriteHistoryPanel history={session.scorecard?.rewrite_history} />
        <ChapterReviewPanel review={session.scorecard?.chapter_review} />
        </div>
        {session.metadata?.parentSessionId && <p>目前為第 {session.metadata.revisionVersion} 版修訂 的獨立審核卷宗。原卷宗：{session.metadata.parentSessionId}。請確認修訂未改變事實，並在核准說明填寫「已確認文字修訂未變更事實」。</p>}
        <section className="review-records" aria-label="審核紀錄與來源證據">
        <h4>審核紀錄與來源證據</h4>
        <p>核准流程：{session.review?.decision === 'approved'
          ? session.approvalState === 'complete' ? '核准流程完成' : '核准尚未完成，請勿視為已發布'
          : '尚未核准'}。歷程只顯示已保存的紀錄。</p>
        <p>文字修訂：{session.textRevisions?.length || 0} 版 · 已保存檢核：{(session.textRevisions || []).reduce((n, r) => n + (r.validations?.length || 0), 0)} 次（本卷宗）。修訂版的建立依據請看上方原卷宗編號。</p>
        <details><summary>人工決策紀錄（{history.length} 次決策）</summary>
        <ol>
          <li><strong>建立審核卷宗</strong><p>{timeLabel(session.createdAt)} · {session.createdBy?.displayName || session.createdBy?.username || '未記錄'}</p>
            <details><summary>查看當時草稿</summary><pre>{reportText(original) || session.failureReason || '未保存草稿'}</pre></details>
          </li>
          {history.map((entry, i) => <li key={`${entry.reviewedAt}-${i}`}>
            <strong>{reviewDecisionLabel(entry.decision)}</strong>
            <p>{timeLabel(entry.reviewedAt)} · {entry.reviewedBy?.displayName || entry.reviewedBy?.username || '未記錄'}</p>
            <p>理由／確認說明：{entry.notes || '未填寫'}</p>
            {entry.statusBefore && <p>卷宗狀態：{entry.statusBefore} → {entry.statusAfter}</p>}
            {entry.legacy && <p>舊紀錄僅保留當時最後一次決策，無法還原更早的修改。</p>}
            {entry.modifiedReport && <details><summary>修改前後對照</summary>
              <ReportDiffView before={reportText(entry.originalDraft)} after={reportText(entry.modifiedReport)} />
            </details>}
          </li>)}
        </ol></details>
        {!history.length && <p>目前尚未提交人工審核決策。保存提案與 AI 重新檢核不計入決策次數；在「03 最後確認與處理」提交核准或標記需修正後才會增加。</p>}
        <details><summary>查看本次草稿的來源證據</summary><ReportSourcesPanel sources={extractReportSources(original)} /></details>
        </section>
        <SourceConfirmationPanel key={session.id} session={session} canRecord={canRecord} candidateRequest={candidateRequest?.sessionId === session.id ? candidateRequest : null}
          onSaved={record => { setSession(current => ({ ...current, sourceConfirmations: [...(current.sourceConfirmations || []).filter(item => item.id !== record.id), record] })); onConfirmationSaved?.(); }} />
        <TextRevisionPanel sessionId={sessionId} refreshKey={refreshKey} sources={extractReportSources(original)} originalContent={reportText(session.draftReport)} onValidatedRevision={onValidatedRevision} />
        <p className="hint">需查證請新增局處查證紀錄；調整文字請保存修訂提案。來源資料有變動時請重新產報；前後產報紀錄目前尚未自動串接。</p>
      </>}
    <style jsx>{`
      .evidence-history{border:1px solid #415779;border-radius:12px;padding:18px;margin:18px 0;background:#101c30;text-align:left;color:#dbeafe;overflow-wrap:anywhere}
      header{display:flex;align-items:center;justify-content:space-between;gap:12px}h3{margin:0;font-size:18px}
      button{background:#24466e;color:#fff;border:1px solid #6085b8;border-radius:8px;padding:8px 12px;cursor:pointer}
      .review-records{background:#13253e;border:1px solid #355778;border-radius:12px;padding:16px;margin:16px 0}.review-records h4{margin:0;font-size:17px}
      .review-records>details{margin-top:10px;border:1px solid #36516d;border-radius:8px;padding:12px}.review-records summary{line-height:1.7}
      ol{padding-left:28px}li{margin:18px 0;padding-left:6px}p{line-height:1.6;white-space:pre-wrap}summary{cursor:pointer;color:#93c5fd}
      pre{white-space:pre-wrap;max-height:360px;overflow:auto;background:#0b1220;padding:14px;border-radius:8px}.hint{color:#9bb2cf;font-size:13px}
    `}</style>
  </section>;
}
