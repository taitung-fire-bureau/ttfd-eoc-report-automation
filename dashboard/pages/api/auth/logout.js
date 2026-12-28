import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../../lib/apiErrors';
// pages/api/auth/logout.js - 登出 API
import { getUserFromRequest } from '../../../lib/auth';
import { logAction, ActionTypes } from '../../../lib/actionLogger';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/auth/logout');

async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }

    try {
        // 取得當前使用者 (如有)
        const user = getUserFromRequest(req);

        if (user) {
            // 記錄登出動作
            const clientIp = req.headers['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown';
            logAction({
                user,
                action: ActionTypes.LOGOUT,
                target: '系統登出',
                details: {},
                ipAddress: clientIp,
            });
        }

        // 清除 Cookie
        res.setHeader('Set-Cookie', 'token=; Path=/; HttpOnly; Max-Age=0; SameSite=Strict');

        return res.status(200).json(publicResponse({
            success: true,
            message: '已登出',
        }));
    } catch (error) {
        log.error('Logout error', error);
        return res.status(500).json(publicResponse({
            success: false,
            ...publicMessage('伺服器暫時無法完成操作，請稍後再試。')
        }));
    }
}

export default withApiErrors(handler);
