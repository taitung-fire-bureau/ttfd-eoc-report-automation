import { publicMessage, publicError } from '../../../lib/publicErrors';
import { withApiErrors, backendError, publicResponse } from '../../../lib/apiErrors';
import { spawn } from 'child_process';
import path from 'path';

import { canCreateHitlSession, getUserFromRequest } from '../../../lib/auth';
import { issueArtifactToken } from '../../../lib/artifactTokens';
import { createLogger } from '../../../lib/logger';
import { resolvePythonCommand } from '../../../lib/pythonCommand';

const log = createLogger('api/board/generate');
const BOARD_TIMEOUT_MS = 300000; // Includes one bounded chapter-review request.

// 呼叫 board_query.py：stdin 一行 JSON，stdout 預期一行 JSON。
function runBoardQuery(payload, timeoutMs) {
    return new Promise((resolve) => {
        const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'board_query.py');
        const projectRoot = path.join(process.cwd(), '..');
        const pythonCommand = resolvePythonCommand();

        let child;
        let settled = false;
        let stdout = '';
        let stderr = '';

        const finish = (result) => {
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            resolve(result);
        };

        const timer = setTimeout(() => {
            if (child) child.kill();
            finish({ timedOut: true, stdout, stderr });
        }, timeoutMs);

        try {
            child = spawn(pythonCommand, [scriptPath], {
                cwd: projectRoot,
                env: process.env,
                windowsHide: true,
            });
        } catch (error) {
            finish({ error, stdout, stderr });
            return;
        }

        child.stdout.setEncoding('utf-8');
        child.stdout.on('data', (chunk) => { stdout += chunk; });
        child.stderr.setEncoding('utf-8');
        child.stderr.on('data', (chunk) => { stderr += chunk; });

        child.on('error', (error) => finish({ error, stdout, stderr }));
        child.on('close', (status) => finish({ status, stdout, stderr }));

        child.stdin.on('error', (error) => {
            if (error.code === 'EPIPE') return;
            finish({ error, stdout, stderr });
        });
        child.stdin.write(`${JSON.stringify(payload)}\n`);
        child.stdin.end();
    });
}

/**
 * 看板 DB 回溯產報（階段 6 code review H-05 後改為**草稿專用**）。
 *
 * ## 為什麼要改
 *
 * 這條路徑不經 AI、也不經人工核可，卻沿用了正式範本 A，產出的檔案與正式公文
 * 無法區分，權限又只要 editor。技術文件原本把它列為「不經 AI 所以不屬發布治理」
 * 的已知限制——但「不經 AI」只表示不需要 AI 草稿規則，不代表可以輸出正式公文。
 *
 * ## 現在
 *
 * 一律以草稿身分輸出（`draft: true`）：正文最前面帶「未經人工核可」浮水印、
 * 存進隔離子目錄、檔名前綴「未核可草稿_」，並以 `kind:'draft'` 的交付憑證下載。
 * 這條路徑**永遠不會**產出正式發布版本；正式版只能走 `/api/report-docx` 的發布閘。
 */
async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
    }

    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ok: false, ...publicMessage('Unauthorized') }));
    }
    if (!canCreateHitlSession(user)) {
        return res.status(403).json(publicResponse({ ok: false, ...publicMessage('Forbidden') }));
    }

    const { event, seq } = req.body || {};
    if (typeof event !== 'string' || !event || typeof seq !== 'number' || !Number.isFinite(seq)) {
        return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid request body') }));
    }

    // draft 固定為 true，不由 request body 決定——否則呼叫端只要多送一個欄位就能
    // 把浮水印關掉，等於這道治理形同虛設。
    const result = await runBoardQuery({ action: 'generate', event, seq, docx: true, draft: true, chapter_review: true }, BOARD_TIMEOUT_MS);
    if (result.timedOut) {
        return res.status(504).json(publicResponse({ ok: false, ...publicMessage('timeout') }));
    }
    if (result.error) {
        // 子程序啟動失敗的細節（路徑、系統錯誤碼）只留伺服器日誌，不回給瀏覽器。
        log.error('board_query.py 無法啟動', result.error);
        return res.status(500).json(publicResponse({ ok: false, ...publicMessage('看板產報程序無法啟動，請聯絡系統管理員。') }));
    }

    let payload;
    try {
        payload = JSON.parse(result.stdout || '{}');
    } catch (error) {
        return res.status(500).json(publicResponse({ ok: false, ...publicError() }));
    }

    if (result.status !== 0 || payload.ok === false) {
        return res.status(payload?.errorType === 'business' ? 400 : 500).json(publicResponse({ ok: false, ...backendError(payload, result.stderr) }));
    }

    return res.status(200).json(publicResponse({
        ok: true,
        md: payload.md,
        chapterReview: payload.chapter_review || null,
        reviewId: payload.review_id || null,
        docxPath: payload.docx_path,
        // 草稿憑證：下載端據此只要求 editor 權限，且不會被誤當成正式公文。
        downloadToken: payload.docx_path
            ? issueArtifactToken({ filePath: payload.docx_path, kind: 'draft' })
            : null,
        isDraft: true,
        draftNotice: '本檔為未經人工核可之草稿（由災情看板資料庫直接統計產生），不得作為正式發布版本。',
        sourceUsed: payload.source_used,
        fallbackReason: payload.fallback_reason || null,
    }));
}

export default withApiErrors(handler);
