// API zod schema 單元測試（R2 polish）。
// 重點驗證「刻意放行 → 交給 handler 領域檢查」與「型別/長度/角色 allow-list 硬性把關」兩類行為。
import { randomBytes } from 'crypto';

import {
    ReviewBodySchema,
    CreateSessionBodySchema,
    SessionsQuerySchema,
    RoleSchema,
    CreateUserBodySchema,
    UpdateUserBodySchema,
    WorkflowStartBodySchema,
    WorkflowResumeBodySchema,
    SnapshotIdQuerySchema,
    LogicCheckBodySchema,
    ActionLogQuerySchema,
    TicketsQuerySchema,
    TicketPatchBodySchema,
    AuditLogBodySchema,
} from '../schemas/ApiSchemas';

describe('ReviewBodySchema', () => {
    test('正常 payload 通過', () => {
        expect(ReviewBodySchema.safeParse({ sessionId: 's1', decision: 'approved' }).success).toBe(true);
    });

    test('空字串放行（讓 handler 回 "Missing sessionId or decision"）', () => {
        // 不在 schema 設 min(1)：空字串需通過 zod，才能落到 handler 既有檢查、維持錯誤訊息一致。
        expect(ReviewBodySchema.safeParse({ sessionId: '', decision: '' }).success).toBe(true);
    });

    test('型別混淆（sessionId 為物件）被擋', () => {
        expect(ReviewBodySchema.safeParse({ sessionId: { evil: 1 }, decision: 'approved' }).success).toBe(false);
    });

    test('超長 decision 被擋', () => {
        expect(ReviewBodySchema.safeParse({ sessionId: 's1', decision: 'x'.repeat(51) }).success).toBe(false);
    });

    test('modifiedReport 可為字串或物件', () => {
        expect(ReviewBodySchema.safeParse({ sessionId: 's1', decision: 'modified', modifiedReport: 'txt' }).success).toBe(true);
        expect(ReviewBodySchema.safeParse({ sessionId: 's1', decision: 'modified', modifiedReport: { body: 'x' } }).success).toBe(true);
    });
});

describe('CreateSessionBodySchema', () => {
    test('缺 draftReport 仍通過 zod（交給 handler 回 "Missing draftReport"）', () => {
        expect(CreateSessionBodySchema.safeParse({ runId: 'r1' }).success).toBe(true);
    });

    test('draftReport 字串/物件皆可', () => {
        expect(CreateSessionBodySchema.safeParse({ draftReport: 'text' }).success).toBe(true);
        expect(CreateSessionBodySchema.safeParse({ draftReport: { body: 'x' } }).success).toBe(true);
    });

    test('reviewType 型別錯誤被擋', () => {
        expect(CreateSessionBodySchema.safeParse({ draftReport: 'x', reviewType: 123 }).success).toBe(false);
    });
});

describe('SessionsQuerySchema', () => {
    test('limit 字串被數值化', () => {
        const parsed = SessionsQuerySchema.safeParse({ limit: '25' });
        expect(parsed.success).toBe(true);
        expect(parsed.data.limit).toBe(25);
    });

    test('空字串 limit 視為未指定', () => {
        const parsed = SessionsQuerySchema.safeParse({ limit: '' });
        expect(parsed.success).toBe(true);
        expect(parsed.data.limit).toBeUndefined();
    });

    test('limit 超過上限被擋', () => {
        expect(SessionsQuerySchema.safeParse({ limit: '99999' }).success).toBe(false);
    });

    test('陣列注入（id 為陣列）被擋', () => {
        expect(SessionsQuerySchema.safeParse({ id: ['a', 'b'] }).success).toBe(false);
    });
});

describe('WorkflowStartBodySchema', () => {
    test('缺 runId 仍通過 zod（交給 handler 回 "Missing runId"）', () => {
        expect(WorkflowStartBodySchema.safeParse({ triggerType: 'manual' }).success).toBe(true);
    });

    test('正常 payload（metadata 物件）通過', () => {
        expect(WorkflowStartBodySchema.safeParse({ runId: 'r1', metadata: { k: 'v' } }).success).toBe(true);
    });

    test('metadata 非物件（字串）被擋——避免壞 payload 進子程序', () => {
        expect(WorkflowStartBodySchema.safeParse({ runId: 'r1', metadata: 'oops' }).success).toBe(false);
    });

    test('runId 型別錯誤（陣列）被擋', () => {
        expect(WorkflowStartBodySchema.safeParse({ runId: ['r1'] }).success).toBe(false);
    });
});

describe('WorkflowResumeBodySchema', () => {
    test('缺 threadId/decision 仍通過 zod（交給 handler 回 "Missing threadId or decision"）', () => {
        expect(WorkflowResumeBodySchema.safeParse({}).success).toBe(true);
    });

    test('正常 payload 通過、modifiedReport 可為物件', () => {
        expect(WorkflowResumeBodySchema.safeParse({ threadId: 't1', decision: 'approved' }).success).toBe(true);
        expect(WorkflowResumeBodySchema.safeParse({ threadId: 't1', decision: 'modified', modifiedReport: { body: 'x' } }).success).toBe(true);
    });

    test('decision 型別錯誤被擋', () => {
        expect(WorkflowResumeBodySchema.safeParse({ threadId: 't1', decision: 42 }).success).toBe(false);
    });
});

