import { submitReview } from '../lib/submitReview';
import { useState, useEffect, useRef } from 'react';
import Head from 'next/head';
import { useAuth } from '../contexts/AuthContext';
import { resolveReportEventName, resolveReportStateKey } from '../lib/reportEventKey';
import { useActionLog } from '../hooks/useActionLog';
import { validateData } from '../schemas/DataSchemas';
import { TrendAnalysisService } from '../services/TrendAnalysisService';
import { marked } from 'marked';
import { cleanReportText } from '../lib/reportMarkdown';
import PipelineHomeTemplate from '../components/PipelineHomeTemplate';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../lib/userMessages';
import QaWidget from '../features/qa/QaWidget';

// 下載前最終清洗：消除後台機器感（防呆——即使 A6 人工編輯過的舊內容殘留也一併處理）。
// 1) 去除任何 [EVD-xxx] 後台事件代碼。
// 2) 去除結尾「## 參考來源 / 參考來源」整段（人工版報告不附此區塊；來源以括號標於章節旁）。
// 處置報告 → Word 可開的 .doc（HTML-based + application/msword）。承辦人員多用 Word，
// 故把 Markdown 草稿轉成帶格式（標題/表格/段落）的 Word 文件，可直接編輯或另存 .docx。
// 字型/字級/表格框線對齊人工版《鳳凰颱風處置報告》：主標題 18pt 置中、大章節 14pt、
// 子項目 13pt、表格內 11pt、細黑實線框、灰色表頭。
function buildReportDoc(markdownText) {
    const bodyHtml = marked.parse(cleanReportText(markdownText), { breaks: true });
    const title = '臺東縣災害應變中心處置報告';
    return `<!DOCTYPE html><html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">
<head><meta charset="utf-8"><title>${title}</title>
<style>
  body{font-family:'標楷體','DFKai-SB','BiauKai','PMingLiU',serif;font-size:13pt;line-height:1.6;color:#000}
  h1{font-size:18pt;text-align:center} h2{font-size:14pt} h3{font-size:13pt}
  p,li{font-size:13pt}
  table{border-collapse:collapse;width:100%} th,td{border:1px solid #000;padding:4px 6px;font-size:11pt} th{background:#eee}
</style></head><body>${bodyHtml}</body></html>`;
}

// 採集冷卻時間：避免連續點擊造成後端資料來源壓力。
const COOLDOWN_SECONDS = 30;

// 首頁可切換的資料來源。
const DATA_SOURCES = {
    real: {
        name: '正式資料',
        description: '使用真實資料來源執行採集流程',
        apiUrl: '/api/data',
        color: '#10b981',
        icon: '🌐'
    },
    mock: {
        name: '模擬資料',
        description: '使用 mock 資料快速驗證前端與流程',
        apiUrl: '/api/data-mock',
        color: '#f59e0b',
        icon: '🧪'
    }
};

// 採集流程的階段清單（依 fetchData 實際執行順序），供首頁顯示「目前跑到哪一步」即時進度。
const COLLECT_STEPS = [
    'A1 / A2 採集（CWA 氣象 + TTFD 災情看板）',
    '資料格式驗證（Schema Gate）',
    '原始資料存檔 + 稽核軌跡',
    '版本差異比對（與上一報次）',
    'A3 異常稽核',
];

