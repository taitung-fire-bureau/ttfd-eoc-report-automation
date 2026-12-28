import { publicMessage, publicError } from '../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../lib/apiErrors';
// /api/qa-meta — 教育訓練 QA 知識庫版本治理資訊（T4，DEVLOG-035）。
// admin only：讀 backend/data/qa_kb.json 的 metadata（非 chunks 欄位）+ 頁數，
// 供 Admin KPI 頁顯示「目前用哪份手冊、哪個嵌入模型、何時建的」。
// 直接 Node 讀檔挑欄位（不 spawn Python、不回傳龐大的 chunks/vectors）。
import fs from 'fs';
import path from 'path';

import { getUserFromRequest } from '../../lib/auth';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/qa-meta');

function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user || user.role !== 'admin') {
        return res.status(403).json(publicResponse({ success: false, ...publicMessage('權限不足，僅管理員可存取') }));
    }
    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    const kbPath = path.join(process.cwd(), '..', 'backend', 'data', 'qa_kb.json');
    if (!fs.existsSync(kbPath)) {
        return res.status(503).json(publicResponse({
            success: false,
            ...publicError(),
        }));
    }

    try {
        const payload = JSON.parse(fs.readFileSync(kbPath, 'utf-8'));
        const { chunks, ...meta } = payload;
        return res.status(200).json(publicResponse({
            success: true,
            meta: { ...meta, chunkCount: Array.isArray(chunks) ? chunks.length : 0 },
        }));
    } catch (error) {
        log.error('qa-meta read failed', { error: error.message });
        return res.status(500).json(publicResponse({ success: false, ...publicMessage('KB metadata 讀取失敗') }));
    }
}

export default withApiErrors(handler);
