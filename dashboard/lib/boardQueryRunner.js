// lib/boardQueryRunner.js — 以 stdin/stdout 各一行 JSON 呼叫 backend/scripts/board_query.py
//
// 這段（找 Python、spawn、收 stdout/stderr、逾時就 kill）原本在
// `api/board/generate.js`、`events.js`、`seqs.js`、`api/report-docx.js` 各抄了一份。
// 新增端點時再抄第五份沒有意義，故抽成共用模組。
//
// ⚠ 既有那四支**刻意沒有一併改寫**：它們目前運作正常且有測試覆蓋，為了統一寫法去
// 動四個正式路徑，風險大於收益。要收斂的話應另案處理，而不是夾帶在功能變更裡。

import { spawn } from 'child_process';
import path from 'path';

import { resolvePythonCommand } from './pythonCommand';

// 既有呼叫端從這裡 import；實作已收斂到 lib/pythonCommand.js（全專案唯一一份）。
export { resolvePythonCommand };

/**
 * 送一個 JSON 物件給 board_query.py，取回它印出的那一行。
 *
 * 一律 resolve，不 reject：呼叫端用 `{ timedOut, error, status, stdout, stderr }`
 * 分流，避免「逾時」與「程式壞掉」在 catch 裡混成同一種。
 */
export function runBoardQuery(payload, timeoutMs) {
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
