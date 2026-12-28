// lib/auth.js - JWT 驗證與密碼處理工具
import bcrypt from 'bcryptjs';
import jwt from 'jsonwebtoken';
import { resolveSigningKey } from './signingKey';

const JWT_EXPIRES_IN = '24h';

// 簽章金鑰來源（含正式環境 fail-fast、開發環境臨時隨機金鑰）見 lib/signingKey.js。

/**
 * 密碼雜湊
 * @param {string} password - 明文密碼
 * @returns {Promise<string>} - bcrypt 雜湊值
 */
export async function hashPassword(password) {
    const salt = await bcrypt.genSalt(10);
    return bcrypt.hash(password, salt);
}

/**
 * 驗證密碼
 * @param {string} password - 明文密碼
 * @param {string} hash - bcrypt 雜湊值
 * @returns {Promise<boolean>}
 */
export async function verifyPassword(password, hash) {
    return bcrypt.compare(password, hash);
}

/**
 * 產生 JWT Token
 * @param {object} payload - Token 內容
 * @returns {string} - JWT Token
 */
export function generateToken(payload) {
    return jwt.sign(payload, resolveSigningKey(), { expiresIn: JWT_EXPIRES_IN });
}

/**
 * 驗證 JWT Token
 * @param {string} token - JWT Token
 * @returns {object|null} - 解碼後的 payload 或 null
 */
export function verifyToken(token) {
    try {
        return jwt.verify(token, resolveSigningKey());
    } catch (error) {
        return null;
    }
}

/**
 * 從 Request 取得 Token
 * @param {object} req - Next.js Request
 * @returns {string|null}
 */
export function getTokenFromRequest(req) {
    // 優先從 Authorization header 取得
    const authHeader = req.headers.authorization;
    if (authHeader && authHeader.startsWith('Bearer ')) {
        return authHeader.substring(7);
    }

    // 其次從 Cookie 取得
    const cookies = req.cookies;
    if (cookies && cookies.token) {
        return cookies.token;
    }

    return null;
}

/**
 * 從 Request 取得當前使用者
 * @param {object} req - Next.js Request
 * @returns {object|null} - 使用者資訊或 null
 */
export function getUserFromRequest(req) {
    const token = getTokenFromRequest(req);
    if (!token) return null;

    const payload = verifyToken(token);
    return payload;
}

export function hasRole(user, allowedRoles = []) {
    if (!user || !user.role) return false;
    return allowedRoles.includes(user.role);
}

export function canCreateHitlSession(user) {
    return hasRole(user, ['admin', 'reviewer', 'editor']);
}

export function canResolveHitlSession(user) {
    return hasRole(user, ['admin', 'reviewer']);
}

/**
 * 發布權限（階段 6）：把已核可的報告輸出成正式格式文件（範本 A DOCX）。
 *
 * 為什麼要與 `canCreateHitlSession` 分開：階段 6 驗收查出 `/api/report-docx` 用的是
 * `canCreateHitlSession`（含 **editor**），也就是「發布權限比核可權限還寬」——
 * 一個不能核可報告的人，可以把未核可的 AI 草稿匯出成正式格式的公文。
 *
 * 現行政策與核可權限同集合（admin / reviewer）。刻意獨立成一個函式而非直接沿用
 * `canResolveHitlSession`：這兩者是不同的業務動作，未來若要把「發布」再收緊到
 * 只有 admin，改這裡一處即可，不會誤動核可權限。
 */
export function canPublishReport(user) {
    return hasRole(user, ['admin', 'reviewer']);
}

export function canViewHitlSessionList(user) {
    return hasRole(user, ['admin', 'reviewer']);
}

export function canViewHitlSessionDetail(user, session) {
    if (hasRole(user, ['admin', 'reviewer'])) return true;
    return session?.createdBy?.id === user?.id;
}
