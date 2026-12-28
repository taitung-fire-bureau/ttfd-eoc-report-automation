import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../../lib/apiErrors';
import crypto from 'crypto';
import fs from 'fs';
import path from 'path';

import { canCreateHitlSession, canPublishReport, getUserFromRequest } from '../../../lib/auth';
import { verifyArtifactToken } from '../../../lib/artifactTokens';
import { createLogger } from '../../../lib/logger';
import { isInsideDirectory, sanitizePathText } from '../../../lib/safePath';

const log = createLogger('api/board/download');

// 非 ASCII 檔名（本系統的檔名帶事件名與「第NN報」）要靠 RFC 5987 的 `filename*`。
// 現代瀏覽器都認 `filename*`，但 `filename` 這道保險絲仍該有意義：原本寫死
// `download.docx`，真的被用到時幾份報告會全部存成同一個檔名——正是這次要修的症狀。
// 改成從真檔名抽出可保留的 ASCII（報次數字、日期時刻、版本、辨識碼都會留下）。
function asciiFallbackName(filename) {
    const ascii = filename
        .replace(/\.docx$/i, '')
        .replace(/[^\x20-\x7E]+/g, '_')   // 中文等非 ASCII → 底線
        .replace(/["\\;]/g, '_')           // 引號／反斜線／分號會破壞 header
        .replace(/_+/g, '_')
        .replace(/^_+|_+$/g, '');
    return `EOC_Report_${ascii || 'download'}.docx`;
}

function contentDispositionFor(filename) {
    const escaped = filename.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    if (/^[\x20-\x7E]+$/.test(filename)) {
        return `attachment; filename="${escaped}"`;
    }
    return `attachment; filename="${asciiFallbackName(filename)}"; `
        + `filename*=UTF-8''${encodeURIComponent(filename)}`;
}

/**
 * 檔案交付端點（階段 6 code review H-05 後改寫）。
 *
 * ## 原本的問題
 *
 * 這裡收的是 `?path=<伺服器絕對路徑>`，只擋路徑穿越，權限只要 `canCreateHitlSession`
 * （含 editor）。結果是：
 *
 * 1. 只要知道或猜到檔名，editor 就能下載**別人的 reviewer 流程產出的正式 DOCX** ——
 *    產出權限收緊了，交付權限還是寬的，等於發布治理有一個後門。
 * 2. 若 render 完成、但發布稽核寫入失敗，檔案已落地，仍可從這裡取走。
 *
 * ## 現在
 *
 * 只接受由產出端簽發的**交付憑證**（見 `lib/artifactTokens.js`），不再接受任意路徑。
 * 憑證裡寫明檔案類別，權限依類別分流：
 *
 * - `official`（正式範本 A 公文）→ 需要 `canPublishReport`（admin／reviewer）
 * - `draft`（未核可草稿）        → 需要 `canCreateHitlSession`（含 editor）
 *
 * 路徑白名單仍保留為第二道：憑證即使外洩，也只能指向報告目錄下的 .docx。
 */
async function handler(req, res) {
    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
    }

    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ok: false, ...publicMessage('Unauthorized') }));
    }

    const token = typeof req.query.token === 'string' ? req.query.token : '';
    if (!token) {
        // 明確講出「不再支援直接指定路徑」，否則舊書籤會得到一個看不懂的 400。
        return res.status(400).json(publicResponse({
            ok: false,
            ...publicMessage('缺少下載憑證：檔案下載必須使用產出時取得的下載連結，不接受直接指定檔案位置。'),
        }));
    }

    const verified = verifyArtifactToken(token);
    if (!verified.ok) {
        // 憑證錯誤一律是 artifactTokens.js 寫死的白話說明（逾期、格式不符等），不含例外內容。
        return res.status(400).json(publicResponse({
            ok: false,
            ...publicMessage(verified.error || '下載憑證無效，請重新產生檔案。'),
        }));
    }

    const allowed = verified.kind === 'official'
        ? canPublishReport(user)
        : canCreateHitlSession(user);
    if (!allowed) {
        return res.status(403).json(publicResponse({
            ok: false,
            ...publicMessage(verified.kind === 'official'
                ? '沒有發布權限：下載正式格式處置報告需要審核（reviewer）或管理員權限。'
                : 'Forbidden'),
        }));
    }

    // 第二道：憑證指向的檔案先過字元白名單（safePath），再確認必須在報告根目錄下、
    // 且是 .docx、且真的存在。之後所有檔案操作都只用重建後的路徑。
    let resolved;
    try {
        resolved = path.resolve(sanitizePathText(String(verified.filePath || ''), '交付憑證的檔案位置'));
    } catch {
        log.warn('Artifact token carries a path with disallowed characters');
        return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid path') }));
    }
    const allowedRoot = path.resolve(process.cwd(), '..', '歷年處置報告_依事件');
    if (
        !isInsideDirectory(allowedRoot, resolved)
        || !resolved.endsWith('.docx')
        || !fs.existsSync(resolved)
    ) {
        log.warn('Artifact token points outside the allowed report root');
        return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid path') }));
    }

    // 第三道（階段 7 P0-B）：**真的把檔案讀出來算一次 SHA-256**，跟憑證裡的比對。
    //
    // 原本這裡只驗簽章、類別、角色與路徑，完全沒用到憑證裡的 `sha256`——
    // 也就是「這張憑證指向的是哪一份 bytes」從來沒被檢查過。只要磁碟上那個檔名
    // 在簽發之後被換掉（並行 render 覆寫、或有人直接動檔案），持舊憑證的人就會
    // 下載到一份**帳本沒記錄過**的內容，而且畫面上什麼都看不出來。
    //
    // 產出端的原子搶名已經讓「並行覆寫」不會發生；這一道是縱深防禦，
    // 對付的是產出端之外的任何改動。
    if (verified.sha256) {
        let actual;
        try {
            actual = crypto.createHash('sha256').update(fs.readFileSync(resolved)).digest('hex');
        } catch (error) {
            log.error('Failed to hash artifact before delivery', error);
            return res.status(500).json(publicResponse({ ok: false, ...publicMessage('檔案讀取失敗，無法確認內容完整性。') }));
        }
        if (actual !== verified.sha256) {
            log.error('Artifact bytes do not match the issued token', {
                file: path.basename(resolved), expected: verified.sha256, actual,
            });
            return res.status(409).json(publicResponse({
                ok: false,
                ...publicMessage('檔案內容與產出當下的紀錄不一致，已停止下載。'
                    + '請重新產生檔案；若重複發生請聯繫系統管理員稽核報告帳本。'),
            }));
        }
    }

    const filename = path.basename(resolved);
    res.setHeader('Content-Type', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
    res.setHeader('Content-Disposition', contentDispositionFor(filename));
    return fs.createReadStream(resolved).pipe(res);
}

export default withApiErrors(handler);
