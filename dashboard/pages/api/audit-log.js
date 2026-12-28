import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// API Route: /api/audit-log
// 管理稽核歷史紀錄

import fs from 'fs';
import path from 'path';
import { atomicWriteFileSync } from '../../lib/atomicWrite';
import { getUserFromRequest, hasRole } from '../../lib/auth';
import { AuditLogBodySchema } from '../../schemas/ApiSchemas';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/audit-log');

// audit §3.14：從 dashboard 根目錄移到 data/，與 hitl-sessions / tickets 等 store 一致
const AUDIT_LOG_PATH = (() => {
    const dataPath = path.join(process.cwd(), 'data', 'audit-history.json');
    const legacyPath = path.join(process.cwd(), 'audit-history.json');
    if (fs.existsSync(legacyPath) && !fs.existsSync(dataPath)) {
        return legacyPath;
    }
    return dataPath;
})();

// 確保檔案存在
function ensureLogFile() {
    if (!fs.existsSync(AUDIT_LOG_PATH)) {
        fs.writeFileSync(AUDIT_LOG_PATH, JSON.stringify([], null, 2));
    }
}

// 讀取歷史紀錄
function readAuditLog() {
    ensureLogFile();
    const data = fs.readFileSync(AUDIT_LOG_PATH, 'utf-8');
    return JSON.parse(data);
}

// 寫入歷史紀錄
function writeAuditLog(logs) {
    atomicWriteFileSync(AUDIT_LOG_PATH, JSON.stringify(logs, null, 2));
}

async function handler(req, res) {
    // 需登入（防禦縱深）。
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ...publicMessage('未授權') }));
    }

    if (req.method === 'GET') {
        // 讀取所有歷史紀錄
        try {
            const logs = readAuditLog();
            res.status(200).json(publicResponse({ logs, total: logs.length }));
        } catch (error) {
            res.status(500).json(publicResponse({ ...internalError(error) }));
        }
    } else if (req.method === 'POST') {
        // 新增一筆歷史紀錄
        try {
            const parsed = AuditLogBodySchema.safeParse(req.body);
            if (!parsed.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('Invalid request body') }));
            }
            const { data, source, audit, reportSeq, a3, a2, topRainfall, topWind } = parsed.data;
            const logs = readAuditLog();

            const newEntry = {
                id: Date.now().toString(),
                timestamp: new Date().toISOString(),
                source: source || 'mock',
                audit: audit || {},
                summary: {
                    rainfallCount: data?.rainfall?.length || 0,
                    windCount: data?.wind?.length || 0,
                    disasterCount: data?.disasters?.length || 0,
                },
                ...(reportSeq !== undefined ? { reportSeq: reportSeq ?? null } : {}),
                ...(a3 !== undefined ? { a3: a3 ?? null } : {}),
                ...(a2 !== undefined ? { a2: a2 ?? null } : {}),
                ...(topRainfall !== undefined ? { topRainfall: topRainfall ?? [] } : {}),
                ...(topWind !== undefined ? { topWind: topWind ?? [] } : {}),
                // 儲存災情資料快照 (只存前5筆)
                disasterSnapshot: data?.disasters?.slice(0, 5) || []
            };

            logs.unshift(newEntry); // 新的在最前面

            // 只保留最近 50 筆紀錄
            if (logs.length > 50) {
                logs.pop();
            }

            writeAuditLog(logs);

            res.status(200).json(publicResponse({ success: true, entry: newEntry }));
        } catch (error) {
            res.status(500).json(publicResponse({ ...internalError(error) }));
        }
    } else if (req.method === 'DELETE') {
        // 清除所有歷史紀錄 — 1150528 決議：限主管(admin)才能清（稽核紀錄不可被一般使用者湮滅）。
        if (!hasRole(user, ['admin'])) {
            log.warn('Non-admin attempted to clear audit history', { username: user.username, role: user.role });
            return res.status(403).json(publicResponse({ ...publicMessage('僅限主管(admin)清除稽核紀錄') }));
        }
        try {
            writeAuditLog([]);
            log.info('Audit history cleared by admin', { username: user.username });
            res.status(200).json(publicResponse({ success: true, message: '歷史紀錄已清除' }));
        } catch (error) {
            res.status(500).json(publicResponse({ ...internalError(error) }));
        }
    } else {
        res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }
}

export default withApiErrors(handler);
