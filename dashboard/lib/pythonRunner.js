import { spawn, spawnSync } from 'child_process';

import { resolvePythonCommand } from './pythonCommand';

export function spawnPythonScript(scriptPath, payload) {
    const pythonCommand = resolvePythonCommand();

    return spawnSync(pythonCommand, [scriptPath], {
        input: Buffer.from(JSON.stringify(payload), 'utf8'),
        encoding: 'utf-8',
        windowsHide: true,
    });
}

// 非同步版：spawn + timeout，不阻塞 Node event loop（QA 機器人 LLM 查詢可能跑數十秒）。
// 回傳 Promise，resolve 物件刻意對齊 spawnSync 的形狀（status / stdout / stderr / error），
// 另加 timedOut 旗標供呼叫端分流（如 /api/qa 回 504）。逾時會 kill 子程序後才 resolve。
export function spawnPythonScriptAsync(scriptPath, payload, { timeoutMs = 60000 } = {}) {
    const pythonCommand = resolvePythonCommand();

    return new Promise((resolve) => {
        const child = spawn(pythonCommand, [scriptPath], { windowsHide: true });

        let stdout = '';
        let stderr = '';
        let timedOut = false;
        let settled = false;

        const settle = (result) => {
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            resolve(result);
        };

        const timer = setTimeout(() => {
            timedOut = true;
            child.kill();
            // kill 後仍會觸發 close 事件；萬一平台上 kill 失效，這裡直接 resolve 兜底。
            settle({ status: null, stdout, stderr, timedOut: true, error: null });
        }, timeoutMs);

        child.stdout.setEncoding('utf-8');
        child.stderr.setEncoding('utf-8');
        child.stdout.on('data', (chunk) => { stdout += chunk; });
        child.stderr.on('data', (chunk) => { stderr += chunk; });

        child.on('error', (error) => settle({ status: null, stdout, stderr, timedOut, error }));
        child.on('close', (code) => settle({ status: code, stdout, stderr, timedOut, error: null }));

        // 子程序提前死掉時 stdin 會 EPIPE，吞掉避免未捕捉例外打掛 API route。
        child.stdin.on('error', () => {});
        child.stdin.write(JSON.stringify(payload), 'utf8');
        child.stdin.end();
    });
}
