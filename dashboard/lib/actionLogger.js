// lib/actionLogger.js - 操作紀錄工具
import fs from 'fs';
import path from 'path';
import { atomicWriteFileSync } from './atomicWrite';

const ACTION_LOG_PATH = path.join(process.cwd(), 'data', 'action-log.json');

// 動作類型常數
export const ActionTypes = {
    LOGIN: 'LOGIN',
    LOGOUT: 'LOGOUT',
    FETCH: 'FETCH',
    EDIT: 'EDIT',
    REVIEW: 'REVIEW',
    PUBLISH: 'PUBLISH',
    CREATE_USER: 'CREATE_USER',
    UPDATE_USER: 'UPDATE_USER',
    DELETE_USER: 'DELETE_USER',
};

/**
 * 確保 data 目錄與 log 檔案存在
 */
function ensureLogFile() {
    const dataDir = path.dirname(ACTION_LOG_PATH);
    if (!fs.existsSync(dataDir)) {
        fs.mkdirSync(dataDir, { recursive: true });
    }
    if (!fs.existsSync(ACTION_LOG_PATH)) {
        fs.writeFileSync(ACTION_LOG_PATH, JSON.stringify([], null, 2));
    }
}

/**
 * 讀取操作紀錄
 * @returns {Array}
 */
export function readActionLog() {
    ensureLogFile();
    const data = fs.readFileSync(ACTION_LOG_PATH, 'utf-8');
    return JSON.parse(data);
}

/**
 * 寫入操作紀錄
 * @param {Array} logs
 */
export function writeActionLog(logs) {
    ensureLogFile();
    atomicWriteFileSync(ACTION_LOG_PATH, JSON.stringify(logs, null, 2));
}

/**
 * 記錄操作
 * @param {object} options
 * @param {object} options.user - 操作者資訊 { id, username, displayName, role }
 * @param {string} options.action - 動作類型 (使用 ActionTypes)
 * @param {string} options.target - 操作對象描述
 * @param {object} options.details - 詳細內容
 * @param {string} options.ipAddress - 來源 IP
 * @returns {object} - 新增的紀錄
 */
export function logAction({ user, action, target, details = {}, ipAddress = 'unknown' }) {
    const logs = readActionLog();

    const newEntry = {
        id: Date.now().toString(),
        userId: user?.id || 'anonymous',
        username: user?.username || 'anonymous',
        displayName: user?.displayName || '匿名',
        role: user?.role || 'unknown',
        action,
        target,
        details,
        timestamp: new Date().toISOString(),
        ipAddress,
    };

    logs.unshift(newEntry);

    // 保留最近 500 筆
    if (logs.length > 500) {
        logs.length = 500;
    }

    writeActionLog(logs);

    return newEntry;
}

/**
 * 查詢操作紀錄
 * @param {object} filters - 篩選條件
 * @param {string} filters.userId - 使用者 ID
 * @param {string} filters.action - 動作類型
 * @param {string} filters.startDate - 開始日期 (ISO)
 * @param {string} filters.endDate - 結束日期 (ISO)
 * @param {number} filters.limit - 筆數限制
 * @returns {Array}
 */
export function queryActionLog(filters = {}) {
    let logs = readActionLog();

    if (filters.userId) {
        logs = logs.filter(log => log.userId === filters.userId);
    }

    if (filters.action) {
        logs = logs.filter(log => log.action === filters.action);
    }

    if (filters.startDate) {
        const start = new Date(filters.startDate);
        logs = logs.filter(log => new Date(log.timestamp) >= start);
    }

    if (filters.endDate) {
        const end = new Date(filters.endDate);
        logs = logs.filter(log => new Date(log.timestamp) <= end);
    }

    if (filters.limit) {
        logs = logs.slice(0, filters.limit);
    }

    return logs;
}
