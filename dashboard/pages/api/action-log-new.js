import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// pages/api/action-log.js - 操作紀錄 API
import { getUserFromRequest } from '../../lib/auth';
import { logAction, queryActionLog, ActionTypes } from '../../lib/actionLogger';
import { ActionLogQuerySchema, ActionLogBodySchema } from '../../schemas/ApiSchemas';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/action-log');

async function handler(req, res) {
    if (req.method === 'GET') {
        // 查詢操作紀錄 (需登入)
        const user = getUserFromRequest(req);
        if (!user) {
            return res.status(401).json(publicResponse({ ...publicMessage('未授權') }));
        }

        try {
            const parsedQuery = ActionLogQuerySchema.safeParse(req.query);
            if (!parsedQuery.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('Invalid query parameters') }));
            }
            const { userId, action, startDate, endDate, limit } = parsedQuery.data;

            const logs = queryActionLog({
                userId,
                action,
                startDate,
                endDate,
                limit: limit ?? 100,  // zod 已數值化並設上限
            });

            return res.status(200).json(publicResponse({
                success: true,
                logs,
                total: logs.length,
            }));
        } catch (error) {
            log.error('Query action log error', error);
            return res.status(500).json(publicResponse({ ...internalError(error) }));
        }

    } else if (req.method === 'POST') {
        // 記錄操作 (需登入)
        const user = getUserFromRequest(req);
        if (!user) {
            return res.status(401).json(publicResponse({ ...publicMessage('未授權') }));
        }

        try {
            const parsed = ActionLogBodySchema.safeParse(req.body);
            if (!parsed.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('Invalid request body') }));
            }
            const { action, target, details } = parsed.data;

            if (!action || !target) {
                return res.status(400).json(publicResponse({ ...publicMessage('缺少必要參數') }));
            }

            const clientIp = req.headers['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown';

            const entry = logAction({
                user,
                action,
                target,
                details: details || {},
                ipAddress: clientIp,
            });

            return res.status(200).json(publicResponse({
                success: true,
                entry,
            }));
        } catch (error) {
            log.error('Log action error', error);
            return res.status(500).json(publicResponse({ ...internalError(error) }));
        }

    } else {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }
}

export default withApiErrors(handler);
