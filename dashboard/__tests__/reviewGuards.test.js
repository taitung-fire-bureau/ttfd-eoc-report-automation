import {
    evaluateReviewRequest,
    evaluateSessionResolvable,
    extractNumericValidation,
} from '../lib/reviewGuards';

// 階段 6：這些規則原本內嵌在 /api/hitl/review 的 handler，/api/workflow/resume 一道都
// 沒有（核可守門的旁路）。抽成純函式後兩處共用，這份測試釘住規則本身，
// 端點層的接線另由 hitlReviewNumericGuard / workflowResumeGuard 兩份測試守。

function session(overrides = {}) {
    return {
        id: 'HITL-1',
        runId: 'RUN-1',
        reviewType: 'human_review',
        status: 'pending',
        draftReport: { body: 'x' },
        logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
        metadata: {},
        // 預設給一份 PASS 的 scorecard：null/NOT_ASSESSED 會觸發 override 理由要求
        // （DEVLOG-060 既有行為），那條另有專屬測試。
        scorecard: { verdict: 'PASS', ai_quality_status: 'OK', overall_weighted_score: 0.9 },
        workflowRuntime: { threadId: 'TH-1', status: 'interrupted' },
        ...overrides,
    };
}

describe('evaluateReviewRequest — 數值檢核 fail-closed', () => {
    test('通過數值檢核的核准放行', () => {
        expect(evaluateReviewRequest({ session: session(), decision: 'approved' }))
            .toEqual({ ok: true });
    });

    test('缺 numericValidation 一律擋（不是 fail-open）', () => {
        const result = evaluateReviewRequest({
            session: session({ logicCheck: {} }),
            decision: 'approved',
        });
        expect(result.ok).toBe(false);
        expect(result.status).toBe(409);
        expect(result.error).toContain('沒有數值檢核紀錄');
    });

    test('publicationAllowed=false 擋核准', () => {
        const result = evaluateReviewRequest({
            session: session({ logicCheck: { numericValidation: { publicationAllowed: false } } }),
            decision: 'approved',
        });
        expect(result.status).toBe(409);
        expect(result.error).toContain('禁止發布');
    });

    test('numericValidation 也可放在 metadata（舊建立管道）', () => {
        const result = evaluateReviewRequest({
            session: session({
                logicCheck: {},
                metadata: { numericValidation: { publicationAllowed: true } },
            }),
            decision: 'approved',
        });
        expect(result.ok).toBe(true);
    });

    test('退回不需要數值檢核通過——擋的是發布，不是擋人把爛報告退掉', () => {
        expect(evaluateReviewRequest({
            session: session({ logicCheck: {} }),
            decision: 'rejected',
        })).toEqual({ ok: true });
    });

    test('hard_gate 審核不受數值檢核守門限制（它跑在 value_source_gate 之前）', () => {
        expect(evaluateReviewRequest({
            session: session({ reviewType: 'hard_gate', logicCheck: {} }),
            decision: 'approved',
        })).toEqual({ ok: true });
    });
});

describe('evaluateReviewRequest — 決策合法性', () => {
    test('未知決策擋下', () => {
        expect(evaluateReviewRequest({ session: session(), decision: 'publish' }))
            .toMatchObject({ ok: false, status: 400, error: 'Invalid decision' });
    });

    test('hard_gate 不接受 modified', () => {
        expect(evaluateReviewRequest({
            session: session({ reviewType: 'hard_gate' }),
            decision: 'modified',
            modifiedReport: 'x',
        })).toMatchObject({ status: 400 });
    });

    test('hard_gate 不接受 changes_requested（它不是草稿審核）', () => {
        expect(evaluateReviewRequest({
            session: session({ reviewType: 'hard_gate' }),
            decision: 'changes_requested',
            notes: '請訂正',
        })).toMatchObject({ ok: false, status: 400, error: 'Invalid decision' });
    });

    test('human_review 的 modified 一律 409（階段 5 起禁止人工改內容）', () => {
        const result = evaluateReviewRequest({
            session: session(),
            decision: 'modified',
            modifiedReport: '改過的內容',
        });
        expect(result.status).toBe(409);
        expect(result.error).toContain('來源快照失效');
    });
});

