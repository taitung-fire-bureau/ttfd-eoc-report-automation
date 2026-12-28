import { spawn, spawnSync } from 'child_process';
import path from 'path';
import { fileURLToPath } from 'url';

import { resolvePythonCommand } from './pythonCommand.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const repoRoot = path.resolve(__dirname, '..', '..');
const host = '127.0.0.1';
const port = 8100;

// 用 sidecar 自己的 /health 判斷是否已在執行（只連本機、免 token）。
// 回任何 HTTP 回應都代表該埠已有服務在聽；連不上或逾時才視為未啟動。
async function isSidecarRunning() {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1000);
    try {
        await fetch(`http://${host}:${port}/health`, { signal: controller.signal, redirect: 'error' });
        return true;
    } catch {
        return false;
    } finally {
        clearTimeout(timer);
    }
}

try {
    const pythonCommand = resolvePythonCommand();
    if (await isSidecarRunning()) {
        console.log('QA sidecar 已在跑');
        process.exit(0);
    }

    const pythonCheck = spawnSync(pythonCommand, ['--version'], { cwd: repoRoot, stdio: 'ignore' });
    if (pythonCheck.error || pythonCheck.status !== 0) {
        if (process.env.PYTHON !== undefined) {
            console.error('PYTHON 指定的直譯器無法執行：', pythonCheck.error || pythonCheck.status);
            process.exit(1);
        }
        console.warn('找不到 Python，QA sidecar 不啟動');
        process.exit(0);
    }

    const uvicornCheck = spawnSync(pythonCommand, ['-c', 'import uvicorn'], {
        cwd: repoRoot,
        env: process.env,
        stdio: 'ignore',
    });
    if (uvicornCheck.error || uvicornCheck.status !== 0) {
        console.warn('uvicorn 未安裝，QA 走 fallback spawn');
        process.exit(0);
    }

    const child = spawn(
        pythonCommand,
        ['-m', 'uvicorn', 'backend.services.qa.server:app', '--host', host, '--port', String(port)],
        {
            cwd: repoRoot,
            env: process.env,
            detached: true,
            stdio: 'ignore',
        },
    );
    child.unref();
    console.log('QA sidecar 啟動中(port 8100)');
    process.exit(0);
} catch (error) {
    if (error.code === 'PYTHON_CONFIGURATION_ERROR') {
        console.error(error.message);
        process.exit(1);
    }
    console.warn('QA sidecar 啟動略過（詳細原因請以除錯模式手動啟動 sidecar 檢查）');
    process.exit(0);
}
