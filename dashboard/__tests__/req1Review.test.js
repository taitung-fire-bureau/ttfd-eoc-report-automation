import { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import PipelineHomeTemplate from '../components/PipelineHomeTemplate';
import StatusPill from '../components/ui/StatusPill';
import ReviewsTab from '../components/admin/ReviewsTab';
import { getDecisionLabel, mapSessionToReviewLog } from '../components/admin/helpers';
import { buildCards } from '../lib/pipelineCards';
import { computeSessionKpis } from '../lib/kpiAggregator';
import { evaluateReviewRequest } from '../lib/reviewGuards';

function ReviewHarness({ submit, failedRun = null }) {
    const [reviewNotes, setReviewNotes] = useState('');
    return <PipelineHomeTemplate showReportModal reviewNotes={reviewNotes}
        setReviewNotes={setReviewNotes} submitHumanReview={submit}
        failedRun={failedRun} pipelineResult={{ publicationAllowed: true }} />;
}

describe.each([null, { reason: '來源時間錯誤', sessionId: 'failed-test' }])('A6 退回修正 failedRun=%j', (failedRun) => {
    test('單一按鈕：空白擋下，填寫理由並確認後送出 changes_requested', () => {
        const alert = jest.spyOn(window, 'alert').mockImplementation(() => {});
        const confirm = jest.spyOn(window, 'confirm').mockReturnValue(true);
        const submit = jest.fn();
        render(<ReviewHarness submit={submit} failedRun={failedRun} />);
        const button = screen.getByRole('button', { name: '標記需修正' });
        expect(screen.queryByRole('button', { name: '退回', exact: true })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: '要求修正', exact: true })).not.toBeInTheDocument();
        expect(button).toBeEnabled();
        fireEvent.click(button);
        const notes = screen.getByLabelText('待處理事項或核准確認說明');
        fireEvent.change(notes, { target: { value: '   ' } });
        expect(button).toBeEnabled();
        fireEvent.click(button);
        expect(submit).not.toHaveBeenCalled();
        fireEvent.change(notes, { target: { value: '請訂正觀測時間後重產' } });
        expect(button).toBeEnabled();
        fireEvent.click(button);
        expect(submit).toHaveBeenCalledTimes(1);
        expect(submit).toHaveBeenCalledWith('changes_requested', expect.anything());
        expect(confirm).toHaveBeenCalledWith(expect.stringContaining('結束本次審核'));
        expect(alert).toHaveBeenCalledTimes(2);
        if (failedRun) expect(screen.queryByRole('button', { name: '核准原始草稿' })).toBeNull();
        alert.mockRestore(); confirm.mockRestore();
    });
});

test.each(['human_review', 'failed_run'])('後端 %s 空理由擋下，具體理由放行，舊 rejected 仍相容', (reviewType) => {
    const session = { reviewType };
    for (const notes of [undefined, '', ' \n\t ']) {
        expect(evaluateReviewRequest({ session, decision: 'changes_requested', notes }))
            .toMatchObject({ ok: false, status: 400 });
    }
    expect(evaluateReviewRequest({ session, decision: 'changes_requested', notes: '請訂正觀測時間' }))
        .toEqual({ ok: true });
    expect(evaluateReviewRequest({ session, decision: 'rejected' })).toEqual({ ok: true });
});

// ⚠ scorecard 必須是**真的評過分**的卡：只有 `{ redo_flag: false }` 的話
// `classifyAgentB` 會因 `overall_weighted_score == null` 判成 NOT_ASSESSED，
// 而偽陽性／偽陰性的分母只收「機器真的評過」的 session（外部程式審查 H-01）。
// 本測試要驗的是「終態分母有沒有含 changes_requested」，不是 AI 停擺情境——
// 那個情境在 `kpiAggregator.test.js` 另有專門的四條。
const sessions = (decisions) => decisions.map((decision) => ({
    scorecard: {
        redo_flag: false,
        overall_weighted_score: 0.9,
        ai_quality_status: 'AI_QUALITY_SCORED',
    },
    review: { decision },
}));

test('KPI approved 1 + changes_requested 1：終態分母 2、人工介入率 1/2', () => {
    const k = computeSessionKpis(sessions(['approved', 'changes_requested']));
    expect(k.sessionCounts).toMatchObject({ total: 2, approved: 1, changes_requested: 1, rejected: 0 });
    expect(k.autoApprovalRate).toBe(0.5);
    expect(k.humanInterventionRate).toBe(0.5);
    expect(k.labeledSessionCount).toBe(2);
    expect(k.falseNegativeRate).toBe(0.5);
});

test('KPI 無 changes_requested：原本分母、人工介入及偽陰性統計不變', () => {
    const k = computeSessionKpis(sessions(['approved', 'rejected', 'modified', 'pending']));
    expect(k.sessionCounts).toEqual({ total: 4, approved: 1, rejected: 1, modified: 1, pending: 1, changes_requested: 0 });
    expect(k.autoApprovalRate).toBe(0.3333);
    expect(k.humanInterventionRate).toBe(0.6667);
    expect(k.labeledSessionCount).toBe(3);
    expect(k.falseNegativeRate).toBe(0.6667);
});

test.each([
    ['changes_requested', '退回修正'],
    ['rejected', '退回／不採用（舊決策）'],
])('%s 標籤與原始決策均正確', (decision, label) => {
    expect(getDecisionLabel(decision)).toBe(label);
    render(<StatusPill palette="session" status={decision} />);
    expect(screen.getByText(label)).toBeInTheDocument();
    const log = mapSessionToReviewLog({ id: 'test', review: { decision } });
    expect(log.details.result.decision).toBe(decision);
    expect(buildCards({ reviewStatus: { type: decision } }).find((c) => c.id === 'A6'))
        .toMatchObject({ value: decision === 'changes_requested' ? '需修正' : label, state: 'warning' });
});

test('後台新舊退件分開顯示計數', () => {
    render(<ReviewsTab stats={{ total: 3, rejected: 1, changes_requested: 2 }} />);
    expect(within(screen.getByText('退回修正').closest('.stat-card')).getByText('2')).toBeInTheDocument();
    expect(within(screen.getByText('退回／不採用（舊決策）').closest('.stat-card')).getByText('1')).toBeInTheDocument();
});
