import { UserFacingError, safeFailureReason } from './publicErrors';
import fs from 'fs';
import path from 'path';
import { atomicWriteFileSync } from './atomicWrite';
import { createTextRevision } from './textRevision';
import { createSourceConfirmation } from './sourceConfirmation';
import { resolveConfiguredPath } from './safePath';

// 環境變數 HITL_SESSION_PATH 可覆寫（測試隔離用）；值須通過 safePath 的字元白名單。
const HITL_SESSION_PATH = resolveConfiguredPath(
    'HITL_SESSION_PATH',
    path.join(process.cwd(), 'data', 'hitl-sessions.json'),
);

function ensureSessionFile() {
    const dataDir = path.dirname(HITL_SESSION_PATH);
    if (!fs.existsSync(dataDir)) {
        fs.mkdirSync(dataDir, { recursive: true });
    }
    if (!fs.existsSync(HITL_SESSION_PATH)) {
        fs.writeFileSync(HITL_SESSION_PATH, JSON.stringify([], null, 2));
    }
}

export function readHitlSessions() {
    ensureSessionFile();
    return JSON.parse(fs.readFileSync(HITL_SESSION_PATH, 'utf-8'));
}

function writeHitlSessions(sessions) {
    ensureSessionFile();
    atomicWriteFileSync(HITL_SESSION_PATH, JSON.stringify(sessions, null, 2));
}

function ensureSessionIndex(sessions, id) {
    const sessionIndex = sessions.findIndex((session) => session.id === id);
    if (sessionIndex === -1) {
        throw new UserFacingError(`HITL session not found: ${id}`);
    }
    return sessionIndex;
}

export function createHitlSession({
    createdBy,
    runId,
    source = 'dashboard',
    reviewType = 'human_review',
    draftReport,
    logicCheck,
    scorecard = null,
    metadata = {},
    // W1：`failed_run` 卷宗沒有草稿，唯一能說明「發生什麼事」的就是這一欄。
    // 它必須是 session 的一等欄位——塞進 metadata 的話，審核頁與稽核端
    // 各自要知道去哪裡撈，漏一處就變成一張空白退件單。
    failureReason = null,
}) {
    const sessions = readHitlSessions();
    const now = new Date().toISOString();
    const session = {
        id: `HITL-${Date.now()}`,
        runId: runId || `RUN-${Date.now()}`,
        reviewType,
        status: 'pending',
        createdAt: now,
        updatedAt: now,
        createdBy: {
            id: createdBy?.id || 'anonymous',
            username: createdBy?.username || 'anonymous',
            displayName: createdBy?.displayName || '未提供名稱',
            role: createdBy?.role || 'unknown',
        },
        source,
        draftReport,
        failureReason: reviewType === 'failed_run' ? safeFailureReason(failureReason, metadata) : null,
        logicCheck: logicCheck || null,
        scorecard,
        metadata,
        review: null,
        reviewHistory: [],
        // D5（2026-05-15）：`lastResumeSummary` 為新名（語意明確 — runtime resume 摘要）。
        // `workflowBridge` 保留為 back-compat 別名，兩者同步寫；舊客戶端可繼續讀舊欄位。
        workflowBridge: null,
        lastResumeSummary: null,
        workflowRuntime: null,
    };

    sessions.unshift(session);
    writeHitlSessions(sessions);
    return session;
}

export function queryHitlSessions({ status, reviewType, limit = 100 } = {}) {
    let sessions = readHitlSessions();

    if (status) {
        sessions = sessions.filter((session) => session.status === status);
    }

    if (reviewType) {
        sessions = sessions.filter((session) => session.reviewType === reviewType);
    }

    return sessions.slice(0, limit);
}

export function getHitlSessionById(id) {
    return readHitlSessions().find((session) => session.id === id) || null;
}

// Synchronous read/check/append/write: no await between optimistic-version check
// and persistence. These proposals never replace the canonical pipeline draft.
export function appendTextRevision(id, input, user) {
    const sessions = readHitlSessions();
    const index = ensureSessionIndex(sessions, id);
    const revision = createTextRevision(sessions[index], input, user);
    sessions[index] = { ...sessions[index], textRevisions: [...(sessions[index].textRevisions || []), revision] };
    writeHitlSessions(sessions);
    return revision;
}

export function appendRevisionValidation(id, revisionId, result) {
    const sessions = readHitlSessions();
    const index = ensureSessionIndex(sessions, id);
    const revision = sessions[index].textRevisions?.find(item => item.id === revisionId);
    if (!revision || revision.contentHash !== result.contentHash) throw new UserFacingError('修訂版本不符，無法保存檢核。');
    revision.validations = [...(revision.validations || []), result];
    writeHitlSessions(sessions);
    return revision;
}

export function linkRevisionSession(id, revisionId, attemptId, childSessionId) {
    const sessions = readHitlSessions();
    const index = ensureSessionIndex(sessions, id);
    const revision = sessions[index].textRevisions?.find(item => item.id === revisionId);
    const validation = revision?.validations?.find(item => item.id === attemptId);
    if (!validation) throw new UserFacingError('找不到修訂檢核紀錄。');
    validation.sessionId = childSessionId;
    writeHitlSessions(sessions);
}

