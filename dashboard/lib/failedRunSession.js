// lib/failedRunSession.js — 失敗產報的卷宗由**伺服器端**建立（W1）
//
// ## 為什麼不能留在瀏覽器建
//
// 原本首頁是這樣：`/api/run-pipeline` 串流回結果 → 前端看到沒有草稿 → 才去
// `POST /api/hitl/sessions` 建卷宗。三個問題：
//
// 1. Format Gate 擋下時，`index.js` 的 `if (!draftBody)` 分支**直接 return**，
//    根本沒走到建立卷宗那段——承辦人按了退回，系統當作沒發生過。
// 2. 就算修好那個分支，瀏覽器關掉、網路斷掉、使用者按 ESC，卷宗一樣不會建。
// 3. Python 拋例外、非 0 離開碼的情況連 `result` 事件都沒有，前端沒有東西可判斷。
//
// 產報是否發生過，是伺服器知道的事實，不該由瀏覽器有沒有收到來決定。
// 所以改成：`/api/run-pipeline` 的子程序收束時，伺服器自己把卷宗建起來。
//
// 這裡刻意抽成純模組而不是寫在 API route 裡——route 只有 HTTP 進得去，
// 失敗路徑（例外、非 0 離開碼、沒有 result 事件）用單元測試才驗得完整。
import path from 'path';
import { ERROR_MESSAGES, safeFailureReason } from './publicErrors';

import { createLogger } from './logger';
import { attachWorkflowRuntime, createHitlSession } from './hitlSessionStore';
import { spawnPythonScript } from './pythonRunner';

const log = createLogger('lib/failedRunSession');

/**
 * 這一次產報到底算不算失敗。
 *
 * 判準是「**有沒有草稿**」，不是「有沒有錯誤」——Format Gate 擋下時流程是
 * 正常結束的（exit 0、有 result 事件），只是沒有東西可以審。
 */
export function isFailedRun({ result, exitCode }) {
    if (exitCode !== 0) return true;
    if (!result) return true;
    return !String(result?.draftReport?.body || '').trim();
}

/** 失敗卷宗只存固定錯誤碼與白話說明，診斷細節由呼叫端寫日誌。 */
export function describeFailure({ result, exitCode, streamError }) {
    const code = result?.stoppedAt === 'format_gate' ? 'FORMAT_GATE_FAILED'
        : result?.stoppedAt === 'a5' ? 'AI_DRAFT_FAILED'
        : exitCode !== 0 || streamError ? 'PIPELINE_FAILED'
        : !result ? 'PIPELINE_NO_RESULT' : 'PIPELINE_NO_DRAFT';
    return `[${code}] ${ERROR_MESSAGES[code]}`;
}

function runWorkflowStart(payload) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'workflow_start.py');
    const result = spawnPythonScript(scriptPath, payload);
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || 'workflow start failed');
    return JSON.parse(result.stdout);
}

/**
 * 建立一份 `failed_run` 卷宗，並把 runtime 掛上去。
 *
 * runtime 一定要啟動：審核 API（`/api/hitl/review`）只接受有 `workflowRuntime.threadId`
 * 的 session（legacy bridge 已退場），沒有 runtime 的卷宗等於建了也送不出決策。
 *
 * **失敗不得影響產報回應**——這是事後記錄，不是產報的一部分。建不起來就記
 * `logger.error` 並回 null，由呼叫端決定要不要告訴使用者。
 *
 * @returns {{session: object, workflowRuntime: object|null}|null}
 */
export function recordFailedRun({
    user,
    runId,
    source = 'dashboard',
    failureReason,
    metadata = {},
}) {
    if (!failureReason || !String(failureReason).trim()) {
        log.error('Refusing to create failed_run session without a reason', { runId });
        return null;
    }
    failureReason = safeFailureReason(failureReason, metadata);
    try {
        const session = createHitlSession({
            createdBy: user,
            runId,
            source,
            reviewType: 'failed_run',
            // 沒有草稿就是沒有草稿。這裡**不**放任何佔位內容——
            // 卷宗裡出現一段憑空的文字，之後就分不出「AI 產的」與「系統補的」。
            draftReport: null,
            failureReason,
            logicCheck: null,
            scorecard: null,
            metadata,
        });

        let workflowRuntime = null;
        try {
            workflowRuntime = runWorkflowStart({
                sessionId: session.id,
                runId: session.runId,
                triggerType: 'failed_run',
                metadata: {
                    ...metadata,
                    reviewType: 'failed_run',
                    source: metadata?.source ?? source,
                    failureReason,
                    startedBy: user
                        ? {
                            id: user.id,
                            username: user.username,
                            displayName: user.displayName,
                            role: user.role,
                        }
                        : null,
                },
            });
            attachWorkflowRuntime({ id: session.id, workflowRuntime });
        } catch (runtimeError) {
            // 卷宗本身已經存在（承辦人查得到這次失敗），只是還不能送決策。
            // 這比「整筆消失」好得多，所以不往上拋。
            log.error('failed_run session created but runtime start failed', runtimeError);
        }

        return { session, workflowRuntime };
    } catch (error) {
        log.error('Failed to record failed run', error);
        return null;
    }
}
