import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, backendError, internalError, publicResponse } from '../../lib/apiErrors';
import path from 'path';

import { getUserFromRequest } from '../../lib/auth';
import { spawnPythonScript } from '../../lib/pythonRunner';
import { interpretLedgerVerifyResult } from '../../lib/auditLedger';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/audit-ledger-verify');

/**
 * 稽核帳本驗章 API（DEVLOG-008）。
 *
 * 唯讀：spawn Python CLI（backend/scripts/audit_ledger_verify.py）走一遍 hash chain，
 * 回報 OK / BROKEN / EMPTY。帳本完整性的真相來源在 Python 端，本路由只轉發結果。
 * 需登入（與 /api/kpi 一致；admin 頁本身已 admin-only 守衛）。
 */
async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    try {
        const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'audit_ledger_verify.py');
        // CLI 不吃 stdin payload（自行讀帳本檔），餵空物件即可。
        const result = spawnPythonScript(scriptPath, {});
        const interpreted = interpretLedgerVerifyResult(result);

        if (!interpreted.ok) {
            return res.status(500).json(publicResponse({ success: false, ...backendError(interpreted) }));
        }

        return res.status(200).json(publicResponse({
            success: true,
            verifiedAt: new Date().toISOString(),
            ...interpreted.payload,
        }));
    } catch (error) {
        log.error('Audit ledger verify error', error);
        return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
    }
}

export default withApiErrors(handler);