export function appendSourceConfirmation(id, input, user) {
    const sessions = readHitlSessions();
    const index = ensureSessionIndex(sessions, id);
    const confirmation = createSourceConfirmation(sessions[index], input, user);
    const records = [...(sessions[index].sourceConfirmations || [])];
    const existingIndex = input.recordId ? records.findIndex(record => record.id === input.recordId)
        : confirmation.candidateKey ? records.findIndex(record => record.candidateKey === confirmation.candidateKey && record.draftHash === confirmation.draftHash) : -1;
    if (input.recordId && existingIndex < 0) throw new UserFacingError('找不到本卷宗的查證紀錄。');
    if (existingIndex >= 0) {
        const previous = records[existingIndex];
        if (input.recordId !== previous.id || input.recordVersion !== (previous.version || 1)) throw new UserFacingError('此疑點已有紀錄或內容已更新，請重新整理後開啟修改。');
        if (confirmation.candidateKey && records.some((record, i) => i !== existingIndex && record.candidateKey === confirmation.candidateKey && record.draftHash === confirmation.draftHash)) throw new UserFacingError('此疑點已有另一筆紀錄，請修改該筆紀錄。');
        const { history, ...snapshot } = previous;
        Object.assign(confirmation, { id: previous.id, version: (previous.version || 1) + 1, history: [...(history || []), snapshot] });
        records[existingIndex] = confirmation;
    } else {
        confirmation.version = 1;
        records.push(confirmation);
    }
    sessions[index] = { ...sessions[index], sourceConfirmations: records };
    writeHitlSessions(sessions);
    return confirmation;
}

export function resolveHitlSession({
    id,
    reviewedBy,
    decision,
    notes = '',
    modifiedReport = null,
    approvalState = 'complete',
}) {
    const sessions = readHitlSessions();
    const sessionIndex = ensureSessionIndex(sessions, id);

    const now = new Date().toISOString();
    const current = sessions[sessionIndex];
    const resolvedSession = {
        ...current,
        status: 'resolved',
        updatedAt: now,
        // 階段 7 P0-C：核可是多步驟寫入（resolve → runtime resume → 寫 DB 核可），
        // 中途失敗前面幾步無法回滾。把進行到哪一步記在 session 上，才分得出
        // 「已完成」與「做到一半」——否則畫面顯示已核可、DB 卻沒有核可紀錄，
        // 而且重試會被「本案已審核」擋掉，變成永遠卡住。
        approvalState,
        approvalStateAt: now,
        review: {
            decision,
            notes,
            modifiedReport,
            // 保留改前原稿：下方 modified 分支會用 modifiedReport 覆蓋 draftReport，
            // 若不先存起來，事後就無法做「修改前後」逐段對比（review diff highlight）。
            originalDraft: current.draftReport ?? null,
            reviewedAt: now,
            reviewedBy: {
                id: reviewedBy?.id || 'anonymous',
                username: reviewedBy?.username || 'anonymous',
                displayName: reviewedBy?.displayName || '未提供名稱',
                role: reviewedBy?.role || 'unknown',
            },
        },
    };

    // Append every decision in the same atomic session write. Preserve the last legacy
    // review on first upgrade instead of silently losing it on a repeated review.
    const previousHistory = Array.isArray(current.reviewHistory) && current.reviewHistory.length
        ? current.reviewHistory : current.review ? [{ ...current.review, legacy: true }] : [];
    resolvedSession.reviewHistory = [...previousHistory, {
        ...resolvedSession.review,
        statusBefore: current.status,
        statusAfter: resolvedSession.status,
        approvalStateAtDecision: approvalState,
    }];

    if (decision === 'modified' && modifiedReport) {
        resolvedSession.draftReport = modifiedReport;
    }

    sessions[sessionIndex] = resolvedSession;
    writeHitlSessions(sessions);
    return resolvedSession;
}


/**
 * 更新核可流程的階段標記（階段 7 P0-C）。
 *
 * 三個階段：`session_resolved` → `runtime_resumed` → `complete`。
 * 只有 `complete` 代表整條鏈都寫完了；其餘兩個代表中途失敗、可重試。
 */
export function markApprovalState({ id, state }) {
    const sessions = readHitlSessions();
    const sessionIndex = ensureSessionIndex(sessions, id);
    const updated = {
        ...sessions[sessionIndex],
        approvalState: state,
        approvalStateAt: new Date().toISOString(),
    };
    sessions[sessionIndex] = updated;
    writeHitlSessions(sessions);
    return updated;
}

/**
 * D5（2026-05-15）：attach runtime resume 摘要到 session。
 *
 * 寫入兩個欄位以保持 back-compat：
 *   - `lastResumeSummary`（新名、推薦）
 *   - `workflowBridge`（舊名、保留供舊客戶端 / 既有 session JSON 比對）
 */
export function attachLastResumeSummary({ id, summary }) {
    const sessions = readHitlSessions();
    const sessionIndex = ensureSessionIndex(sessions, id);

    const current = sessions[sessionIndex];
    const nextNode = summary?.nextNode;
    const pendingNodes = new Set(['a6_human_coordinator', 'hard_gate']);
    const status = pendingNodes.has(nextNode) ? 'pending' : current.status;

    const updatedSession = {
        ...current,
        status,
        updatedAt: new Date().toISOString(),
        lastResumeSummary: summary,
        workflowBridge: summary, // back-compat 鏡像
    };

    sessions[sessionIndex] = updatedSession;
    writeHitlSessions(sessions);
    return updatedSession;
}

/**
 * @deprecated D5（2026-05-15）：改用 `attachLastResumeSummary({ id, summary })`。
 * 保留為 wrapper 給舊呼叫端 / 暫未遷移的整合測試。
 */
export function attachWorkflowBridgeResult({ id, workflowBridge }) {
    return attachLastResumeSummary({ id, summary: workflowBridge });
}

export function attachWorkflowRuntime({ id, workflowRuntime }) {
    const sessions = readHitlSessions();
    const sessionIndex = ensureSessionIndex(sessions, id);

    const current = sessions[sessionIndex];
    const updatedSession = {
        ...current,
        updatedAt: new Date().toISOString(),
        workflowRuntime,
    };

    sessions[sessionIndex] = updatedSession;
    writeHitlSessions(sessions);
    return updatedSession;
}
