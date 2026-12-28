// hooks/useActionLog.js - 操作紀錄 Hook
import { useCallback } from 'react';
import { useAuth } from '../contexts/AuthContext';

/**
 * 操作紀錄 Hook
 * 提供統一的操作紀錄介面
 */
export function useActionLog() {
    const { user } = useAuth();

    /**
     * 記錄操作
     * @param {string} action - 動作類型
     * @param {string} target - 操作對象
     * @param {object} details - 詳細內容
     */
    const logAction = useCallback(async (action, target, details = {}) => {
        try {
            await fetch('/api/action-log', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    action,
                    target,
                    details,
                }),
            });
        } catch (error) {
            console.error('Failed to log action:', error);
        }
    }, []);

    /**
     * 記錄擷取資料動作
     */
    const logFetch = useCallback((source, count) => {
        return logAction('FETCH', `擷取${source}資料`, { source, count });
    }, [logAction]);

    /**
     * 記錄編輯動作
     */
    const logEdit = useCallback((target, changes) => {
        return logAction('EDIT', target, { changes });
    }, [logAction]);

    /**
     * 記錄審核動作
     */
    const logReview = useCallback((target, result) => {
        return logAction('REVIEW', target, { result });
    }, [logAction]);

    /**
     * 記錄發布動作
     */
    const logPublish = useCallback((target, content) => {
        return logAction('PUBLISH', target, { contentLength: content?.length });
    }, [logAction]);

    return {
        logAction,
        logFetch,
        logEdit,
        logReview,
        logPublish,
    };
}

export default useActionLog;
