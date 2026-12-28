import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../../lib/apiErrors';
// pages/api/auth/login.js - 登入 API
import fs from 'fs';
import path from 'path';
import { verifyPassword, generateToken } from '../../../lib/auth';
import { logAction, ActionTypes } from '../../../lib/actionLogger';
import { LoginBodySchema } from '../../../schemas/ApiSchemas';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/auth/login');

const USERS_PATH = path.join(process.cwd(), 'data', 'users.json');

// 讀取使用者資料
function getUsers() {
    if (!fs.existsSync(USERS_PATH)) {
        return [];
    }
    return JSON.parse(fs.readFileSync(USERS_PATH, 'utf-8'));
}

async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }

    // R2：以 zod 驗證輸入（型別 + 長度上限），取代原本的 truthy 檢查。
    const parsed = LoginBodySchema.safeParse(req.body);
    if (!parsed.success) {
        return res.status(400).json(publicResponse({
            success: false,
            ...publicMessage('請輸入有效的帳號和密碼')
        }));
    }
    const { username, password } = parsed.data;

    try {
        const users = getUsers();
        const user = users.find(u => u.username === username && u.active !== false);

        if (!user) {
            return res.status(401).json(publicResponse({
                success: false,
                ...publicMessage('帳號或密碼錯誤')
            }));
        }

        // 密碼驗證一律走 bcrypt（P0-2：移除明文預設密碼後門；種子帳號的 hash 已對應
        // 部署時建立的雜湊，不提供預設密碼）。
        const isValid = await verifyPassword(password, user.password);

        if (!isValid) {
            return res.status(401).json(publicResponse({
                success: false,
                ...publicMessage('帳號或密碼錯誤')
            }));
        }

        // 產生 Token
        const tokenPayload = {
            id: user.id,
            username: user.username,
            displayName: user.displayName,
            role: user.role,
        };
        const token = generateToken(tokenPayload);

        // 記錄登入動作
        const clientIp = req.headers['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown';
        logAction({
            user: tokenPayload,
            action: ActionTypes.LOGIN,
            target: '系統登入',
            details: { method: 'password' },
            ipAddress: clientIp,
        });

        // 設定 Cookie
        res.setHeader('Set-Cookie', `token=${token}; Path=/; HttpOnly; Max-Age=86400; SameSite=Strict`);

        return res.status(200).json(publicResponse({
            success: true,
            user: tokenPayload,
        }));
    } catch (error) {
        log.error('Login error', error);
        return res.status(500).json(publicResponse({
            success: false,
            ...publicMessage('伺服器暫時無法完成登入，請稍後再試。')
        }));
    }
}

export default withApiErrors(handler);
