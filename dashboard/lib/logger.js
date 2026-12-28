/**
 * Dashboard API 結構化 logging（DEVLOG-010）。
 *
 * 與後端 backend/utils/logging_config.py 的 JsonFormatter 形狀對齊
 * （timestamp / level / logger / message + 額外結構化欄位），並用**同一個** env 開關
 * `EOC_LOG_FORMAT=json|plain`（預設 plain）——這樣一個環境變數就能同時切後端 Python 與
 * 前端 Node 兩側的日誌格式，正式環境聚合時兩邊長一樣。
 *
 * - plain（預設）：沿用 console[level]，輸出與原本幾乎一致（僅前綴 [logger]）→ 零行為變更。
 * - json：印單行 JSON 到 stderr（error/warn）或 stdout（info/debug）。
 * - 僅標準庫，無新依賴（同後端「僅 stdlib」紀律）。
 *
 * 用法：const log = createLogger('api/kpi'); log.error('載入失敗', err);
 */

const LEVEL_LABELS = { error: 'ERROR', warn: 'WARN', info: 'INFO', debug: 'DEBUG' };
const CONSOLE_METHOD = { error: 'error', warn: 'warn', info: 'info', debug: 'log' };

function logFormat() {
    return (process.env.EOC_LOG_FORMAT || 'plain').toLowerCase();
}

/**
 * 把任意 context 正規化成可序列化物件：
 *  - Error          → { error: message, stack }
 *  - 一般物件        → 原樣（內含的 Error 值也轉成訊息）
 *  - 字串/數字/陣列  → { detail: value }
 *  - undefined/null → undefined（不帶額外欄位）
 */
export function normalizeContext(context) {
    if (context === undefined || context === null) return undefined;
    if (context instanceof Error) return { error: context.message, stack: context.stack };
    if (typeof context === 'object' && !Array.isArray(context)) {
        const out = {};
        for (const [k, v] of Object.entries(context)) {
            out[k] = v instanceof Error ? v.message : v;
        }
        return out;
    }
    return { detail: context };
}

/**
 * 純函式：組出一行 JSON 日誌字串（方便單元測試，不碰 I/O）。
 * level 傳大寫標籤（ERROR/WARN/…）；context 應已正規化。
 */
export function formatLogLine(level, name, message, context, now = new Date()) {
    const data = {
        timestamp: now.toISOString(),
        level,
        logger: name,
        message,
    };
    if (context && typeof context === 'object') {
        for (const [k, v] of Object.entries(context)) data[k] = v;
    }
    return JSON.stringify(data);
}

function emit(level, name, message, context) {
    if (logFormat() === 'json') {
        const line = formatLogLine(LEVEL_LABELS[level], name, message, normalizeContext(context));
        const stream = level === 'error' || level === 'warn' ? process.stderr : process.stdout;
        stream.write(line + '\n');
        return;
    }
    // plain：保留原本 console 行為（含 context 物件），僅加 [logger] 前綴
    const method = CONSOLE_METHOD[level] || 'log';
    if (context === undefined) {
        console[method](`[${name}] ${message}`);
    } else {
        console[method](`[${name}] ${message}`, context);
    }
}

export function createLogger(name) {
    return {
        error: (message, context) => emit('error', name, message, context),
        warn: (message, context) => emit('warn', name, message, context),
        info: (message, context) => emit('info', name, message, context),
        debug: (message, context) => emit('debug', name, message, context),
    };
}
