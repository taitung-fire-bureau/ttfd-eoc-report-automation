import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import QuickReportDraft from './QuickReportDraft';
import ApprovalNotesHelper from './ApprovalNotesHelper';
import BoardDraftPreview from './BoardDraftPreview';
import ReviewTab from './ReviewTab';
import ReviewWorkspaceStyles from './ReviewWorkspaceStyles';
const InlineReview = ({ children }) => children;
import { approvalBlockers } from '../lib/approvalReadiness';
import FlowStatusPanel from './FlowStatusPanel';
import AlertGroup from './AlertGroup';
import ReviewEvidenceHistory from './ReviewEvidenceHistory';
import SourceReviewCandidates from './SourceReviewCandidates';
import { alertPresentation, groupedAlerts, FRESHNESS_GUIDANCE } from '../lib/alertPresentation';

import { a2SourceLabel } from '../lib/a2Merge';
import { boardSourceBadge, boardWarningBadge } from '../lib/boardSourceBadge';
import { cwaPartialBadge, cwaSourceBadge } from '../lib/cwaSourceBadge';
import { approveButtonTitle, numericCheckHeadline } from '../lib/numericCheckLabels';
import { buildCards, runtimeLabel } from '../lib/pipelineCards';
import { renderReportHtml } from '../lib/reportMarkdown';

const DEFAULT_SOURCES = {
  real: { name: '正式資料', icon: '🌐' },
  mock: { name: '模擬資料', icon: '🧪' },
};

function AlertExplanation({ alert, result }) {
  const info = alertPresentation(alert, result);
  return <>
    <div style={{ marginBottom: 12 }}>
      <div>{info.code} {alert.severity ? `（${alert.severity}）` : ''}</div>
      <div>{alert.description || alert.message}</div>
      {alert.report_location?.chapter && <div>報告位置：{alert.report_location.chapter}／{alert.report_location.section || ''}</div>}
      {alert.source_location?.source_record_id && <div>來源紀錄：{alert.source_location.source_record_id}</div>}
    </div>
  </>;
}

function evidenceSummary(item) {
  if (!item) return '無摘要';
  if (item.source === 'A1') {
    const place = item.location || item.town || item.station || item.name || '未知測站';
    const rainfall = item.rainfall ?? item.hr3 ?? item.value ?? '-';
    return `${place} ${rainfall} mm`;
  }
  if (item.source === 'A2') {
    return item.content || item.summary || '災情看板事件';
  }
  return item.summary || item.content || '證據項目';
}

// 卡片顯示邏輯（stageState/buildCards/runtimeLabel）已抽至 ../lib/pipelineCards（DEVLOG-049，供 Jest 直測）。

