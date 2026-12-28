import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../../lib/apiErrors';
// pages/api/auth/me.js - 取得當前使用者資訊
import { getUserFromRequest } from '../../../lib/auth';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/auth/me');

async function handler(req, res) {
    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }

    try {
        const user = getUserFromRequest(req);

        // 「whoami」語意：未登入回 200 + user:null（而非 401）。
        // 這支是 AuthContext 掛載時的探測，未登入屬正常狀態、非錯誤；回 401 會在瀏覽器
        // console 留下假性錯誤雜訊。AuthContext 既有邏輯 `setUser(data.user)` 對 null 行為不變。
        if (!user) {
            return res.status(200).json(publicResponse({
                success: true,
                authenticated: false,
                user: null,
            }));
        }

        return res.status(200).json(publicResponse({
            success: true,
            authenticated: true,
            user: {
                id: user.id,
                username: user.username,
                displayName: user.displayName,
                role: user.role,
            },
        }));
    } catch (error) {
        log.error('Get user error', error);
        return res.status(500).json(publicResponse({
            success: false,
            ...publicMessage('伺服器暫時無法完成操作，請稍後再試。')
        }));
    }
}

export default withApiErrors(handler);
