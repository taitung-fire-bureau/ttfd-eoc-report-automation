import { publicMessage, publicError } from '../../../lib/publicErrors';
import { withApiErrors, backendError, publicResponse } from '../../../lib/apiErrors';
import { spawn } from 'child_process';
import path from 'path';

import { getUserFromRequest } from '../../../lib/auth';
import { createLogger } from '../../../lib/logger';
import { resolvePythonCommand } from '../../../lib/pythonCommand';

const log = createLogger('api/board/seqs');
const BOARD_TIMEOUT_MS = 30000;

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

async function handler(req, res) {
    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
    }

    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ok: false, ...publicMessage('Unauthorized') }));
    }

    const event = typeof req.query.event === 'string' ? req.query.event : '';
    if (!event) {
        return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Missing event') }));
    }

    const result = await runBoardQuery({ action: 'seqs', event }, BOARD_TIMEOUT_MS);
    if (result.timedOut) {
        return res.status(504).json(publicResponse({ ok: false, ...publicMessage('timeout') }));
    }
    if (result.error) {
        // 子程序啟動失敗的細節（路徑、系統錯誤碼）只留伺服器日誌，不回給瀏覽器。
        log.error('board_query.py 無法啟動', result.error);
        return res.status(500).json(publicResponse({ ok: false, ...publicMessage('看板查詢程序無法啟動，請聯絡系統管理員。') }));
    }

    let payload;
    try {
        payload = JSON.parse(result.stdout || '{}');
    } catch (error) {
        return res.status(500).json(publicResponse({ ok: false, ...publicError() }));
    }

    if (result.status !== 0 || payload?.ok === false) {
        return res.status(payload?.errorType === 'business' ? 400 : 500).json(publicResponse({ ok: false, ...backendError(payload, result.stderr) }));
    }
    return res.status(200).json(publicResponse(payload));
}

export default withApiErrors(handler);
