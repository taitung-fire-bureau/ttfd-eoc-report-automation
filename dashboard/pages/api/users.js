import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// pages/api/users.js - 使用者管理 API
import fs from 'fs';
import path from 'path';
import { hashPassword, getUserFromRequest } from '../../lib/auth';
import { logAction, ActionTypes } from '../../lib/actionLogger';
import { CreateUserBodySchema, UpdateUserBodySchema } from '../../schemas/ApiSchemas';

const USERS_PATH = path.join(process.cwd(), 'data', 'users.json');

// 讀取使用者資料
function getUsers() {
    if (!fs.existsSync(USERS_PATH)) {
        return [];
    }
    return JSON.parse(fs.readFileSync(USERS_PATH, 'utf-8'));
}

// 寫入使用者資料
function saveUsers(users) {
    const dataDir = path.dirname(USERS_PATH);
    if (!fs.existsSync(dataDir)) {
        fs.mkdirSync(dataDir, { recursive: true });
    }
    fs.writeFileSync(USERS_PATH, JSON.stringify(users, null, 2));
}

async function handler(req, res) {
    // 檢查權限 (僅 admin)
    const currentUser = getUserFromRequest(req);
    if (!currentUser || currentUser.role !== 'admin') {
        return res.status(403).json(publicResponse({ ...publicMessage('權限不足，僅管理員可存取') }));
    }

    const clientIp = req.headers['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown';

    if (req.method === 'GET') {
        // 列出所有使用者 (不含密碼)
        try {
            const users = getUsers().map(u => ({
                id: u.id,
                username: u.username,
                displayName: u.displayName,
                role: u.role,
                createdAt: u.createdAt,
                active: u.active !== false,
            }));

            return res.status(200).json(publicResponse({
                success: true,
                users,
                total: users.length,
            }));
        } catch (error) {
            return res.status(500).json(publicResponse({ ...internalError(error) }));
        }

    } else if (req.method === 'POST') {
        // 新增使用者
        try {
            // R2：zod 驗證型別 + 長度 + 角色 allow-list（取代 truthy 檢查；擋未知角色注入）。
            const parsed = CreateUserBodySchema.safeParse(req.body);
            if (!parsed.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('缺少必要參數或格式錯誤（角色須為 admin/reviewer/editor）') }));
            }
            const { username, password, displayName, role } = parsed.data;

            const users = getUsers();

            // 檢查帳號是否已存在
            if (users.find(u => u.username === username)) {
                return res.status(400).json(publicResponse({ ...publicMessage('帳號已存在') }));
            }

            const hashedPassword = await hashPassword(password);
            const newUser = {
                id: `user_${Date.now()}`,
                username,
                password: hashedPassword,
                displayName,
                role,
                createdAt: new Date().toISOString(),
                active: true,
            };

            users.push(newUser);
            saveUsers(users);

            // 記錄操作
            logAction({
                user: currentUser,
                action: ActionTypes.CREATE_USER,
                target: `新增使用者：${displayName}`,
                details: { username, role },
                ipAddress: clientIp,
            });

            return res.status(200).json(publicResponse({
                success: true,
                user: {
                    id: newUser.id,
                    username: newUser.username,
                    displayName: newUser.displayName,
                    role: newUser.role,
                },
            }));
        } catch (error) {
            return res.status(500).json(publicResponse({ ...internalError(error) }));
        }

    } else if (req.method === 'PUT') {
        // 更新使用者
        try {
            // R2：zod 驗證；id 必要、其餘選填（沿用「有值才更新」語意），role 限 allow-list。
            const parsed = UpdateUserBodySchema.safeParse(req.body);
            if (!parsed.success) {
                return res.status(400).json(publicResponse({ ...publicMessage('缺少使用者 ID 或格式錯誤（角色須為 admin/reviewer/editor）') }));
            }
            const { id, displayName, role, password, active } = parsed.data;

            const users = getUsers();
            const userIndex = users.findIndex(u => u.id === id);

            if (userIndex === -1) {
                return res.status(404).json(publicResponse({ ...publicMessage('使用者不存在') }));
            }

            // 更新資料
            if (displayName) users[userIndex].displayName = displayName;
            if (role) users[userIndex].role = role;
            if (active !== undefined) users[userIndex].active = active;
            if (password) {
                users[userIndex].password = await hashPassword(password);
            }

            saveUsers(users);

            // 記錄操作
            logAction({
                user: currentUser,
                action: ActionTypes.UPDATE_USER,
                target: `更新使用者：${users[userIndex].displayName}`,
                details: { id, changes: { displayName, role, active, passwordChanged: !!password } },
                ipAddress: clientIp,
            });

            return res.status(200).json(publicResponse({
                success: true,
                user: {
                    id: users[userIndex].id,
                    username: users[userIndex].username,
                    displayName: users[userIndex].displayName,
                    role: users[userIndex].role,
                    active: users[userIndex].active,
                },
            }));
        } catch (error) {
            return res.status(500).json(publicResponse({ ...internalError(error) }));
        }

    } else {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }
}

export default withApiErrors(handler);
