import { publicMessage, publicPayloadError } from './publicErrors';
// lib/reviewExecution.js — 人工審核決策的**單一執行流程**（階段 6 code review H-02）
//
// ## 問題
//
// `/api/hitl/review` 與 `/api/workflow/resume` 做的是同一件事，階段 6 讓它們共用了
// `lib/reviewGuards.js` 的守門，但**只共用了守門**。實際執行順序仍是兩套：
//
// | 步驟                         | /api/hitl/review | /api/workflow/resume |
// |------------------------------|------------------|----------------------|
// | 送出前查 DB 現況（fail-closed）| ✅               | ❌                    |
// | runtime resume                | ✅               | ✅                    |
// | `approve_report()` 寫 DB      | ✅               | ❌                    |
//
// 結果是從 `/api/workflow/resume` 核可，session 會變 `approved`、稽核帳本會留下
// `final_approval`，但 DB 的 `reports.approved_at` 永遠是 NULL——留下一筆與資料庫
// 真實狀態不符的「最終核可」，而且那一報其實從未真正完成核可。
// 更糟的是它只信建立 session 當下的 `numericValidation` 快照：先用通過的快照建
// session，之後把 DB 改成 blocked，這個入口照樣核可成功。
//
// ## 修法
//
// 把整段流程抽成這一個函式，兩個 endpoint 都只是「解析請求 → 呼叫它 → 轉成 HTTP
// 回應」。守門、DB 二次驗證、runtime、核可寫入、session finalize 只有一份實作，
// 不可能再有一邊漏做。
//
// ## 執行順序（刻意如此）
//
// 1. session 可否被審核（擋重複核可、終態）
// 2. 領域守門（`evaluateReviewRequest`）
// 3. **DB 二次驗證**：核可前查目前 DB 的 validation_status / publication_blocked，
//    不能只信建立 session 當下的快照
// 4. 呼叫端的 preflight（例如 threadId 是否存在）——**最後一個唯讀檢查**
// 5. resolve session（寫入審核結果）
// 6. runtime resume（推進 LangGraph）
// 7. **`approve_report()`**：把核可寫進 DB，並把**當下這份內容**綁成不可變產物
//
// 1～4 全部唯讀，任何一步不過都不會留下痕跡；5 之後才開始寫。
//
// 第 6 步帶 `content` 是 H-01 的另一半：沒有它，DB 只會記「這報被核可了」，
// 不會記「核可的是哪一份 bytes」。

import path from 'path';

import { spawnPythonScript } from './pythonRunner';
import { evaluateReviewRequest, evaluateSessionResolvable, isApprovalRetry } from './reviewGuards';
import { markApprovalState, resolveHitlSession } from './hitlSessionStore';

/** 這次決策要不要走「正式核可」那條路（DB 二次驗證 + approve_report）。 */
export function isFinalApproval(reviewType, decision) {
    return (reviewType || 'human_review') === 'human_review' && decision === 'approved';
}

/** CLI 用 `ok:false` 表達的「業務拒絕」（承辦人看得懂、也知道怎麼處理）。 */
export class ReviewRefused extends Error {
    constructor(reasonCode, message, replacement) {
        super(message);
        this.name = 'ReviewRefused';
        this.reasonCode = reasonCode;
        this.replacement = replacement;
    }
}

function numericLedgerAction(payload) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'approve_numeric_report.py');
    const result = spawnPythonScript(scriptPath, payload);
    if (result.error) throw result.error;
    if (result.status !== 0) {
        throw new Error(result.stderr || 'Numeric validation ledger approval failed');
    }
    let parsed;
    try {
        parsed = JSON.parse(result.stdout || '{}');
    } catch (error) {
        // 核可寫入的回應解讀不了 → 當成失敗。這一步是決定性的，不能「大概成功」。
        throw new Error(`approve_numeric_report.py 回應無法解讀：${result.stdout}`);
    }
    // `ok` 必須是嚴格布林：缺欄位／型別怪異一律當協定錯誤，不得當成成功
    // （沿用 lib/publicationGate.js 的同一條原則）。
    if (parsed.ok === false) {
        throw new ReviewRefused(
            parsed.reasonCode || 'REVIEW_REFUSED',
            publicPayloadError(parsed).error,
            parsed.replacement,
        );
    }
    if (parsed.ok !== true) {
        throw new Error(`approve_numeric_report.py 回應協定錯誤：${result.stdout}`);
    }
    return parsed;
}

/**
 * 取出「這次要被核可的那一份內容」。
 *
 * `modified` 在階段 5 之後已被禁止（人工修改會讓來源座標失效），所以正常情況下
 * 核可的一定是草稿原文。仍保留 `modifiedReport` 分支：萬一未來政策放寬，綁定的
 * 也必須是實際送出的那一份，不能悄悄綁成草稿。
 */
export function extractApprovedContent(session, modifiedReport) {
    if (typeof modifiedReport === 'string' && modifiedReport.trim()) {
        return modifiedReport;
    }
    const draft = session?.draftReport;
    if (typeof draft === 'string' && draft.trim()) return draft;
    if (draft && typeof draft === 'object') {
        const body = draft.body ?? draft.content ?? draft.markdown;
        if (typeof body === 'string' && body.trim()) return body;
    }
    return null;
}

