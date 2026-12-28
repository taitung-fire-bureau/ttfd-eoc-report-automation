// API request body 驗證 schema（R2，zod）。
// 用既有的 zod（dashboard 已相依）對 API 輸入做宣告式驗證，取代散落的手動 if 檢查。
// 涵蓋 login + HITL review / sessions（POST body）。
import { z } from 'zod';

export const LoginBodySchema = z.object({
    username: z.string().min(1).max(100),
    password: z.string().min(1).max(200),
});

// 系統角色 allow-list（對齊 UsersTab 下拉與 users.json seed）。
// 原本 role 直收任意字串——以 enum 限定已知角色，擋掉拼錯 / 越權注入未知角色。
export const RoleSchema = z.enum(['admin', 'reviewer', 'editor']);

// /api/users POST（新增使用者，admin only）。原 truthy 檢查 → zod 型別+長度+角色 allow-list。
export const CreateUserBodySchema = z.object({
    username: z.string().min(1).max(100),
    password: z.string().min(1).max(200),
    displayName: z.string().min(1).max(100),
    role: RoleSchema,
}).passthrough();

// /api/users PUT（更新使用者）。id 必要；其餘欄位選填，沿用 handler「有值才更新」語意。
export const UpdateUserBodySchema = z.object({
    id: z.string().min(1).max(200),
    displayName: z.string().min(1).max(100).optional(),
    role: RoleSchema.optional(),
    password: z.string().min(1).max(200).optional(),
    active: z.boolean().optional(),
}).passthrough();

// 報告本文：可為純文字，或帶 body 欄位的結構化物件。
const reportPayload = z.union([z.string().max(200000), z.record(z.string(), z.any())]);

// /api/hitl/review POST。zod 在此負責「型別 + 長度上限」這層硬性把關
// （擋掉型別混淆攻擊與超大 payload）。decision 是否合法、modified 是否帶內容
// 等「領域規則」仍留在 handler——它們依賴 session.reviewType，且測試對其錯誤訊息有斷言。
// 注意：sessionId / decision 不在此設 min(1)，空字串會放行給 handler 既有的
// 「Missing sessionId or decision」檢查，維持回應一致。
export const ReviewBodySchema = z.object({
    sessionId: z.string().max(200),
    decision: z.string().max(50),
    notes: z.string().max(5000).nullish(),
    modifiedReport: reportPayload.nullish(),
    replacementRunId: z.string().max(200).nullish(),
}).passthrough();

// /api/workflow/start POST。會 spawn Python runtime——嚴格確保 metadata 為物件，
// 避免壞型別 payload 進子程序。runId 必要性仍交給 handler 既有 truthy 檢查（維持 "Missing runId"）。
export const WorkflowStartBodySchema = z.object({
    runId: z.string().max(200).nullish(),
    triggerType: z.string().max(50).nullish(),
    sessionId: z.string().max(200).nullish(),
    metadata: z.record(z.string(), z.any()).nullish(),
}).passthrough();

// /api/workflow/resume POST。threadId/decision 必要性交給 handler（維持 "Missing threadId or decision"）。
export const WorkflowResumeBodySchema = z.object({
    threadId: z.string().max(200).nullish(),
    sessionId: z.string().max(200).nullish(),
    decision: z.string().max(50).nullish(),
    // 階段 6：本端點改與 /api/hitl/review 共用守門，需要 notes 才能判「要求修正」
    // 與 override 理由是否填寫。長度上限與 ReviewBodySchema 一致。
    notes: z.string().max(5000).nullish(),
    modifiedReport: reportPayload.nullish(),
    replacementRunId: z.string().max(200).nullish(),
}).passthrough();

// /api/hitl/sessions GET query。query 值天生是字串（或重複時為陣列），
// 以 z.string() 擋掉陣列注入；limit 數值化並設上限防超大查詢。
// 空字串 limit 視為「未指定」→ handler 套預設 100，維持原行為。
export const SessionsQuerySchema = z.object({
    id: z.string().max(200).optional(),
    status: z.string().max(50).optional(),
    reviewType: z.string().max(50).optional(),
    limit: z.preprocess(
        (v) => (v === '' || v == null ? undefined : v),
        z.coerce.number().int().min(1).max(1000).optional(),
    ),
}).passthrough();

