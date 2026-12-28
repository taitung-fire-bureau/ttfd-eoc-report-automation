import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// API Route: /api/version-diff
// 版本差異比對 - 對比本次與前一次擷取的資料變動

import fs from 'fs';
import path from 'path';

import { createLogger } from '../../lib/logger';

const log = createLogger('api/version-diff');

// audit §3.14：見 dashboard/pages/api/audit-log.js 同步說明
const AUDIT_LOG_PATH = (() => {
    const dataPath = path.join(process.cwd(), 'data', 'audit-history.json');
    const legacyPath = path.join(process.cwd(), 'audit-history.json');
    if (fs.existsSync(legacyPath) && !fs.existsSync(dataPath)) {
        return legacyPath;
    }
    return dataPath;
})();

function readAuditLog() {
    if (!fs.existsSync(AUDIT_LOG_PATH)) {
        return [];
    }
    return JSON.parse(fs.readFileSync(AUDIT_LOG_PATH, 'utf-8'));
}

// 計算數值變化
function calcChange(current, previous) {
    const curr = parseFloat(current) || 0;
    const prev = parseFloat(previous) || 0;
    const diff = curr - prev;
    const trend = diff > 0 ? '⬆️' : diff < 0 ? '⬇️' : '→';
    return {
        current: curr,
        previous: prev,
        diff: diff.toFixed(1),
        trend,
        significant: Math.abs(diff) > 5 // 變化超過 5 視為顯著
    };
}

// 比對兩份資料
function compareData(current, previous) {
    const diff = {
        timestamp: {
            current: current?.timestamp || 'N/A',
            previous: previous?.timestamp || 'N/A'
        },
        rainfall: [],
        wind: [],
        disasters: {
            added: [],
            removed: [],
            changed: 0
        },
        summary: {
            rainfallChanges: 0,
            windChanges: 0,
            disasterChanges: 0
        }
    };

    // 比對雨量資料
    const currRainfall = current?.disasterSnapshot?.length > 0 ? [] : []; // 簡化版：從 summary 比對
    const currRainfallCount = current?.summary?.rainfallCount || 0;
    const prevRainfallCount = previous?.summary?.rainfallCount || 0;
    diff.summary.rainfallChanges = currRainfallCount - prevRainfallCount;

    // 比對風速資料
    const currWindCount = current?.summary?.windCount || 0;
    const prevWindCount = previous?.summary?.windCount || 0;
    diff.summary.windChanges = currWindCount - prevWindCount;

    // 比對災情資料
    const currDisasterCount = current?.summary?.disasterCount || 0;
    const prevDisasterCount = previous?.summary?.disasterCount || 0;
    diff.summary.disasterChanges = currDisasterCount - prevDisasterCount;

    // 詳細災情比對
    const currDisasters = current?.disasterSnapshot || [];
    const prevDisasters = previous?.disasterSnapshot || [];

    // 找出新增的災情
    currDisasters.forEach(curr => {
        const found = prevDisasters.find(prev =>
            prev.content === curr.content && prev.category === curr.category
        );
        if (!found) {
            diff.disasters.added.push(curr);
        }
    });

    // 找出移除的災情
    prevDisasters.forEach(prev => {
        const found = currDisasters.find(curr =>
            curr.content === prev.content && curr.category === prev.category
        );
        if (!found) {
            diff.disasters.removed.push(prev);
        }
    });

    return diff;
}

async function handler(req, res) {
    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }

    try {
        const logs = readAuditLog();

        if (logs.length < 2) {
            return res.status(200).json(publicResponse({
                hasPrevious: false,
                message: '尚無前一版本可供比對',
                diff: null
            }));
        }

        const current = logs[0]; // 最新一筆
        const previous = logs[1]; // 前一筆

        const diff = compareData(current, previous);

        // 產生變動摘要文字
        const summaryLines = [];

        if (diff.summary.disasterChanges !== 0) {
            const sign = diff.summary.disasterChanges > 0 ? '+' : '';
            summaryLines.push(`📢 災情：${sign}${diff.summary.disasterChanges} 筆`);
        }

        if (diff.disasters.added.length > 0) {
            summaryLines.push(`🆕 新增 ${diff.disasters.added.length} 筆災情`);
        }

        if (diff.disasters.removed.length > 0) {
            summaryLines.push(`✅ 結案 ${diff.disasters.removed.length} 筆災情`);
        }

        res.status(200).json(publicResponse({
            hasPrevious: true,
            current: {
                id: current.id,
                timestamp: current.timestamp,
                source: current.source
            },
            previous: {
                id: previous.id,
                timestamp: previous.timestamp,
                source: previous.source
            },
            diff,
            summaryText: summaryLines.length > 0
                ? summaryLines.join('\n')
                : '📊 資料無顯著變動'
        }));
    } catch (error) {
        log.error('Error comparing versions', error);
        res.status(500).json(publicResponse({ ...internalError(error) }));
    }
}

export default withApiErrors(handler);
