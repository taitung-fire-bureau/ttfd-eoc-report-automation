import { buildCards } from '../lib/pipelineCards';
import { evaluateReviewRequest } from '../lib/reviewGuards';

const warning = { requires_confirmation: true, message: '海域資料時效待確認' };

test('completed runtime with changes requested is not a green approval', () => {
    const c = buildCards({ workflowRuntime: { status: 'completed' }, reviewStatus: { type: 'changes_requested' } })
        .find(c => c.id === 'A6');
    expect(c).toMatchObject({ value: '需修正', state: 'warning' });
});

test('source failure and missing baseline appear in separate cards', () => {
    const cards = buildCards({ pipelineResult: { publicationAllowed: false, numericValidation: {
        summary: { unverified: 525 }, baseline: { status: 'missing' },
        checks: [{ scope: 'current_source', status: 'failed', severity: 'P2' }],
    } } });
    expect(cards.find(c => c.id === '數值來源檢核')).toMatchObject({ value: '禁止發布', state: 'error' });
    expect(cards.find(c => c.id === '跨報檢核')).toMatchObject({ value: '未比對', state: 'warning' });
    expect(cards.find(c => c.id === 'Hard Gate').detail).toContain('禁止發布');
});

test('old disaster uses yellow card with pending-confirmation label even after done stream event', () => {
    const cards = buildCards({ pipelineStageStatus: { 'Format Gate': 'done' },
        pipelineResult: { formatGate: { passed: true, verdict: 'PASS', violations: [warning], failures: [] } } });
    const gate = cards.find(c => c.id === 'Format Gate');
    expect(gate.state).toBe('warning');
    expect(gate.value).toBe('時效待確認');
    expect(gate.detail).toContain('1 筆待確認');
});

test('approval requires explicit confirmation notes; rejection remains available', () => {
    const session = { reviewType: 'human_review', logicCheck: {
        freshnessWarnings: [warning], numericValidation: { publicationAllowed: true },
    } };
    expect(evaluateReviewRequest({ session, decision: 'approved', notes: '同意' }).ok).toBe(false);
    expect(evaluateReviewRequest({ session, decision: 'approved', notes: '已查證海巡署，無變化' }).ok).toBe(true);
    expect(evaluateReviewRequest({ session, decision: 'changes_requested', notes: '請更新船班' }).ok).toBe(true);
});
