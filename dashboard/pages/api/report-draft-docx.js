import { publicMessage, publicError } from '../../lib/publicErrors';
import { withApiErrors, internalError, backendError, publicResponse } from '../../lib/apiErrors';
// api/report-draft-docx.js — 未核可草稿的「範本 A」DOCX
//
// ## 這支端點解決什麼
//
// 承辦人逆向山陀兒第 21 報做了 `docx_template/範本A_自動編號.docx`（標楷體、
// A4、壹/一/(一) 由 Word 多層級清單自動產生，按 Enter 會續號）。但首頁的
// 「下載處置報告」在未經人工核可時會被發布閘擋下，退路是前端用 HTML 湊一個
// `.doc`——Word 打得開，卻完全沒經過那個範本。於是同一套系統產出的檔案，格式
// 取決於「這報核可了沒」，而不是取決於承辦人設定了什麼範本。
//
// 這支端點讓草稿也走同一個範本，但**不放寬任何一條核可規則**：
//
//   - 不碰發布閘、不寫 `publication` 稽核事件、不簽 `official` 憑證
//   - 一律加浮水印、檔名前綴 `未核可草稿_`、存隔離目錄（由 Python 端強制）
//   - 憑證 `kind: 'draft'`，下載端只要 editor 權限，且不會被誤認為正式公文
//
// 換句話說：**變的是版面，不是權限**。想要一份沒有浮水印的正式公文，仍然只有
// 人工核可那一條路（`/api/report-docx`）。

import { canCreateHitlSession, getUserFromRequest } from '../../lib/auth';
import { issueArtifactToken } from '../../lib/artifactTokens';
import { runBoardQuery } from '../../lib/boardQueryRunner';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/report-draft-docx');

const BOARD_TIMEOUT_MS = 180000;

async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
    }

    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ok: false, ...publicMessage('Unauthorized') }));
    }
    // 草稿的產出權限比照草稿的下載權限（`api/board/download.js` 對 kind='draft'
    // 要求 canCreateHitlSession），兩道門用同一個判準，不會一邊鬆一邊緊。
    if (!canCreateHitlSession(user)) {
        return res.status(403).json(publicResponse({
            ok: false,
            ...publicMessage('沒有產出草稿格式文件的權限。'),
        }));
    }

    const { md, event, seq, statisticsCutoff, workflowRunId, sources, draftType } = req.body || {};
    if (typeof md !== 'string' || !md.trim()) {
        return res.status(400).json(publicResponse({ ok: false, ...publicMessage('缺少草稿內容。') }));
    }

    const result = await runBoardQuery({
        action: 'render_draft_docx',
        draftType: draftType === 'layout' ? 'layout' : null,
        md,
        event: typeof event === 'string' ? event : null,
        seq: Number.isFinite(Number(seq)) ? Number(seq) : null,
        statisticsCutoff: typeof statisticsCutoff === 'string' ? statisticsCutoff : null,
        // 只是寫進 docx 的來源附檔供回查，**不代表這份草稿與該 run 有核可關係**。
        workflowRunId: typeof workflowRunId === 'string' ? workflowRunId : null,
        sources: Array.isArray(sources) ? sources : [],
    }, BOARD_TIMEOUT_MS);

    if (result.timedOut) {
        return res.status(504).json(publicResponse({ ok: false, ...publicMessage('草稿格式文件產出逾時。') }));
    }
    if (result.error) {
        log.error('Draft docx render spawn failed', result.error);
        return res.status(500).json(publicResponse({ ok: false, ...internalError(result.error) }));
    }

    let payload;
    try {
        payload = JSON.parse(result.stdout || '{}');
    } catch (error) {
        log.error('Invalid JSON from board_query.py', { stderr: result.stderr });
        return res.status(500).json(publicResponse({ ok: false, ...publicError() }));
    }

    if (result.status !== 0 || payload.ok !== true || !payload.docx_path) {
        return res.status(500).json(publicResponse({
            ok: false,
            reasonCode: payload?.reason_code || 'RENDER_FAILED',
            ...backendError(payload),
        }));
    }

    return res.status(200).json(publicResponse({
        ok: true,
        docxPath: payload.docx_path,
        downloadToken: issueArtifactToken({
            filePath: payload.docx_path,
            kind: 'draft',
            sha256: payload.artifact_sha256 || null,
        }),
        isDraft: true,
        draftNotice: draftType === 'layout'
            ? '本檔為未比對、未核可的版型草稿，不得作為正式發布版本。'
            : '本檔為未經人工核可之 AI 草稿，不得作為正式發布版本。',
        contentSha256: payload.content_sha256,
    }));
}

export default withApiErrors(handler);
