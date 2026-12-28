import { publicMessage, publicError } from '../../lib/publicErrors';
import { withApiErrors, backendError, publicResponse } from '../../lib/apiErrors';
import { spawn } from 'child_process';
import crypto from 'crypto';
import fs from 'fs';
import path from 'path';

import { canPublishReport, getUserFromRequest } from '../../lib/auth';
import { spawnPythonScript } from '../../lib/pythonRunner';
import { resolvePythonCommand } from '../../lib/pythonCommand';
import { logAction, ActionTypes } from '../../lib/actionLogger';
import { createLogger } from '../../lib/logger';
import { parsePublicationGateResponse } from '../../lib/publicationGate';
import { issueArtifactToken } from '../../lib/artifactTokens';

const log = createLogger('api/report-docx');

const BOARD_TIMEOUT_MS = 180000;

/**
 * 發布閘（階段 6）：輸出範本 A 正式格式 DOCX 之前，先確認這一報已通過人工核可。
 *
 * 判準集中在 `backend/services/publication_gate.py`，本檔只轉發結果與訊息，
 * 不自己另編一套判斷——否則 Node 與 Python 兩邊遲早講出不一樣的話。
 *
 * `action:'publish'` 會在放行的同時寫一筆 `publication` 稽核事件；那筆寫不進去
 * 就整個回 ok:false（稽核鏈是發布的前置條件，不是事後的附帶紀錄）。
 *
 * ## 回應的解讀交給 `lib/publicationGate.js`（code review M-01）
 *
 * 原本這裡是 `JSON.parse(...)` 後由呼叫端寫 `if (!gate.ok)`。那只擋 falsy——
 * `{"ok":"false"}`（字串是 truthy）或 `{"ok":true,"publishable":false}` 都會放行。
 * 現在每一欄都正面比對，且區分「CLI 講的話聽不懂（系統故障）」與「CLI 明確說不行
 * （業務拒絕）」，前者回 500、後者回 409。
 */
function checkPublicationGate(runId, user, action = 'check', extra = {}) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'publication_check.py');
    const result = spawnPythonScript(scriptPath, {
        runId,
        action,
        actor: user?.username || user?.name || user?.id || 'unknown',
        actorRole: user?.role || 'unknown',
        artifact: 'docx',
        ...extra,
    });
    if (result.error) throw result.error;
    if (result.status !== 0) {
        throw new Error(result.stderr || 'publication gate check failed');
    }
    return parsePublicationGateResponse(result.stdout, { runId, action });
}

// 正式公文落地後算一次雜湊：稽核事件要記「發出去的那份檔案」的指紋，
// 只記路徑無法證明事後看到的檔案就是當時那些 bytes（code review H-01）。
function sha256OfFile(filePath) {
    try {
        return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex');
    } catch (error) {
        log.warn('Failed to hash rendered docx', { filePath, error: error.message });
        return null;
    }
}

// Spawn board_query.py with one JSON object on stdin and one JSON object on stdout.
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

