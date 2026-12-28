import { withApiErrors, publicResponse } from '../../lib/apiErrors';
// /api/health — liveness/readiness probe（R2）。
// 供監控 / 負載平衡 / uptime 檢查使用；不需登入。
// readiness：確認資料目錄可讀寫（dashboard 的 JSON store 依賴它）。
import fs from 'fs';
import path from 'path';

function handler(req, res) {
    const checks = {};

    try {
        const dataDir = path.join(process.cwd(), 'data');
        fs.accessSync(dataDir, fs.constants.R_OK | fs.constants.W_OK);
        checks.dataDir = 'ok';
    } catch {
        // 資料目錄不可讀寫 → 視為 degraded（仍回報，由監控判斷）
        checks.dataDir = 'unavailable';
    }

    const healthy = Object.values(checks).every((v) => v === 'ok');
    res.status(healthy ? 200 : 503).json(publicResponse({
        status: healthy ? 'ok' : 'degraded',
        checks,
        timestamp: new Date().toISOString(),
    }));
}

export default withApiErrors(handler);
