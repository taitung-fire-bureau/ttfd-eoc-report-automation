import { publicMessage } from './publicErrors';
// lib/reviewGuards.js — A6 人工審核的共用守門（階段 6）
//
// ## 為什麼要抽出來
//
// 階段 5 把「未通過數值檢核不得核准」等三道守門寫在 `pages/api/hitl/review.js` 的
// handler 裡。階段 6 驗收查出 `pages/api/workflow/resume.js` 是**同一件事的第二個入口**
// （同樣 admin/reviewer 權限、同樣呼叫 `workflow_resume.py`、同樣能送 `approved`），
// 卻一道守門都沒有，而且零測試覆蓋——等於整組守門有一個公開的旁路。
//
// 把規則抽成純函式後，兩個入口共用同一份判斷，新增守門只會有一個地方要改。
// 純函式（不碰 req/res、不碰 IO）也讓失敗路徑可以逐條寫單元測試。
//
// ## 回傳契約
//
// `{ ok: true }` 或 `{ ok: false, status, error }`；`status` 直接就是要回的 HTTP 狀態碼。

import { NOT_ASSESSED, classifyAgentB, requiresOverrideReason } from './gateVerdict';

export const HARD_GATE_DECISIONS = new Set(['approved', 'rejected', 'pending']);
export const HUMAN_REVIEW_DECISIONS = new Set([
    'approved',
    'rejected',
    'modified',
    'changes_requested',
    'pending',
]);
// W1：失敗產報的卷宗沒有草稿，**沒有東西可以核准**。
// 只剩兩個有意義的動作：整份不採用（rejected）、請回源頭訂正重產（changes_requested）。
export const FAILED_RUN_DECISIONS = new Set(['rejected', 'changes_requested']);

/**
 * 每個 reviewType 允許的決策。**白名單**：對不上就沒有預設值可落。
 *
 * 修復前是 `reviewType === 'hard_gate' ? A : B`，於是任何未知型別
 * （含拼錯的、含日後新增卻忘了接的）都會拿到 human_review 的完整權限，
 * 包括核准。守門的分派本身不該有 fallback。
 */
const DECISIONS_BY_REVIEW_TYPE = new Map([
    ['human_review', HUMAN_REVIEW_DECISIONS],
    ['hard_gate', HARD_GATE_DECISIONS],
    ['failed_run', FAILED_RUN_DECISIONS],
]);

/**
 * 取出這個 session 的數值檢核結果。兩個位置都要看：`logicCheck` 是 run-pipeline
 * 建 session 時放的，`metadata` 是舊建立管道放的。
 */
export function extractNumericValidation(session) {
    return session?.logicCheck?.numericValidation
        || session?.metadata?.numericValidation
        || null;
}

/**
 * 這次人工決策可不可以送出。
 *
 * @param {object} args
 * @param {object} args.session   HITL session（未 resolve 前的原始狀態）
 * @param {string} args.decision  已正規化（小寫、去空白）的決策值
 * @param {string} [args.notes]   審核備註／理由
 * @returns {{ok: true} | {ok: false, status: number, error: string}}
 */
