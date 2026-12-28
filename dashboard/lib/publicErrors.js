// 對外錯誤有明確型別；內部例外只能依代碼取得固定文案。
export const ERROR_MESSAGES = Object.freeze({
    INTERNAL_ERROR: '系統暫時無法完成操作，請稍後再試或聯絡系統管理員。',
    PYTHON_CONFIGURATION_ERROR: 'Python 設定無效，請聯絡系統管理員。',
    PIPELINE_FAILED: '產報程序未能完成，請稍後再試或聯絡系統管理員。',
    PIPELINE_START_FAILED: '產報程序無法啟動，請聯絡系統管理員。',
    PIPELINE_NO_RESULT: '工作流沒有回傳結果，請稍後重試。',
    PIPELINE_NO_DRAFT: '工作流未產生報告草稿，請檢查資料後重試。',
    FORMAT_GATE_FAILED: '報告格式檢查未通過，流程在產生草稿前停止。',
    AI_DRAFT_FAILED: 'AI 草擬未能產生報告內容，請稍後重試。',
    SOURCE_UNAVAILABLE: '資料來源暫時無法使用，請稍後再試。',
});

export function publicError(errorCode = 'INTERNAL_ERROR') {
    const code = Object.hasOwn(ERROR_MESSAGES, errorCode) ? errorCode : 'INTERNAL_ERROR';
    return { errorType: 'public', errorCode: code, error: ERROR_MESSAGES[code] };
}

// 只供程式明確撰寫的業務說明使用，不接受例外原文或子程序輸出。
export function publicMessage(message) {
    return { errorType: 'business', errorCode: 'REQUEST_REJECTED', error: message };
}

export function isBusinessErrorPayload(data) {
    return data?.errorType === 'business'
        && ['REQUEST_REJECTED', 'VALIDATION_ERROR'].includes(data.errorCode)
        && typeof data.error === 'string' && data.error.length > 0;
}

export function publicPayloadError(data) {
    if (isBusinessErrorPayload(data)) {
        return { errorType: 'business', errorCode: data.errorCode, error: data.error };
    }
    return publicError(data?.errorCode);
}

export function safeFailureReason(value, metadata = {}) {
    const codes = ['PIPELINE_FAILED', 'PIPELINE_START_FAILED', 'PIPELINE_NO_RESULT',
        'PIPELINE_NO_DRAFT', 'FORMAT_GATE_FAILED', 'AI_DRAFT_FAILED'];
    let code = codes.find((candidate) => typeof value === 'string' && value.startsWith(`[${candidate}]`));
    if (!code) code = metadata.stoppedAt === 'format_gate' ? 'FORMAT_GATE_FAILED'
        : metadata.stoppedAt === 'a5' ? 'AI_DRAFT_FAILED' : 'PIPELINE_FAILED';
    return `[${code}] ${ERROR_MESSAGES[code]}`;
}

// runtime 錯誤等舊診斷欄位只輸出「[代碼] 固定說明」：代碼須為已知代碼，文字一律取自常數表，不回傳儲存的原文。
export function safeRuntimeError(value) {
    const code = Object.keys(ERROR_MESSAGES).find((candidate) => typeof value === 'string' && value.startsWith(`[${candidate}]`));
    const { errorCode, error } = publicError(code);
    return `[${errorCode}] ${error}`;
}

export class UserFacingError extends Error {
    constructor(message) {
        super(message);
        this.name = 'UserFacingError';
        this.code = 'VALIDATION_ERROR';
    }
}
