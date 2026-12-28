// lib/publicationGate.js — 發布閘 CLI 回應的嚴格解讀（階段 6 code review M-01）
//
// ## 為什麼要一個模組來讀一個 JSON
//
// 原本 `report-docx.js` 是這樣判的：
//
//     const gate = JSON.parse(result.stdout || '{}');
//     if (!gate.ok) { ...拒絕... }
//     // 否則放行 renderer
//
// `!gate.ok` 只擋 falsy。CLI 若因 regression 或輸出污染回了 `{"ok":"false"}`
// （字串 "false" 是 truthy）、`{"ok":1}`，甚至 `{"ok":true,"publishable":false}`，
// 全都會被當成「授權成功」。這是把**協定型別錯誤**解讀成**授權**——高完整性
// 邊界上不可以這樣讀。
//
// 這裡改成正面表列：每一欄都要精確等於預期值，多一個型別不符就整個拒絕。
// 拒絕分兩種，呼叫端要能分辨：
//   - `PROTOCOL_ERROR` → CLI 講的話我聽不懂，這是**系統故障**（回 500）
//   - 其他 reasonCode   → CLI 明確說了不能發，這是**業務結果**（回 409）
//
// 分開的理由：把系統故障報成「本報尚未核可」會讓承辦人去按一個沒用的按鈕；
// 把業務拒絕報成 500 則會讓人以為是系統壞了而反覆重試。

import { publicError, publicPayloadError, isBusinessErrorPayload } from './publicErrors';
import { createLogger } from './logger';
const log = createLogger('publicationGate');
export const PROTOCOL_ERROR = 'PROTOCOL_ERROR';

const VALID_ACTIONS = new Set(['check', 'publish']);

function protocolFailure(detail) {
    log.error('Invalid publication gate response', { detail });
    return {
        ok: false,
        protocolError: true,
        reasonCode: PROTOCOL_ERROR,
        ...publicError(),
    };
}

/**
 * 嚴格解讀發布閘 CLI 的一行 JSON。
 *
 * @param {string} stdout   CLI 的原始 stdout
 * @param {object} expected `{ runId, action }` — 我問的是哪個 run 的哪個動作
 * @returns {{ok: true, gate: object} | {ok: false, protocolError?: boolean, reasonCode: string, error: string}}
 */
export function parsePublicationGateResponse(stdout, expected = {}) {
    const { runId, action } = expected;

    let parsed;
    try {
        parsed = JSON.parse(String(stdout ?? '').trim() || 'null');
    } catch (error) {
        return protocolFailure(`stdout 不是合法 JSON（${error.message}）`);
    }
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return protocolFailure('回應不是 JSON 物件');
    }

    // 先確認「回答的是我問的那一題」。runId／action 對不上代表呼叫串接錯了，
    // 這時就算 ok:true 也不能採信——它講的是別份報告。
    if (typeof parsed.action !== 'string' || !VALID_ACTIONS.has(parsed.action)) {
        return protocolFailure(`action 欄位無效：${JSON.stringify(parsed.action)}`);
    }
    if (action !== undefined && parsed.action !== action) {
        return protocolFailure(`action 不符：預期 ${action}，實得 ${parsed.action}`);
    }
    if (typeof parsed.runId !== 'string') {
        return protocolFailure('runId 欄位缺漏或型別錯誤');
    }
    if (runId !== undefined && parsed.runId !== runId) {
        return protocolFailure(`runId 不符：預期 ${runId}，實得 ${parsed.runId}`);
    }

    // `ok` 必須是布林值本身，不接受 'true' / 1 / 任何 truthy 值。
    if (typeof parsed.ok !== 'boolean') {
        return protocolFailure(`ok 欄位必須是布林值，實得 ${JSON.stringify(parsed.ok)}`);
    }

    if (parsed.ok === false) {
        if (!isBusinessErrorPayload(parsed)) {
            log.error('Publication gate returned an internal or unclassified error', parsed);
            return { ok: false, protocolError: true,
                reasonCode: parsed.reasonCode === 'AUDIT_WRITE_FAILED' ? 'AUDIT_WRITE_FAILED' : PROTOCOL_ERROR,
                ...publicPayloadError(parsed) };
        }
        // 業務拒絕：一定要有 reasonCode，否則沒辦法對承辦人交代卡在哪。
        const reasonCode = typeof parsed.reasonCode === 'string' && parsed.reasonCode
            ? parsed.reasonCode
            : null;
        const message = typeof parsed.message === 'string' && parsed.message
            ? parsed.message
            : (typeof parsed.error === 'string' && parsed.error ? parsed.error : null);
        if (!reasonCode && !message) {
            return protocolFailure('ok:false 但沒有 reasonCode 也沒有訊息');
        }
        return {
            ok: false,
            protocolError: false,
            reasonCode: reasonCode || 'NOT_PUBLISHABLE',
            ...publicPayloadError(parsed),
        };
    }

    // ok:true 還不夠——`publishable` 必須也精確是 true。
    // （`{"ok":true,"publishable":false}` 這種自相矛盾的回應必須擋掉。）
    if (parsed.publishable !== true) {
        return protocolFailure(
            `ok:true 但 publishable 不是 true（實得 ${JSON.stringify(parsed.publishable)}）`,
        );
    }
    // 放行時一定要帶得回「核可的是哪一份內容」，否則 H-01 的綁定在 Node 這端就斷了。
    if (typeof parsed.contentSha256 !== 'string' || !parsed.contentSha256.trim()) {
        return protocolFailure('放行回應缺少 contentSha256（無法確認核可的是哪一份內容）');
    }

    return { ok: true, gate: parsed };
}