export function evaluateReviewRequest({ session, decision, notes, modifiedReport }) {
    const reviewType = session?.reviewType || 'human_review';
    const allowed = DECISIONS_BY_REVIEW_TYPE.get(reviewType);

    if (!allowed) {
        return {
            ok: false,
            status: 400,
            ...publicMessage(`未知的審核型別「${reviewType}」，拒絕處理。`),
        };
    }
    if (!allowed.has(decision)) {
        // failed_run 的訊息要說清楚為什麼不能核准，否則承辦人會以為是權限問題。
        if (reviewType === 'failed_run') {
            return {
                ok: false,
                status: 400,
                ...publicMessage('本次產報沒有產出草稿，沒有可核准或可修改的內容。'
                    + '請選擇「退回」或「要求修正」。'),
            };
        }
        return { ok: false, status: 400, ...publicMessage('Invalid decision') };
    }
    if (reviewType === 'hard_gate' && decision === 'modified') {
        return { ok: false, status: 400, ...publicMessage('modified decision is not supported for hard_gate') };
    }
    if (decision === 'modified' && (!modifiedReport || !String(modifiedReport).trim())) {
        return { ok: false, status: 400, ...publicMessage('modifiedReport is required for modified decision') };
    }

    // 「要求修正」必須寫清楚要修什麼，否則承辦人收到一張沒有指示的退件。
    // 這是階段 6 新增動作，一開始就把理由設成必填，不留「之後再補」的空間。
    if (decision === 'changes_requested' && !(notes && String(notes).trim())) {
        return {
            ok: false,
            status: 400,
            ...publicMessage('「要求修正」必須在備註(notes)寫明要訂正哪些內容，承辦人才知道要改什麼。'),
        };
    }

    // DEVLOG-061 階段 5：human_review 是 A6 對「已產出草稿」的審核，run_pipeline 這時
    // 一定跑過 value_source_gate + numeric_validation；缺 numericValidation 只代表舊
    // session 或建立管道有問題，不是「沒有業務數值可驗」，一律視同未通過（fail-closed）。
    // hard_gate 審核發生在 A3／Format Gate 階段、value_source_gate 之前，本來就不會有
    // numericValidation，不受這道守門限制。
    const numericValidation = extractNumericValidation(session);
    if (reviewType === 'human_review' && decision === 'approved'
        && session?.metadata?.revisionId && !String(notes || '').includes('已確認文字修訂未變更事實')) {
        return { ok: false, status: 409, ...publicMessage('請確認修訂差異，並在核准說明填寫「已確認文字修訂未變更事實」。') };
    }
    if (reviewType === 'human_review' && decision === 'approved'
        && session?.logicCheck?.freshnessWarnings?.length
        && !(typeof notes === 'string' && notes.trim().startsWith('已查證') && notes.trim().length > 3)) {
        return { ok: false, status: 409, ...publicMessage('請先查證時效警示，在備註以「已查證」開頭填寫查證方式與確認結果。') };
    }
    if (reviewType === 'human_review' && decision === 'approved') {
        if (!numericValidation || numericValidation.publicationAllowed !== true) {
            return {
                ok: false,
                status: 409,
                ...publicMessage(numericValidation
                    ? '本報自動數值檢核未通過，禁止發布。請回災情看板來源列訂正後重新產報；人工備註不能覆寫數值錯誤。'
                    : '本報沒有數值檢核紀錄，禁止核准。請重新產報以取得完整的數值來源檢核結果。'),
            };
        }
    }

    // DEVLOG-061 階段 5：人工修改版一律拒絕。
    //
    // 階段 6 後修：`decision` 是不是 `modified` **不是**判斷的依據——真正該擋的是
    // 「這次送出來的內容不是產報流程產生的那一份」。原本只看 decision，於是
    // `{decision:'approved', modifiedReport:'...'}` 這種組合完全不受限；核可綁定
    // 內容（H-01）上線後，它會直接把人工改過的字串綁成核可版本，等於用一個新欄位
    // 繞過了整條政策。所以改成看**有沒有夾帶修改版**。
    if (reviewType === 'human_review'
        && (decision === 'modified'
            || (decision === 'approved' && modifiedReport && String(modifiedReport).trim()))) {
        return {
            ok: false,
            status: 409,
            ...publicMessage('人工修改會使報告座標與來源快照失效。請回來源資料訂正並重新產報、重新檢核。'),
        };
    }

    // DEVLOG-003: 核准一份 Agent B 判 FAIL 的報告 = 推翻機器判決，需在備註填 override 理由。
    // DEVLOG-060: NOT_ASSESSED（AI 根本沒評成）同樣要求理由，但**訊息必須分開**——
    // 沿用「未通過（FAIL）」的說法會把「AI 停擺」講成「品質不合格」。
    if (requiresOverrideReason(session?.scorecard, decision, reviewType)
        && !(notes && String(notes).trim())) {
        const notAssessed = classifyAgentB(session?.scorecard) === NOT_ASSESSED;
        return {
            ok: false,
            status: 400,
            ...publicMessage(notAssessed
                ? 'AI 品質評分未執行（AI 服務不可用），本報沒有 AI 分數——這不等於品質不合格。前三道固定檢查不受影響；核准前請在備註(notes)填寫人工確認理由後再送出。'
                : '此報告未通過 Agent B 評分（FAIL）。核准 = 推翻機器判決，請在備註(notes)填寫核准理由後再送出。'),
        };
    }

    return { ok: true };
}

/**
 * 這個 session 現在還能不能被審核。
 *
 * 階段 6 要求「重複核可」必須被擋下：session 已 resolved 就不該再送一次決策。
 * runtime 端另有 completed/error 保護（`workflow_runtime.resume_workflow_run`），
 * 但那道要等 spawn Python 才觸發，且訊息是給工程師看的；這裡先擋，回白話原因。
 */
export function evaluateSessionResolvable(session) {
    if (!session) {
        return { ok: false, status: 404, ...publicMessage('Session not found') };
    }
    if (session.status === 'resolved') {
        const previous = session.review?.decision;
        return {
            ok: false,
            status: 409,
            ...publicMessage(previous
                ? `本案已於 ${session.review?.reviewedAt || '稍早'} 由 ${session.review?.reviewedBy?.displayName || '他人'} 審核為「${previous}」，不可重複審核。如需變更請重新產報。`
                : '本案已完成審核，不可重複審核。'),
        };
    }
    const runtimeStatus = session.workflowRuntime?.status;
    if (runtimeStatus === 'completed') {
        return { ok: false, status: 409, ...publicMessage('本案的工作流已結束，不可再次送出決策。') };
    }
    if (runtimeStatus === 'error') {
        return {
            ok: false,
            status: 409,
            ...publicMessage('本案的工作流處於錯誤狀態，不可再次送出決策。請聯繫系統管理員確認稽核紀錄後重新產報。'),
        };
    }
    return { ok: true };
}

/** 核可流程中途失敗後留下的階段（見 hitlSessionStore.markApprovalState）。 */
export const INCOMPLETE_APPROVAL_STATES = new Set(['session_resolved', 'runtime_resumed']);

/**
 * 這一次請求是不是「同一個人、同一個決策」的重試？（階段 7 P0-C）
 *
 * 只有在 session 已 resolve、但核可鏈**沒走完**時才成立。這是刻意窄的判斷：
 * 它唯一的作用是讓卡在半途的案子能被推完，不是給人第二次改決策的機會。
 * 決策不同一律不算重試，會被 `evaluateSessionResolvable` 正常擋成「不可重複審核」。
 */
export function isApprovalRetry(session, decision) {
    if (!session || session.status !== 'resolved') return false;
    if ((session.reviewType || 'human_review') !== 'human_review') return false;
    if (decision !== 'approved') return false;
    if (session.review?.decision !== 'approved') return false;
    return INCOMPLETE_APPROVAL_STATES.has(session.approvalState);
}
