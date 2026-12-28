// lib/userMessages.js — 畫面上的錯誤訊息只用「寫給使用者看的文字」。
// 例外物件（err.message 等）可能帶有系統內部細節，一律不直接顯示；
// 未標明型別的 error 欄位不能視為公開訊息。
import { ERROR_MESSAGES, isBusinessErrorPayload } from './publicErrors';
export const NETWORK_ERROR_MESSAGE = '連線失敗或伺服器暫時無法回應，請稍後再試。';

export function serverErrorMessage(data, fallback) {
    if (isBusinessErrorPayload(data)) return data.error;
    if (data?.errorType === 'public' && Object.hasOwn(ERROR_MESSAGES, data.errorCode)) {
        return ERROR_MESSAGES[data.errorCode];
    }
    return fallback;
}
