import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import SourceReviewCandidates from '../components/SourceReviewCandidates';
afterEach(() => { delete global.fetch; });
test('shows candidate details and does not offer approval', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ success: true, sessionId: 's', runId: 'run', findings: [{ kind: 'route_heading', department: '觀光發展處', quote: '綠島航線：台東⇄蘭嶼', question: '請確認航線', report_lines: [18] }] }) });
  render(<SourceReviewCandidates sessionId="s" />);
  await screen.findByText('1. 觀光發展處｜航線名稱待確認');
  fireEvent.click(screen.getByText('1. 觀光發展處｜航線名稱待確認'));
  expect(screen.getByText('請確認航線')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /核准/ })).toBeNull();
});
test('switching version removes old candidates and errors are explicit', async () => {
  global.fetch = jest.fn().mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, sessionId: 's', runId: 'old', findings: [] }) })
    .mockResolvedValueOnce({ ok: false, json: async () => ({ success: false, error: '本版缺來源快照' }) });
  const view = render(<SourceReviewCandidates sessionId="s" />);
  await screen.findByText('本版報告：old');
  view.rerender(<SourceReviewCandidates sessionId="new" />);
  await waitFor(() => expect(screen.queryByText('本版報告：old')).toBeNull());
  await screen.findByRole('alert');
  expect(screen.queryByText(/本次未找到/)).toBeNull();
});