describe('evaluateReviewRequest — 要求修正（階段 6 新動作）', () => {
    test('帶理由時放行', () => {
        expect(evaluateReviewRequest({
            session: session(),
            decision: 'changes_requested',
            notes: '第捌章收容人數與看板不符，請訂正後重產',
        })).toEqual({ ok: true });
    });

    test('沒寫理由就擋——退件必須說明要改什麼', () => {
        const result = evaluateReviewRequest({ session: session(), decision: 'changes_requested' });
        expect(result.status).toBe(400);
        expect(result.error).toContain('要訂正哪些內容');
    });

    test('只有空白的理由不算理由', () => {
        expect(evaluateReviewRequest({
            session: session(), decision: 'changes_requested', notes: '   ',
        }).status).toBe(400);
    });

    test('要求修正不需要數值檢核通過', () => {
        expect(evaluateReviewRequest({
            session: session({ logicCheck: {} }),
            decision: 'changes_requested',
            notes: '請補來源',
        })).toEqual({ ok: true });
    });
});

describe('evaluateReviewRequest — Agent B override 理由', () => {
    test('FAIL 報告核准需理由', () => {
        const result = evaluateReviewRequest({
            session: session({ scorecard: { verdict: 'FAIL', overall_weighted_score: 0.3 } }),
            decision: 'approved',
        });
        expect(result.status).toBe(400);
        expect(result.error).toContain('推翻機器判決');
    });

    test('AI 未評分的訊息與「品質不合格」分開（DEVLOG-060）', () => {
        const result = evaluateReviewRequest({
            session: session({
                scorecard: {
                    verdict: 'NOT_ASSESSED',
                    ai_quality_status: 'AI_QUALITY_UNAVAILABLE',
                    overall_weighted_score: null,
                },
            }),
            decision: 'approved',
        });
        expect(result.status).toBe(400);
        expect(result.error).toContain('這不等於品質不合格');
    });

    test('填了理由就放行', () => {
        expect(evaluateReviewRequest({
            session: session({ scorecard: { verdict: 'FAIL', overall_weighted_score: 0.3 } }),
            decision: 'approved',
            notes: '已人工逐項核對看板來源列',
        })).toEqual({ ok: true });
    });
});

describe('evaluateSessionResolvable — 擋重複核可', () => {
    test('未審核的案件可審', () => {
        expect(evaluateSessionResolvable(session())).toEqual({ ok: true });
    });

    test('已 resolved 的案件不可重複審核，訊息帶出上一次的決定', () => {
        const result = evaluateSessionResolvable(session({
            status: 'resolved',
            review: {
                decision: 'approved',
                reviewedAt: '2026-08-30T10:00:00Z',
                reviewedBy: { displayName: '陳同仁' },
            },
        }));
        expect(result.status).toBe(409);
        // 必須標成業務訊息，否則 API 出口會把它換成「系統暫時無法完成操作」，
        // 審核人員會以為是系統壞了而一直重試。
        expect(result.errorType).toBe('business');
        expect(result.error).toContain('陳同仁');
        expect(result.error).toContain('approved');
    });

    test('runtime completed 不可再送決策', () => {
        const result = evaluateSessionResolvable(session({
            workflowRuntime: { threadId: 'TH-1', status: 'completed' },
        }));
        expect(result).toMatchObject({ ok: false, status: 409 });
        expect(result.error).toContain('工作流已結束');
    });

    test('runtime error 不可再送決策', () => {
        const result = evaluateSessionResolvable(session({
            workflowRuntime: { threadId: 'TH-1', status: 'error' },
        }));
        expect(result).toMatchObject({ ok: false, status: 409 });
        expect(result.error).toContain('錯誤狀態');
    });

    test('找不到案件回 404', () => {
        expect(evaluateSessionResolvable(null)).toMatchObject({ ok: false, status: 404 });
    });
});