// Pipeline 過程 → 給承辦人員視覺化閱讀的 HTML（自含樣式、中文用系統字型；可 Ctrl+P 另存 PDF）。
function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function pipelineTable(rows, cols, labels) {
    if (!rows || rows.length === 0) return "<p class='muted'>（無資料）</p>";
    const head = labels.map((l) => `<th>${escapeHtml(l)}</th>`).join('');
    const body = rows.map((r) => '<tr>' + cols.map((c) => `<td>${escapeHtml(r?.[c] ?? '')}</td>`).join('') + '</tr>').join('');
    return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

// 「此階段未執行」的統一說明區塊（誠實標註，不留白讓人誤會是漏資料）。
function notRunBlock(note) {
    return `<div class="notrun"><span class="tag tag-skip">未執行</span>${escapeHtml(note)}</div>`;
}

function buildPipelineHtml(p) {
    const s = p.stages || {};
    const col = s.A1A2_collection || {};
    const a3 = s.A3_anomaly_audit || {};
    const hg = s.hard_gate || {};
    const a4 = s.A4_context || {};
    const fg = s.format_gate || {};
    const a5 = s.A5_draft || {};
    const ab = s.agent_b_scoring || {};
    const a6 = s.A6_human_review || {};

    const warns = a3.warnings || [];
    const warnHtml = warns.length
        ? warns.map((w) => `<div class="warn"><b>${escapeHtml(w.category)}</b><span class="tag">${escapeHtml(w.severity)}</span><span class="tag">${escapeHtml(w.action)}</span><div>${escapeHtml(w.message)}</div><div class="muted">建議：${escapeHtml(w.suggestion)}</div></div>`).join('')
        : "<p class='muted'>無異常警示</p>";

    const hgWarns = hg.warnings || [];
    const hgHtml = hgWarns.length
        ? hgWarns.map((w) => `<div class="warn"><b>${escapeHtml(w.category)}</b><span class="tag">${escapeHtml(w.severity)}</span><div>${escapeHtml(w.message)}</div></div>`).join('')
        + `<p>Hard Gate 決策：<b>${escapeHtml(hg.decision || '尚未處理')}</b>${hg.statusMessage ? `（${escapeHtml(hg.statusMessage)}）` : ''}</p>`
        : "<p class='muted'>未觸發 Hard Gate（無需人工放行的攔截項）</p>";

    const report = a6.reviewedReport || a5.report || '（尚未產生處置報告）';

    // A4 / Format Gate / Agent B：執行過則秀真實資料，否則維持「未執行」說明。
    const a4Html = a4.executed
        ? `<p>Evidence 向量嵌入：<b>${escapeHtml(a4.evidenceChunkCount)}</b> 筆（供 A5 RAG）</p>`
          + `<h3>D State Vector（各鄉鎮最新風速 / 雨量）</h3><pre>${escapeHtml(JSON.stringify(a4.dStateVector || {}, null, 2))}</pre>`
          + (a4.degradationReport?.fallback_used ? `<p class="muted">第二路徑降級：fallback_used=true</p>` : '')
        : notRunBlock(a4.note || '');
    const fgHtml = fg.executed
        ? `<p>判決：<b>${escapeHtml(fg.verdict || (fg.passed ? 'PASS' : 'FAIL'))}</b></p>`
          + (fg.failures?.length ? `<h3>未通過項目</h3>` + fg.failures.map((f) => `<div class="warn">${escapeHtml(f)}</div>`).join('') : "<p class='muted'>格式驗證全數通過</p>")
        : notRunBlock(fg.note || '');
    const abHtml = ab.executed
        ? `<p>判決：<b>${escapeHtml(ab.verdict || '')}</b>　加權總分：<b>${escapeHtml(typeof ab.overallScore === 'number' ? ab.overallScore.toFixed(4) : (ab.overallScore ?? '—'))}</b>（門檻 0.85）</p>`
          + pipelineTable([{
              f: ab.scores?.faithfulness, c: ab.scores?.context_recall, a: ab.scores?.answer_relevancy, co: ab.scores?.coherence,
          }], ['f', 'c', 'a', 'co'], ['數據準確度 40%', '資料覆蓋 25%', '語氣符合 20%', '邏輯連貫 15%'])
          + (ab.humanReviewRequired ? `<p class="muted">需人工介入：humanReviewRequired=true</p>` : '')
        : notRunBlock(ab.note || '');
    const pipelineExecuted = !!a4.executed;

    return `<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>EOC Pipeline 過程報告</title><style>
    body{font-family:'Microsoft JhengHei','Noto Sans CJK TC','PingFang TC',sans-serif;margin:24px;color:#111;font-size:13px;line-height:1.6}
    h1{font-size:22px;margin:0 0 4px} h2{font-size:16px;border-bottom:2px solid #333;padding-bottom:4px;margin:20px 0 8px}
    h3{font-size:14px;margin:12px 0 4px;color:#333}
    table{border-collapse:collapse;width:100%;margin:6px 0} th,td{border:1px solid #aaa;padding:5px 7px;text-align:left;vertical-align:top}
    th{background:#f0f0f0} .muted{color:#777}
    .warn{border:1px solid #e0a000;background:#fff8e6;padding:8px 10px;border-radius:6px;margin:6px 0}
    .notrun{border:1px dashed #bbb;background:#f7f7f7;color:#666;padding:8px 10px;border-radius:6px;margin:6px 0}
    .tag{font-size:11px;padding:1px 7px;border-radius:8px;background:#eee;margin-left:6px}
    .tag-skip{background:#e2e2e2;color:#666;margin-left:0;margin-right:8px}
    pre{white-space:pre-wrap;word-wrap:break-word;background:#f6f6f6;border:1px solid #ddd;padding:10px;border-radius:6px;font-size:12px}
    .meta span{display:inline-block;margin-right:18px;color:#555} .hint{color:#888;font-size:11px;margin-top:24px;border-top:1px dashed #ccc;padding-top:8px}
    .modebar{background:#eef3ff;border:1px solid #b9cdff;color:#33508f;padding:6px 10px;border-radius:6px;margin:8px 0 0;font-size:12px}
    @media print{.hint{display:none}}
    </style></head><body>
    <h1>臺東縣 EOC — Pipeline 過程報告</h1>
    <div class="meta"><span>匯出時間：${escapeHtml(p.exportedAt)}</span><span>資料來源：${escapeHtml(p.sourceName)}</span><span>統計截止：${escapeHtml(p.statisticsCutoff)}</span></div>
    <div class="modebar">${pipelineExecuted
        ? '流程模式：完整工作流（A1/A2、A3、A4、Format Gate、A5、Agent B 皆已實際執行；Hard Gate / A6 為人工節點）'
        : '流程模式：簡化 demo（A1/A2、A3、Hard Gate、A5、A6 實際執行；A4、Format Gate、Agent B 尚未執行，請按「產生處置報告」走完整工作流）'}</div>
    <h2>A1 / A2 採集</h2>
    <h3>雨量站點</h3>${pipelineTable(col.rainfall, ['name', 'town', 'hr1', 'hr3', 'hr24'], ['測站', '鄉鎮', '1hr', '3hr', '24hr'])}
    <h3>風速站點</h3>${pipelineTable(col.wind, ['name', 'town', 'windSpeed', 'windDir', 'gust'], ['測站', '鄉鎮', '風速', '風向', '陣風'])}
    <h3>災情看板</h3>${pipelineTable(col.disasters, ['category', 'content', 'department', 'timestamp'], ['分類', '內容', '單位', '時間'])}
    <h2>A3 異常稽核（${warns.length} 筆警示）</h2>${warnHtml}
    <h2>Hard Gate 硬性攔截（${hgWarns.length} 筆需人工放行）</h2>${hgHtml}
    <h2>A4 情境管理</h2>${a4Html}
    <h2>Format Gate 格式驗證</h2>${fgHtml}
    <h2>A5 草稿生成</h2>${a5.executed ? "<p class='muted'>已生成草稿，內容見下方「處置報告內容」。</p>" : notRunBlock(a5.note || '尚未產生處置報告。')}
    <h2>Agent B 評分</h2>${abHtml}
    <h2>A6 人工審核</h2><p>決策：<b>${escapeHtml(a6.decision || '尚未審核')}</b></p>
    <h2>處置報告內容</h2><pre>${escapeHtml(report)}</pre>
    <div class="hint">提示：用瀏覽器開啟此檔；如需 PDF，請按 Ctrl+P → 目的地選「另存為 PDF」。</div>
    </body></html>`;
}

export default function Home({ isPageActive = true, onResetWorkspace, workspaceMode = 'collect' }) {
    // 使用者與權限狀態。
    const { user, logout, isAdmin, loading: authLoading } = useAuth();
    // W1：`logPublish` / `logReview` 已從本頁移除——它們原本只在「沒有審核卷宗」
    // 的 fail-open 分支裡被呼叫，而那條路正是偽造發布事件的來源。
    // 正式的審核與發布紀錄一律由 `/api/hitl/review` → runtime → 稽核帳本寫入。
    useActionLog();

    const [loading, setLoading] = useState(false);
    const [data, setData] = useState(null);
    const [timestamp, setTimestamp] = useState(null);
    const [cooldown, setCooldown] = useState(0);
    const [showWarning, setShowWarning] = useState(false);
    const [activeSource, setActiveSource] = useState('real'); // F5／重設回正式資料；站內往返保留目前來源。
    const [fetchStatus, setFetchStatus] = useState(null); // 'success' | 'error' | null
    const [fetchError, setFetchError] = useState(null);
    const [versionDiff, setVersionDiff] = useState(null); // 與上一報次的版本差異。
    const [logicCheck, setLogicCheck] = useState(null); // A3 異常稽核結果。
    const [schemaErrors, setSchemaErrors] = useState(null); // 資料格式驗證問題。
    const [collectStep, setCollectStep] = useState(-1); // 採集即時進度：-1=未跑，0..N-1=進行中步驟，N=全部完成
    const [trendSummary, setTrendSummary] = useState(null); // 趨勢變化提示。

    // 保存上一輪資料供趨勢分析，不觸發重新渲染。
    const prevDataRef = useRef(null);

    // 報告、工作流與人工審核狀態。
    const [reportContent, setReportContent] = useState(null);
    const [reportLoading, setReportLoading] = useState(false);
    const [showReportModal, setShowReportModal] = useState(false);
    // Phase 4：「產生報告」改走完整工作流 /api/run-pipeline，保存 A4/FormatGate/AgentB 真實結果。
    const [pipelineResult, setPipelineResult] = useState(null);  // run-pipeline 最終結果（含 dStateVector/formatGate/scorecard）
    const [pipelineRunning, setPipelineRunning] = useState(false); // 跑工作流中
    const [reportStartedAt, setReportStartedAt] = useState(null);
    const [rewriteProgress, setRewriteProgress] = useState('');
    const [localReportModel, setLocalReportModel] = useState('');
    const [pipelineStageStatus, setPipelineStageStatus] = useState({}); // 串流即時每階段狀態：{ A4:'running'|'done'|'error', ... } 供卡片依序點亮
    // 上一次「沒產出草稿」的 runId。承辦人接著再按一次「產生報告」時把它當成
    // retryOfRunId 送出去——沒有這個身分，重按會被成效統計算成**第二次產報**，
    // 「retry 不得算成新的產報」這條規則在真實 UI 上就不成立（階段 8 code review H-02）。
    const [lastFailedRunId, setLastFailedRunId] = useState(null);
    const [reviewDecision, setReviewDecision] = useState(null);
    const [reviewNotes, setReviewNotes] = useState('');
    const [reviewedReportContent, setReviewedReportContent] = useState('');
    const [reviewStatus, setReviewStatus] = useState(null);
    const [reviewSessionId, setReviewSessionId] = useState(null);
    const [parentReviewView, setParentReviewView] = useState(null);
    // W1：這一次產報沒產出草稿時的卷宗（{ reason, sessionId }）。
    // 有值＝審核視窗要顯示「失敗版」：只有退回修正，沒有可審的內容。
    const [failedRun, setFailedRun] = useState(null);
    const [workflowRuntime, setWorkflowRuntime] = useState(null);
    const [showHardGateModal, setShowHardGateModal] = useState(false);
    const [hardGateSessionId, setHardGateSessionId] = useState(null);
    const [hardGateRuntime, setHardGateRuntime] = useState(null);
    const [hardGateNotes, setHardGateNotes] = useState('');
    const [hardGateStatus, setHardGateStatus] = useState(null);

    // 資料庫產報（看板資料庫 → 處置報告）：颱風事件/報次下拉與產報狀態。
    const [boardEvents, setBoardEvents] = useState(null);   // null=尚未載入（控制區隱藏），[]=載入過
    const [boardEvent, setBoardEvent] = useState('');
    const [boardSeqs, setBoardSeqs] = useState([]);
    const [boardSeq, setBoardSeq] = useState('');
    const [boardGenLoading, setBoardGenLoading] = useState(false);
    const [boardDocxPath, setBoardDocxPath] = useState(null);
    // H-05：下載改用產出時簽發的交付憑證，不再把伺服器路徑丟回 query string。
    const [boardDocxToken, setBoardDocxToken] = useState(null);
    const [boardDraftPreview, setBoardDraftPreview] = useState(null);
    // 最近一次看板查詢的資料來源：{ sourceUsed: 'db'|'tsv', fallbackReason }。
    // 'tsv' 代表 DB 直連失敗、已退回本地備份快照——畫面須明確標示，避免誤把舊資料當即時。
    const [boardSource, setBoardSource] = useState(null);
    const [reportSeq, setReportSeq] = useState('1');
    const [previousReportState, setPreviousReportState] = useState(null);

    // 登入後載入一次颱風事件清單（失敗不擋首頁——控制區維持隱藏即可）。
    useEffect(() => {
        if (!user || boardEvents !== null) return;
        fetch('/api/board/events')
            .then((res) => (res.ok ? res.json() : null))
            .then((json) => {
                setBoardEvents(json?.ok ? json.events : []);
                if (json?.ok && json.source_used) {
                    setBoardSource({ sourceUsed: json.source_used, fallbackReason: json.fallback_reason || null });
                }
            })
            .catch(() => setBoardEvents([]));
    }, [user, boardEvents]);

    // 選事件 → 載該事件報次清單。
    const onBoardEventChange = async (title) => {
        setBoardEvent(title);
        setBoardSeq('');
        setBoardSeqs([]);
        setBoardDocxPath(null);
        if (!title) return;
        try {
            const res = await fetch(`/api/board/seqs?event=${encodeURIComponent(title)}`);
            const json = await res.json();
            setBoardSeqs(json?.ok ? json.seqs : []);
            if (json?.ok && json.source_used) {
                setBoardSource({ sourceUsed: json.source_used, fallbackReason: json.fallback_reason || null });
            }
        } catch {
            setBoardSeqs([]);
        }
    };

    // 初次載入或重設後預選第一筆；返回首頁時保留已選事件。
    useEffect(() => {
        const firstTitle = boardEvents?.[0]?.title;
        if (!boardEvent && firstTitle) onBoardEventChange(firstTitle);
    }, [boardEvents, boardEvent]);

    const onBoardSeqChange = (seq) => {
        setBoardSeq(seq);
        if (seq) setReportSeq(String(seq));
    };

    const onReportSeqChange = (seq) => {
        setReportSeq(seq);
        if (boardSeq && String(boardSeq) !== String(seq)) {
            setBoardSeq('');
        }
    };

    const getEffectiveReportSeq = () => {
        const seq = Number(boardSeq || reportSeq);
        return Number.isInteger(seq) && seq > 0 ? seq : null;
    };

    // ⚠ 事件身分與前端快照鍵是兩件事，不可共用一支（外部程式審查 H-02）。
    //    拿 activeSource（real／mock）當事件名，會讓所有沒選看板事件的正式產報
    //    在帳本裡共用同一個 event_key，兩個不同災害互相當 N-1 基準。
    const getReportEventName = () => resolveReportEventName(boardEvent);
    const getReportStateKey = () => resolveReportStateKey(boardEvent, activeSource);

    const loadPreviousDState = async (seq) => {
        const currentSeq = Number(seq);
        if (!Number.isInteger(currentSeq) || currentSeq <= 1) {
            setPreviousReportState({ found: false, previousSeq: currentSeq - 1 || null });
            return null;
        }
        const previousSeq = currentSeq - 1;
        try {
            const params = new URLSearchParams({
                source: activeSource,
                event: getReportStateKey(),
                seq: String(previousSeq),
            });
            const res = await fetch(`/api/report-state?${params.toString()}`);
            const json = await res.json();
            const dStateVector = json?.ok && json.found ? json.state?.dStateVector || null : null;
            setPreviousReportState({
                found: Boolean(dStateVector),
                previousSeq,
                updatedAt: json?.state?.updatedAt || null,
            });
            return dStateVector;
        } catch {
            setPreviousReportState({ found: false, previousSeq, error: true });
            return null;
        }
    };

    const saveDStateSnapshot = async (result, seq) => {
        if (!result?.dStateVector || !seq) return;
        try {
            await fetch('/api/report-state', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    source: activeSource,
                    event: getReportStateKey(),
                    reportSeq: seq,
                    runId: result.runId || null,
                    dStateVector: result.dStateVector,
                }),
            });
        } catch (error) {
            console.warn('Failed to save report state snapshot:', error);
        }
    };

    // 資料庫產報：看板資料庫 → 處置報告 md（顯示於既有報告區）＋ docx（下載鈕）。
    const generateBoardReport = async () => {
        if (!boardEvent || !boardSeq || boardGenLoading) return;
        setBoardGenLoading(true);
        setBoardDocxPath(null);
        setBoardDocxToken(null);
        try {
            const res = await fetch('/api/board/generate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ event: boardEvent, seq: Number(boardSeq) }),
            });
            const json = await res.json();
            if (json?.ok && json.md) {
                setBoardDraftPreview(json); // Separate draft preview; preserve active A6 report.
                setBoardDocxPath(json.docxPath || null);
                setBoardDocxToken(json.downloadToken || null);
                if (json.sourceUsed) {
                    setBoardSource({ sourceUsed: json.sourceUsed, fallbackReason: json.fallbackReason || null });
                }
            } else {
                setFetchStatus('error');
                setFetchError(serverErrorMessage(json, '操作未完成，請稍後再試。') || '資料庫產報失敗');
            }
        } catch (err) {
            setFetchStatus('error');
            setFetchError(NETWORK_ERROR_MESSAGE);
        } finally {
            setBoardGenLoading(false);
        }
    };

    const hardGateWarnings = logicCheck?.warnings?.filter((warning) => warning.action === 'REQUIRE_HUMAN_REVIEW') || [];

    // 採集冷卻倒數。
    useEffect(() => {
        if (cooldown > 0) {
            const timer = setTimeout(() => setCooldown(cooldown - 1), 1000);
            return () => clearTimeout(timer);
        }
    }, [cooldown]);

    // 支援舊 mock-site 入口；首頁暫存只放在本次頁面記憶體，F5 不還原。
    useEffect(() => {
        const urlParams = new URLSearchParams(window.location.search);
        const autoFetch = urlParams.get('autoFetch');
        const env = urlParams.get('env');

        // 清掉舊版快取，避免刷新後重新帶回部分舊資料。
        try { sessionStorage.removeItem('dashboardState'); } catch { /* storage may be disabled */ }

        if (autoFetch === 'true') {
            // 測試入口預設使用模擬資料。
            if (env === 'test') {
                setActiveSource('mock');
            }
            // 等 activeSource 套用後再採集，避免讀到切換前的來源。
            const timer = setTimeout(() => {
                fetchData();
                // 移除一次性 URL 參數，避免重新整理後重複採集。
                window.history.replaceState({}, '', window.location.pathname);
            }, 500);
            return () => clearTimeout(timer);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps -- 僅 mount 處理一次入口；fetchData 不入 deps 以免重抓
    }, []);

    // mock 資料更新時同步通知首頁重新採集。
    useEffect(() => {
        const syncChannel = new BroadcastChannel('eoc-sync-channel');

        syncChannel.onmessage = (event) => {
            if (event.data.type === 'DATA_UPDATED') {
                console.log('收到 mock 資料更新通知，重新採集 dashboard 資料。');
                // 只在目前使用 mock 來源時自動刷新。
                if (activeSource === 'mock') {
                    setCooldown(0); // 跳過冷卻。
                    fetchData();
                }
            }
        };

        return () => syncChannel.close();
        // eslint-disable-next-line react-hooks/exhaustive-deps -- 僅依 activeSource 觸發；fetchData 不入 deps
    }, [activeSource]);

    // 視窗開啟時鎖背景捲動：避免底頁在 A6 / Hard Gate 視窗開啟期間捲動，
    // 與 scrollbar-gutter:stable 一起根除「開窗→左側卡片壓縮跑版」。
    useEffect(() => {
        const modalOpen = isPageActive && (showReportModal || showHardGateModal);
        if (!modalOpen) return undefined;
        const prev = document.body.style.overflow;
        document.body.style.overflow = 'hidden';
        return () => { document.body.style.overflow = prev; };
    }, [isPageActive, showReportModal, showHardGateModal]);

    // 切換資料來源時清空舊資料，避免正式 / 模擬狀態混用。
    const switchSource = (source) => {
        setActiveSource(source);
        setData(null);
        setTimestamp(null);
        setCooldown(0);
        setFetchStatus(null);
        setFetchError(null);
        setSchemaErrors(null);
        setPreviousReportState(null);
    };

    const fetchData = async () => {
        if (cooldown > 0) {
            setShowWarning(true);
            setTimeout(() => setShowWarning(false), 3000);
            return;
        }

        setReportStartedAt(Date.now());
        setLoading(true);
        setShowWarning(false);
        setFetchStatus(null);
        setFetchError(null);
        setCollectStep(0); // 步驟①：A1/A2 採集

        // 給人看的節奏：讓 agent 卡片的「藍框掃描」效果可被肉眼看見（模擬資料太快會一閃而過）。
        const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
        const STEP_PACE_MS = 500;

        try {
            await sleep(STEP_PACE_MS); // 讓 A1/A2 藍框先顯示一下
            const source = DATA_SOURCES[activeSource];
            const response = await fetch(source.apiUrl);
            const rawResult = await response.json();

            if (!response.ok) {
                setFetchStatus('error');
                setFetchError(rawResult.hint || serverErrorMessage(rawResult, `${source.name} 採集失敗`));
                setCollectStep(-1); // 失敗則收起進度條（錯誤橫幅另外顯示）
                setLoading(false);
                return null;
            }

            setCollectStep(1); // 步驟②：資料格式驗證

            // 執行 Schema 驗證。
            const validation = validateData(rawResult);

            if (!validation.success) {
                setSchemaErrors(validation.errors);
                // 格式不完全符合時仍盡量顯示可用資料，讓操作員看得到採集結果與錯誤提示。
                if (validation.data) {
                    setData(validation.data);
                } else {
                    setData(rawResult); // 最後 fallback：保留原始回應。
                }
            } else {
                setSchemaErrors(null);
                setData(validation.data);
            }

            const result = validation.data || rawResult; // 後續流程使用通過驗證的資料，否則沿用原始資料。

            // 執行趨勢分析。
            if (prevDataRef.current) {
                const analysis = TrendAnalysisService.analyze(result, prevDataRef.current);
                if (analysis.hasSignificantChange) {
                    setTrendSummary(analysis.summary);
                    // 趨勢提示短暫顯示後自動收起。
                    setTimeout(() => setTrendSummary(null), 8000);
                }
            }
            // 保存本輪資料，供下一輪趨勢分析比較。
            prevDataRef.current = result;

            setTimestamp(new Date().toLocaleString('zh-TW'));
            setCooldown(COOLDOWN_SECONDS);
            setFetchStatus('success');
            setCollectStep(2); // 步驟③：原始資料存檔 + 稽核軌跡

            // 1150528 決議：開啟「完整原始資料整包存檔」（先全部打包；目前資料無個資需求，
            // 個資保存/銷毀/去識別化程序暫擱置，見 data_retention_policy.md「擱置與回補觸發條件」）。
            try {
                await fetch('/api/snapshot', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        source: activeSource,
                        rawData: result,
                        metadata: { savedAt: new Date().toISOString(), audit: result.audit || {} }
                    })
                });
            } catch (e) {
                console.error('Failed to save raw snapshot:', e);
            }

            setCollectStep(3); // 步驟④：版本差異比對
            let diffData = null;
            try {
                const diffRes = await fetch('/api/version-diff');
                diffData = await diffRes.json();
                setVersionDiff(diffData);
            } catch (e) {
                console.error('Failed to fetch version diff:', e);
            }

            // 執行 A3 異常稽核。
            setCollectStep(4); // 步驟⑤：A3 異常稽核
            await sleep(STEP_PACE_MS); // 讓 A3 藍框顯示一下
            let checkData = null;
            try {
                const checkRes = await fetch('/api/logic-check', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ data: result, report: '' })
                });
                checkData = await checkRes.json();
                setLogicCheck(checkData);
            } catch (e) {
                console.error('Failed to run logic check:', e);
            }

            const topStations = (rows, accessor, n = 3) => (Array.isArray(rows) ? rows : [])
                .map((item) => ({
                    name: item?.location || item?.town || item?.station || item?.name || null,
                    value: accessor(item),
                }))
                .filter((station) => Number.isFinite(station.value))
                .sort((a, b) => b.value - a.value)
                .slice(0, n);

            // 保存稽核紀錄。
            try {
                await fetch('/api/audit-log', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        data: result,
                        source: activeSource,
                        audit: result.audit,
                        reportSeq: getEffectiveReportSeq(),
                        a3: {
                            requiresHumanReview: checkData?.requiresHumanReview ?? null,
                            warningCount: checkData?.warnings?.length ?? 0,
                            riskLevel: checkData?.summary?.riskLevel ?? null,
                        },
                        a2: {
                            source: result?.dataStatus?.a2?.source ?? null,
                            degraded: result?.dataStatus?.a2?.status === 'degraded',
                            reason: result?.dataStatus?.a2?.reason ?? null,
                        },
                        topRainfall: topStations(result?.rainfall, (item) => Number(item?.rainfall ?? item?.hr3 ?? item?.value)),
                        topWind: topStations(result?.wind, (item) => Number(item?.gust ?? item?.wind ?? item?.value)),
                    })
                });
            } catch (e) {
                console.error('Failed to save audit log:', e);
            }

            setCollectStep(COLLECT_STEPS.length); // 全部完成

            // 成功提示短暫顯示後自動收起。
            setTimeout(() => { setFetchStatus(null); setCollectStep(-1); }, 3000);

            // 首頁由 _app 保留完整工作區；不寫入可跨 F5 還原的瀏覽器儲存。

            setLoading(false);
            // 一鍵到底：回傳新鮮的 data / logicCheck，讓 runFullPipeline 不必等 state 更新即可續跑。
            return { data: result, logicCheck: checkData };
        } catch (error) {
            console.error('Error fetching data:', error);
            setFetchStatus('error');
            setFetchError(NETWORK_ERROR_MESSAGE);
            setCollectStep(-1); // 失敗則收起進度條（錯誤橫幅另外顯示）
            setLoading(false);
            return null;
        }
    };

    const buildHardGateDraftReport = () => ({
        title: 'Hard Gate 人工確認',
        body: hardGateWarnings.length > 0
            ? hardGateWarnings
                .map((warning, index) => `${index + 1}. [${String(warning.severity || 'medium').toUpperCase()}] ${warning.message}`)
                .join('\n')
            : '目前沒有待確認的 Hard Gate 異常。',
        sources: [],
        generated_at: new Date().toISOString(),
    });

    const buildHardGateMetadata = () => ({
        riskLevel: logicCheck?.summary?.riskLevel || 'HIGH',
        riskColor: logicCheck?.summary?.riskColor || '#ef4444',
        activeErrors: hardGateWarnings.map((warning, index) => ({
            id: warning.id || `HG-${index + 1}`,
            severity: warning.severity || 'medium',
            message: warning.message,
            description: warning.message,
            suggestion: warning.suggestion || '',
            triggeredAt: new Date().toISOString(),
            resolved: false,
        })),
    });

    const openHardGateModal = async () => {
        setHardGateStatus(null);
        if (hardGateSessionId) {
            setShowHardGateModal(true);
            return;
        }

        try {
            const response = await fetch('/api/hitl/sessions', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    runId: `HG-${Date.now()}`,
                    source: activeSource,
                    reviewType: 'hard_gate',
                    draftReport: buildHardGateDraftReport(),
                    logicCheck,
                    metadata: buildHardGateMetadata(),
                }),
            });
            const result = await response.json();
            if (!result.success) {
                throw new Error(serverErrorMessage(result, '操作未完成，請稍後再試。') || 'Failed to create hard gate session');
            }
            setHardGateSessionId(result.session.id);
            setHardGateRuntime(result.workflowRuntime || result.session.workflowRuntime || null);
            setShowHardGateModal(true);
        } catch (error) {
            console.error('Hard Gate session creation error:', error);
            alert('建立 Hard Gate 審核失敗，請稍後再試。');
        }
    };

    const submitHardGateDecision = async (decision) => {
        if (!hardGateSessionId) {
            alert('Hard Gate session 尚未建立。');
            return;
        }

        try {
            const response = await fetch('/api/hitl/review', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    sessionId: hardGateSessionId,
                    decision,
                    notes: hardGateNotes,
                }),
            });
            const result = await response.json();
            if (!result.success) {
                throw new Error(serverErrorMessage(result, '操作未完成，請稍後再試。') || 'Failed to resolve hard gate session');
            }
            setHardGateRuntime(result.workflowRuntime || result.session?.workflowRuntime || null);
            setHardGateStatus({
                type: decision,
                message: decision === 'approved'
                    ? '已核准 Hard Gate，流程會回到 A4 繼續。'
                    : '已退回 Hard Gate，流程將在此結束。',
            });
        } catch (error) {
            console.error('Hard Gate review submission error:', error);
            alert('送出 Hard Gate 決策失敗，請稍後再試。');
        }
    };

    // 產生處置報告。
    const generateReport = async (dataOverride = null, logicCheckOverride = null) => {
        // 一鍵到底時，fetchData 剛回傳的新鮮值經參數帶入（state 此時尚未更新）；
        // 手動點按時兩參數為 null，沿用既有 state。
        const effectiveData = dataOverride || data;
        const effectiveLogicCheck = logicCheckOverride || logicCheck;
        if (!effectiveData) {
            alert('請先取得資料後再生成報告。');
            return;
        }

        if (!dataOverride) setReportStartedAt(Date.now());
        setReportLoading(true);
        setPipelineRunning(true);
        setReportContent(null);
        setPipelineResult(null);
        setRewriteProgress('');
        setPipelineStageStatus({});   // 清空上一輪的階段燈號
        setParentReviewView(null);
        // W1：審核狀態必須**在這裡**就清掉，不能等成功取得草稿才清。
        // 「上一次成功、這一次失敗」時，舊的 reviewSessionId 還指著上一報，
        // 承辦人對這一次按的退回會被記到前一份卷宗上。
        setReviewSessionId(null);
        setWorkflowRuntime(null);
        setReviewDecision(null);
        setReviewStatus(null);
        setReviewedReportContent(null);
        setFailedRun(null);

        let result = null;
        let streamError = null;
        // 伺服器端在子程序收束時建立的失敗卷宗（W1）。前端不自己建，
        // 以免瀏覽器與伺服器各建一份、或前端沒收到就什麼都沒有。
        let reviewSessionEvent = null;
        // 失敗收束：只用寫給使用者看的文字（伺服器回報的訊息或固定訊息），不顯示例外物件內容。
        const reportRunFailure = (userText) => {
            // W1：連結果都沒回來的情況（Python 例外、非 0 離開碼）伺服器一樣會建卷宗。
            // 收得到就把審核視窗掛上去，讓承辦人當場就能退回並留紀錄；
            // 收不到（例如瀏覽器先斷線）卷宗仍在後台，只是這一頁看不到。
            if (reviewSessionEvent?.sessionId) {
                setFailedRun({
                    reason: reviewSessionEvent.failureReason || (userText || '工作流執行失敗'),
                    sessionId: reviewSessionEvent.sessionId,
                });
                setReviewSessionId(reviewSessionEvent.sessionId);
                setWorkflowRuntime(reviewSessionEvent.workflowRuntime || null);
                setShowReportModal(true);
            }
            alert(`工作流執行失敗：${userText || ''}
請確認 Ollama 服務是否正常。`);
        };
        // 資料蒐集其實在 `/api/data` 就開始了，比 Python 進入點早好幾秒到數十秒。
        // 不把它傳過去的話，「資料蒐集開始 → 草稿完成」會被系統性低估
        // （階段 8 code review H-01）。有 `data.audit.reportTimestamp` 就用它，
        // 沒有就退回現在——退回時 Python 會把那段標成 `unmeasured`，不會假裝是 0 秒。
        const collectionStartedAt = effectiveData?.audit?.reportTimestamp || new Date().toISOString();
        const effectiveReportSeq = getEffectiveReportSeq();
        const previousDState = effectiveReportSeq ? await loadPreviousDState(effectiveReportSeq) : null;

        try {
            // Phase 4-B：走完整工作流，並「邊收串流邊依序點亮」各 agent 卡（NDJSON）。
            const response = await fetch('/api/run-pipeline', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    data: effectiveData,
                    localReportModel: localReportModel || undefined,
                    source: activeSource,
                    eventName: getReportEventName(),
                    reportSeq: effectiveReportSeq,
                    collectionStartedAt,
                    // 上一次沒產出草稿就再按一次＝重試，不是新的一次產報。
                    retryOfRunId: lastFailedRunId,
                    // 僅供既有 X1/X2 相容檢查；全欄位數值基準由 Python 伺服器端
                    // 依同事件、精確 N-1、已核准版本查帳本，不能由前端指定。
                    previousDState,
                })
            });

            if (!response.ok || !response.body) {
                let msg = response.statusText;
                try { const j = await response.json(); msg = serverErrorMessage(j, msg); } catch (e) { /* ignore */ }
                console.error('Pipeline run error:', msg);
                reportRunFailure(msg);
                return;
            }

            // 逐行讀 NDJSON：stage 事件 → 即時點亮對應卡片；result 事件 → 最終結果。
            const reader = response.body.getReader();
            const decoder = new TextDecoder();
            let buf = '';
            for (;;) {
                const { done, value } = await reader.read();
                if (done) break;
                buf += decoder.decode(value, { stream: true });
                let i;
                while ((i = buf.indexOf('\n')) >= 0) {
                    const line = buf.slice(0, i).trim();
                    buf = buf.slice(i + 1);
                    if (!line) continue;
                    let evt;
                    try { evt = JSON.parse(line); } catch (e) { continue; }
                    if (evt.event === 'stage') {
                        if (evt.message) setRewriteProgress(evt.message);
                        else if (evt.rewriteRound && evt.status === 'running') setRewriteProgress(`第 ${evt.rewriteRound} 次文字改善：${evt.stage === 'A5' ? '編修與事實一致性檢查中' : '重新評分中'}（最多 2 次）`);
                        setPipelineStageStatus((prev) => ({ ...prev, [evt.stage]: evt.status }));
                    } else if (evt.event === 'result') {
                        result = evt.result;
                    } else if (evt.event === 'review_session') {
                        reviewSessionEvent = evt;
                    } else if (evt.event === 'error') {
                        streamError = serverErrorMessage(evt, '操作未完成，請稍後再試。') || '工作流執行失敗';
                    }
                }
            }

            if (!result) {
                const failureText = streamError || '工作流未回傳結果';
                console.error('Pipeline run error:', failureText);
                reportRunFailure(failureText);
                return;
            }

            setPipelineResult(result);
            // 不在草稿產生時把它存成下一報基準。只有 A6 核准且自動數值檢核通過的
            // ledger report 才能成為精確 N-1 基準；report-state.json 保留舊 X1/X2 相容讀取。
            // 看板補齊來源：綠(DB)/黃(TSV)標籤；被跳過(none)也要顯示灰標＋原因，
            // 判閉仍合併時帶 warning 給「⚠ 看板資料時效提醒」badge（1150711 拍板）。
            if (result.boardEnrichment?.sourceUsed) {
                setBoardSource({
                    sourceUsed: result.boardEnrichment.sourceUsed,
                    fallbackReason: result.boardEnrichment.fallbackReason
                        || result.boardEnrichment.reason
                        || null,
                    warning: result.boardEnrichment.warning || null,
                    latestReportAt: result.boardEnrichment.latestReportAt || null,
                });
            }
            const draftBody = result.draftReport?.body || null;
            // 有草稿＝這一次成功了，重試鏈到此結束；沒草稿＝記住這個 runId，
            // 下一次按下去就是它的重試。
            setLastFailedRunId(draftBody ? null : (result.runId || null));

            if (!draftBody) {
                // 流程在 A5 之前停（多半是 Format Gate 未過）——誠實提示，不假裝有報告。
                //
                // W1：這裡原本開了審核視窗就 `return`，跳過下方建立 HITL session 的
                // 整段程式，於是 `reviewSessionId` 恆為 null，承辦人按下的退回
                // 只會寫一筆沒有卷宗編號的 action-log，後台查不到。
                // 現在卷宗改由伺服器端在子程序收束時建立，這裡只負責接住它。
                // 卷宗只存「錯誤碼＋白話說明」；哪幾項格式檢查沒過，取自本次已收到的
                // result（規則引擎的白話訊息，不含例外原文），讓承辦人知道要回看板訂正什麼。
                const gateFailures = result.stoppedAt === 'format_gate'
                    ? (result.formatGate?.failures || []).filter((item) => typeof item === 'string' && item)
                    : [];
                const baseReason = reviewSessionEvent?.failureReason
                    || (result.stoppedAt === 'format_gate'
                        ? '報告格式檢查未通過：'
                        : 'AI 草擬未能產生報告內容（請確認 Ollama 服務）。');
                const reason = gateFailures.length
                    ? `${baseReason}\n${gateFailures.map((item) => `- ${item}`).join('\n')}`
                    : baseReason;
                setFailedRun({ reason, sessionId: reviewSessionEvent?.sessionId || null });
                if (reviewSessionEvent?.sessionId) {
                    setReviewSessionId(reviewSessionEvent.sessionId);
                    setWorkflowRuntime(reviewSessionEvent.workflowRuntime || null);
                }
                alert(`工作流已執行，但未產生處置報告。\n\n${reason}`);
                setShowReportModal(true);
                return;
            }

            setReportContent(draftBody);
            setReviewedReportContent(draftBody);
            setReviewDecision(null);
            setReviewNotes('');
            setReviewStatus(null);
            setReviewSessionId(null);
            setWorkflowRuntime(null);

            // 一律建立 HITL session（DEVLOG-050）：PASS 也入史——核准/修改/退回全走正式審核 API，
            // 歷史頁「A6 人工審核」才看得到備註與修改前後對比（先前只在 FAIL/異常建 session，
            // PASS 路徑的審核紀錄會漏）。建立失敗不擋流程（catch 照舊），A6 卡退回本機決策顯示。
            {
                try {
                    const reviewLogicCheck = {
                        ...(effectiveLogicCheck || {}),
                        requiresHumanReview: Boolean(
                            effectiveLogicCheck?.requiresHumanReview
                            || result.humanReviewRequired
                            || !result.publicationAllowed
                        ),
                        sourceConflicts: result.sourceConflicts || [],
                        freshnessWarnings: (result.formatGate?.violations || []).filter(v => v.requires_confirmation),
                        numericValidation: result.numericValidation || null,
                        publicationAllowed: Boolean(result.publicationAllowed),
                    };
                    const hitlRes = await fetch('/api/hitl/sessions', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            runId: result.runId || `RUN-${Date.now()}`,
                            source: activeSource,
                            reviewType: 'human_review',
                            // 保存完整草稿物件，A6／歷史頁才能顯示 primary／fallback 來源 badge；
                            // 各消費端既有 getReportText 已相容 { body }。
                            draftReport: result.draftReport,
                            logicCheck: reviewLogicCheck,
                            scorecard: result.scorecard || null,
                            metadata: {
                                generatedAt: result.draftReport?.generated_at,
                                model: result.draftReport?.model_version,
                                // DEVLOG-051: 開場白來源（fallback=LLM 降級退官話），歷史可稽核
                                openingSource: result.openingSource || null,
                                verdict: result.scorecard?.verdict,
                                reportSeq: effectiveReportSeq,
                                previousReportSeq: effectiveReportSeq ? effectiveReportSeq - 1 : null,
                                previousDStateFound: Boolean(previousDState),
                                sourceConflicts: result.sourceConflicts || [],
                                numericValidation: result.numericValidation || null,
                                publicationAllowed: Boolean(result.publicationAllowed),
                            },
                        }),
                    });
                    const hitlData = await hitlRes.json();
                    if (hitlData.success) {
                        setReviewSessionId(hitlData.session.id);
                        setWorkflowRuntime(hitlData.workflowRuntime || hitlData.session.workflowRuntime || null);
                    }
                } catch (hitlError) {
                    console.error('Failed to create HITL session:', hitlError);
                }
            }

            setShowReportModal(true);
        } catch (error) {
            console.error('Pipeline run error:', error);
            reportRunFailure(NETWORK_ERROR_MESSAGE);
        } finally {
            setPipelineRunning(false);
            setReportLoading(false);
        }
    };

    // 一鍵到底：採集 → 無異常自動續跑產生報告；A3 偵測到需人工介入的異常則停在採集，
    // 由使用者改用「產生處置報告」按鈕（人工介入路徑）。
    const runFullPipeline = async () => {
        const collected = await fetchData();
        if (!collected) return; // 採集失敗 / 冷卻中（fetchData 已處理提示）

        const check = collected.logicCheck;
        const hasAnomaly = Boolean(
            check?.requiresHumanReview
            || check?.warnings?.some((w) => w.action === 'REQUIRE_HUMAN_REVIEW')
        );
        if (hasAnomaly) {
            // 有異常 → 停在採集，等人工介入（不自動產報告）。
            return;
        }
        await generateReport(collected.data, check);
    };

    // 下載處置報告。
    const downloadReport = async () => {
        const contentToDownload = reviewedReportContent || reportContent;
        if (!contentToDownload) return;

        // \u4F3A\u670D\u5668\u7AEF\u7684\u6B63\u5F0F\u683C\u5F0F\uFF08\u7BC4\u672C A DOCX\uFF09\u8D70\u767C\u5E03\u9598\uFF0C\u672A\u7D93\u4EBA\u5DE5\u6838\u53EF\u4E0D\u6703\u7D66\u3002
        // \u9019\u689D fallback \u662F\u7D14\u524D\u7AEF\u7522\u751F\u7684 .doc\uFF0C\u4F3A\u670D\u5668\u64CB\u4E0D\u4F4F\u5B83\uFF0C\u6240\u4EE5\u53EA\u80FD**\u8AA0\u5BE6\u6A19\u793A**\uFF1A
        // \u6A94\u540D\u8207\u5167\u6587\u90FD\u5BEB\u660E\u300C\u672A\u6838\u53EF\u8349\u7A3F\u300D\uFF0C\u907F\u514D\u5B83\u88AB\u7576\u6210\u6B63\u5F0F\u767C\u5E03\u7248\u672C\u6D41\u51FA\u53BB\u3002
        // \u7528\u4F3A\u670D\u5668\u7C3D\u767C\u7684\u6191\u8B49\u4E0B\u8F09\uFF08\u6B63\u5F0F\u7248\u8207\u8349\u7A3F\u7248\u5171\u7528\uFF1B\u5DEE\u5225\u53EA\u5728\u6191\u8B49\u88E1\u7684 kind\uFF09\u3002
        const downloadByToken = (token) => {
            const a = document.createElement('a');
            a.href = `/api/board/download?token=${encodeURIComponent(token)}`;
            a.rel = 'noopener';
            a.style.display = 'none';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
        };

        // \u7B2C\u4E00\u9806\u4F4D\u7684\u9000\u8DEF\uFF1A\u8ACB\u4F3A\u670D\u5668\u7528**\u540C\u4E00\u500B Word \u7BC4\u672C**\uFF08\u7BC4\u672CA_\u81EA\u52D5\u7DE8\u865F\uFF09\u7522\u4E00\u4EFD\u8349\u7A3F\u3002
        //
        // \u300C\u6C92\u6709\u7D93\u904E\u4EBA\u5DE5\u6838\u53EF\u300D\u8A72\u9000\u6389\u7684\u662F\u767C\u5E03\u8CC7\u683C\uFF0C\u4E0D\u662F\u7248\u9762\u3002\u6B64\u524D\u9019\u88E1\u76F4\u63A5\u8DF3\u5230\u4E0B\u9762\u90A3\u500B
        // \u524D\u7AEF\u81EA\u7522\u7684 .doc\uFF08\u5176\u5BE6\u662F HTML \u6539\u526F\u6A94\u540D\uFF09\uFF0C\u65BC\u662F\u627F\u8FA6\u4EBA\u62FF\u5230\u7684\u683C\u5F0F\u53D6\u6C7A\u65BC\u9019\u5831\u6838\u53EF
        // \u4E86\u6C92\u2014\u2014\u81EA\u52D5\u7DE8\u865F\u3001\u6A23\u5F0F\u3001\u8868\u683C\u6846\u7DDA\u5168\u90FD\u4E0D\u662F\u4ED6\u8A2D\u5B9A\u7684\u90A3\u4E00\u5957\u3002
        //
        // \u8349\u7A3F\u7684\u4E09\u9053\u6A19\u793A\uFF08\u6D6E\u6C34\u5370\uFF0F\u6A94\u540D\u524D\u7DB4\uFF0F\u9694\u96E2\u76EE\u9304\uFF09\u7531 /api/report-draft-docx \u5728
        // \u4F3A\u670D\u5668\u7AEF\u5F37\u5236\uFF0C\u524D\u7AEF\u62FF\u4E0D\u6389\u3002
        const draftDocxDownload = async () => {
            const res = await fetch('/api/report-draft-docx', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    md: contentToDownload,
                    event: getReportEventName() || null,
                    seq: getEffectiveReportSeq() || null,
                    statisticsCutoff: timestamp || null,
                    workflowRunId: pipelineResult?.runId || null,
                    sources: pipelineResult?.draftReport?.sources || [],
                }),
            });
            let json = null;
            try { json = await res.json(); } catch (e) { /* ignore */ }
            if (!res.ok || !json?.ok || !json.downloadToken) {
                throw new Error(serverErrorMessage(json, '操作未完成，請稍後再試。') || res.statusText || 'report-draft-docx failed');
            }
            downloadByToken(json.downloadToken);
        };

        // \u6700\u5F8C\u4E00\u9053\u9000\u8DEF\uFF1A\u524D\u7AEF\u81EA\u7522\u7684 .doc\uFF08HTML \u6539\u526F\u6A94\u540D\uFF09\u3002\u4F3A\u670D\u5668\u6216 Python \u6574\u500B\u4E0D\u53EF\u7528
        // \u6642\u81F3\u5C11\u9084\u62FF\u5F97\u5230\u5167\u5BB9\uFF0C\u4F46\u5B83**\u6C92\u6709\u5957\u7BC4\u672C**\uFF0C\u683C\u5F0F\u8207\u6B63\u5F0F\u516C\u6587\u4E0D\u540C\u3002\u53EA\u6709\u5728\u4E0A\u9762\u90A3\u689D
        // \u4E5F\u5931\u6557\u6642\u624D\u6703\u8D70\u5230\u9019\u88E1\uFF0C\u4E14\u6703\u5728\u63D0\u793A\u88E1\u8AAA\u6E05\u695A\u3002
        const legacyDocDownload = () => {
            // BOM keeps Word's legacy HTML import on UTF-8 when docx rendering fails.
            const banner = '\u26A0 \u672A\u7D93\u4EBA\u5DE5\u6838\u53EF\u4E4B AI \u8349\u7A3F\uFF0C\u50C5\u4F9B\u5167\u90E8\u6AA2\u8996\uFF0C\u4E0D\u5F97\u4F5C\u70BA\u6B63\u5F0F\u767C\u5E03\u7248\u672C\u3002\n\n';
            const seq = getEffectiveReportSeq();
            // \u6A94\u540D\u8981\u80FD\u5206\u51FA\u300C\u7B2C\u5E7E\u5831\u300D\uFF1A\u539F\u672C\u53EA\u6709\u65E5\u671F\uFF0C\u540C\u4E00\u5929\u4E0B\u8F09\u7684\u6BCF\u4E00\u5831\u90FD\u662F\u540C\u4E00\u500B\u6A94\u540D\u3002
            // \u5831\u6B21\u53D6\u4E0D\u5230\u6642\u4E0D\u63A8\u6E2C\uFF08\u4E0D\u5BEB\u300C\u7B2C00\u5831\u300D\uFF09\uFF0C\u53EA\u9760\u65E5\u671F\u6642\u523B\u5340\u5225\u3002
            const seqPart = seq ? `_\u7B2C${String(seq).padStart(2, '0')}\u5831` : '';
            const stamp = new Date().toISOString().slice(0, 16).replace(/[-:]/g, '').replace('T', '-');
            triggerDownload(
                '\uFEFF' + buildReportDoc(banner + contentToDownload),
                'application/msword;charset=utf-8',
                `EOC_\u672A\u6838\u53EF\u8349\u7A3F${seqPart}_${stamp}.doc`,
            );
        };

        const fallbackDownload = async (reason) => {
            let templateUsed = true;
            try {
                await draftDocxDownload();
            } catch (error) {
                templateUsed = false;
                console.warn('Draft docx render failed; falling back to legacy .doc:', error);
                legacyDocDownload();
            }
            if (reason) {
                window.alert(
                    `\u7121\u6CD5\u8F38\u51FA\u6B63\u5F0F\u683C\u5F0F\u8655\u7F6E\u5831\u544A\uFF1A${reason}\n\n`
                    + (templateUsed
                        ? '\u5DF2\u6539\u70BA\u4E0B\u8F09\u300C\u672A\u6838\u53EF\u8349\u7A3F\u300D\u7248\u672C\uFF1A\u5957\u7528\u8207\u6B63\u5F0F\u516C\u6587\u76F8\u540C\u7684 Word \u7BC4\u672C\uFF0C'
                          + '\u4F46\u5167\u6587\u6709\u6D6E\u6C34\u5370\u3001\u6A94\u540D\u6A19\u793A\u300C\u672A\u6838\u53EF\u8349\u7A3F\u300D\u3002'
                        : '\u6B63\u5F0F\u7BC4\u672C\u7522\u51FA\u4E5F\u5931\u6557\uFF0C\u5DF2\u6539\u70BA\u4E0B\u8F09\u7C21\u6613\u683C\u5F0F\u8349\u7A3F\uFF08\u672A\u5957\u7528 Word \u7BC4\u672C\uFF0C'
                          + '\u81EA\u52D5\u7DE8\u865F\u8207\u8868\u683C\u6A23\u5F0F\u6703\u8207\u6B63\u5F0F\u516C\u6587\u4E0D\u540C\uFF09\u3002'),
                );
            }
        };

        try {
            const res = await fetch('/api/report-docx', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    md: contentToDownload,
                    workflowRunId: pipelineResult?.runId || null,
                    sources: pipelineResult?.draftReport?.sources || [],
                }),
            });
            let json = null;
            try { json = await res.json(); } catch (e) { /* ignore */ }
            if (!res.ok || !json?.ok || !json.docxPath) {
                await fallbackDownload(serverErrorMessage(json, res.statusText || 'report-docx failed'));
                return;
            }

            if (!json.downloadToken) {
                await fallbackDownload('\u4F3A\u670D\u5668\u672A\u7C3D\u767C\u4E0B\u8F09\u6191\u8B49\uFF0C\u7121\u6CD5\u53D6\u5F97\u6B63\u5F0F\u683C\u5F0F\u6587\u4EF6\u3002');
                return;
            }
            const a = document.createElement('a');
            a.href = `/api/board/download?token=${encodeURIComponent(json.downloadToken)}`;
            a.rel = 'noopener';
            a.style.display = 'none';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
        } catch (error) {
            console.warn('Official docx download failed; falling back to draft template:', error);
            // 把伺服器的白話理由（尚未核可／數值檢核未過／無發布權限）帶給承辦人，
            // 不要靜默退成草稿——那會讓人以為自己拿到的就是正式版。
            await fallbackDownload(NETWORK_ERROR_MESSAGE);
        }
    };

    // 組出「Pipeline 過程資料」物件（各階段狀態 + 證據 + 異常 + 決策），供 JSON / HTML 兩種匯出共用。
    // 重要：首頁是「簡化 demo 流程」，只實際執行 A1/A2、A3、A5(Ollama)、A6 與 Hard Gate；
    // A4 情境管理 / Format Gate / Agent B 評分在此捷徑不會執行，故誠實標 executed:false + 說明，
    // 不杜撰資料（呼應系統反諂媚/不捏造原則）。階段順序對齊真實 pipeline。
    const NOT_RUN_NOTE = '首頁為簡化 demo 流程，未執行此階段；完整資料需執行後端 LangGraph 工作流（runtime + sqlite checkpoint）。';
    const buildPipelineObject = () => ({
        exportedAt: new Date().toISOString(),
        source: activeSource,
        sourceName: currentSource?.name || activeSource,
        reportSeq: getEffectiveReportSeq(),
        previousReportState: previousReportState || null,
        statisticsCutoff: timestamp || null,
        pipelineMode: 'simplified-demo',
        stages: {
            A1A2_collection: {
                executed: !!data,
                rainfall: data?.rainfall || [],
                wind: data?.wind || [],
                disasters: data?.disasters || [],
                dataStatus: data?.dataStatus || null,
            },
            A3_anomaly_audit: {
                executed: !!logicCheck,
                requiresHumanReview: logicCheck?.requiresHumanReview || false,
                warnings: logicCheck?.warnings || [],
                passed: logicCheck?.passed || [],
                summary: logicCheck?.summary || null,
            },
            hard_gate: {
                executed: true,
                triggered: hardGateWarnings.length > 0,
                warnings: hardGateWarnings,
                decision: hardGateStatus?.type || null,
                statusMessage: hardGateStatus?.message || null,
                runtime: hardGateRuntime || null,
            },
            A4_context: pipelineResult ? {
                executed: true,
                evidenceChunkCount: pipelineResult.evidenceChunkCount ?? 0,
                dStateVector: pipelineResult.dStateVector || null,
                diffLog: pipelineResult.diffLog || [],
                degradationReport: pipelineResult.degradationReport || null,
            } : {
                executed: false,
                note: NOT_RUN_NOTE + '（d_state_vector / 第二路徑降級）',
            },
            format_gate: pipelineResult ? {
                executed: true,
                passed: pipelineResult.formatGate?.passed ?? null,
                verdict: pipelineResult.formatGate?.verdict || null,
                failures: pipelineResult.formatGate?.failures || [],
            } : {
                executed: false,
                note: NOT_RUN_NOTE + '（格式驗證 format_gate_passed / failures）',
            },
            A5_draft: {
                executed: !!reportContent,
                report: reportContent || null,
                // DEVLOG-051: 開場白來源（llm=LLM 潤飾/fallback=降級退官話/no_events=無災情事件）
                openingSource: pipelineResult?.openingSource || null,
                note: reportContent ? null : '尚未產生處置報告：請先按「產生處置報告」，且該機需執行本機 Ollama。',
            },
            // DEVLOG-060: `executed` 必須反映「AI 到底有沒有評分」。
            // 階段 4 起 AI 掛掉時 scorecard 仍存在（未評分卡），若沿用
            // `scorecard ? executed:true`，稽核紀錄會宣稱 Agent B 執行過——
            // 那正是「AI 評分冒充固定規則結果」在稽核層的翻版。
            agent_b_scoring: (pipelineResult?.scorecard
                && pipelineResult.scorecard.ai_quality_status !== 'AI_QUALITY_UNAVAILABLE') ? {
                executed: true,
                aiQualityStatus: pipelineResult.scorecard.ai_quality_status || null,
                verdict: pipelineResult.scorecard.verdict || null,
                overallScore: pipelineResult.scorecard.overall_weighted_score ?? null,
                scores: {
                    faithfulness: pipelineResult.scorecard.faithfulness,
                    context_recall: pipelineResult.scorecard.context_recall,
                    answer_relevancy: pipelineResult.scorecard.answer_relevancy,
                    coherence: pipelineResult.scorecard.coherence,
                },
                redoFlag: pipelineResult.scorecard.redo_flag ?? null,
                humanReviewRequired: pipelineResult.humanReviewRequired ?? null,
            } : {
                executed: false,
                aiQualityStatus: pipelineResult?.scorecard?.ai_quality_status || null,
                note: pipelineResult?.scorecard?.ai_quality_status === 'AI_QUALITY_UNAVAILABLE'
                    ? 'AI 品質提示未執行（AI 服務不可用）：本報沒有 AI 分數，不等於品質不合格；前三道固定檢查不受影響。'
                    : NOT_RUN_NOTE + '（四維度 scorecard / 加權分數 / redo_flag）',
            },
            A6_human_review: {
                executed: !!(reviewDecision || reviewStatus),
                decision: reviewDecision || null,
                status: reviewStatus || null,
                reviewedReport: reviewedReportContent || null,
                runtime: workflowRuntime || null,
            },
            versionDiff: versionDiff || null,
            schemaErrors: schemaErrors || [],
        },
    });

    const triggerDownload = (content, mime, filename) => {
        const blob = new Blob([content], { type: mime });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        a.rel = 'noopener';
        a.style.display = 'none';
        document.body.appendChild(a);
        a.click();
        // 真實 Chrome 的下載是非同步的：若在 click() 後「同步」移除連結並 revoke，
        // 瀏覽器可能來不及讀到 download 檔名，導致檔案存成 blob 內部編號且無副檔名。
        // 因此把清理動作延後到下一輪事件迴圈之後，確保檔名已被瀏覽器接手。
        setTimeout(() => {
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
        }, 1500);
    };

    // 「下載 JSON」按鈕已退場（DEVLOG-045：承辦人看不懂）；機器可讀 pipeline 物件
    // 仍由 buildPipelineObject 組出供 HTML 匯出使用。
    // HTML：改在新分頁直接開啟給承辦人員閱讀（1150711 回報：靜默下載看不出是什麼、
    // 也開不了檔案位置）；要存檔在新分頁 Ctrl+S、要 PDF 用 Ctrl+P。
    const openPipelineHtml = () => {
        if (!data) return;
        const url = URL.createObjectURL(new Blob([buildPipelineHtml(buildPipelineObject())], { type: 'text/html;charset=utf-8' }));
        window.open(url, '_blank', 'noopener');
        setTimeout(() => URL.revokeObjectURL(url), 60000); // 延後 revoke，留時間給新分頁載入
    };

    const submitHumanReview = async (decision, reviewWindow = window) => {
        const alert = message => reviewWindow.alert(message);
        const finalContent =
            decision === 'modified' ? reviewedReportContent : (reviewedReportContent || reportContent);

        // W1：這一次沒產出草稿時，沒有東西可以核准或修改。
        // 後端 `reviewGuards.FAILED_RUN_DECISIONS` 是真正的守門，這裡只是先講清楚原因。
        if (failedRun && !['rejected', 'changes_requested'].includes(decision)) {
            alert('本次產報沒有產出報告草稿，沒有可核准或可修改的內容。\n請填寫要訂正的內容，再選擇「退回修正」。');
            return;
        }
        if (decision === 'changes_requested' && !reviewNotes?.trim()) {
            alert('請先在待處理事項填寫需要查證或訂正的內容，再標記需修正。');
            return;
        }

        if (decision === 'approved' && pipelineResult?.publicationAllowed !== true) {
            alert('本報尚未通過自動數值檢核，禁止發布。請依警示回到災情看板來源列訂正後重新產報。');
            return;
        }
        if (decision === 'modified') {
            alert('人工修改會讓既有數值座標與來源快照失效。請先回災情看板訂正來源資料，再重新產報與檢核；不可直接把修改版標成正確。');
            return;
        }

        if (decision === 'modified' && !finalContent?.trim()) {
            alert('請先輸入人工修改後的報告內容。');
            return;
        }

        // 核准前必須先有處置報告（A5 草稿）；否則「核准」會變成核准空內容、且畫面看不到報告。
        if (decision === 'approved' && !finalContent?.trim()) {
            alert('尚未有可核准的處置報告。請先點「產生處置報告」產生草稿，再按核准。');
            return;
        }

        // W1：**沒有卷宗就不受理決策**（移除 fail-open）。
        //
        // 原本這裡是 `if (reviewSessionId) {...} else {...}`，else 分支只寫一筆
        // 沒有 sessionId、沒有 runId 的 action-log，後台審核頁（讀 /api/hitl/sessions）
        // 完全看不到——承辦人做了審核，系統當作沒發生過。
        // 更嚴重的是 else 分支在 decision === 'approved' 時還會呼叫 `logPublish()`：
        // 在**一道守門都沒經過**的狀態下寫一筆發布事件，等於偽造發布紀錄。
        //
        // 卷宗建不起來是系統問題，要讓人看見並重試，不是安靜地降級成本機紀錄。
        if (!reviewSessionId) {
            alert(
                '找不到本次產報的審核卷宗，決策未送出。\n\n'
                + '這通常代表建立卷宗時發生錯誤。請重新產生一次報告；'
                + '若持續發生，請聯繫系統管理員查看伺服器記錄。',
            );
            return;
        }

        try {
            {
                const reviewData = await submitReview({
                    sessionId: reviewSessionId, decision, notes: reviewNotes,
                    modifiedReport: decision === 'modified' ? finalContent : null,
                }, fetch, message => reviewWindow.confirm(message));
                if (reviewData.cancelled) {
                    setReviewStatus({ type: 'info', message: '已取消取代既有核准版本，本次尚未核准；可確認後再送出。' });
                    return;
                }
                if (!reviewData.success) {
                    // 顯示後端的具體原因（如「核准 FAIL 報告需填備註」），不要吞成籠統訊息
                    const failureText = serverErrorMessage(reviewData, 'Failed to resolve HITL session');
                    setReviewStatus({ type: 'error', message: `送出人工審核決策失敗：${failureText}` });
                    alert(`送出人工審核決策失敗：${failureText}`);
                    return;
                }
                setWorkflowRuntime(reviewData.workflowRuntime || reviewData.session?.workflowRuntime || null);
            }

            setReviewDecision(decision);
            setReviewStatus({
                type: decision,
                message:
                    decision === 'approved'
                        ? '已核准草稿，流程可繼續往後執行。'
                        : decision === 'rejected'
                            ? (failedRun
                                ? '已退回／不採用（舊決策），本次產報紀錄與失敗原因已存入審核卷宗。'
                                : '已退回／不採用（舊決策），流程在人工審核節點結束。')
                            : decision === 'changes_requested'
                                ? '已標記本報需修正，請依備註完成查證、訂正來源後重新產報；不會派送給其他人。'
                                : '已送出人工修改版本，後續會以人工修正版為準。',
            });
        } catch (error) {
            console.error('Human review submission error:', error);
            // 顯示後端的具體原因（如「核准 FAIL 報告需填備註」），不要吞成籠統訊息
            setReviewStatus({ type: 'error', message: `送出人工審核決策失敗：${NETWORK_ERROR_MESSAGE}` });
            alert(`送出人工審核決策失敗：${NETWORK_ERROR_MESSAGE}`);
        }
    };

    const resetDashboard = () => {
        if (onResetWorkspace) {
            onResetWorkspace();
            return;
        }
        setData(null);
        setTimestamp(null);
        setFetchStatus(null);
        setFetchError(null);
        setVersionDiff(null);
        setLogicCheck(null);
        setSchemaErrors(null);
        setTrendSummary(null);
        setReportContent(null);
        setReportStartedAt(null);
        setReportLoading(false);
        setShowReportModal(false);
        setParentReviewView(null);
        setPipelineResult(null);
        setPipelineRunning(false);
        setPipelineStageStatus({});
        setReviewDecision(null);
        setReviewNotes('');
        setReviewedReportContent('');
        setReviewStatus(null);
        setReviewSessionId(null);
        setWorkflowRuntime(null);
        setFailedRun(null);
        setShowHardGateModal(false);
        setHardGateSessionId(null);
        setHardGateRuntime(null);
        setHardGateNotes('');
        setHardGateStatus(null);
        setPreviousReportState(null);
        setCooldown(0);
    };

    const currentSource = DATA_SOURCES[activeSource];

    if (authLoading) {
        return null;
    }

    return (
        <>
            {isPageActive && <Head>
                <title>{workspaceMode === 'board' ? '資料庫產報｜臺東縣 EOC' : '正式產報｜臺東縣 EOC'}</title>
                <meta name="description" content="臺東縣災害應變中心處置報告自動化系統首頁" />
                <meta name="viewport" content="width=device-width, initial-scale=1" />
            </Head>}
            <PipelineHomeTemplate
                user={user}
                isAdmin={isAdmin}
                logout={logout}
                timestamp={timestamp}
                dataSources={DATA_SOURCES}
                activeSource={activeSource}
                switchSource={switchSource}
                currentSource={currentSource}
                showWarning={showWarning}
                cooldown={cooldown}
                loading={loading}
                collectStep={collectStep}
                collectSteps={COLLECT_STEPS}
                fetchData={fetchData}
                runFullPipeline={runFullPipeline}
                data={data}
                fetchStatus={fetchStatus}
                fetchError={fetchError}
                logicCheck={logicCheck}
                trendSummary={trendSummary}
                schemaErrors={schemaErrors}
                reportLoading={reportLoading}
                reportContent={reportContent}
                pipelineResult={pipelineResult}
                pipelineRunning={pipelineRunning}
                reportStartedAt={reportStartedAt}
                pipelineStageStatus={pipelineStageStatus}
                rewriteProgress={reportLoading ? rewriteProgress : ''}
                generateReport={generateReport}
                downloadReport={downloadReport}
                openPipelineHtml={openPipelineHtml}
                onReset={resetDashboard}
                workflowRuntime={workflowRuntime}
                reviewStatus={reviewStatus}
                reviewSessionId={reviewSessionId}
                onValidatedRevision={session => {
                    if (session.id === reviewSessionId) return;
                    setParentReviewView({ reviewSessionId, reportContent, reviewedReportContent,
                        reviewDecision, reviewNotes, reviewStatus, workflowRuntime, logicCheck, pipelineResult,
                        parent: parentReviewView });
                    setReviewSessionId(session.id);
                    setReportContent(session.draftReport.body);
                    setReviewedReportContent(session.draftReport.body);
                    setReviewDecision(null); setReviewNotes(''); setReviewStatus(null);
                    setWorkflowRuntime(session.workflowRuntime);
                    setLogicCheck(session.logicCheck);
                    setPipelineResult(previous => ({ ...previous, runId: session.runId,
                        revisionVersion: session.metadata.revisionVersion, activeErrors: [],
                        sourceConflicts: session.logicCheck.sourceConflicts || [],
                        draftReport: session.draftReport, scorecard: session.scorecard,
                        numericValidation: session.logicCheck.numericValidation, publicationAllowed: true,
                        humanReviewRequired: true,
                        humanConfirmationReasons: (session.logicCheck.freshnessWarnings || []).map(item => ({ code: item.rule_id, severity: 'P3', description: item.message })),
                        formatGate: { passed: true, violations: session.logicCheck.freshnessWarnings || [] },
                    }));
                }}
                onReturnToParentReview={parentReviewView ? () => {
                    const saved = parentReviewView;
                    setReviewSessionId(saved.reviewSessionId); setReportContent(saved.reportContent);
                    setReviewedReportContent(saved.reviewedReportContent); setReviewDecision(saved.reviewDecision);
                    setReviewNotes(saved.reviewNotes); setReviewStatus(saved.reviewStatus);
                    setWorkflowRuntime(saved.workflowRuntime); setLogicCheck(saved.logicCheck);
                    setPipelineResult(saved.pipelineResult); setParentReviewView(saved.parent);
                } : null}
                reviewDecision={reviewDecision}
                setReviewDecision={setReviewDecision}
                reviewNotes={reviewNotes}
                setReviewNotes={setReviewNotes}
                reviewedReportContent={reviewedReportContent}
                setReviewedReportContent={setReviewedReportContent}
                submitHumanReview={submitHumanReview}
                showReportModal={showReportModal}
                setShowReportModal={setShowReportModal}
                failedRun={failedRun}
                hardGateWarnings={hardGateWarnings}
                hardGateRuntime={hardGateRuntime}
                hardGateStatus={hardGateStatus}
                hardGateNotes={hardGateNotes}
                setHardGateNotes={setHardGateNotes}
                showHardGateModal={showHardGateModal}
                setShowHardGateModal={setShowHardGateModal}
                submitHardGateDecision={submitHardGateDecision}
                openHardGateModal={openHardGateModal}
                boardEvents={boardEvents}
                boardEvent={boardEvent}
                onBoardEventChange={onBoardEventChange}
                boardSeqs={boardSeqs}
                boardSeq={boardSeq}
                onBoardSeqChange={onBoardSeqChange}
                boardSource={boardSource}
                localReportModel={localReportModel}
                onLocalReportModelChange={setLocalReportModel}
                reportSeq={reportSeq}
                onReportSeqChange={onReportSeqChange}
                previousReportState={previousReportState}
                generateBoardReport={generateBoardReport}
                boardDraftPreview={boardDraftPreview}
                workspaceMode={workspaceMode}
                separateReviewTab={true}
                boardGenLoading={boardGenLoading}
                boardDocxPath={boardDocxPath}
                boardDocxToken={boardDocxToken}
            />
            <QaWidget />
        </>
    );
}