async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
    }

    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ok: false, ...publicMessage('Unauthorized') }));
    }
    // 階段 6：發布是獨立授權動作，不再沿用 canCreateHitlSession（那含 editor，
    // 會讓沒有核可權限的人可以匯出正式格式公文）。
    if (!canPublishReport(user)) {
        return res.status(403).json(publicResponse({
            ok: false,
            ...publicMessage('沒有發布權限：輸出正式格式處置報告需要審核（reviewer）或管理員權限。'),
        }));
    }

    const { md, workflowRunId, sources } = req.body || {};
    if (typeof md !== 'string' || !md.trim()) {
        return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid request body') }));
    }

    // 階段 6 要求 2/7：未經人工核可不得成為正式發布版本，且不得存在繞過核可的路徑。
    // 沒有 workflowRunId ＝ 無法回溯到帳本裡任何一報，也就無從證明它檢核過、核可過，
    // 一律拒絕。首頁在這種情況會退回本地 .doc 下載（明顯不是正式格式），不會靜默成功。
    if (typeof workflowRunId !== 'string' || !workflowRunId.trim()) {
        return res.status(400).json(publicResponse({
            ok: false,
            reasonCode: 'MISSING_RUN_ID',
            ...publicMessage('缺少報告編號（workflowRunId），無法確認這份內容是否通過檢核與人工核可，不予輸出正式格式文件。'),
        }));
    }

    let gate;
    try {
        gate = checkPublicationGate(workflowRunId, user, 'check');
    } catch (error) {
        // 細節（子程序 stderr、路徑）只留伺服器日誌，不回給瀏覽器。
        log.error('Publication gate check failed', error);
        return res.status(500).json(publicResponse({ ok: false, ...publicMessage('發布閘檢查程序執行失敗，請聯絡系統管理員。') }));
    }
    if (!gate.ok) {
        // 協定錯誤＝系統故障（500）；業務拒絕＝尚未達可發布狀態（409）。
        return res.status(gate.protocolError ? 500 : 409).json(publicResponse({
            ok: false,
            reasonCode: gate.reasonCode || 'NOT_PUBLISHABLE',
            ...backendError(gate),
        }));
    }

    // H-01：`md` 只是呼叫端的**一致性宣告**（「我畫面上顯示的是這一份」），
    // 不是要輸出的內容。真正送進 renderer 的是資料庫裡那份不可變的核可產物；
    // board_query.py 會比對兩者的 SHA-256，不一致就回 CONTENT_MISMATCH。
    const result = await runBoardQuery({
        action: 'render_docx',
        md,
        workflowRunId,
        sources: Array.isArray(sources) ? sources : [],
    }, BOARD_TIMEOUT_MS);
    if (result.timedOut) {
        return res.status(504).json(publicResponse({ ok: false, ...publicMessage('timeout') }));
    }
    if (result.error) {
        log.error('board_query.py 無法啟動', result.error);
        return res.status(500).json(publicResponse({ ok: false, ...publicMessage('報告輸出程序無法啟動，請聯絡系統管理員。') }));
    }

    let payload;
    try {
        payload = JSON.parse(result.stdout || '{}');
    } catch (error) {
        return res.status(500).json(publicResponse({ ok: false, ...publicError() }));
    }

    if (result.status !== 0 || payload.ok !== true) {
        // 內容不符／未達發布條件是**業務拒絕**（承辦人看得懂、可自行處理），
        // 不該報成 500 讓人以為系統壞了。
        const businessCodes = new Set([
            'CONTENT_MISMATCH', 'MISSING_RUN_ID', 'ARTIFACT_MISSING',
            'NOT_IN_LEDGER', 'VALIDATION_NOT_PASSED', 'PUBLICATION_BLOCKED',
            'BLOCK_FLAG_UNKNOWN', 'NOT_APPROVED', 'INVALID_APPROVED_AT',
            'NO_APPROVED_ARTIFACT', 'ARTIFACT_CORRUPT',
        ]);
        const reasonCode = payload?.reason_code || null;
        const status = businessCodes.has(reasonCode) ? 409 : 500;
        return res.status(status).json(publicResponse({
            ok: false,
            reasonCode: reasonCode || 'RENDER_FAILED',
            ...backendError(payload),
        }));
    }

    // 送去 render 的必須就是發布閘放行的那一版。兩邊各自查了一次 DB，中間若有人
    // 重新核可就會對不上——這種情況寧可不發，也不要發出一份沒人能說清是哪一版的公文。
    if (payload.content_sha256 !== gate.gate.contentSha256) {
        log.error('Rendered content sha mismatch against publication gate', {
            runId: workflowRunId,
            gateSha: gate.gate.contentSha256,
            renderedSha: payload.content_sha256,
        });
        return res.status(409).json(publicResponse({
            ok: false,
            reasonCode: 'CONTENT_MISMATCH',
            ...publicMessage('產出的內容與發布閘核可的版本不一致，已中止發布。請重新整理後再試一次。'),
        }));
    }

    // 檔案已產出才記發布事件（先產檔再落帳，避免記了卻沒東西）。稽核鏈寫不進去
    // 就不回報成功——正式文件已存在硬碟上卻查不到誰發的，是稽核上最糟的狀態，
    // 回 500 至少讓承辦人知道要找系統管理員，而不是以為一切正常。
    const artifactSha256 = payload.artifact_sha256 || sha256OfFile(payload.docx_path);
    try {
        const published = checkPublicationGate(workflowRunId, user, 'publish', {
            artifactPath: payload.docx_path,
            artifactSha256,
        });
        if (!published.ok) {
            return res.status(500).json(publicResponse({
                ok: false,
                reasonCode: published.reasonCode || 'AUDIT_WRITE_FAILED',
                ...backendError(published),
            }));
        }
    } catch (error) {
        log.error('Publication audit write failed', error);
        return res.status(500).json(publicResponse({ ok: false, ...publicMessage('發布稽核紀錄寫入失敗，請聯絡系統管理員。') }));
    }

    logAction({
        user,
        action: ActionTypes.PUBLISH,
        target: 'EOC Report DOCX',
        details: {
            runId: workflowRunId,
            docxPath: payload.docx_path,
            contentSha256: payload.content_sha256,
            approvedVersion: payload.approved_version,
            artifactSha256,
            contentLength: md.length,
        },
        ipAddress: req.headers?.['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown',
    });

    // H-05：交付憑證在**稽核落帳成功之後**才簽發。稽核失敗時檔案雖已落地，
    // 但沒有憑證就下載不到——交付權限不會比發布權限寬。
    return res.status(200).json(publicResponse({
        ok: true,
        docxPath: payload.docx_path,
        downloadToken: issueArtifactToken({
            filePath: payload.docx_path,
            kind: 'official',
            runId: workflowRunId,
            sha256: artifactSha256,
        }),
        contentSha256: payload.content_sha256,
        approvedVersion: payload.approved_version,
    }));
}

export default withApiErrors(handler);
