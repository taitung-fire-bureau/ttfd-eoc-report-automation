import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// API Route: /api/snapshot
// 原始資料快照管理 - 確保 AI 產製內容「有據可查」
//
// 儲存佈局（2026-05-27 起，DEVLOG-016 按 source 分流）：
//   snapshots/
//   ├── real/   ← 正式資料：保存政策 §3.1 要求 A2 原始抓取歸檔 15 年 → 不按數量自動刪除
//   │   ├── <id>/snapshot.json
//   │   └── index.json
//   └── mock/   ← 測試資料：可整夾一鍵清除；保留小上限避免無限增長
//       ├── <id>/snapshot.json
//       └── index.json
// 分流動機：① 方便清測試資料（刪 snapshots/mock/ 即可）；② 避免測試採集的 mock 快照
//   把要保存 15 年的 real 快照從共用上限擠出去刪掉。（DEVLOG-016）
//
// ⚠️ 真正的 Warm/Cold 15 年歸檔（data_retention_policy.md §四遷移策略）待政策核定後再接；
//   本次僅做「實體分流 + real 不自動刪」，不實作去識別化/自動銷毀（管理層 1150528 暫緩，因現況無個資）。

import { createLogger } from '../../lib/logger';
import fs from 'fs';

const log = createLogger('api/snapshot');
import path from 'path';

import { getUserFromRequest } from '../../lib/auth';
import { SnapshotBodySchema, SnapshotIdQuerySchema } from '../../schemas/ApiSchemas';

const SNAPSHOTS_DIR = path.join(process.cwd(), 'snapshots');

// 已知資料來源；其餘正規化為 'other'（同時防止 source 拼進路徑造成 traversal）。
const ALLOWED_SOURCES = ['real', 'mock', 'other'];
// 每個來源的保留上限（FIFO 刪最舊）。real 不設上限（保存 15 年方向，只增不刪）。
const SOURCE_CAPS = { mock: 30, other: 30 };

function normalizeSource(raw) {
    const s = (raw || '').toString().toLowerCase().trim();
    return ALLOWED_SOURCES.includes(s) ? s : 'other';
}

function sourceDirPath(sourceDir) {
    return path.join(SNAPSHOTS_DIR, sourceDir);
}

function ensureDir(dir) {
    if (!fs.existsSync(dir)) {
        fs.mkdirSync(dir, { recursive: true });
    }
}

// 產生時間戳記 ID
function generateSnapshotId() {
    const now = new Date();
    return now.toISOString().replace(/[:.]/g, '-');
}

function readIndex(indexPath) {
    if (!fs.existsSync(indexPath)) return [];
    try {
        return JSON.parse(fs.readFileSync(indexPath, 'utf-8'));
    } catch {
        return [];
    }
}

// 讀單筆快照：若帶 source 只找該夾；否則依序找 real/mock/other，最後相容舊版根目錄。
function findSnapshot(id, sourceDir) {
    const candidates = sourceDir
        ? [path.join(sourceDirPath(sourceDir), id, 'snapshot.json')]
        : [
            ...ALLOWED_SOURCES.map((s) => path.join(sourceDirPath(s), id, 'snapshot.json')),
            path.join(SNAPSHOTS_DIR, id, 'snapshot.json'), // legacy 舊版根目錄
        ];
    return candidates.find((p) => fs.existsSync(p)) || null;
}

// 列出快照：帶 source 只列該夾；否則合併所有來源（每筆標注 source），依時間新到舊排序。
function listSnapshots(sourceDir) {
    if (sourceDir) {
        return readIndex(path.join(sourceDirPath(sourceDir), 'index.json'))
            .map((e) => ({ ...e, source: e.source || sourceDir }));
    }
    const merged = [];
    for (const s of ALLOWED_SOURCES) {
        for (const e of readIndex(path.join(sourceDirPath(s), 'index.json'))) {
            merged.push({ ...e, source: e.source || s });
        }
    }
    // 相容舊版根目錄 index.json
    for (const e of readIndex(path.join(SNAPSHOTS_DIR, 'index.json'))) {
        merged.push(e);
    }
    merged.sort((a, b) => String(b.timestamp).localeCompare(String(a.timestamp)));
    return merged;
}

