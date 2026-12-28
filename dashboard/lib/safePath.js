import path from 'path';

// 三份路徑 helper 共用相同規則：保留合法 Unicode，不裁切或改寫輸入。
// 這裡只驗字元；根目錄限制與檔案授權仍由呼叫端負責。
const MAX_PATH_LENGTH = 4096;
const FORMAT_RANGES = [
    [0xad, 0xad],
    [0x600, 0x605],
    [0x61c, 0x61c],
    [0x6dd, 0x6dd],
    [0x70f, 0x70f],
    [0x890, 0x891],
    [0x8e2, 0x8e2],
    [0x180e, 0x180e],
    [0x200b, 0x200f],
    [0x202a, 0x202e],
    [0x2060, 0x2064],
    [0x2066, 0x206f],
    [0xfeff, 0xfeff],
    [0xfff9, 0xfffb],
    [0x110bd, 0x110bd],
    [0x110cd, 0x110cd],
    [0x13430, 0x1343f],
    [0x1bca0, 0x1bca3],
    [0x1d173, 0x1d17a],
    [0xe0001, 0xe0001],
    [0xe0020, 0xe007f]
];
const EXCLUDED_CHARS = new Set(['"', '<', '>', '|', '*', '?', '`']);

function rebuildCodePoint(inputCode) {
    // 用輸入與常數邊界比較來選字元；輸入不作索引，也不參與輸出字元碼的運算。
    let low = 0;
    let high = 0x10ffff;
    while (low <= high) {
        const middle = Math.floor((low + high) / 2);
        if (inputCode < middle) high = middle - 1;
        else if (inputCode > middle) low = middle + 1;
        else return String.fromCodePoint(middle);
    }
    throw new Error('路徑含有不允許的字元');
}

export function sanitizePathText(raw, label = '路徑') {
    if (typeof raw !== 'string') throw new TypeError(`${label} 必須是字串`);
    if (!raw || Array.from(raw).length > MAX_PATH_LENGTH) throw new Error(`${label} 長度不合理`);
    let rebuilt = '';
    for (const ch of raw) {
        const code = ch.codePointAt(0);
        if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)
            || (code >= 0xd800 && code <= 0xdfff) || code === 0xfffe || code === 0xffff
            || FORMAT_RANGES.some(([low, high]) => code >= low && code <= high)
            || EXCLUDED_CHARS.has(ch)) {
            throw new Error(`${label} 含有不允許的字元`);
        }
        rebuilt += rebuildCodePoint(code);
    }
    const colonAt = rebuilt.indexOf(':');
    if (colonAt !== -1 && (colonAt !== 1 || !/^[A-Za-z]:/.test(rebuilt)
        || rebuilt.indexOf(':', colonAt + 1) !== -1)) {
        throw new Error(`${label} 的冒號位置不合法（只允許磁碟代號）`);
    }
    return rebuilt;
}

/**
 * 讀取「環境變數指定的資料檔路徑」。
 * - 未設定 → 回傳 defaultPath（由呼叫端以程式常數組成）。
 * - 有設定 → 驗證字元後，絕對路徑直接用、相對路徑以 baseDir 解析。
 * @param {string} envName
 * @param {string} defaultPath
 * @param {{ baseDir?: string }} [options]
 * @returns {string}
 */
export function resolveConfiguredPath(envName, defaultPath, { baseDir = process.cwd() } = {}) {
    const configured = process.env[envName];
    if (!configured) return defaultPath;
    const safe = sanitizePathText(configured, `環境變數 ${envName}`);
    return path.isAbsolute(safe) ? path.normalize(safe) : path.join(baseDir, safe);
}

/**
 * candidatePath 解析後是否位於 rootDir 之內（不含 rootDir 本身）。
 * 用 path.relative 判斷，避免「/data/report-evil」被當成「/data/report」底下的字串前綴陷阱。
 */
export function isInsideDirectory(rootDir, candidatePath) {
    const root = path.resolve(rootDir);
    const target = path.resolve(candidatePath);
    const relative = path.relative(root, target);
    return relative !== ''
        && relative !== '..'
        && !relative.startsWith(`..${path.sep}`)
        && !path.isAbsolute(relative);
}
