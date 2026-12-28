// 未設定才自動偵測；部署人員指定的路徑仍須由部署環境控管其執行權限。
import fs from 'fs';
import path from 'path';
import { createLogger } from './logger';
import { sanitizePathText } from './safePath';

const log = createLogger('pythonCommand');

const PYTHON_EXECUTABLE_NAME = /^python(\d+(\.\d+)*)?(\.exe)?$/i;

function isRegularFile(filePath) {
    try { return fs.statSync(filePath).isFile(); } catch { return false; }
}

export function resolvePythonCommand() {
    const configured = process.env.PYTHON;
    if (configured !== undefined) {
        try {
            const safe = sanitizePathText(configured, '環境變數 PYTHON');
            if (safe === 'python') return 'python';
            if (safe === 'python3') return 'python3';
            if (safe === 'py') return 'py';
            if (/^python3\.\d+$/.test(safe)) return safe;
            const resolved = path.resolve(process.cwd(), safe);
            if (!PYTHON_EXECUTABLE_NAME.test(path.basename(resolved))) {
                throw new Error('PYTHON 檔名必須為 python 樣式，不可附帶參數');
            }
            if (!isRegularFile(resolved)) throw new Error('PYTHON 指定的檔案不存在或不是一般檔案');
            return resolved;
        } catch (cause) {
            log.error('Invalid PYTHON configuration', cause);
            const error = new Error('Python 設定無效，請聯絡系統管理員。', { cause });
            error.code = 'PYTHON_CONFIGURATION_ERROR';
            throw error;
        }
    }
    const roots = [process.cwd(), path.join(process.cwd(), '..'), path.join(process.cwd(), '..', '..')];
    for (const root of roots) {
        for (const candidate of [path.join(root, '.venv', 'Scripts', 'python.exe'), path.join(root, '.venv', 'bin', 'python')]) {
            if (isRegularFile(candidate)) return candidate;
        }
    }
    return 'python';
}