async function handler(req, res) {
    // 需登入（防禦縱深：頁面雖有 client 端守衛，但 API 先前完全開放）。
    if (!getUserFromRequest(req)) {
        return res.status(401).json(publicResponse({ ...publicMessage('未授權') }));
    }

    ensureDir(SNAPSHOTS_DIR);

    if (req.method === 'POST') {
        // 儲存新快照
        try {
            const parsed = SnapshotBodySchema.safeParse(req.body);
            if (!parsed.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('Invalid request body') }));
            }
            const { source, rawData, metadata } = parsed.data;
            const sourceDir = normalizeSource(source);
            const baseDir = sourceDirPath(sourceDir);
            ensureDir(baseDir);

            const snapshotId = generateSnapshotId();
            const snapshotPath = path.join(baseDir, snapshotId);
            fs.mkdirSync(snapshotPath, { recursive: true });

            // 儲存原始資料（保留原始 source 字串，並記正規化後的 sourceDir）
            const snapshotData = {
                id: snapshotId,
                timestamp: new Date().toISOString(),
                source: source || 'unknown',
                sourceDir,
                metadata: metadata || {},
                rawData: rawData
            };

            fs.writeFileSync(
                path.join(snapshotPath, 'snapshot.json'),
                JSON.stringify(snapshotData, null, 2)
            );

            // 更新該來源的索引
            const indexPath = path.join(baseDir, 'index.json');
            const index = readIndex(indexPath);

            index.unshift({
                id: snapshotId,
                timestamp: snapshotData.timestamp,
                source: source || 'unknown',
                summary: {
                    rainfallStations: rawData?.rainfall?.length || 0,
                    windStations: rawData?.wind?.length || 0,
                    disasterCount: rawData?.disasters?.length || 0
                }
            });

            // 僅對有上限的來源（mock/other）做 FIFO 刪舊；real 不自動刪（保存 15 年方向）。
            const cap = SOURCE_CAPS[sourceDir];
            while (cap && index.length > cap) {
                const oldSnapshot = index.pop();
                const oldPath = path.join(baseDir, oldSnapshot.id);
                if (fs.existsSync(oldPath)) {
                    fs.rmSync(oldPath, { recursive: true });
                }
            }

            fs.writeFileSync(indexPath, JSON.stringify(index, null, 2));

            res.status(200).json(publicResponse({
                success: true,
                snapshotId,
                source: sourceDir,
                message: '快照已儲存'
            }));
        } catch (error) {
            log.error('Error saving snapshot', error);
            res.status(500).json(publicResponse({ ...internalError(error) }));
        }
    } else if (req.method === 'GET') {
        // 讀取快照
        try {
            // id 會拼進檔案路徑——以白名單 pattern 擋 path traversal。source 另經 normalizeSource 白名單。
            const parsedQuery = SnapshotIdQuerySchema.safeParse(req.query);
            if (!parsedQuery.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('Invalid snapshot id') }));
            }
            const { id, source } = parsedQuery.data;
            const sourceDir = source ? normalizeSource(source) : null;

            if (id) {
                // 讀取特定快照
                const snapshotPath = findSnapshot(id, sourceDir);
                if (!snapshotPath) {
                    return res.status(404).json(publicResponse({ ...publicMessage('快照不存在') }));
                }
                const snapshotData = JSON.parse(fs.readFileSync(snapshotPath, 'utf-8'));
                res.status(200).json(publicResponse(snapshotData));
            } else {
                // 讀取快照列表（可選 source 篩選）
                const snapshots = listSnapshots(sourceDir);
                res.status(200).json(publicResponse({ snapshots, total: snapshots.length }));
            }
        } catch (error) {
            log.error('Error reading snapshot', error);
            res.status(500).json(publicResponse({ ...internalError(error) }));
        }
    } else {
        res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }
}

export default withApiErrors(handler);
