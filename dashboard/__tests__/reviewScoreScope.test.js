import {render, screen} from '@testing-library/react';
import ReviewScoreScope from '../components/ReviewScoreScope';

test('saved revision score is distinct from experimental checks and approval', () => {
  const view = render(<ReviewScoreScope revisionVersion={2} scorecard={{
    overall_weighted_score: .91, verdict: 'PASS', judge_model: 'saved-model',
    faithfulness: .8, context_recall: .9, passing_threshold: .85,
    scoring_coverage: {status:'completed',body_characters:3456},
    rubric_snapshot: {weights:{faithfulness:.4}},
  }} />);
  expect(screen.getByText(/第 2 版修訂 · 品質分數 0.91/)).toBeTruthy();
  expect(screen.getByText(/逐項事實比對：尚未納入本版評分/)).toBeTruthy();
  expect(screen.getByText(/分數不是事實正確率/)).toBeTruthy();
  expect(view.container.textContent).toContain('saved-model');
  expect(view.container.textContent).toContain('40%');
  view.rerender(<ReviewScoreScope scorecard={{overall_weighted_score:.72,verdict:'FAIL',failed_reasons:['來源涵蓋不足']}} />);
  expect(screen.getByText(/原始草稿 · 品質分數 0.72/)).toBeTruthy();
  expect(screen.getByText('來源涵蓋不足')).toBeTruthy();
  expect(view.container.textContent).not.toContain('saved-model');
});

test.each([undefined, {}, {overall_weighted_score:null}, {overall_weighted_score:NaN},
  {overall_weighted_score:.99,ai_quality_status:'AI_QUALITY_UNAVAILABLE'}])('missing assessment is not a pass', scorecard => {
  const {container}=render(<ReviewScoreScope scorecard={scorecard} />);
  expect(screen.getByText(/未取得有效品質分數/)).toBeTruthy();
  expect(container.textContent).not.toContain('品質分數 0.99');
  expect(screen.getByText(/未確認完整正文評分範圍/)).toBeTruthy();
});
