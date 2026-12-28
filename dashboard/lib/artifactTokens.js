// lib/artifactTokens.js — 檔案交付憑證（階段 6 code review H-05）
//
// ## 問題
//
// `/api/board/download?path=...` 只擋了路徑穿越（`..`），卻沒擋「同一個報告根目錄
// 內的越權讀取」：任何有 editor 權限的人只要知道或猜到檔名，就能下載別人的
// reviewer 流程產出的正式 DOCX。也就是**產出權限收緊了，交付權限還是寬的**。
// 而且 render 完成後、發布稽核寫入失敗時，檔案已經落在硬碟上，仍可被這條路徑取走。
//
// ## 修法
//
// 下載端點不再接受任意伺服器路徑，只接受一張**由產出端簽發的憑證**。
// 憑證是 `payload.signature` 的 base64url 字串，簽章用 `JWT_SECRET`（HMAC-SHA256）。
//
// 這樣有三個直接效果：
//   1. 沒有經過合法產出流程的檔案，拿不到憑證 → 下載不到（不必維護白名單）。
//   2. 發布稽核失敗時不簽發憑證 → 已落地的檔案交付不出去。
//   3. 憑證裡寫明 `kind`（official / draft），下載端可以對正式公文要求發布權限、
//      對草稿要求較低權限，兩者不會混用同一道門。
//
// 刻意用簽章而不是伺服器端的 registry：registry 要嘛存記憶體（重啟就掉、多實例
// 不共用），要嘛再開一張表。簽章是無狀態的，且「誰簽的、簽了什麼」都在字串裡。

import crypto from 'crypto';

import { resolveSigningKey } from './signingKey';

export const ARTIFACT_KINDS = new Set(['official', 'draft']);

// 交付憑證只用於「剛產好、現在要下載」，給 10 分鐘足夠且能限制被轉貼的窗口。
const DEFAULT_TTL_MS = 10 * 60 * 1000;

// 簽章金鑰與登入 token 同源（JWT_SECRET），規則見 lib/signingKey.js。

function b64url(buffer) {
    return Buffer.from(buffer).toString('base64')
        .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function fromB64url(text) {
    const padded = String(text).replace(/-/g, '+').replace(/_/g, '/');
    return Buffer.from(padded + '='.repeat((4 - (padded.length % 4)) % 4), 'base64');
}

function sign(payloadB64) {
    return b64url(crypto.createHmac('sha256', resolveSigningKey()).update(payloadB64).digest());
}

/**
 * 簽發一張檔案交付憑證。
 *
 * @param {object} args
 * @param {string} args.filePath 伺服器上的絕對路徑
 * @param {'official'|'draft'} args.kind 正式公文還是未核可草稿
 * @param {string} [args.runId]   對應的報告 run_id（正式公文必填，供稽核回查）
 * @param {string} [args.sha256]  檔案內容雜湊（有就寫進憑證，下載時可再核對）
 * @param {number} [args.ttlMs]
 */
export function issueArtifactToken({ filePath, kind, runId = null, sha256 = null, ttlMs = DEFAULT_TTL_MS }) {
    if (!filePath || typeof filePath !== 'string') {
        throw new Error('filePath is required');
    }
    if (!ARTIFACT_KINDS.has(kind)) {
        throw new Error(`unknown artifact kind: ${kind}`);
    }
    const payload = { p: filePath, k: kind, r: runId, h: sha256, exp: Date.now() + ttlMs };
    const payloadB64 = b64url(JSON.stringify(payload));
    return `${payloadB64}.${sign(payloadB64)}`;
}

/**
 * 驗證憑證。任何一步不成立都回 `{ ok: false, error }`，不回部分結果。
 */
export function verifyArtifactToken(token) {
    if (typeof token !== 'string' || !token.includes('.')) {
        return { ok: false, error: '下載憑證格式不正確。' };
    }
    const index = token.lastIndexOf('.');
    const payloadB64 = token.slice(0, index);
    const signature = token.slice(index + 1);
    if (!payloadB64 || !signature) {
        return { ok: false, error: '下載憑證格式不正確。' };
    }

    const expected = sign(payloadB64);
    // 定長比較：避免用 === 比字串時的時間差被拿來逐字元試簽章。
    const a = Buffer.from(signature);
    const b = Buffer.from(expected);
    if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
        return { ok: false, error: '下載憑證簽章無效。' };
    }

    let payload;
    try {
        payload = JSON.parse(fromB64url(payloadB64).toString('utf-8'));
    } catch (error) {
        return { ok: false, error: '下載憑證內容無法解讀。' };
    }
    if (!payload || typeof payload !== 'object') {
        return { ok: false, error: '下載憑證內容無法解讀。' };
    }
    if (typeof payload.exp !== 'number' || Date.now() > payload.exp) {
        return { ok: false, error: '下載憑證已逾期，請重新產生檔案。' };
    }
    if (typeof payload.p !== 'string' || !payload.p) {
        return { ok: false, error: '下載憑證缺少檔案位置。' };
    }
    if (!ARTIFACT_KINDS.has(payload.k)) {
        return { ok: false, error: '下載憑證的檔案類別無效。' };
    }

    return {
        ok: true,
        filePath: payload.p,
        kind: payload.k,
        runId: payload.r || null,
        sha256: payload.h || null,
    };
}