// ── 較低風險路由（log / report / snapshot / tickets）批次遷移（2026-05-23）──

// /api/snapshot POST：rawData 為任意原始資料快照；metadata 須為物件。
export const SnapshotBodySchema = z.object({
    source: z.string().max(200).nullish(),
    rawData: z.any().optional(),
    metadata: z.record(z.string(), z.any()).nullish(),
}).passthrough();

// /api/snapshot GET query：id 會拼進檔案路徑（path.join(SNAPSHOTS_DIR, id, ...)），
// 以白名單 pattern 擋 path traversal（../、絕對路徑、分隔符）。snapshot id 為時間戳記，
// 只含英數與 dash。未帶 id → 列表，故 optional。
export const SnapshotIdQuerySchema = z.object({
    id: z.string().regex(/^[A-Za-z0-9_-]+$/, 'invalid snapshot id').max(120).optional(),
    // source 會經 normalizeSource 白名單（real/mock/other）再拼路徑；此處僅限長度與字元集。
    source: z.string().regex(/^[A-Za-z0-9_-]+$/, 'invalid source').max(20).optional(),
}).passthrough();

// /api/audit-log POST：data 任意、audit 物件。
export const AuditLogBodySchema = z.object({
    data: z.any().optional(),
    source: z.string().max(200).nullish(),
    audit: z.record(z.string(), z.any()).nullish(),
    reportSeq: z.coerce.number().int().min(1).max(9999).nullish(),
    a3: z.object({
        requiresHumanReview: z.boolean().nullish(),
        warningCount: z.coerce.number().int().min(0).nullish(),
        riskLevel: z.string().max(100).nullish(),
    }).partial().nullish(),
    a2: z.object({
        source: z.string().max(100).nullish(),
        degraded: z.boolean().nullish(),
        reason: z.string().max(1000).nullish(),
    }).partial().nullish(),
    topRainfall: z.array(z.object({
        name: z.string().max(200).nullish(),
        value: z.number().nullish(),
    }).partial()).max(10).nullish(),
    topWind: z.array(z.object({
        name: z.string().max(200).nullish(),
        value: z.number().nullish(),
    }).partial()).max(10).nullish(),
}).passthrough();

// /api/logic-check POST：report 須為字串（內部以 regex.test(report) 比對）；data 為物件。
export const LogicCheckBodySchema = z.object({
    data: z.record(z.string(), z.any()).nullish(),
    report: z.string().max(200000).nullish(),
}).passthrough();

// /api/generate-report POST：data 必要性交給 handler（維持 "Missing data"）。
export const GenerateReportBodySchema = z.object({
    data: z.any().optional(),
}).passthrough();

// /api/run-pipeline POST（Phase 3）：跑完整工作流（A3→A4→FormatGate→A5→AgentB）。
// 會 spawn Python 子程序，故型別把關；data 必要性交給 handler（維持 "Missing data"）。
// reportSeq 影響 degradation 早期報判定；previousDState 供跨報次 diff（皆選填）。
export const RunPipelineBodySchema = z.object({
    data: z.any().optional(),
    runId: z.string().max(200).nullish(),
    triggerType: z.string().max(50).nullish(),
    reportSeq: z.coerce.number().int().min(1).max(9999).nullish(),
    previousDState: z.record(z.string(), z.any()).nullish(),
    ollamaModel: z.string().max(100).nullish(),
    localReportModel: z.enum(['gemma3:4b', 'gemma4:12b']).optional(),
    // 階段 8 成效量測：這三個欄位決定這次產報被算成哪一類、算不算新的一次產報。
    // `source` 首頁一直都在送（`index.js` 的 `source: activeSource`），只是過去靠
    // `.passthrough()` 混過去、schema 上看不出它存在；量測開始依賴它之後就必須明列，
    // 否則下次有人整理 schema 會把一個實際有用的欄位當成殘留而刪掉。
    // `runKind` 供 CLI／排程明確指定；`retryOfRunId` 讓「重跑」不被算成新的產報。
    source: z.string().max(50).nullish(),
    runKind: z.enum(['live', 'drill', 'replay', 'unknown']).nullish(),
    retryOfRunId: z.string().max(200).nullish(),
    // 資料蒐集其實在 /api/data 就開始了，比 Python 進入點早；不傳的話
    // 「蒐集開始 → 草稿完成」會被系統性低估（階段 8 code review H-01）。
    collectionStartedAt: z.string().max(40).nullish(),
}).passthrough();

