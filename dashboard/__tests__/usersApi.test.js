/**
 * /api/users 權限測試（API 權限稽核 2026-05-25）。
 * 使用者管理是權限模型的「皇冠珠寶」——鎖住「僅 admin 可存取」，非 admin 一律 403。
 */
import handler from '../pages/api/users';
import { getUserFromRequest } from '../lib/auth';

jest.mock('fs', () => ({
    existsSync: jest.fn(() => true),
    readFileSync: jest.fn(() => '[]'),
    writeFileSync: jest.fn(),
    mkdirSync: jest.fn(),
}));
jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), hashPassword: jest.fn() }));
jest.mock('../lib/actionLogger', () => ({ logAction: jest.fn(), ActionTypes: {} }));

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

function mockReq(method) {
    return { method, headers: {}, socket: { remoteAddress: '127.0.0.1' } };
}

describe('/api/users — 僅 admin 可存取', () => {
    beforeEach(() => jest.clearAllMocks());

    test('未登入 → 403', async () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();
        await handler(mockReq('GET'), res);
        expect(res.status).toHaveBeenCalledWith(403);
    });

    test('editor → 403', async () => {
        getUserFromRequest.mockReturnValue({ username: 'e', role: 'editor' });
        const res = mockRes();
        await handler(mockReq('GET'), res);
        expect(res.status).toHaveBeenCalledWith(403);
    });

    test('reviewer → 403', async () => {
        getUserFromRequest.mockReturnValue({ username: 'r', role: 'reviewer' });
        const res = mockRes();
        await handler(mockReq('GET'), res);
        expect(res.status).toHaveBeenCalledWith(403);
    });

    test('admin → 通過權限門（GET 回 200）', async () => {
        getUserFromRequest.mockReturnValue({ username: 'a', role: 'admin' });
        const res = mockRes();
        await handler(mockReq('GET'), res);
        expect(res.status).toHaveBeenCalledWith(200);
    });
});
