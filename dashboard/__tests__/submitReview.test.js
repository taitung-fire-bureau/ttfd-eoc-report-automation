import { submitReview } from '../lib/submitReview';
const replacement = { success: false, reasonCode: 'REPORT_REPLACEMENT_CONFIRMATION', replacement: { runId: 'old', reportSeq: 1, approvedAt: '2026-09-20' } };
const response = value => Promise.resolve({ json: async () => value });
test('cancel replacement keeps original request unapproved', async () => {
  const fetcher = jest.fn(() => response(replacement));
  expect(await submitReview({ decision: 'approved' }, fetcher, () => false)).toEqual({ cancelled: true });
  expect(fetcher).toHaveBeenCalledTimes(1);
});
test('acknowledges exact previous run, no automatic repeat if baseline changes again', async () => {
  const fetcher = jest.fn().mockImplementationOnce(() => response(replacement)).mockImplementationOnce(() => response({ ...replacement, replacement: { runId: 'concurrent' } }));
  const confirm = jest.fn(() => true);
  const result = await submitReview({ decision: 'approved' }, fetcher, confirm);
  expect(JSON.parse(fetcher.mock.calls[1][1].body).replacementRunId).toBe('old');
  expect(result.replacement.runId).toBe('concurrent');
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('基準'));
});
