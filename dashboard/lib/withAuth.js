// lib/withAuth.js - API 認證中介層
import { getUserFromRequest } from './auth';

/**
 * API 認證中介層 (Higher Order Function)
 * @param {Function} handler - API handler
 * @param {object} options - 選項
 * @param {string[]} options.roles - 允許的角色 (空陣列 = 任意已登入使用者)
 * @returns {Function} - 包裝後的 handler
 */
export function withAuth(handler, options = {}) {
    const { roles = [] } = options;

    return async (req, res) => {
        const user = getUserFromRequest(req);

        if (!user) {
            return res.status(401).json({
                error: '未授權',
                message: '請先登入',
            });
        }

        // 檢查角色權限
        if (roles.length > 0 && !roles.includes(user.role)) {
            return res.status(403).json({
                error: '權限不足',
                message: `需要 ${roles.join(' 或 ')} 權限`,
            });
        }

        // 將使用者資訊附加到 request
        req.user = user;

        return handler(req, res);
    };
}

/**
 * 僅限管理員存取
 */
export function withAdmin(handler) {
    return withAuth(handler, { roles: ['admin'] });
}

/**
 * 僅限編輯者或管理員存取
 */
export function withEditor(handler) {
    return withAuth(handler, { roles: ['admin', 'editor'] });
}

/**
 * 僅限審核者或管理員存取
 */
export function withReviewer(handler) {
    return withAuth(handler, { roles: ['admin', 'reviewer'] });
}
