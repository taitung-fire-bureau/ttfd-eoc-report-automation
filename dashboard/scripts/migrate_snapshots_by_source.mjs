// 一次性遷移：把舊版「混存在 snapshots/ 根目錄」的快照，按各自的 source 欄位
// 歸位到 snapshots/<real|mock|other>/<id>/，並重建各來源 index.json、移除舊根 index.json。
//
// 對應 DEVLOG-016（snapshot 按 source 分流）。冪等：重跑只處理仍在根目錄的舊格式快照。
//
// 用法（在 dashboard/ 目錄下）：
//   node scripts/migrate_snapshots_by_source.mjs           # dry-run（只印計畫，不動檔）
//   node scripts/migrate_snapshots_by_source.mjs --apply   # 實際搬移

import fs from 'fs';
import path from 'path';

const APPLY = process.argv.includes('--apply');
const SNAPSHOTS_DIR = path.join(process.cwd(), 'snapshots');
const ALLOWED_SOURCES = ['real', 'mock', 'other'];

function normalizeSource(raw) {
    const s = (raw || '').toString().toLowerCase().trim();
    return ALLOWED_SOURCES.includes(s) ? s : 'other';
}

if (!fs.existsSync(SNAPSHOTS_DIR)) {
    console.log(`沒有 snapshots 目錄（${SNAPSHOTS_DIR}），無需遷移。`);
    process.exit(0);
}

// 找出仍在根目錄的舊格式快照：是資料夾、不是來源夾、且內含 snapshot.json
const entries = fs.readdirSync(SNAPSHOTS_DIR, { withFileTypes: true });
const legacy = entries.filter((e) =>
    e.isDirectory()
    && !ALLOWED_SOURCES.includes(e.name)
    && fs.existsSync(path.join(SNAPSHOTS_DIR, e.name, 'snapshot.json'))
);

console.log(`掃描 ${SNAPSHOTS_DIR}`);
console.log(`找到 ${legacy.length} 筆舊格式快照待歸位。${APPLY ? '' : '（dry-run；加 --apply 才實際搬移）'}`);

const moved = { real: 0, mock: 0, other: 0 };
for (const dir of legacy) {
    const id = dir.name;
    const srcPath = path.join(SNAPSHOTS_DIR, id);
    let source = 'other';
    try {
        const snap = JSON.parse(fs.readFileSync(path.join(srcPath, 'snapshot.json'), 'utf-8'));
        source = normalizeSource(snap.source);
    } catch (e) {
        console.warn(`  ⚠️ 讀取 ${id}/snapshot.json 失敗，歸入 other：${e.message}`);
    }
    const destDir = path.join(SNAPSHOTS_DIR, source, id);
    console.log(`  ${id}  →  ${source}/`);
    if (APPLY) {
        fs.mkdirSync(path.join(SNAPSHOTS_DIR, source), { recursive: true });
        fs.renameSync(srcPath, destDir);
    }
    moved[source] += 1;
}

if (APPLY) {
    // 重建每個來源的 index.json（依資料夾掃描，timestamp 新到舊）
    for (const source of ALLOWED_SOURCES) {
        const baseDir = path.join(SNAPSHOTS_DIR, source);
        if (!fs.existsSync(baseDir)) continue;
        const ids = fs.readdirSync(baseDir, { withFileTypes: true })
            .filter((e) => e.isDirectory() && fs.existsSync(path.join(baseDir, e.name, 'snapshot.json')))
            .map((e) => e.name);
        const index = ids.map((id) => {
            const snap = JSON.parse(fs.readFileSync(path.join(baseDir, id, 'snapshot.json'), 'utf-8'));
            return {
                id: snap.id || id,
                timestamp: snap.timestamp,
                source: snap.source || source,
                summary: {
                    rainfallStations: snap.rawData?.rainfall?.length || 0,
                    windStations: snap.rawData?.wind?.length || 0,
                    disasterCount: snap.rawData?.disasters?.length || 0,
                },
            };
        }).sort((a, b) => String(b.timestamp).localeCompare(String(a.timestamp)));
        fs.writeFileSync(path.join(baseDir, 'index.json'), JSON.stringify(index, null, 2));
        console.log(`重建 ${source}/index.json（${index.length} 筆）`);
    }
    // 移除舊根 index.json（內容已分流到各來源）
    const rootIndex = path.join(SNAPSHOTS_DIR, 'index.json');
    if (fs.existsSync(rootIndex)) {
        fs.rmSync(rootIndex);
        console.log('移除舊根 index.json');
    }
}

console.log(`\n完成。real=${moved.real} mock=${moved.mock} other=${moved.other}${APPLY ? '（已套用）' : '（dry-run）'}`);