describe('extractNumericValidation', () => {
    test('logicCheck 優先於 metadata', () => {
        const found = extractNumericValidation({
            logicCheck: { numericValidation: { publicationAllowed: true } },
            metadata: { numericValidation: { publicationAllowed: false } },
        });
        expect(found.publicationAllowed).toBe(true);
    });

    test('兩處皆無時回 null（讓呼叫端 fail-closed，不是回 {}）', () => {
        expect(extractNumericValidation({})).toBeNull();
    });
});

// ── W1：失敗產報的卷宗（failed_run）與未知型別 ──────────────────────

function failedRunSession(overrides = {}) {
    return {
        id: 'HITL-F1',
        runId: 'RUN-F1',
        reviewType: 'failed_run',
        status: 'pending',
        draftReport: null,
        failureReason: '報告格式檢查未通過，流程在產生草稿前停止。',
        logicCheck: null,
        scorecard: null,
        metadata: {},
        workflowRuntime: { threadId: 'TH-F1', status: 'interrupted' },
        ...overrides,
    };
}

describe('evaluateReviewRequest — failed_run（W1）', () => {
    test('退回放行（承辦人對失敗的產報做的第一個動作）', () => {
        expect(evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'rejected',
            notes: '看板時間欄位有誤',
        })).toEqual({ ok: true });
    });

    test('退回不強制填備註', () => {
        expect(evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'rejected',
        })).toEqual({ ok: true });
    });

    test('要求修正放行，但理由必填', () => {
        expect(evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'changes_requested',
            notes: '請訂正第 3 報的觀測時間後重產',
        })).toEqual({ ok: true });

        expect(evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'changes_requested',
        })).toMatchObject({ ok: false, status: 400 });
    });

    test('不接受核准——沒有草稿就沒有可核准的內容', () => {
        const result = evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'approved',
        });
        expect(result).toMatchObject({ ok: false, status: 400, errorType: 'business' });
        expect(result.error).toContain('沒有產出草稿');
    });

    test('不接受 modified：連原稿都沒有，改不出「修改版」', () => {
        expect(evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'modified',
            modifiedReport: '我自己寫的報告',
        })).toMatchObject({ ok: false, status: 400 });
    });

    test('不接受 pending（失敗的產報沒有「稍後再處理」，重產即可）', () => {
        expect(evaluateReviewRequest({
            session: failedRunSession(),
            decision: 'pending',
        })).toMatchObject({ ok: false, status: 400 });
    });
});

describe('evaluateReviewRequest — 未知 reviewType 一律拒絕（W1）', () => {
    // 修復前是 `reviewType === 'hard_gate' ? A : B`，任何沒對上的值都會落到
    // human_review 分支，等於用一個沒人認得的型別拿到完整審核權限（含核准）。
    test.each(['unknown', 'HUMAN_REVIEW', 'failed-run', 'admin_override'])(
        'reviewType=%p 送核准會被擋下',
        (reviewType) => {
            const result = evaluateReviewRequest({
                session: failedRunSession({
                    reviewType,
                    // 刻意給一份「完全合格」的數值檢核與評分：擋下來的理由必須是
                    // 型別未知，不是因為別的守門先攔到。
                    logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
                    scorecard: { verdict: 'PASS', ai_quality_status: 'OK', overall_weighted_score: 0.9 },
                }),
                decision: 'approved',
            });
            expect(result.ok).toBe(false);
            expect(result.status).toBe(400);
            expect(result.error).toContain('未知的審核型別');
        },
    );

    // 未設定（undefined/空字串）沿用既有卷宗的預設：那是「沒寫」，不是「寫了個沒人認得的值」。
    test('reviewType 未設定時仍視為 human_review（既有卷宗相容）', () => {
        expect(evaluateReviewRequest({
            session: session({ reviewType: undefined }),
            decision: 'approved',
        })).toEqual({ ok: true });
    });
});
