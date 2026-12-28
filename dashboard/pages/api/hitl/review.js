import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, backendError, internalError, publicResponse } from '../../../lib/apiErrors';
import path from 'path';

import { canResolveHitlSession, getUserFromRequest } from '../../../lib/auth';
import { logAction, ActionTypes } from '../../../lib/actionLogger';
import { ReviewBodySchema } from '../../../schemas/ApiSchemas';
import { spawnPythonScript } from '../../../lib/pythonRunner';
import { executeHumanReview } from '../../../lib/reviewExecution';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/hitl/review');
import {
    attachLastResumeSummary,
    getHitlSessionById,
    attachWorkflowRuntime,
} from '../../../lib/hitlSessionStore';

function getReportTextLength(report, modifiedReport) {
    if (typeof modifiedReport === 'string') {
        return modifiedReport.length;
    }
    if (typeof report === 'string') {
        return report.length;
    }
    if (report && typeof report === 'object') {
        return String(report.body || '').length;
    }
    return 0;
}

function runWorkflowResume(threadId, session, decision, modifiedReport) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'workflow_resume.py');
    const result = spawnPythonScript(scriptPath, {
        threadId,
        session,
        decision,
        modifiedReport,
    });

    if (result.error) {
        throw result.error;
    }

    if (result.status !== 0) {
        throw new Error(result.stderr || 'Workflow resume failed');
    }

    return JSON.parse(result.stdout);
}

