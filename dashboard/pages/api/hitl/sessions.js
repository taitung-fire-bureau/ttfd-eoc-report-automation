import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../../lib/apiErrors';
import path from 'path';

import {
    canCreateHitlSession,
    canViewHitlSessionDetail,
    canViewHitlSessionList,
    getUserFromRequest,
} from '../../../lib/auth';
import { spawnPythonScript } from '../../../lib/pythonRunner';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/hitl/sessions');
import {
    attachWorkflowRuntime,
    createHitlSession,
    getHitlSessionById,
    queryHitlSessions,
} from '../../../lib/hitlSessionStore';
import { CreateSessionBodySchema, SessionsQuerySchema } from '../../../schemas/ApiSchemas';

function runWorkflowStart(payload) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'workflow_start.py');
    const result = spawnPythonScript(scriptPath, payload);

    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || 'workflow start failed');
    return JSON.parse(result.stdout);
}

async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method === 'GET') {
        try {
            const parsedQuery = SessionsQuerySchema.safeParse(req.query);
            if (!parsedQuery.success) {
                return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid query parameters') }));
            }
            const { id, status, reviewType, limit } = parsedQuery.data;

            if (id) {
                const session = getHitlSessionById(id);
                if (!session) {
                    return res.status(404).json(publicResponse({ success: false, ...publicMessage('Session not found') }));
                }
                if (!canViewHitlSessionDetail(user, session)) {
                    return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
                }
                res.setHeader('Cache-Control', 'no-store');
                return res.status(200).json(publicResponse({ success: true, session, canRecordSourceConfirmation: canCreateHitlSession(user) }));
            }

            if (!canViewHitlSessionList(user)) {
                return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
            }

            const sessions = queryHitlSessions({
                status,
                reviewType,
                limit: limit ?? 100,  // zod 已數值化並設上限；空/未指定 → 預設 100
            });

            return res.status(200).json(publicResponse({
                success: true,
                sessions,
                total: sessions.length,
            }));
        } catch (error) {
            log.error('Query HITL sessions error', error);
            return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
        }
    }

    if (req.method === 'POST') {
        try {
            if (!canCreateHitlSession(user)) {
                return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
            }

            // R2：以 zod 做型別 / 長度上限把關；draftReport 必要性仍由下方 truthy 檢查負責。
            const parsed = CreateSessionBodySchema.safeParse(req.body);
            if (!parsed.success) {
                return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
            }
            const {
                runId,
                source,
                reviewType,
                draftReport,
                failureReason,
                logicCheck,
                scorecard,
                metadata,
                autoStartWorkflow = true,
            } = parsed.data;

            // W1：`failed_run` 是「這次沒產出草稿」的卷宗，本來就不會有 draftReport；
            // 但它**必須**說明為什麼失敗，否則承辦人收到的是一張空白退件單，
            // 後台也分不出「流程失敗」與「有人建了個空 session」。
            const isFailedRun = reviewType === 'failed_run';
            if (isFailedRun) {
                if (!failureReason || !String(failureReason).trim()) {
                    return res.status(400).json(publicResponse({
                        success: false,
                        ...publicMessage('Missing failureReason for failed_run review'),
                    }));
                }
            } else if (!draftReport) {
                return res.status(400).json(publicResponse({ success: false, ...publicMessage('Missing draftReport') }));
            }

            let session = createHitlSession({
                createdBy: user,
                runId,
                source,
                reviewType,
                draftReport,
                failureReason,
                logicCheck,
                scorecard,
                metadata,
            });

            let workflowRuntime = null;
            if (autoStartWorkflow) {
                workflowRuntime = runWorkflowStart({
                    sessionId: session.id,
                    runId: session.runId,
                    triggerType: reviewType || 'human_review',
                    metadata: {
                        ...metadata,
                        reviewType: reviewType || 'human_review',
                        // 階段 8 code review M-03：`source` 是 request 的 top-level 欄位
                        // （首頁送 'real' / 'mock'），過去只存進 session、沒有進 workflow
                        // metadata。成效量測從 metadata 讀它來分「正式實戰／模擬演練」，
                        // 少了這一行，所有走人工審核入口的 run 都會被分到 unknown，
                        // 實戰次數少算。`metadata.source` 若有值以它為準（呼叫端更明確）。
                        source: metadata?.source ?? source,
                        draftReport,
                        // failed_run 沒有草稿；把失敗原因帶進 runtime 初始狀態，
                        // 讓 workflow 端不必去補一段假草稿也知道這是什麼案子。
                        failureReason: failureReason || null,
                        scorecard,
                        sourceConflicts: logicCheck?.sourceConflicts || metadata?.sourceConflicts || [],
                        retryCount: metadata?.retryCount || 0,
                        startedBy: {
                            id: user.id,
                            username: user.username,
                            displayName: user.displayName,
                            role: user.role,
                        },
                    },
                });

                session = attachWorkflowRuntime({
                    id: session.id,
                    workflowRuntime,
                });
            }

            return res.status(200).json(publicResponse({ success: true, session, workflowRuntime }));
        } catch (error) {
            log.error('Create HITL session error', error);
            return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
        }
    }

    return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
}

export default withApiErrors(handler);
