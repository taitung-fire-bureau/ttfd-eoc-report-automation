#!/usr/bin/env node
/**
 * D5（2026-05-15）：把既有 hitl-sessions.json 內的 `workflowBridge` 鏡像到新欄位
 *                  `lastResumeSummary`（單向 backfill — 不刪舊欄位、可重複執行）。
 *
 * 用法：
 *   node scripts/migrate_workflow_bridge_to_last_resume_summary.mjs           # dry-run
 *   node scripts/migrate_workflow_bridge_to_last_resume_summary.mjs --apply   # 寫回檔案
 *   node scripts/migrate_workflow_bridge_to_last_resume_summary.mjs --path=/abs/hitl-sessions.json
 *
 * 行為（每筆 session）：
 *   - 若 lastResumeSummary 已有值 → 略過（不覆寫）
 *   - 若 workflowBridge 有值且 lastResumeSummary 缺/空 → 把 workflowBridge 的值複製過去
 *   - 兩者皆缺 → 不動
 *
 * 此 script 安全可重跑：相同輸入會產生相同結果（idempotent）。
 */
import fs from 'fs';
import path from 'path';

import { rebuildPathText } from './safePathText.mjs';

function parseArgs(argv) {
    const args = { apply: false, sessionPath: null };
    for (const raw of argv.slice(2)) {
        if (raw === '--apply') args.apply = true;
        else if (raw.startsWith('--path=')) args.sessionPath = raw.slice('--path='.length);
        else if (raw === '--help' || raw === '-h') {
            console.log('Usage: node migrate_workflow_bridge_to_last_resume_summary.mjs [--apply] [--path=/abs/path]');
            process.exit(0);
        }
    }
    return args;
}

// --path= 參數與環境變數 HITL_SESSION_PATH 都是外部輸入：先過字元白名單
// （safePathText.mjs），不合法就停止，不改用其他檔案。
function resolveSessionPath(custom) {
    const configured = custom || process.env.HITL_SESSION_PATH;
    if (!configured) return path.resolve(process.cwd(), 'data', 'hitl-sessions.json');
    const safe = rebuildPathText(configured);
    if (!safe) {
        console.error('ERROR: session 檔路徑含有不允許的字元（請檢查 --path 或 HITL_SESSION_PATH）');
        process.exit(1);
    }
    return path.resolve(process.cwd(), safe);
}

function isBlank(value) {
    return value === undefined || value === null || value === ''
        || (typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === 0);
}

function migrate(sessions) {
    const changes = [];
    const next = sessions.map((session) => {
        if (!session || typeof session !== 'object') return session;
        const bridge = session.workflowBridge;
        const summary = session.lastResumeSummary;

        if (!isBlank(summary)) return session;  // 已有新欄位 — 略過
        if (isBlank(bridge)) return session;     // 兩邊都缺 — 不動

        changes.push({ id: session.id || '<no-id>', action: 'mirror' });
        return { ...session, lastResumeSummary: bridge };
    });
    return { next, changes };
}

function main() {
    const { apply, sessionPath: customPath } = parseArgs(process.argv);
    const target = resolveSessionPath(customPath);

    if (!fs.existsSync(target)) {
        console.error(`ERROR: session file not found: ${target}`);
        process.exit(1);
    }

    const raw = fs.readFileSync(target, 'utf-8');
    let sessions;
    try {
        sessions = JSON.parse(raw);
    } catch (e) {
        console.error(`ERROR: invalid JSON in ${target}: ${e.message}`);
        process.exit(2);
    }

    if (!Array.isArray(sessions)) {
        console.error(`ERROR: expected top-level JSON array, got ${typeof sessions}`);
        process.exit(3);
    }

    const { next, changes } = migrate(sessions);

    console.log(`target:  ${target}`);
    console.log(`sessions: ${sessions.length}`);
    console.log(`changes:  ${changes.length}`);
    for (const c of changes.slice(0, 10)) console.log(`  ${c.action}: ${c.id}`);
    if (changes.length > 10) console.log(`  ... +${changes.length - 10} more`);

    if (!apply) {
        console.log('\n[dry-run] no file written. Re-run with --apply to persist.');
        return;
    }

    if (changes.length === 0) {
        console.log('\nNo changes needed.');
        return;
    }

    const backup = `${target}.bak-${new Date().toISOString().replace(/[:.]/g, '-')}`;
    fs.copyFileSync(target, backup);
    fs.writeFileSync(target, JSON.stringify(next, null, 2));
    console.log(`\nWrote ${target}`);
    console.log(`Backup at ${backup}`);
}

main();
