import { fireEvent, render, screen, within, act } from '@testing-library/react';
import PipelineHomeTemplate from '../components/PipelineHomeTemplate';
jest.mock('../components/FlowStatusPanel', () => () => null);
jest.mock('../components/ReviewEvidenceHistory', () => () => null);
jest.mock('../lib/reportMarkdown', () => ({ renderReportHtml: () => '' }));
const result = { publicationAllowed: true, scorecard: { overall_weighted_score: 0.95 } };

test('approval receives the review document window and shows pending feedback', async () => {
  const frame = document.createElement('iframe'); document.body.appendChild(frame);
  let finish;
  const send = jest.fn(() => new Promise(resolve => { finish = resolve; }));
  const view = render(<PipelineHomeTemplate showReportModal pipelineResult={result}
    submitHumanReview={send} reviewNotes="已查證：現況確認" />, {container:frame.contentDocument.body});
  fireEvent.click(within(frame.contentDocument.body).getByRole('button', {name:'核准原始草稿'}));
  expect(send).toHaveBeenCalledWith('approved', frame.contentWindow);
  expect(within(frame.contentDocument.body).getByRole('button', {name:'正在送出核准…'}).disabled).toBe(true);
  await act(async () => finish());
  view.unmount(); frame.remove();
});
test('revision confirmation preserves notes and does not submit; return is available at bottom', () => {
  const apply = jest.fn(), send = jest.fn(), back = jest.fn();
  const props = { showReportModal: true, pipelineResult: { ...result, revisionVersion: 1 },
    reviewNotes: '已查證：確認內容', setReviewNotes: apply, submitHumanReview: send,
    onReturnToParentReview: back };
  const { rerender } = render(<PipelineHomeTemplate {...props} />);
  expect(screen.getByRole('button', { name: '核准第 1 版修訂' }).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: '我已比對修訂且事實未變更，帶入確認說明' }));
  expect(apply).toHaveBeenCalledWith('已查證：確認內容\n已確認文字修訂未變更事實。');
  expect(send).not.toHaveBeenCalled();
  rerender(<PipelineHomeTemplate {...props} reviewNotes={apply.mock.calls[0][0]} />);
  expect(screen.getByRole('button', { name: '核准第 1 版修訂' }).disabled).toBe(false);
  fireEvent.click(screen.getAllByRole('button', { name: '← 返回上一版報告審核' }).at(-1));
  expect(back).toHaveBeenCalledTimes(1);
});
test('cancel correction leaves review open and never sends a decision', () => {
  const send = jest.fn(); const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
  render(<PipelineHomeTemplate showReportModal pipelineResult={result} reviewNotes="尚待查證" submitHumanReview={send} />);
  fireEvent.click(screen.getByRole('button', { name: '標記需修正' }));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('結束本次審核'));
  expect(send).not.toHaveBeenCalled(); confirm.mockRestore();
});
test('resolved review cannot be submitted again', () => {
  render(<PipelineHomeTemplate showReportModal pipelineResult={result} reviewNotes="已查證：確認內容" reviewDecision="changes_requested" />);
  expect(screen.getByRole('button', { name: '核准原始草稿' }).disabled).toBe(true);
  expect(screen.getByRole('button', { name: '標記需修正' }).disabled).toBe(true);
  expect(screen.getByText(/本次審核已送出並結束/)).toBeTruthy();
});
