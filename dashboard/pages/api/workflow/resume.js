import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, backendError, internalError, publicResponse } from '../../../lib/apiErrors';
import path from 'path';

import { canResolveHitlSession, getUserFromRequest } from '../../../lib/auth';
import {
    attachWorkflowBridgeResult,
    attachWorkflowRuntime,
    getHitlSessionById,
} from '../../../lib/hitlSessionStore';
import { executeHumanReview } from '../../../lib/reviewExecution';
import { logAction, ActionTypes } from '../../../lib/actionLogger';
import { WorkflowResumeBodySchema } from '../../../schemas/ApiSchemas';
import { spawnPythonScript } from '../../../lib/pythonRunner';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/workflow/resume');

function runWorkflowResume(payload) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'workflow_resume.py');
    const result = spawnPythonScript(scriptPath, payload);

    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || 'workflow resume failed');
    return JSON.parse(result.stdout);
}

/**
 * 恢復人工審核中的工作流並套用決策。
 *
 * ## 階段 6 修補：這裡原本是核可守門的旁路
 *
 * 這個端點與 `/api/hitl/review` 做的是同一件事（同樣 admin/reviewer 權限、同樣
 * spawn `workflow_resume.py`、同樣能送 `approved`），但驗收時查出它**一道領域守門
 * 都沒有**，也**沒有任何測試覆蓋**：
 *
 * - 不檢查數值檢核是否通過（階段 5 的 fail-closed 守門被整個繞過）
 * - 不要求 Agent B 判 FAIL／未評分時的 override 理由
 * - 不呼叫 `resolveHitlSession`（審核結果不會寫進 session，歷史查不到誰審的）
 * - 不呼叫 `logAction`（**完全沒有稽核紀錄**）
 *
 * 修法：
 * 1. `sessionId` 改為必填——沒有 session 就無從守門、也無從留審核紀錄，
 *    這種呼叫本來就不該被允許（要低階操作請用 CLI，那條有 Python 層守門與帳本）。
 * 2. 套用與 `/api/hitl/review` 完全相同的 `reviewGuards`。
 * 3. 走 `resolveHitlSession` 留下審核紀錄，並補 `logAction`（含修改前後狀態與理由）。
 *
 * ## code review H-02：共用守門 ≠ 共用流程
 *
 * 上面第 2 點只做到了**守門**共用。實際執行順序仍是兩套，這個入口少了兩步：
 * 核可前的 **DB 二次驗證**，以及核可後的 **`approve_report()`**。後果是從這裡核可
 * 會讓 session 變 approved、稽核帳本留下 `final_approval`，但 `reports.approved_at`
 * 永遠是 NULL——一筆與資料庫真實狀態不符的「最終核可」，而且它其實從未真正
 * 完成核可。更嚴重的是它只信建立 session 當下的數值檢核快照：先用通過的快照建
 * session、之後把 DB 改成 blocked，這個入口照樣核可成功。
 *
 * 現在兩個入口都只呼叫 `lib/reviewExecution.executeHumanReview()`，順序只有一份實作。
 */
async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    if (!canResolveHitlSession(user)) {
        return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
    }

    try {
        // R2：zod 驗證型別/長度（會 spawn Python runtime）；必要性檢查維持原訊息。
        const parsed = WorkflowResumeBodySchema.safeParse(req.body);
        if (!parsed.success) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
        }
        const { threadId, sessionId, decision, modifiedReport, notes, replacementRunId } = parsed.data;

        if (!threadId || !decision) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Missing threadId or decision') }));
        }
        if (!sessionId) {
            return res.status(400).json(publicResponse({
                success: false,
                ...publicMessage('缺少 sessionId：人工決策必須綁定審核案件，否則無法完成守門與稽核紀錄。'),
            }));
        }

        const normalizedDecision = typeof decision === 'string'
            ? decision.trim().toLowerCase()
            : '';

        const session = getHitlSessionById(sessionId);
        if (!session) {
            return res.status(404).json(publicResponse({ success: false, ...publicMessage('Session not found') }));
        }
        if (session.workflowRuntime?.threadId && session.workflowRuntime.threadId !== threadId) {
            return res.status(400).json(publicResponse({
                success: false,
                ...publicMessage('threadId 與該審核案件的工作流不符，拒絕執行。'),
            }));
        }

        const previousStatus = session.status;
        const outcome = executeHumanReview({
            session,
            sessionId,
            decision: normalizedDecision,
            user,
            notes,
            modifiedReport,
            replacementRunId,
            runResume: (resolvedSession) => runWorkflowResume({
                threadId,
                decision: normalizedDecision,
                modifiedReport,
                session: resolvedSession,
            }),
        });
        if (!outcome.ok) {
            return res.status(outcome.status).json(publicResponse({ success: false, ...backendError(outcome), reasonCode: outcome.reasonCode, replacement: outcome.replacement }));
        }
        const resolvedSession = outcome.resolvedSession;
        const runtime = outcome.runtime;

        let updatedSession = attachWorkflowRuntime({
            id: sessionId,
            workflowRuntime: runtime,
        });
        if (runtime.lastResumeResult) {
            updatedSession = attachWorkflowBridgeResult({
                id: sessionId,
                workflowBridge: runtime.lastResumeResult,
            });
        }

        logAction({
            user,
            action: ActionTypes.REVIEW,
            target: session.reviewType || 'human_review',
            details: {
                sessionId,
                runId: session.runId,
                threadId,
                via: 'workflow/resume',
                statusBefore: previousStatus,
                statusAfter: updatedSession?.status ?? resolvedSession?.status ?? null,
                runtimeStatusBefore: session.workflowRuntime?.status ?? null,
                runtimeStatusAfter: runtime?.status ?? null,
                reason: notes || '',
                contentSha256: outcome.approval?.contentSha256 ?? null,
                approvedVersion: outcome.approval?.approvedVersion ?? null,
                result: {
                    decision: normalizedDecision,
                    nextNode: runtime?.lastResumeResult?.nextNode ?? null,
                },
            },
            ipAddress: req.headers?.['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown',
        });

        return res.status(200).json(publicResponse({
            success: true,
            runtime,
            session: updatedSession,
        }));
    } catch (error) {
        log.error('Workflow resume error', error);
        return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
    }
}

export default withApiErrors(handler);