describe('SnapshotIdQuerySchema（path traversal 防護）', () => {
    test('合法時間戳記 id 通過', () => {
        expect(SnapshotIdQuerySchema.safeParse({ id: '2026-05-23T10-30-00-000Z' }).success).toBe(true);
    });

    test('未帶 id（列表）通過', () => {
        expect(SnapshotIdQuerySchema.safeParse({}).success).toBe(true);
    });

    test.each(['../../etc/passwd', 'a/b', '..', 'a.json', 'C:\\x'])('traversal payload %s 被擋', (id) => {
        expect(SnapshotIdQuerySchema.safeParse({ id }).success).toBe(false);
    });
});

describe('LogicCheckBodySchema', () => {
    test('report 字串 + data 物件通過', () => {
        expect(LogicCheckBodySchema.safeParse({ data: { rainfall: [] }, report: '淹水' }).success).toBe(true);
    });

    test('report 為物件被擋（內部以 regex.test 比對需字串）', () => {
        expect(LogicCheckBodySchema.safeParse({ report: { body: 'x' } }).success).toBe(false);
    });
});

describe('ActionLogQuerySchema / TicketsQuerySchema', () => {
    test('limit 數值化、空字串視為未指定', () => {
        expect(ActionLogQuerySchema.safeParse({ limit: '50' }).data.limit).toBe(50);
        expect(ActionLogQuerySchema.safeParse({ limit: '' }).data.limit).toBeUndefined();
    });

    test('陣列注入被擋', () => {
        expect(ActionLogQuerySchema.safeParse({ userId: ['a', 'b'] }).success).toBe(false);
        expect(TicketsQuerySchema.safeParse({ status: ['open', 'closed'] }).success).toBe(false);
    });
});

describe('TicketPatchBodySchema', () => {
    test('缺 action_type 仍通過 zod（交給 handler / store 把關）', () => {
        expect(TicketPatchBodySchema.safeParse({}).success).toBe(true);
    });

    test('型別錯誤（action_type 為數字）被擋', () => {
        expect(TicketPatchBodySchema.safeParse({ action_type: 1 }).success).toBe(false);
    });
});

describe('RoleSchema / 使用者管理', () => {
    test.each(['admin', 'reviewer', 'editor'])('合法角色 %s 通過', (role) => {
        expect(RoleSchema.safeParse(role).success).toBe(true);
    });

    test('未知角色被擋（擋越權注入）', () => {
        expect(RoleSchema.safeParse('superadmin').success).toBe(false);
    });

    test('CreateUserBodySchema：完整 payload 通過、缺欄位被擋', () => {
        // 測試用密碼於執行期隨機產生，原始碼不留寫死的密碼。
        const ok = { username: 'u', password: randomBytes(9).toString('base64url'), displayName: 'D', role: 'editor' };
        expect(CreateUserBodySchema.safeParse(ok).success).toBe(true);
        expect(CreateUserBodySchema.safeParse({ ...ok, role: undefined }).success).toBe(false);
        expect(CreateUserBodySchema.safeParse({ ...ok, role: 'root' }).success).toBe(false);
    });

    test('UpdateUserBodySchema：id 必要、其餘選填', () => {
        expect(UpdateUserBodySchema.safeParse({ id: 'user_1' }).success).toBe(true);
        expect(UpdateUserBodySchema.safeParse({ id: 'user_1', active: false }).success).toBe(true);
        expect(UpdateUserBodySchema.safeParse({ displayName: 'no id' }).success).toBe(false);
        expect(UpdateUserBodySchema.safeParse({ id: 'user_1', role: 'root' }).success).toBe(false);
    });
});

describe('AuditLogBodySchema', () => {
    test('preserves enriched audit snapshot fields', () => {
        const parsed = AuditLogBodySchema.safeParse({
            data: { rainfall: [] },
            source: 'real',
            audit: { saved: true },
            reportSeq: 3,
            a3: { requiresHumanReview: false, warningCount: 0, riskLevel: 'LOW' },
            a2: { source: 'db', degraded: false, reason: null },
            topRainfall: [{ name: '台東', value: 42.5 }],
            topWind: [{ name: '成功', value: 18.2 }],
        });

        expect(parsed.success).toBe(true);
        expect(parsed.data).toMatchObject({
            reportSeq: 3,
            a3: { requiresHumanReview: false, warningCount: 0, riskLevel: 'LOW' },
            a2: { source: 'db', degraded: false, reason: null },
            topRainfall: [{ name: '台東', value: 42.5 }],
            topWind: [{ name: '成功', value: 18.2 }],
        });
    });

    test('accepts legacy audit-log payload without enriched fields', () => {
        const parsed = AuditLogBodySchema.safeParse({
            data: { rainfall: [], wind: [], disasters: [] },
            source: 'mock',
            audit: {},
        });

        expect(parsed.success).toBe(true);
        expect(parsed.data.reportSeq).toBeUndefined();
        expect(parsed.data.a3).toBeUndefined();
        expect(parsed.data.a2).toBeUndefined();
        expect(parsed.data.topRainfall).toBeUndefined();
        expect(parsed.data.topWind).toBeUndefined();
    });
});