function loadWorkflowRuntime(threadId) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'workflow_status.py');
    const result = spawnPythonScript(scriptPath, { threadId });

    if (result.error) {
        throw result.error;
    }

    if (result.status !== 0) {
        throw new Error(result.stderr || 'Workflow status lookup failed');
    }

    return JSON.parse(result.stdout);
}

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
        // R2：以 zod 做型別 / 長度上限把關（擋型別混淆與超大 payload）。
        // 領域規則（decision 合法值、modified 需帶內容）仍在下方依 session 狀態判斷。
        const parsed = ReviewBodySchema.safeParse(req.body);
        if (!parsed.success) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
        }
        const { sessionId, decision, notes, modifiedReport, replacementRunId } = parsed.data;
        const normalizedDecision = typeof decision === 'string' ? decision.trim().toLowerCase() : '';

        if (!sessionId || !decision) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Missing sessionId or decision') }));
        }

        const session = getHitlSessionById(sessionId);
        if (!session) {
            return res.status(404).json(publicResponse({ success: false, ...publicMessage('Session not found') }));
        }

        const reviewType = session.reviewType || 'human_review';

        const threadId = session.workflowRuntime?.threadId;
        const previousStatus = session.status;
        let runtimeResult = null;
        let lastResumeSummary = null;

        // 階段 6 code review H-02：守門、DB 二次驗證、runtime、核可寫入的**順序**
        // 全部集中在 `lib/reviewExecution.js`，與 `/api/workflow/resume` 共用同一份
        // 實作（此前兩個入口只共用守門，DB 驗證與 approve_report() 只有這邊有）。
        const outcome = executeHumanReview({
            session,
            sessionId,
            decision: normalizedDecision,
            user,
            notes,
            modifiedReport,
            replacementRunId,
            // threadId 要在做任何寫入之前就確認：runtime 拿不到就整件事做不了，
            // 這時若已經 resolve 過 session，會留下一個「已審核卻沒推進工作流」的
            // 殘局（code review H-03 實測到的其中一種）。放在 preflight 而不是
            // 函式開頭，是為了讓領域守門先回話——承辦人該看到的是「數值檢核未通過」，
            // 不是一句他無法處理的技術訊息。
            preflight: () => (threadId ? { ok: true } : {
                ok: false,
                status: 400,
                ...publicMessage('Session has no workflow runtime threadId. Legacy bridge has been retired — please recreate the HITL session so a new runtime thread is created.'),
            }),
            runResume: (resolvedSession) => {
                try {
                    const runtime = runWorkflowResume(threadId, resolvedSession, normalizedDecision, modifiedReport);
                    if (!runtime?.lastResumeResult) {
                        throw new Error('Workflow runtime completed without resume output');
                    }
                    return runtime;
                } catch (error) {
                    try {
                        const latestRuntime = loadWorkflowRuntime(threadId);
                        if (!latestRuntime?.runId || latestRuntime.runId === session.runId) {
                            attachWorkflowRuntime({
                                id: sessionId,
                                workflowRuntime: latestRuntime,
                            });
                        } else {
                            log.warn('Skip syncing mismatched workflow runtime after failure', {
                                sessionRunId: session.runId,
                                latestRunId: latestRuntime.runId,
                            });
                        }
                    } catch (syncError) {
                        log.error('Sync workflow runtime after failure error', syncError);
                    }
                    throw error;
                }
            },
        });
        if (!outcome.ok) {
            return res.status(outcome.status).json(publicResponse({ success: false, ...backendError(outcome), reasonCode: outcome.reasonCode, replacement: outcome.replacement }));
        }
        const resolvedSession = outcome.resolvedSession;
        runtimeResult = outcome.runtime;
        lastResumeSummary = runtimeResult?.lastResumeResult;

        let persistedSession = attachLastResumeSummary({
            id: sessionId,
            summary: lastResumeSummary,
        });
        if (runtimeResult) {
            persistedSession = attachWorkflowRuntime({
                id: sessionId,
                workflowRuntime: runtimeResult,
            });
            persistedSession = attachLastResumeSummary({
                id: sessionId,
                summary: lastResumeSummary,
            });
        }
        const contentLength = getReportTextLength(session.draftReport, modifiedReport);

        const clientIp = req.headers['x-forwarded-for'] || req.socket?.remoteAddress || 'unknown';
        logAction({
            user,
            action: ActionTypes.REVIEW,
            target: session.reviewType || 'human_review',
            details: {
                sessionId,
                runId: session.runId,
                // 階段 6 要求 4：稽核紀錄要能回答「從什麼狀態改成什麼狀態」。
                // 原本只記結果，看不出這次動作實際改動了什麼。
                statusBefore: previousStatus,
                statusAfter: persistedSession?.status ?? resolvedSession?.status ?? null,
                runtimeStatusBefore: session.workflowRuntime?.status ?? null,
                runtimeStatusAfter: runtimeResult?.status ?? null,
                reason: notes || '',
                result: {
                    decision: normalizedDecision,
                    notes: notes || '',
                    contentLength,
                    requiresHumanReview: Boolean(session.logicCheck?.requiresHumanReview),
                    nextNode: lastResumeSummary.nextNode,
                },
            },
            ipAddress: clientIp,
        });

        if (normalizedDecision === 'approved') {
            // 注意：這筆 PUBLISH 記的是「核可」這個動作本身，不是「正式文件已輸出」。
            // 實際輸出正式格式 DOCX 另有 `/api/report-docx` 的發布閘與獨立 PUBLISH 紀錄。
            logAction({
                user,
                action: ActionTypes.PUBLISH,
                target: 'EOC Report Approval',
                details: {
                    sessionId,
                    runId: session.runId,
                    contentLength,
                    // H-01：核可紀錄要能回答「核可的是哪一份內容」。
                    contentSha256: outcome.approval?.contentSha256 ?? null,
                    approvedVersion: outcome.approval?.approvedVersion ?? null,
                    reason: notes || '',
                },
                ipAddress: clientIp,
            });
        }

        return res.status(200).json(publicResponse({
            success: true,
            session: persistedSession,
            // D5：`lastResumeSummary` 為新名（推薦使用），`workflowBridge` 保留為 back-compat 鏡像
            lastResumeSummary,
            workflowBridge: lastResumeSummary,
            workflowRuntime: runtimeResult,
            legacyFallbackUsed: false,
            workflowSource: 'runtime',
        }));
    } catch (error) {
        log.error('Resolve HITL session error', error);
        return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
    }
}

export default withApiErrors(handler);
