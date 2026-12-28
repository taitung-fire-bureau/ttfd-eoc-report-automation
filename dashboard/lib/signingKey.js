// lib/signingKey.js — 登入 token（JWT）與檔案交付憑證共用的 HMAC 簽章金鑰來源（全專案唯一一份）。
//
// - 正式環境（NODE_ENV=production）未設 JWT_SECRET → 直接丟錯（fail-fast）。
// - 開發／測試環境未設 → 警告，改用「本次行程啟動時隨機產生」的臨時金鑰。
//   原始碼裡不存在任何固定的預設金鑰，因此讀過原始碼的人也無法偽造 token；
//   代價只是重新啟動後既有登入與下載連結失效（開發環境可接受）。
// - 惰性取值（P0-2）：只在真的要簽章／驗章時才讀，避免 build 期誤觸發。

import crypto from 'crypto';

import { createLogger } from './logger';

const log = createLogger('signingKey');

let ephemeralDevelopmentKey = null;

export function resolveSigningKey() {
    const configured = process.env.JWT_SECRET;
    if (configured) return configured;
    if (process.env.NODE_ENV === 'production') {
        throw new Error('JWT_SECRET 環境變數未設定：正式環境必須設定，拒絕使用臨時簽章金鑰。');
    }
    if (!ephemeralDevelopmentKey) {
        ephemeralDevelopmentKey = crypto.randomBytes(32).toString('hex');
        log.warn('JWT_SECRET 未設定：改用本次啟動隨機產生的臨時簽章金鑰（重啟後需重新登入；正式環境務必設定）');
    }
    return ephemeralDevelopmentKey;
}
