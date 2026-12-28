import FlowStatusPanel from '../components/FlowStatusPanel';
import { buildCards } from '../lib/pipelineCards';

export default function FlowPreview() {
  const pipelineResult = {
    draftReport: { body: '示意草稿' }, publicationAllowed: false, evidenceChunkCount: 179,
    formatGate: { passed: true, violations: Array.from({ length: 4 }, () => ({ requires_confirmation: true })) },
    numericValidation: { summary: { unverified: 523 }, baseline: { status: 'missing' }, checks: [{ scope: 'current_source', severity: 'P2', status: 'failed' }] },
    scorecard: { overall_weighted_score: 0.87, verdict: 'PASS' },
  };
  const reviewStatus = { type: 'changes_requested' };
  const cards = buildCards({ pipelineResult, reviewStatus, data: { rainfall: Array(94), disasters: Array(24) }, logicCheck: { warnings: [] }, hardGateWarnings: [] });
  return <main style={{ background: '#0b1323', minHeight: '100vh', padding: '32px', fontFamily: 'system-ui, sans-serif' }}>
    <div style={{ maxWidth: 1200, margin: '0 auto' }}>
      <p style={{ color: '#93c5fd', margin: '0 0 18px' }}>版面預覽 · 依截圖狀態示意，非即時檢核結果</p>
      <FlowStatusPanel cards={cards} pipelineResult={pipelineResult} reviewStatus={reviewStatus} />
    </div>
  </main>;
}