// /api/action-log-new GET query / POST body。
export const ActionLogQuerySchema = z.object({
    userId: z.string().max(200).optional(),
    action: z.string().max(100).optional(),
    startDate: z.string().max(40).optional(),
    endDate: z.string().max(40).optional(),
    limit: z.preprocess(
        (v) => (v === '' || v == null ? undefined : v),
        z.coerce.number().int().min(1).max(10000).optional(),
    ),
}).passthrough();

export const ActionLogBodySchema = z.object({
    action: z.string().max(100).nullish(),  // 必要性交給 handler（維持 "缺少必要參數"）
    target: z.string().max(500).nullish(),
    details: z.record(z.string(), z.any()).nullish(),
}).passthrough();

// /api/tickets GET query（list 過濾條件，皆字串；以 z.string() 擋陣列注入）。
export const TicketsQuerySchema = z.object({
    status: z.string().max(40).optional(),
    source: z.string().max(40).optional(),
    runId: z.string().max(200).optional(),
    classCode: z.string().max(10).optional(),
    includeCounts: z.string().max(10).optional(),
}).passthrough();

// /api/tickets/[id] PATCH body。action_type 合法值由 ticketStore（shared_constants 來源）把關，
// 不在此重複 enum 以免漂移；必要性檢查維持 handler 的 "action_type required"。
export const TicketPatchBodySchema = z.object({
    action_type: z.string().max(40).nullish(),
    actor: z.string().max(200).nullish(),
    description: z.string().max(5000).nullish(),
    evidence_before: z.any().optional(),
    evidence_after: z.any().optional(),
}).passthrough();

// /api/qa POST（教育訓練 QA 機器人，DEVLOG-034）。會 spawn Python 檢索/LLM，
// 嚴格限制 question 為 1~500 字字串，擋掉超大 payload 與型別混淆。
export const QaBodySchema = z.object({
    question: z.string().min(1).max(500),
}).passthrough();

// /api/qa-feedback POST（QA 👍/👎 回饋，T8）。只收評價與重建稽核所需欄位；
// question 由 server 端雜湊存指紋、不存全文（比照 questionAudit 紀律）。回饋只進審核佇列，不自動學習。
export const QaFeedbackBodySchema = z.object({
    collection: z.enum(['emic', 'eoc', 'auto']).optional(),
    sourceVersion: z.string().regex(/^[a-f0-9]{64}$/).optional(),
    rating: z.enum(['up', 'down']),
    question: z.string().min(1).max(500),
    matched: z.boolean().optional(),
    degraded: z.boolean().optional(),
    slides: z.array(z.number()).max(10).optional(),
}).passthrough();

// 審核卷宗的三種型別。**這是白名單，不是提示**——未知型別一律 400。
//
// W1（2026-09-15）之前 `reviewType` 是任意字串，任何沒對上的值會在
// `reviewGuards` 裡落到 `human_review` 分支，等於用一個沒人認得的型別
// 拿到完整的人工審核權限（含核准）。
export const REVIEW_TYPES = ['human_review', 'hard_gate', 'failed_run'];

// /api/hitl/sessions POST（建立 HITL session）。draftReport 必要性同樣交給
// handler 既有的 truthy 檢查（維持「Missing draftReport」訊息），zod 僅做型別 / 長度。
export const CreateSessionBodySchema = z.object({
    runId: z.string().max(200).nullish(),
    source: z.string().max(200).nullish(),
    reviewType: z.enum(REVIEW_TYPES).nullish(),
    draftReport: reportPayload.nullish(),
    // `failed_run` 專用：這一次為什麼沒產出草稿（Format Gate 失敗清單／A5 無回應／例外）。
    // 卷宗少了它就只是一張空白的退件單，承辦人看不出發生什麼事。
    failureReason: z.string().max(4000).nullish(),
    logicCheck: z.record(z.string(), z.any()).nullish(),
    scorecard: z.record(z.string(), z.any()).nullish(),
    metadata: z.record(z.string(), z.any()).nullish(),
    autoStartWorkflow: z.boolean().nullish(),
}).passthrough();