/**
 * 執行一次人工審核決策。
 *
 * @param {object} args
 * @param {object} args.session         未 resolve 前的 session
 * @param {string} args.sessionId
 * @param {string} args.decision        已正規化的決策值
 * @param {object} args.user            審核者
 * @param {string} [args.notes]
 * @param {string} [args.modifiedReport]
 * @param {(resolvedSession: object) => object} args.runResume
 *        呼叫端提供的 runtime 執行函式（兩個 endpoint 傳入的參數形狀不同，
 *        但都必須在**同一個位置**被呼叫，所以由這裡決定時機、由呼叫端決定細節）
 * @param {() => ({ok: true} | {ok: false, status: number, error: string})} [args.preflight]
 *        呼叫端自己的前置檢查（例如「這個 session 有沒有 runtime threadId」）。
 *        在領域守門之後、**任何寫入之前**執行——順序很重要：領域守門要先回話，
 *        承辦人才會看到「數值檢核未通過」這種看得懂的理由，而不是一句技術性的
 *        「沒有 threadId」；但它也必須早於 `resolveHitlSession`，否則會留下
 *        「session 已標記審核完成、工作流卻沒動」的殘局。
 * @returns {{ok: true, resolvedSession, runtime, approval} | {ok: false, status, error}}
 */
export function executeHumanReview({
    session,
    sessionId,
    decision,
    user,
    notes,
    modifiedReport,
    replacementRunId,
    runResume,
    preflight,
}) {
    const reviewType = session?.reviewType || 'human_review';

    // 階段 7 P0-C：先看這是不是「卡在半途的核可」的重試。是的話就不能被
    // 「本案已審核」擋掉——那會讓一個 DB 沒寫成的核可永遠推不完。
    const retry = isApprovalRetry(session, decision);
    const retryStage = retry ? session.approvalState : null;

    if (!retry) {
        const resolvable = evaluateSessionResolvable(session);
        if (!resolvable.ok) return resolvable;
    }

    const guard = evaluateReviewRequest({ session, decision, notes, modifiedReport });
    if (!guard.ok) return guard;

    const actor = user?.username || user?.name || user?.id || 'unknown';
    const finalApproval = isFinalApproval(reviewType, decision);

    // 3) 先把「要核可的那一份內容」取出來。取不到就不能核可：
    //    沒有內容可綁的核可，發布閘本來就不會放行，不如在這裡誠實擋下並說明。
    let approvedContent = null;
    if (finalApproval) {
        approvedContent = extractApprovedContent(session, modifiedReport);
        if (!approvedContent) {
            return {
                ok: false,
                status: 409,
                ...publicMessage('找不到這次要核可的報告內容，無法完成核可（核可必須綁定一份具體的報告內容）。請重新產報後再審核。'),
            };
        }
    }

    // 4) DB 二次驗證 + **草稿出處驗證**（都唯讀）。
    //    前者：session 快照可能是好幾個小時前建的，期間 DB 可能已被數值檢核標成
    //    blocked——只信快照就等於守門形同虛設。
    //    後者（階段 7 P0-A）：確認這份內容真的是這一報由 pipeline 產出的。少了它，
    //    reviewer 可以拿一個合法的 runId 配自己寫的草稿蓋章——鎖裝在門上，
    //    門框卻是使用者遞進來的。
    //    兩者都排在 preflight 之前：先把領域問題講完（承辦人看得懂的理由），
    //    再談呼叫端自己的技術前提。
    if (finalApproval) {
        try {
            numericLedgerAction({
                runId: session.runId,
                actor,
                action: 'check',
                notes,
                content: approvedContent,
                replacementRunId,
            });
        } catch (error) {
            if (error instanceof ReviewRefused) {
                return { ok: false, status: 409, ...publicMessage(error.message), reasonCode: error.reasonCode, replacement: error.replacement };
            }
            throw error;
        }
    }

    if (typeof preflight === 'function') {
        const pre = preflight();
        if (pre && pre.ok === false) return pre;
    }

    // ── 以下開始寫入。每寫完一步就標記進度，中途失敗時才知道要從哪裡續。──
    //
    // 順序刻意維持「session → runtime → DB 核可」：DB 核可是發布閘唯一認的條件，
    // 放最後代表任何中途失敗都是 **fail-closed**（那一報不會變成可發布）。
    // 反過來把 DB 放第一步雖然比較好寫，卻會出現「可以發布、但工作流沒推進」的狀態。
    let resolvedSession = session;
    let runtime = null;

    if (!retry) {
        resolvedSession = resolveHitlSession({
            id: sessionId,
            reviewedBy: user,
            decision,
            notes,
            modifiedReport,
            // 非最終核可（退回／要求修正等）沒有後續 DB 步驟，一步到位就是完成。
            approvalState: finalApproval ? 'session_resolved' : 'complete',
        });
    }

    // 6) runtime resume（重試時，若上次已經 resume 過就不再做一次）
    if (!retry || retryStage === 'session_resolved') {
        runtime = runResume(resolvedSession);
        if (finalApproval) {
            resolvedSession = markApprovalState({ id: sessionId, state: 'runtime_resumed' });
        }
    }

    // 7) 核可寫入 DB + 綁定內容（H-01）。
    //    `approve_report` 對「同一份內容」是冪等的，所以重試不會寫成兩筆核可。
    let approval = null;
    if (finalApproval) {
        try {
        approval = numericLedgerAction({
            runId: session.runId,
            actor,
            action: 'approve',
            notes,
            content: approvedContent,
            replacementRunId,
        });
        } catch (error) {
            if (error instanceof ReviewRefused) return { ok: false, status: 409, ...publicMessage(error.message), reasonCode: error.reasonCode, replacement: error.replacement };
            throw error;
        }
        resolvedSession = markApprovalState({ id: sessionId, state: 'complete' });
    }

    return {
        ok: true,
        resolvedSession,
        // 重試時沒有重新 resume，回既有的 runtime 摘要，不要回 null 讓呼叫端誤判。
        runtime: runtime ?? resolvedSession.workflowRuntime ?? null,
        approval,
        retried: retry,
    };
}