export default function PipelineHomeTemplate(props) {
  const [confirmationRefresh, setConfirmationRefresh] = useState(0);
  const [candidateRequest, setCandidateRequest] = useState(null);
  const dbMode = props.workspaceMode === 'board';
  const ReviewSurface = props.separateReviewTab ? ReviewTab : InlineReview;
  const {
    user,
    isAdmin,
    logout,
    timestamp,
    dataSources = DEFAULT_SOURCES,
    activeSource = 'real',
    switchSource,
    currentSource,
    showWarning,
    cooldown,
    loading,
    collectStep,
    fetchData,
    runFullPipeline,
    data,
    fetchStatus,
    fetchError,
    logicCheck,
    trendSummary,
    schemaErrors,
    reportLoading,
    reportContent,
    pipelineResult,
    pipelineRunning,
    reportStartedAt,
    pipelineStageStatus,
    generateReport,
    downloadReport,
    openPipelineHtml,
    onReset,
    workflowRuntime,
    reviewStatus,
    reviewSessionId,
    onValidatedRevision,
    reviewDecision,
    reviewNotes,
    setReviewNotes,
    reviewedReportContent,
    submitHumanReview,
    showReportModal,
    setShowReportModal,
    // W1：本次產報未產出草稿時的卷宗（{ reason, sessionId }）；有值＝顯示失敗版審核視窗
    failedRun = null,
    hardGateWarnings,
    hardGateRuntime,
    hardGateStatus,
    hardGateNotes,
    setHardGateNotes,
    showHardGateModal,
    setShowHardGateModal,
    submitHardGateDecision,
    openHardGateModal,
    // 資料庫產報（看板資料庫 → 處置報告）：未傳這組 props 時控制區不顯示，零影響
    boardEvents,
    boardEvent,
    onBoardEventChange,
    boardSeqs,
    boardSeq,
    onBoardSeqChange,
    boardSource,
    reportSeq,
    onReportSeqChange,
    previousReportState,
    generateBoardReport,
    boardGenLoading,
    boardDocxPath,
    boardDocxToken,
  } = props;

  const [reviewSending, setReviewSending] = useState(false);
  const reviewSendingRef = useRef(false);
  const reviewElement = useRef(null);
  const attachReviewElement = useCallback(node => {
    reviewElement.current = node;
    if (!node) return;
    const owner = node.ownerDocument;
    owner.defaultView.requestAnimationFrame(() => {
      if (reviewElement.current !== node) return;
      node.scrollTop = 0;
      if (node.parentElement) node.parentElement.scrollTop = 0;
      if (owner.scrollingElement) owner.scrollingElement.scrollTop = 0;
      node.scrollIntoView?.({block:'start', behavior:'instant'});
      owner.getElementById('a6-page-top')?.focus({preventScroll:true});
    });
  }, [reviewSessionId]);
  useEffect(() => {
    if (!showReportModal) return;
    const frame = requestAnimationFrame(() => {
      const top = reviewElement.current?.ownerDocument.getElementById('a6-page-top');
      if (reviewElement.current) reviewElement.current.scrollTop = 0;
      reviewElement.current?.scrollIntoView?.({block:'start', behavior:'instant'});
      top?.focus({preventScroll:true});
    });
    return () => cancelAnimationFrame(frame);
  }, [reviewSessionId, showReportModal]);
  const sendReviewDecision = async decision => {
    if (reviewSendingRef.current || reviewDecision) return;
    const reviewWindow = reviewElement.current?.ownerDocument?.defaultView || window;
    if (decision === 'changes_requested') {
      if (!reviewNotes?.trim()) { reviewWindow.alert('請先填寫待處理事項，再標記需修正。'); return; }
      if (!reviewWindow.confirm('「標記需修正」會結束本次審核，之後須重新產報才能核准。\n\n若只是暫停查證，請按「取消」，再使用「關閉」離開；不必標記需修正。\n\n確定要結束本次審核並標記需修正嗎？')) return;
    }
    reviewSendingRef.current = true;
    setReviewSending(true);
    try { await submitHumanReview?.(decision, reviewWindow); }
    finally { reviewSendingRef.current = false; setReviewSending(false); }
  };
  const approvalReasons = approvalBlockers(pipelineResult, reviewNotes, reviewDecision, reviewSending);
  const alertGroups = groupedAlerts(pipelineResult);
  const sourceInfo = currentSource || dataSources[activeSource] || DEFAULT_SOURCES.real;
  const cards = buildCards({
    collectStep: typeof collectStep === 'number' ? collectStep : -1,
    data,
    logicCheck,
    schemaErrors,
    hardGateWarnings,
    pipelineRunning,
    pipelineResult,
    pipelineStageStatus,
    workflowRuntime,
    hardGateRuntime,
    // A6 無 runtime session 時（評分 PASS 路徑）改依人工決策顯示（DEVLOG-049）
    reviewStatus,
    reviewDecision,
  });
  const evidence = [
    ...(data?.rainfall || []).slice(0, 3).map((item, index) => ({ id: `CWA-${index + 1}`, source: 'A1', ...item })),
    ...(data?.disasters || []).slice(0, 3).map((item, index) => ({ id: `FIRE-${index + 1}`, source: 'A2', ...item })),
  ];
  const disasterRows = data?.disasters?.length
    ? data.disasters
    : [{
        category: data?.dataStatus?.a2?.status === 'degraded' ? 'A2 降級' : '系統提示',
        content: data?.dataStatus?.a2?.message
          || (data ? '看板目前無掛載案件。' : '尚未開始採集。'),
        department: 'A2 消防局災情看板',
      }];
  // A2 災情來源小字（看板資料庫／網頁備援／db+web；DEVLOG-044）
  const a2Source = a2SourceLabel(data?.dataStatus?.a2?.source);

  const canOpenHumanReview = Boolean(logicCheck?.requiresHumanReview || pipelineResult?.humanReviewRequired || workflowRuntime);
  const canOpenHardGate = Boolean(hardGateWarnings?.length || hardGateRuntime);
  const riskCode = logicCheck?.summary?.riskLevel;
  const riskLabel = ({ LOW: '低（LOW）', MEDIUM: '中（MEDIUM）', HIGH: '高（HIGH）', OK: '未見異常（OK）' })[riskCode] || riskCode || '尚未檢查';
  // 看板來源 badge（綠/黃/灰）＋時效提醒（應變中心判閉仍合併時）；邏輯在 lib 供 Jest 直測。
  const sourceBadge = boardSourceBadge(boardSource);
  const warningBadge = boardWarningBadge(boardSource);
  // 氣象來源 badge（綠=即時／黃=歷史備援／紅=過期或無備援；DEVLOG-059）。
  // 資料直接吃 /api/data 的 dataStatus.a1，邏輯在 lib 供 Jest 直測。
  const cwaBadge = cwaSourceBadge(data?.dataStatus?.a1);
  const cwaPartial = cwaPartialBadge(data?.dataStatus?.a1);

  return (
    <div className={`shell ${dbMode ? 'db-workspace' : 'collect-workspace'} ${activeSource === 'mock' ? 'mode-mock' : 'mode-real'}`}>
      {activeSource === 'mock' && (
        <div className="mode-banner">目前使用模擬資料：首頁會使用本機 demo fixture，不會呼叫正式 CWA / TTFD 來源。</div>
      )}

      <header className="hero">
        <div className="hero-copy">
          <p className="eyebrow">資通作業科 × 科技救災分隊</p>
          <h1>臺東縣 EOC 災害處置報告自動化</h1>
          <strong>{dbMode ? '資料庫產報｜資料庫草稿工作區' : '正式產報｜採集、檢核與人工審核'}</strong>
          <p className="description">{dbMode ? '選取資料庫報次、查看草稿及逐章建議，並下載同版型 Word 草稿。' : '採集即時資料、追蹤產報進度，完成檢核及人工審核後下載正式報告。'}</p>

        </div>
        <div className="hero-side">
          <div className="user-strip">
            <div><span>目前使用者</span><strong>{user?.displayName || user?.username || '訪客'}</strong></div>
            {user && <button onClick={logout} className="hero-logout">登出</button>}
          </div>
          <nav className="hero-links">
            <a href="/" target="_blank" rel="noopener">正式產報</a>
            <a href="/board" target="_blank" rel="noopener">資料庫產報</a>
            <Link href="/history" target={dbMode ? '_blank' : undefined}>歷史紀錄</Link>
            {isAdmin && <Link href="/admin">管理</Link>}
            {!user && <Link href="/login">登入</Link>}
            {!dbMode && canOpenHumanReview && <button className="success-btn" onClick={() => setShowReportModal?.(true)}>開啟 A6 人工審核</button>}
          </nav>
        </div>
      </header>

      <div className="toolbar">
        {activeSource !== 'mock' && <QuickReportDraft event={boardEvent || ''} seq={boardSeq ? Number(boardSeq) : null} user={user} />}
        {Array.isArray(boardEvents) && (
          <div className="event-controls">
            <select
              value={boardEvent || ''}
              onChange={(e) => onBoardEventChange?.(e.target.value)}
              aria-label="選擇颱風事件"
            >
              <option value="">選擇颱風事件…</option>
              {boardEvents.map((ev) => (
                <option key={ev.id} value={ev.title}>
                  {ev.addtime ? `${ev.title}（${ev.addtime.slice(0, 7)}）` : ev.title}
                </option>
              ))}
            </select>
            {dbMode && <><select
              value={boardSeq || ''}
              onChange={(e) => onBoardSeqChange?.(e.target.value)}
              disabled={!boardEvent || !(boardSeqs || []).length}
              aria-label="選擇第幾報"
            >
              <option value="">第幾報…</option>
              {(boardSeqs || []).map((s) => (
                <option key={s.seq} value={s.seq}>第 {s.seq} 報（{(s.cutoff || '').slice(5, 16).replace('T', ' ')}）</option>
              ))}
            </select>
            <button
              onClick={generateBoardReport}
              disabled={!boardEvent || !boardSeq || boardGenLoading}
              className="success-btn"
            >
              {boardGenLoading ? '資料庫產報中...' : '資料庫產報'}
            </button>
            {boardDocxPath && boardDocxToken && (
              <a
                className="purple-btn word-btn"
                href={`/api/board/download?token=${encodeURIComponent(boardDocxToken)}`}
                title="本檔為未經人工核可之草稿，不得作為正式發布版本"
              >
                下載 Word（未核可草稿）
              </a>
            )}
            </>}
            {sourceBadge && (
              <span className={`db-source-badge ${sourceBadge.variant}`} title={sourceBadge.title}>
                {sourceBadge.label}
              </span>
            )}
            {warningBadge && (
              <span className={`db-source-badge ${warningBadge.variant}`} title={warningBadge.title}>
                {warningBadge.label}
              </span>
            )}
          </div>
        )}
        <div className="report-options">
        <div className="report-seq-control">
          <label htmlFor="report-sequence">本報次</label>
          <div className="sequence-stepper">
            <button type="button" aria-label="減少報次" disabled={Number(reportSeq || 1) <= 1}
              onClick={() => onReportSeqChange?.(String(Math.max(1, Number(reportSeq || 1) - 1)))}>−</button>
            <input
              id="report-sequence"
              type="number"
              min="1"
              max="9999"
              step="1"
              value={reportSeq || ''}
              onChange={(e) => onReportSeqChange?.(e.target.value)}
              aria-label="本報次"
            />
            <button type="button" aria-label="增加報次" disabled={Number(reportSeq) >= 9999}
              onClick={() => onReportSeqChange?.(String(Math.min(9999, Number(reportSeq || 1) + 1)))}>＋</button>
          </div>
          <em>
            {previousReportState?.found
              ? `已讀取第 ${previousReportState.previousSeq} 報`
              : Number(reportSeq) > 1
                ? `尚無第 ${Number(reportSeq) - 1} 報狀態`
                : '第一報不比對上一報'}
          </em>
        </div>
        <div className="report-model-control">
          <label htmlFor="local-report-model">產報模型</label>
          <select id="local-report-model" className="model-select" value={props.localReportModel || ''}
            disabled={Boolean(loading || reportLoading || pipelineRunning)}
            onChange={event => props.onLocalReportModelChange?.(event.target.value)}
            title="套用至本次採集後產報的撰稿、評分、文字改善及逐章審查">
            <option value="">原有設定（各階段模型）</option>
            <option value="gemma3:4b">Gemma 3 · 4B（較輕量）</option>
            <option value="gemma4:12b">Gemma 4 · 12B（較耗資源）</option>
          </select>
        </div>
        </div>
        <div className="actions">
          <button onClick={runFullPipeline || fetchData} disabled={loading || reportLoading} className="primary-btn">
            {loading || reportLoading ? '執行中...' : '執行採集流程'}
          </button>
          {/* 不能直接綁 generateReport：onClick 會把點擊事件塞進 dataOverride 參數，
              事件物件含 DOM 循環引用，JSON.stringify 會炸 Converting circular structure */}
          <button onClick={() => generateReport?.()} disabled={!data || reportLoading} className="success-btn">
            {reportLoading ? '產生中...' : '產生處置報告'}
          </button>
          <button
            onClick={downloadReport}
            disabled={!reportContent}
            className="purple-btn"
            title="下載 Word 可開啟的處置報告（.doc）；檔案會存到瀏覽器的「下載」資料夾"
          >
            下載報告
          </button>
          <button
            onClick={openPipelineHtml}
            disabled={!data || !openPipelineHtml}
            className="purple-btn"
            title="在新分頁開啟各 Agent 流程紀錄（A1-A6 執行過程）；要存檔可在新分頁按 Ctrl+S"
          >
            檢視 Pipeline
          </button>
          <button onClick={onReset} className="danger-btn">重設</button>
        </div>
      </div>

      {showWarning && <div className="banner warning">請等待 {cooldown} 秒後再重新採集。</div>}
      {fetchStatus === 'error' && <div className="banner error">資料採集失敗：{fetchError || '請確認 API 或模擬資料服務狀態。'}</div>}
      {data?.dataStatus?.a2?.status === 'degraded' && (
        <div className="banner warning">
          <strong>A2 災情看板已降級。</strong> {data.dataStatus.a2.message || data.dataStatus.a2.reason}
        </div>
      )}
      {/* DEVLOG-051: A5 開場白 LLM 降級提示（額度用盡/服務不可用退官話時誠實揭露） */}
      {pipelineResult?.openingSource === 'fallback' && (
        <div className="banner warning">
          <strong>⚠ AI 開場白潤飾未生效。</strong>「壹、災情簡要」開場白已改用制式範本（LLM 不可用或雲端額度用盡）；報告數據內容不受影響，僅開場白文字較制式。
        </div>
      )}
      {/* DEVLOG-060: AI 品質提示不可用 — 明確講「未評分」，不可講成「AI 判定不合格」 */}
      {pipelineResult?.aiQualityStatus === 'AI_QUALITY_UNAVAILABLE' && (
        <div className="banner warning">
          <strong>⚠ AI 品質提示未執行。</strong>AI 評分服務目前不可用，本報沒有 AI 分數（這不等於品質不合格）。
          前三道固定檢查（格式驗證、資料異常、跨報累計）不依賴 AI，已照常完成；請依固定檢查結果與報告內容人工審核。
        </div>
      )}
      {/* DEVLOG-060: P1/P2 異常「警告要大聲」— 流程照跑，但必須看得見且說得出是哪幾條 */}
      {alertGroups.length > 0 && <div className="banner error">
        <strong>本報有 {alertGroups.reduce((sum, group) => sum + group.items.length, 0)} 項待處理事項，請依下列分組查看。</strong>
        {alertGroups.some(group => group.card === 'Format Gate') && <p>{FRESHNESS_GUIDANCE}</p>}
        {alertGroups.map(group => <AlertGroup group={group} key={group.card}>
          <ol>{group.items.map(item => <li key={item.key}>
            <p>{item.message}</p>
            <details><summary>查看檢核代號與原始明細</summary>
              {item.originals.map((alert, i) => <AlertExplanation key={i} alert={alert} result={pipelineResult} />)}
            </details>
          </li>)}</ol>
        </AlertGroup>)}
      </div>}
      {/* DEVLOG-061: 數值來源檢核。**檢核跑過而且乾淨**也要講出來——
          「沒有紅字」與「根本沒檢查」在畫面上必須分得出來。 */}
      {pipelineResult?.valueProvenance?.status === 'not_checked' && (
        <div className="banner error">
          <strong>⚠ 數值來源檢核未能執行。</strong>本報所有數字都<u>沒有</u>比對過來源
          （{pipelineResult.valueProvenance.note || '原因不明'}），請人工逐項確認後再發布。
        </div>
      )}
      {pipelineResult?.valueProvenance?.status === 'ok'
        && pipelineResult.valueProvenance.total > 0 && (
        <div className="banner info">
          數值來源檢核已執行：本報掃描 {pipelineResult.valueProvenance.total} 個數字，
          待人工確認 {pipelineResult.valueProvenance.unsourced_count ?? 0} 筆
          （精確資料欄位 {pipelineResult.valueProvenance.counts?.sourced ?? 0}、
          換算或加總 {pipelineResult.valueProvenance.counts?.derived ?? 0}、
          日期報次等行政數值 {pipelineResult.valueProvenance.counts?.admin ?? 0}）。
          此檢核只表示報告 token 已連到指定來源列欄，不代表系統替承辦認定現實事件真偽。
        </div>
      )}
      {pipelineResult?.numericValidation && (
        <div className={`banner ${pipelineResult.publicationAllowed ? 'info' : 'error'}`}>
          {/* W3 後修（外部程式審查 H-04）：NV-B001 改成不阻擋之後，
              「查無基準」也會讓 publicationAllowed=True。只看這個布林值就會把
              **根本沒做跨報比對**的一報標成「自動數值檢核通過」——正好踩到
              本專案「不得把沒檢查講成檢查通過」的要求。
              review2 H-03：說法收進 lib/numericCheckLabels.js，與核准按鈕的
              tooltip 共用同一處實作（上一輪只改了這個橫幅，按鈕還寫「已通過」）。 */}
          <strong>{numericCheckHeadline(pipelineResult)}</strong>
          {' '}當報未驗證 {pipelineResult.numericValidation.summary?.unverified ?? 0} 筆；
          跨報基準：{pipelineResult.numericValidation.baseline?.status === 'not_applicable'
            ? '第一報，不適用'
            : pipelineResult.numericValidation.baseline?.status === 'found'
              ? `第 ${pipelineResult.numericValidation.baseline.requiredReportSeq} 報（已核准）`
              : `缺少第 ${pipelineResult.numericValidation.baseline?.requiredReportSeq} 報的核准基準`}。

        </div>
      )}
      {trendSummary && <div className="banner info">{trendSummary}</div>}
      {schemaErrors?.length > 0 && <div className="banner info">資料格式驗證發現 {schemaErrors.length} 筆問題。</div>}
      {hardGateStatus?.message && <div className="banner info">{hardGateStatus.message}</div>}

      {props.rewriteProgress && <div className="banner info" role="status">{props.rewriteProgress}</div>}
      <main className="layout">
        {dbMode ? <section className="panel db-intro"><h2>資料庫產報</h2><p>選擇事件與資料庫報次，按「資料庫產報」。結果保留在右側報告預覽，可展開全文與逐章建議。</p><p>使用與正式產報相同的 Word 範本及人車裝備表格。此入口僅提供未核准草稿。</p>{boardGenLoading && <p role="status">正在讀取資料與產生逐章建議，請稍候…</p>}</section> : <FlowStatusPanel alertCards={alertGroups.map(group => group.card)} cards={cards} pipelineResult={pipelineResult} reviewStatus={reviewStatus}
          running={Boolean(loading || reportLoading || pipelineRunning)} collecting={Boolean(loading)} startedAt={reportStartedAt} />}

        <div className="preview-column"><aside className="panel preview-panel">
          <div className="panel-head">
            <h2>報告預覽</h2>
            <span>{sourceInfo.name}</span>
          </div>
          {dbMode ? <BoardDraftPreview draft={props.boardDraftPreview} inline /> : <>
          <div className="preview-meta">
            <div><span>採集時間</span><strong>{timestamp || '尚未產生'}</strong></div>
            <div><span>人工審核流程（A6 Runtime）</span><strong>{runtimeLabel(workflowRuntime)}</strong></div>
            <div><span>前段異常攔截（Hard Gate）</span><strong>{cards.find(card => card.id === 'Hard Gate')?.value || '尚未啟動'}</strong></div>
            <div><span>資料異常程度（風險等級）</span><strong>{riskLabel}</strong></div>
          </div>
          {(reviewedReportContent || reportContent)
            ? <div className="report-preview md-body" dangerouslySetInnerHTML={{ __html: renderReportHtml(reviewedReportContent || reportContent) }} />
            : <pre className="report-preview">尚未產生處置報告草稿。</pre>}
          </>}
        </aside></div>
      </main>

      <details className="panel board-disclosure">
        <summary className="panel-head board-heading">
          <h2>災情看板</h2>
          <span>A2 採集摘要{a2Source ? `（${a2Source}）` : ''}</span>
          <span className="board-toggle"><span className="board-show">＋ 展開看板</span><span className="board-hide">－ 收合看板</span></span>
        </summary>
        <div className="board-grid">
          {disasterRows.map((item, index) => (
            <article className="board-card" key={`${item.category || 'notice'}-${index}`}>
              <div className="board-category">{item.category || '災情事件'}</div>
              <div className="board-content" tabIndex={0} role="region" aria-label={`${item.department || item.category || '災情'}內容，可捲動查看`}>{item.content || item.summary || '無描述'}</div>
              <div className="board-footer">
                <span>{item.department || item.source || '災情看板'}</span>
                <span>{item.timestamp || item.created_at || sourceInfo.name}</span>
              </div>
            </article>
          ))}
        </div>
      </details>

      {(cwaBadge || cwaPartial) && (
        <div className="weather-source-row">
          {cwaBadge && (
            <span className={`db-source-badge ${cwaBadge.variant}`} title={cwaBadge.title}>
              {cwaBadge.label}
            </span>
          )}
          {cwaPartial && (
            <span className={`db-source-badge ${cwaPartial.variant}`} title={cwaPartial.title}>
              {cwaPartial.label}
            </span>
          )}
        </div>
      )}

      <div className="stats-row">
        <div className="stat-box"><strong>{data ? `${data.rainfall?.length || 0} 筆` : '待採集'}</strong><span>雨量資料</span></div>
        <div className="stat-box"><strong>{data ? `${data.wind?.length || 0} 筆` : '待採集'}</strong><span>風速資料</span></div>
        <div className="stat-box"><strong>{hardGateWarnings?.length || 0} 筆</strong><span>前段攔截警示（Hard Gate 警示）</span></div>
        <div className="stat-box"><strong>{riskLabel}</strong><span>資料異常程度（風險等級）</span></div>
      </div>

      <section className="panel">
        <div className="panel-head">
          <h2>報告參考資料（證據清單）</h2>
          <span>氣象與災情資料節錄（A1 + A2 摘要）</span>
        </div>
        <table className="evidence-table">
          <thead>
            <tr><th>證據 ID</th><th>來源</th><th>摘要</th></tr>
          </thead>
          <tbody>
            {evidence.length === 0 ? (
              <tr><td colSpan="3">尚未採集證據。</td></tr>
            ) : evidence.map((item) => (
              <tr key={item.id}><td>{item.id}</td><td>{item.source}</td><td>{evidenceSummary(item)}</td></tr>
            ))}
          </tbody>
        </table>
      </section>

      {(canOpenHumanReview || canOpenHardGate) && (
        <div className="quick-actions">
          {canOpenHumanReview && <button onClick={() => setShowReportModal?.(true)} className="success-btn">開啟 A6 人工審核</button>}
          {canOpenHardGate && <button onClick={openHardGateModal || (() => setShowHardGateModal?.(true))} className="danger-btn">開啟 Hard Gate 審核</button>}
        </div>
      )}


      {showReportModal && (
        <ReviewSurface onClose={() => setShowReportModal?.(false)}>
        <div className="modal-overlay a6-overlay">
          <div ref={attachReviewElement} className="modal-card a6-modal" role="dialog" aria-modal="true" aria-label="A6 人工審核" onClick={(event) => event.stopPropagation()}>
            <ReviewWorkspaceStyles />
            <div className="panel-head a6-hero">
              <div><p className="a6-eyebrow">REPORT REVIEW · A6</p>
              <h2>{failedRun ? 'A6 人工審核（本次未產出報告）' : 'A6 人工審核'}</h2>
              <p className="a6-version" role="status">{pipelineResult?.revisionVersion ? `目前審核：第 ${pipelineResult.revisionVersion} 版修訂` : '目前審核：原始草稿'}</p>
              <p className="a6-version-id">報告編號：{pipelineResult?.runId || '尚未建立'}<br />審核卷宗：{reviewSessionId || '尚未建立'}</p>
              <p className="a6-subtitle">{pipelineResult?.revisionVersion ? '核准將針對此修訂版；可按「返回上一版報告審核」切回查看。' : '核對來源・記錄查證・確認發布'}</p></div>
              <div className="a6-header-actions" role="group" aria-label="審核視窗操作">
              {props.onReturnToParentReview && <button type="button" className="a6-close-btn" disabled={reviewSending} onClick={props.onReturnToParentReview}>← 返回上一版報告審核</button>}
              <button type="button" className="a6-close-btn" disabled={reviewSending} onClick={() => setShowReportModal?.(false)}>✕ 關閉視窗</button>
              </div>
            </div>
            <nav id="a6-page-top" tabIndex={-1} className="a6-overview" aria-label="人工審核段落導覽">
              {[
                ['01', '檢核狀態', failedRun ? '未產出草稿' : pipelineResult?.publicationAllowed ? '數值檢核通過' : '數值待處理'],
                ['02', '查證與修訂', alertGroups.length ? `${alertGroups.reduce((n, g) => n + g.items.length, 0)} 項提醒待檢視` : '檢視來源與報告內容'],
                ['03', '最後確認與處理', reviewDecision ? '本次審核已送出' : '等待承辦人確認'],
              ].map(([number, title, status]) => <button key={number} type="button" onClick={event => {
                const section = event.currentTarget.ownerDocument.getElementById(`a6-section-${number}`);
                section?.scrollIntoView({ block: 'start', behavior: 'smooth' });
                section?.focus({ preventScroll: true });
              }}><span className="a6-step-badge">{number}</span><span>{title}</span><strong>{status}</strong></button>)}
            </nav>
            <section id="a6-section-01" tabIndex={-1} className="review-final" aria-label="檢核狀態">
            <h3 className="a6-section-heading"><span><span className="a6-step-badge">01</span> 檢核狀態</span><span className="a6-page-actions"><button type="button" className="review-action" onClick={event => { const top = event.currentTarget.ownerDocument.getElementById("a6-page-top"); top?.scrollIntoView({block:"start",behavior:"smooth"}); top?.focus({preventScroll:true}); }}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 4h14M6 13l6-6 6 6M12 7v13" /></svg>跳至頁首</button><button type="button" className="review-action" onClick={event => { const bottom = event.currentTarget.ownerDocument.getElementById("a6-page-bottom"); bottom?.scrollIntoView({block:"end",behavior:"smooth"}); bottom?.focus({preventScroll:true}); }}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 20h14M6 11l6 6 6-6M12 17V4" /></svg>跳至頁尾</button></span></h3>
            {reviewStatus?.message && <div className="banner info">{reviewStatus.message}</div>}
            {/* W1：失敗產報的審核視窗。沒有草稿就不呈現「可核准」的樣子——
                顯示失敗原因，只留退回修正動作。 */}
            {failedRun && (
              <div className="banner error">
                <strong>本次產報未產生報告草稿，沒有可核准的內容。</strong>
                <details className="a6-alert-group"><summary>展開產報失敗原因</summary>
                  <ol>{String(failedRun.reason || '未提供原因').split('\n').filter(line => line.trim()).map((line, index) => <li key={index}>{line}</li>)}</ol>
                </details>
                {failedRun.sessionId
                  ? <span className="hint">審核卷宗：{failedRun.sessionId}（本次決策會記入此卷宗）</span>
                  : <span className="hint">⚠ 尚未取得審核卷宗編號，決策無法送出；請重新產生一次報告。</span>}
              </div>
            )}
            {alertGroups.length > 0 && <div className="a6-alerts">
              <p>待處理事項：點選分類展開明細，依編號查證。</p>
              {alertGroups.map(group => <details key={group.card} className="a6-alert-group">
                <summary>{group.label}（{group.items.length} 項）</summary>
                <ol>{group.items.map(item => <li key={item.key}><p>{item.message}</p></li>)}</ol>
              </details>)}
            </div>}
            {pipelineResult?.formatGate?.violations?.some(v => v.requires_confirmation) && <details className="a6-alert-group">
              <summary>時效查證與核准填寫說明</summary>
              <p>{FRESHNESS_GUIDANCE}</p>
              <p>備註請以「已查證」開頭，填寫查證方式及確認結果；資料有變動時，請聯繫局處訂正來源後重新產報。</p>
            </details>}
            </section>
            {!failedRun && <SourceReviewCandidates refreshKey={confirmationRefresh} key={reviewSessionId || 'pending'} sessionId={reviewSessionId} onReviewCandidate={item => setCandidateRequest({ ...item })} />}
            <section id="a6-section-02" tabIndex={-1} className="review-final" aria-label="查證與修訂">
            <h3 className="a6-section-heading"><span><span className="a6-step-badge">02</span> 查證與修訂</span><span className="a6-page-actions"><button type="button" className="review-action" onClick={event => { const top = event.currentTarget.ownerDocument.getElementById("a6-page-top"); top?.scrollIntoView({block:"start",behavior:"smooth"}); top?.focus({preventScroll:true}); }}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 4h14M6 13l6-6 6 6M12 7v13" /></svg>跳至頁首</button><button type="button" className="review-action" onClick={event => { const bottom = event.currentTarget.ownerDocument.getElementById("a6-page-bottom"); bottom?.scrollIntoView({block:"end",behavior:"smooth"}); bottom?.focus({preventScroll:true}); }}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 20h14M6 11l6 6 6-6M12 17V4" /></svg>跳至頁尾</button></span></h3>
            {props.onReturnToParentReview && <p>目前查看修訂版。返回前請先保存文字提案，未送出的確認說明請先自行保留；返回不會刪除已保存的版本。</p>}
            <ReviewEvidenceHistory onConfirmationSaved={() => setConfirmationRefresh(n => n + 1)} candidateRequest={candidateRequest?.sessionId === reviewSessionId ? candidateRequest : null} sessionId={reviewSessionId} refreshKey={reviewStatus} onValidatedRevision={onValidatedRevision} />
            </section>
            <section id="a6-section-03" tabIndex={-1} className="review-final" aria-label="最後確認與處理" aria-busy={reviewSending}>
              <h3 className="a6-section-heading"><span><span className="a6-step-badge">03</span> 最後確認與處理</span><span className="a6-page-actions"><button type="button" className="review-action" onClick={event => { const top = event.currentTarget.ownerDocument.getElementById("a6-page-top"); top?.scrollIntoView({block:"start",behavior:"smooth"}); top?.focus({preventScroll:true}); }}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 4h14M6 13l6-6 6 6M12 7v13" /></svg>跳至頁首</button><button type="button" className="review-action" onClick={event => { const bottom = event.currentTarget.ownerDocument.getElementById("a6-page-bottom"); bottom?.scrollIntoView({block:"end",behavior:"smooth"}); bottom?.focus({preventScroll:true}); }}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 20h14M6 11l6 6 6-6M12 17V4" /></svg>跳至頁尾</button></span></h3>
              <p>文字修改請先保存提案並重新檢核，再開啟修訂版審核。整份報告仍需查證或訂正來源時，再填寫待處理事項並標記需修正。</p>
              {pipelineResult?.revisionVersion && <p>目前核准對象為第 {pipelineResult.revisionVersion} 版修訂。請比對修改內容後，在下方填寫「已確認文字修訂未變更事實」；若有時效警示，請先以「已查證」開頭記錄查證結果。</p>}
            {!failedRun && <ApprovalNotesHelper notesId="a6-review-notes" key={reviewSessionId || pipelineResult?.runId || 'current'} notes={reviewNotes} onApply={setReviewNotes} disabled={reviewSending || Boolean(reviewDecision)} />}
            {failedRun && <label htmlFor="a6-review-notes">待處理事項或核准確認說明</label>}
            <textarea
              id="a6-review-notes"
              className="notes"
              aria-label="待處理事項或核准確認說明"
              disabled={reviewSending}
              value={reviewNotes || ''}
              onChange={(event) => setReviewNotes?.(event.target.value)}
              placeholder="核准：填寫查證或人工確認說明。標記需修正：填寫需要訂正的內容。"
            />
            {!failedRun && <div className={`banner ${approvalReasons.length ? 'info' : 'success'}`} role="status" aria-live="polite">
              <strong>{approvalReasons.length ? '目前無法核准的原因' : '填寫條件已符合，可以送出核准；請確認查證內容屬實。'}</strong>
              {approvalReasons.length > 0 && <ol>{approvalReasons.map(reason => <li key={reason}>{reason}</li>)}</ol>}
            </div>}
            {pipelineResult?.revisionVersion && <div className="revision-confirmation">
              <p>請先比對修訂前後內容，確認人數、數量、地點、時間及處置狀態未變更，再點下方按鈕。此按鈕只補入說明，不會送出核准。</p>
              <button type="button" className="review-action"
                disabled={reviewSending || Boolean(reviewDecision) || String(reviewNotes || '').includes('已確認文字修訂未變更事實')}
                onClick={() => setReviewNotes?.(`${String(reviewNotes || '').trim()}\n已確認文字修訂未變更事實。`.trim())}>
                {String(reviewNotes || '').includes('已確認文字修訂未變更事實') ? '已填入文字修訂確認' : '我已比對修訂且事實未變更，帶入確認說明'}
              </button>
            </div>}
            <p className="hint">只是稍後繼續查證：請使用「關閉」，不要按「標記需修正」。關閉不會結束審核；尚未送出的說明仍須自行保存，重新整理可能遺失。</p>
            <div className="actions">
              {!failedRun && (
                <button
                  onClick={() => sendReviewDecision('approved')}
                  className="success-btn"
                  disabled={approvalReasons.length > 0}
                  title={approvalReasons.join('；') || approveButtonTitle(pipelineResult)}
                >{reviewSending ? '正在送出核准…' : pipelineResult?.revisionVersion ? `核准第 ${pipelineResult.revisionVersion} 版修訂` : '核准原始草稿'}</button>
              )}
              <button
                onClick={() => sendReviewDecision('changes_requested')}
                className="warn-btn"
                disabled={reviewSending || Boolean(reviewDecision)}
              >{reviewSending ? '正在送出…' : '標記需修正'}</button>
              <span className="hint">這是本次報告的待辦紀錄，不會派送給其他人；請由承辦人完成查證、來源訂正後重新產報。</span>
            </div>
              {reviewSending && <div role="status" className="review-progress"><span className="progress-track"><span /></span>正在送出審核決策，請稍候，勿重複點擊…</div>}
              {reviewStatus?.message && <p role="status">{reviewStatus.message}</p>}
            </section>
            <footer className="a6-footer">
              {props.onReturnToParentReview && <button type="button" className="a6-close-btn" disabled={reviewSending} onClick={props.onReturnToParentReview}>← 返回上一版報告審核</button>}
              <button type="button" className="a6-close-btn" disabled={reviewSending} onClick={() => setShowReportModal?.(false)}><span aria-hidden="true">✕</span> 關閉視窗</button>
            </footer>
            <div id="a6-page-bottom" tabIndex={-1} aria-label="人工審核頁尾" />
          </div>
        </div>
        </ReviewSurface>
      )}

      {showHardGateModal && (
        <div className="modal-overlay" onClick={() => setShowHardGateModal?.(false)}>
          <div className="modal-card" onClick={(event) => event.stopPropagation()}>
            <div className="panel-head">
              <h2>Hard Gate 審核</h2>
              <button className="ghost-btn" onClick={() => setShowHardGateModal?.(false)}>關閉</button>
            </div>
            <ul className="warning-list">
              {(hardGateWarnings || []).map((warning, index) => <li key={`${warning.id || 'hg'}-${index}`}>{warning.message || String(warning)}</li>)}
            </ul>
            <textarea className="notes" value={hardGateNotes || ''} onChange={(event) => setHardGateNotes?.(event.target.value)} placeholder="Hard Gate 決策備註..." />
            <div className="actions">
              <button onClick={() => submitHardGateDecision?.('approved')} className="success-btn">核准並繼續</button>
              <button onClick={() => submitHardGateDecision?.('pending')} className="purple-btn">維持待審</button>
              <button onClick={() => submitHardGateDecision?.('rejected')} className="danger-btn">退回並停止</button>
            </div>
          </div>
        </div>
      )}

      <style jsx>{`
        .db-workspace .source-switch,.db-workspace .report-options,.db-workspace .toolbar > .actions,
        .db-workspace > section.panel,.db-workspace > details.panel,.db-workspace > .stats-row,.db-workspace > .weather-source-row { display:none; }
        .db-workspace .layout { grid-template-columns:minmax(260px,1fr) minmax(0,3fr); align-items:start; }
        .db-workspace .preview-column { position:static; }
        .db-workspace .preview-column .preview-panel { height:auto; position:static; overflow:visible; }
        .db-intro p { margin-top:20px; line-height:1.8; }
        .shell { font-size:18px; }
        .hero { padding:24px!important; }
        .hero .hero-copy { justify-content:center; gap:18px; padding:4px 0; }
        .hero .mini-card { align-content:center; padding:18px; }
        .hero .hero-side { align-self:stretch; justify-content:end; align-content:end; gap:16px; }
        .hero-side { display:grid; grid-template-columns:1fr; gap:12px; }
        .hero { grid-template-columns:minmax(0,1fr) auto!important; }
        .hero-links a { font-size:17px!important; }
        .toolbar { flex-wrap:wrap; }
        .toolbar select,.toolbar button { font-size:16px!important; }
        .report-preview { font-size:18px!important; }
        @media(max-width:1000px){.db-workspace .layout,.hero{grid-template-columns:1fr!important;}}

        .shell {
          min-height: 100vh;
          padding: 32px;
          background: #0f172a;
          color: #e5eef9;
        }
        .shell.mode-mock {
          background: #072616;
        }
        .hero,
        .panel,
        .toolbar,
        .stat-box {
          background: #111b2e;
          border: 1px solid #22304a;
          border-radius: 18px;
        }
        .hero {
          display: grid;
          grid-template-columns: 1fr 320px;
          gap: 24px;
          padding: 32px;
          margin-bottom: 24px;
          background: linear-gradient(135deg, #173152, #0f2037);
        }
        .hero-copy {
          display: flex;
          flex-direction: column;
          justify-content: space-evenly;
          align-items: flex-start;
          gap: 18px;
          padding: 8px 0;
          min-width: 0;
        }
        .hero-copy .eyebrow, .hero-copy h1, .hero-copy .description, .hero-copy .hero-links { margin: 0; }
        .hero-copy .eyebrow { margin-bottom:12px; line-height:1.8; letter-spacing:.22em; }
        .hero-copy .description { max-width: 850px; line-height: 1.7; }
        .eyebrow {
          color: #cfe3ff;
          font-size: 15px;
          font-weight: 700;
          letter-spacing: 0.08em;
          margin: 0 0 12px;
        }
        .hero h1 {
          font-size: clamp(30px, 2.6vw, 46px);
          line-height: 1.1;
          margin: 0 0 16px;
        }
        .description {
          font-size: 18px;
          color: #c7d7ea;
        }
        .hero-links,
        .actions,
        .source-switch,
        .quick-actions {
          display: flex;
          gap: 12px;
          flex-wrap: wrap;
        }
        .hero-links {
          margin: 0; justify-content:flex-end; align-items:center;
        }
        .user-strip { display:flex; justify-content:flex-end; align-items:center; gap:14px; margin-bottom:16px; justify-self:end; }
        .user-strip div { display:flex; align-items:center; flex-wrap:wrap; gap:8px 14px; padding:12px 16px; border:1px solid #355578; border-radius:12px; background:rgba(15,30,49,.55); }
        .user-strip span { color:#9bb2cf; font-size:15px; }
        .user-strip button { min-width:96px; }
        @media(max-width:1000px) { .hero .hero-side { justify-content:stretch; }.hero-links,.user-strip { justify-content:flex-start; } }
        .hero-links :global(a) {
          color: #ffffff;
          font-family:inherit;
          font-size: 17px;
          font-weight: 700;
          background: #24466e;
          border: 1px solid #60a5fa;
          border-radius: 10px;
          padding: 8px 16px;
          text-decoration: none;
          cursor:pointer;
        }
        .hero-links :global(a:hover) {
          background: #2d5487;
          border-color: #93c5fd;
        }
        .hero-logout { border:0; background:transparent; color:#e4efff; font:inherit; font-size:17px; font-weight:700; padding:12px 16px; cursor:pointer; }
        .hero-logout:hover { color:#93c5fd; text-decoration:underline; text-underline-offset:5px; }
        .hero-logout:focus-visible { outline:2px solid #7dd3fc; outline-offset:4px; }
        @media(max-width:1000px) { .user-strip { justify-self:start; } }
        .hero-side {
          display: grid;
          gap: 16px;
        }
        .mini-card {
          padding: 22px;
          border-radius: 16px;
          background: #121d31;
          border: 1px solid #27334d;
          display: grid;
          gap: 8px;
        }
        .mini-card span,
        .mini-card em {
          color: #9bb2cf;
        }
        .toolbar {
          display: flex;
          justify-content: space-between;
          align-items: center;
          flex-wrap: wrap;
          gap: 12px;
          padding: 18px;
          margin-bottom: 24px;
        }
        .event-controls {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
        }
        .event-controls select {
          background: #1a2740;
          color: #fff;
          border: 1px solid #2c3e5f;
          border-radius: 10px;
          padding: 10px 12px;
          font-weight: 700;
          max-width: 220px;
          cursor: pointer;
        }
        .event-controls select:disabled {
          opacity: .48;
          cursor: not-allowed;
        }
        .event-controls .word-btn {
          text-decoration: none;
          display: inline-block;
        }
        .db-source-badge {
          padding: 8px 12px;
          border-radius: 999px;
          font-size: 12px;
          font-weight: 700;
          white-space: nowrap;
          cursor: help;
        }
        .db-source-badge.live {
          background: rgba(34, 197, 94, .14);
          color: #4ade80;
          border: 1px solid rgba(74, 222, 128, .45);
        }
        .db-source-badge.fallback {
          background: rgba(245, 158, 11, .14);
          color: #fbbf24;
          border: 1px solid rgba(251, 191, 36, .5);
        }
        .db-source-badge.skipped {
          background: rgba(148, 163, 184, .14);
          color: #cbd5e1;
          border: 1px solid rgba(148, 163, 184, .45);
        }
        .db-source-badge.warn {
          background: rgba(239, 68, 68, .12);
          color: #fca5a5;
          border: 1px solid rgba(252, 165, 165, .5);
        }
        /* 過期備援／無備援：比 warn 更重，代表「這筆不能當即時用」（DEVLOG-059） */
        .db-source-badge.stale {
          background: rgba(239, 68, 68, .2);
          color: #fecaca;
          border: 1px solid rgba(248, 113, 113, .7);
        }
        .weather-source-row {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;
          margin: 0 0 -8px;
        }
        .report-options { display: flex; align-items: stretch; gap: 12px; flex-wrap: wrap; min-width: 0; }
        .report-model-control { min-width: 0; }
        .report-seq-control, .report-model-control {
          display: flex;
          align-items: center;
          gap: 10px;
          flex-wrap: wrap;
          background: #0f1726;
          border: 1px solid #2c3e5f;
          border-radius: 12px;
          padding: 8px 10px;
        }
        .report-seq-control label, .report-model-control label {
          display: flex;
          align-items: center;
          gap: 8px;
          color: #dbeafe;
          font-weight: 700;
        }
        .report-seq-control input {
          width: 68px;
          text-align: center;
          appearance: textfield;
          -moz-appearance: textfield;
          background: #1a2740;
          color: #fff;
          border: 1px solid #2c3e5f;
          border-radius: 8px;
          padding: 8px 10px;
          font-weight: 700;
        }
        .report-seq-control em {
          color: #8aa2c5;
          font-size: 12px;
          font-style: normal;
        }
        .model-select { background: #1a2740; color: #fff; border: 1px solid #6085b8; border-radius: 8px; padding: 8px; max-width: 100%; }
        .sequence-stepper { display: flex; align-items: center; gap: 6px; }
        .sequence-stepper button { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border: 1px solid #6085b8; border-radius: 8px; background: #24466e; color: #fff; font-size: 22px; cursor: pointer; }
        .sequence-stepper button:hover:not(:disabled) { background: #32639a; }
        .sequence-stepper button:disabled { opacity: .4; cursor: not-allowed; }
        .sequence-stepper button:focus-visible { outline: 2px solid #93c5fd; outline-offset: 2px; }
        .sequence-stepper input::-webkit-inner-spin-button, .sequence-stepper input::-webkit-outer-spin-button { -webkit-appearance: none; margin: 0; }
        .mode-banner,
        .banner {
          text-align: left;
          padding: 14px 18px;
          border-radius: 14px;
          margin-bottom: 18px;
        }
        .mode-banner {
          background: #0c4729;
          color: #bbf7d0;
          border: 1px solid #16a34a;
        }
        .banner.error {
          background: #32191c;
          color: #fecaca;
          border: 1px solid #7f1d1d;
        }
        .banner li { margin: 12px 0; text-align: left; }
        .banner :global(a) { color: inherit; font-weight: 700; text-decoration: underline; }
        .banner :global(details) { font-size: 0.85em; opacity: 0.85; overflow-wrap: anywhere; }
        .banner :global(summary) { cursor: pointer; }
        .pipeline-card { scroll-margin-top: 24px; text-align: left; }
        .pipeline-card:target { outline: 3px solid #facc15; outline-offset: 4px; }
        .banner.warning {
          background: #342814;
          color: #fde68a;
          border: 1px solid #a16207;
        }
        .banner.info {
          background: #13273d;
          color: #bfdbfe;
          border: 1px solid #1d4ed8;
        }
        .ghost-btn,
        .source-btn,
        .primary-btn,
        .success-btn,
        .purple-btn,
        .danger-btn {
          border: none;
          border-radius: 10px;
          padding: 11px 16px;
          font-weight: 700;
          cursor: pointer;
        }
        .ghost-btn,
        .source-btn {
          background: #1a2740;
          color: #fff;
        }
        .source-btn.active {
          background: #f4b22f;
          color: #231600;
        }
        .primary-btn {
          background: #2563eb;
          color: #fff;
        }
        .success-btn {
          background: #16a34a;
          color: #fff;
        }
        .purple-btn {
          background: #7c3aed;
          color: #fff;
        }
        .danger-btn {
          background: #dc2626;
          color: #fff;
        }
        .warn-btn {
          background: #f4b22f;
          color: #231600;
          border: none;
          border-radius: 10px;
          padding: 11px 16px;
          font-weight: 700;
          cursor: pointer;
        }
        .failure-reason {
          white-space: pre-wrap;
          word-break: break-word;
          margin: 8px 0 6px;
          font-size: 13px;
          line-height: 1.6;
        }
        .hint {
          display: block;
          font-size: 12px;
          opacity: .85;
        }
        button:disabled {
          opacity: .48;
          cursor: not-allowed;
        }
        .layout {
          display: grid;
          grid-template-columns: 2fr 1.1fr;
          gap: 24px;
          margin-bottom: 24px;
        }
        /* grid 子項預設 min-width:auto：報告預覽的寬表格會把右欄撐寬、壓縮左欄
           「流程狀態」（DEVLOG-047 版面修復）。min-width:0 讓欄寬由 grid 比例決定，
           寬內容改由 .md-body table 自身的 overflow-x 捲動吸收。 */
        .layout > * {
          min-width: 0;
        }
        /* 右欄脫離內容撐高計算，整列高度只由左側流程決定。 */
        .preview-column { position: relative; min-height: 0; }
        .preview-column .preview-panel {
          position: absolute;
          inset: 0 0 24px;
          margin: 0;
          min-height: 0;
          box-sizing: border-box;
          overflow: hidden;
          display: flex;
          flex-direction: column;
        }
        .panel {
          padding: 24px;
          margin-bottom: 24px;
        }
        .panel-head {
          display: flex;
          justify-content: space-between;
          gap: 16px;
          align-items: center;
          margin-bottom: 18px;
        }
        .panel-head h2 {
          margin: 0;
          font-size: 18px;
        }
        .panel-head span {
          color: #8aa2c5;
          font-size: 14px;
        }
        .card-grid {
          display: grid;
          grid-template-columns: repeat(3, minmax(0, 1fr));
          gap: 16px;
        }
        .pipeline-card,
        .board-card {
          background: #0f1726;
          border: 1px solid #2b3952;
          border-radius: 14px;
          padding: 18px;
        }
        /* 狀態外框用 box-shadow 疊 2px（視覺約 3px）——直接加 border-width 會位移版面。
           running 另加呼吸動畫，一眼看出目前跑到哪張卡（1150711 回報外框不夠明顯）。 */
        .pipeline-card.state-running {
          border-color: #3b82f6;
          box-shadow: 0 0 0 2px #3b82f6;
          animation: running-pulse 1.4s ease-in-out infinite;
        }
        .pipeline-card.state-done {
          border-color: #22c55e;
          box-shadow: 0 0 0 2px #22c55e;
        }
        .pipeline-card.state-warning {
          border-color: #f59e0b;
          box-shadow: 0 0 0 2px #f59e0b;
        }
        .pipeline-card.state-error {
          border-color: #ef4444;
          box-shadow: 0 0 0 2px #ef4444;
        }
        @keyframes running-pulse {
          0%, 100% {
            box-shadow: 0 0 0 2px #3b82f6;
          }
          50% {
            box-shadow: 0 0 0 4px rgba(59, 130, 246, 0.45);
          }
        }
        .pipeline-top {
          display: flex;
          justify-content: space-between;
          color: #8aa2c5;
          margin-bottom: 12px;
        }
        .pipeline-card h3 { margin:0 0 12px; }
        .board-disclosure .board-heading { cursor:pointer; list-style:none; margin-bottom:0; gap:16px; flex-wrap:wrap; }
        .board-heading::-webkit-details-marker { display:none; }
        .board-heading:focus-visible { outline:2px solid #7dd3fc; outline-offset:6px; border-radius:8px; }
        .board-toggle { color:#a7d7ff; border:1px solid #456b91; border-radius:999px; padding:7px 14px; font-weight:700; }
        .board-hide { display:none; }
        .board-disclosure[open] .board-hide { display:inline; }
        .board-disclosure[open] .board-show { display:none; }
        .board-disclosure[open] .board-heading { margin-bottom:20px; }
        .board-content { scrollbar-width:thin; scrollbar-color:#6683a4 #132238; color-scheme:dark; }
        .board-content::-webkit-scrollbar { width:8px; }
        .board-content::-webkit-scrollbar-track { background:#132238; border-radius:8px; }
        .board-content::-webkit-scrollbar-thumb { background:#6683a4; border-radius:8px; }
        .board-content::-webkit-scrollbar-thumb:hover { background:#9bbad9; }
        .board-card { height: 420px; box-sizing: border-box; display: flex; flex-direction: column; min-width: 0; }
        .board-category, .board-footer { flex-shrink: 0; }
        .board-content {
          flex: 1;
          min-height: 0;
          overflow: auto;
          scrollbar-gutter: stable;
          overscroll-behavior: contain;
          margin: 0 0 10px;
        }
        .pipeline-card p,
        .board-footer {
          color: #9bb2cf;
          font-size: 14px;
        }
        .preview-meta {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 12px;
          margin-bottom: 16px;
        }
        .preview-meta div,
        .stat-box {
          background: #0f1726;
          border-radius: 12px;
          padding: 14px;
        }
        .preview-meta span,
        .stat-box span {
          display: block;
          color: #8aa2c5;
          font-size: 13px;
          margin-bottom: 7px;
        }
        .report-preview,
        .report-preview-full {
          background: #0b1220;
          border-radius: 12px;
          padding: 16px;
          max-height: 420px;
          overflow: auto;
          white-space: pre-wrap;
        }
        /* 報告預覽 markdown 渲染樣式（DEVLOG-045）：渲染後不再需要 pre-wrap */
        .preview-panel .report-preview {
          flex: 1;
          height: 0;
          min-height: 0;
          max-height: none;
          margin: 0;
        }
        .preview-panel .panel-head, .preview-panel .preview-meta { flex-shrink: 0; }
        .md-body {
          white-space: normal;
          line-height: 1.7;
          font-size: 14px;
          color: #dbe6f7;
        }
        .md-body :global(h1) {
          font-size: 19px;
          text-align: center;
          margin: 6px 0 14px;
          color: #f3f7ff;
        }
        .md-body :global(h2) {
          font-size: 16px;
          margin: 18px 0 8px;
          padding-bottom: 4px;
          border-bottom: 1px solid #2c3e5f;
          color: #cfe0ff;
        }
        .md-body :global(h3) {
          font-size: 14.5px;
          margin: 14px 0 6px;
          color: #a9c4ef;
        }
        .md-body :global(p) { margin: 6px 0; }
        .md-body :global(ul), .md-body :global(ol) { margin: 6px 0 6px 22px; }
        .md-body :global(li) { margin: 3px 0; }
        .md-body :global(table) {
          border-collapse: collapse;
          margin: 8px 0 12px;
          width: 100%;
          font-size: 13px;
          display: block;
          overflow-x: auto;   /* 寬表在自身容器內橫向捲動，不撐破面板 */
        }
        .md-body :global(th), .md-body :global(td) {
          border: 1px solid #33476b;
          padding: 5px 8px;
          text-align: left;
          white-space: nowrap;
        }
        .md-body :global(th) {
          background: #16223a;
          color: #cfe0ff;
          font-weight: 700;
        }
        .md-body :global(tr:nth-child(even) td) { background: #0e1728; }
        .md-body :global(hr) { border: 0; border-top: 1px solid #2c3e5f; margin: 12px 0; }
        .md-body :global(strong) { color: #f3f7ff; }
        .board-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
          gap: 16px;
        }
        .board-category {
          font-size: 12px;
          letter-spacing: .08em;
          color: #8aa2c5;
          text-transform: uppercase;
          margin-bottom: 10px;
        }
        .board-footer {
          display: flex;
          justify-content: space-between;
          border-top: 1px solid #24314a;
          padding-top: 10px;
        }
        .stats-row {
          display: grid;
          grid-template-columns: repeat(4, 1fr);
          gap: 16px;
          margin-bottom: 24px;
        }
        .stat-box {
          text-align: center;
        }
        .stat-box strong {
          font-size: 36px;
          color: #22c55e;
        }
        .evidence-table {
          width: 100%;
          border-collapse: collapse;
        }
        .evidence-table th,
        .evidence-table td {
          padding: 13px;
          border-bottom: 1px solid #22304a;
          text-align: left;
        }
        .modal-overlay {
          position: fixed;
          inset: 0;
          background: rgba(5, 10, 20, .78);
          display: flex;
          justify-content: center;
          align-items: center;
          padding: 24px;
          z-index: 50;
        }
        .modal-card {
          width: min(960px, 100%);
          max-height: 90vh;
          overflow: auto;
          background: #101a2d;
          border: 1px solid #24324b;
          border-radius: 18px;
          padding: 24px;
        }
        .review-final{margin-top:24px;padding-top:20px;border-top:1px solid #415779;text-align:left}.review-final p{line-height:1.7}.review-progress{padding:14px;color:#bfdbfe;background:#172f50;border-radius:8px;margin:12px 0}.progress-track{display:block;height:5px;overflow:hidden;background:#26344e;border-radius:4px;margin-bottom:10px}.progress-track span{display:block;width:35%;height:100%;background:#60a5fa;animation:review-slide 1.2s linear infinite}@keyframes review-slide{from{transform:translateX(-100%)}to{transform:translateX(390%)}}@media(prefers-reduced-motion:reduce){.progress-track span{animation:none}}
        .a6-overlay { padding: 8px; }
        .a6-footer { display: flex; flex-wrap: wrap; gap: 12px; justify-content: flex-end; position: sticky; bottom: 0; padding: 12px 0; margin-top: 16px; background: #101a2d; border-top: 1px solid #415779; z-index: 2; }
        .a6-close-btn { display: inline-flex; align-items: center; justify-content: center; gap: 10px; min-width: 180px; min-height: 52px; padding: 12px 24px; border: 2px solid #bfdbfe; border-radius: 12px; background: #bfdbfe; color: #10233e; font-size: 18px; font-weight: 800; box-shadow: 0 4px 16px rgba(96,165,250,.3); cursor: pointer; }
        .a6-close-btn:hover:not(:disabled) { background: #eff6ff; border-color: #fff; }
        .a6-close-btn:focus-visible { outline: 3px solid #facc15; outline-offset: 4px; }
        .a6-close-btn:disabled { opacity: .5; cursor: wait; }
        @media(max-width:720px) { .a6-close-btn { width: 100%; } }
        .a6-version { display:inline-block;background:#24466e;border:2px solid #f6c560;border-radius:10px;padding:10px 16px;color:#fde68a;font-size:22px;font-weight:700;margin:12px 0; }
        .a6-version-id { color:#b9d3ef;overflow-wrap:anywhere;font-size:14px;line-height:1.7; }
        .a6-hero { padding:24px; border:1px solid #355477; border-radius:18px; background:linear-gradient(120deg,#1b3c60,#13263e); align-items:center; }
        .a6-header-actions { display:flex;justify-content:flex-end;align-items:center;gap:12px;flex-wrap:wrap;margin-left:auto; }
        @media(max-width:900px) { .a6-hero { flex-wrap:wrap;gap:16px; }.a6-header-actions { width:100%;margin-left:0;justify-content:flex-start; } }
        .a6-eyebrow { color:#7dd3fc; font-size:12px; font-weight:700; letter-spacing:2px; margin:0 0 8px; }
        .a6-subtitle { color:#b7cbe3; margin:10px 0 0; }
        .a6-overview { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:14px; margin:20px 0; }
        .a6-overview>button { cursor:pointer; text-align:left; font:inherit; color:inherit; padding:18px; border:1px solid #345171; border-radius:14px; background:#14243b; }
        .a6-overview button>span:not(.a6-step-badge) { display:inline; font-size:16px; font-weight:700; color:#91b6dd; margin-bottom:9px; }
        .review-action { display:inline-flex; align-items:center; justify-content:center; gap:8px; background:#24466e; color:#fff; border:1px solid #6085b8; border-radius:8px; padding:12px 16px; font:inherit; font-weight:700; cursor:pointer; }
        .review-action:hover:not(:disabled) { background:#32639a; border-color:#93c5fd; }
        .review-action:focus-visible { outline:3px solid #7dd3fc; outline-offset:3px; }
        .review-action:disabled { opacity:.55; cursor:not-allowed; }
        .a6-page-actions { display:inline-flex; flex-wrap:wrap; gap:10px; }
        .a6-section-heading { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; }
        .a6-step-badge { font-weight:700; }
        .a6-overview strong { display:block; margin-top:12px; color:#e3f1ff; }
        .a6-overview button:focus-visible { outline:3px solid #7dd3fc; }.review-final { scroll-margin-top:20px; }.a6-step-badge { display:inline-flex; padding:8px 11px; border-radius:10px; background:#244668; color:#8bd4ff; margin-right:8px; }
        .a6-modal .review-final { padding:24px; border:1px solid #355477; background:#122238; border-radius:18px; }
        @media(max-width:720px) { .a6-overview { grid-template-columns:1fr; } .a6-hero { padding:18px; } .a6-modal .review-final { padding:16px; } }
        .a6-modal { background:linear-gradient(160deg,#101f34,#0c1729); width: min(1600px, calc(100vw - 48px)); max-width: none; max-height: calc(100dvh - 48px); box-sizing: border-box; overflow-x: hidden; }
        .a6-alert-group { margin: 12px 0; padding: 12px 16px; border: 1px solid #a7792f; border-radius: 10px; text-align: left; }
        .a6-alert-group summary { cursor: pointer; font-weight: 700; color: #fecaca; }
        .a6-alert-group ol { padding-inline-start: 2.8em; margin: 12px 0; }
        .a6-alert-group li { padding-left: 6px; margin-bottom: 12px; overflow-wrap: anywhere; }
        @media(max-width:720px) { .a6-modal { width: calc(100vw - 16px); max-height: calc(100dvh - 16px); padding: 16px; } }
        .notes,
        .report-editor {
          box-sizing: border-box;
          width: 100%;
          min-height: 96px;
          background: #0b1220;
          color: #e5eef9;
          border: 1px solid #26344e;
          border-radius: 12px;
          padding: 14px;
          margin-bottom: 16px;
        }
        .report-editor {
          min-height: 420px;
        }
        .warning-list {
          margin: 0 0 16px;
          padding-left: 20px;
        }
        .warning-list li {
          margin-bottom: 8px;
        }
        @media (max-width: 1200px) {
          .preview-column .preview-panel { position: static; height: 75vh; min-height: 480px; margin-bottom: 24px; }
          .preview-panel .report-preview { min-height: 0; }
          .layout,
          .hero {
            grid-template-columns: 1fr;
          }
          .card-grid {
            grid-template-columns: repeat(2, minmax(0, 1fr));
          }
          .stats-row {
            grid-template-columns: repeat(2, 1fr);
          }
        }
        @media (max-width: 720px) {
          .shell {
            padding: 16px;
          }
          .hero h1 {
            font-size: 34px;
          }
          .toolbar {
            align-items: flex-start;
          }
          .card-grid,
          .stats-row,
          .preview-meta {
            grid-template-columns: 1fr;
          }
        }
      `}</style>
    </div>
  );
}
