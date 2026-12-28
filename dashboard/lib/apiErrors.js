import { createLogger } from './logger';
import { publicError, publicPayloadError, safeFailureReason, safeRuntimeError, UserFacingError } from './publicErrors';

const log = createLogger('api/errors');

export function internalError(error) {
    if (error instanceof UserFacingError) {
        return { errorType: 'business', errorCode: 'VALIDATION_ERROR', error: error.message };
    }
    log.error('Request failed', error);
    return publicError(error?.code);
}

export function backendError(payload, diagnostics) {
    log.error('Backend request failed', { payload, diagnostics });
    return publicPayloadError(payload);
}

// 同樣清理歷史卷宗中的舊診斷欄位；一般資料與可公開的業務訊息保留原形狀。
export function publicResponse(payload) {
    if (Array.isArray(payload)) return payload.map(publicResponse);
    if (!payload || typeof payload !== 'object' || Object.getPrototypeOf(payload) !== Object.prototype) return payload;
    const result = {};
    for (const [key, value] of Object.entries(payload)) {
        if (['stderr', 'stderrTail', 'stack', 'traceback'].includes(key)) continue;
        if (key === 'failureReason' && value) result[key] = safeFailureReason(value, payload.metadata || payload);
        else if (['lastRuntimeError', 'last_error'].includes(key) && value) result[key] = safeRuntimeError(value);
        else result[key] = publicResponse(value);
    }
    if (typeof payload.error === 'string' && payload.error) {
        if (!payload.errorType) log.error('Unclassified response error', payload.error);
        Object.assign(result, publicPayloadError(payload));
    }
    return result;
}

// 同時接住同步 throw 與非同步 reject，包含進入 route 的 try 之前發生的設定錯誤。
export function withApiErrors(handler) {
    return function guardedHandler(req, res) {
        const fail = (error) => {
            const payload = { ok: false, success: false, ...internalError(error) };
            if (res.headersSent) {
                if (!res.writableEnded) res.end();
                return;
            }
            return res.status(error instanceof UserFacingError ? 400 : 500).json(payload);
        };
        try {
            const result = handler(req, res);
            return result && typeof result.catch === 'function' ? result.catch(fail) : result;
        } catch (error) {
            return fail(error);
        }
    };
}
