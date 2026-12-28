import { fireEvent, render, screen } from '@testing-library/react';
import BoardDraftPreview from '../components/BoardDraftPreview';
jest.mock('../lib/reportMarkdown', () => ({ renderReportHtml: x => x }));

test('inline DB preview keeps the result visible without a destructive close action', () => {
  render(<BoardDraftPreview inline draft={{ md: '保留的草稿', reviewId: 'DB-REVIEW-retained' }} />);
  expect(screen.getByRole('region', { name: 'DB 草稿預覽' })).toBeTruthy();
  expect(screen.getByRole('region', { name: 'DB 草稿預覽' }).style.width).toBe('100%');
  expect(screen.getByRole('region', { name: 'DB 草稿預覽' }).style.maxHeight).toBe('none');
  expect(screen.queryByRole('button', { name: '關閉 DB 草稿' })).toBeNull();
  expect(screen.getByText('保留的草稿')).toBeTruthy();
});
test('DB advice stays a draft and offers no approval action', () => {
  const close = jest.fn();
  render(<BoardDraftPreview onClose={close} draft={{ md: '測試正文', reviewId: 'DB-REVIEW-test', downloadToken: 'draft-token',
    chapterReview: { status: 'unavailable', reason: '模型未回應' } }} />);
  expect(screen.getByRole('dialog', { name: 'DB 草稿預覽' })).toBeTruthy();
  expect(screen.getByText(/DB-REVIEW-test/)).toBeTruthy();
  expect(screen.getByText(/逐章建議未完成/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /核准/ })).toBeNull();
  expect(screen.getByRole('link', { name: '下載未核准草稿' }).getAttribute('href')).toContain('draft-token');
  fireEvent.click(screen.getAllByRole('button', { name: '關閉 DB 草稿' })[1]);
  expect(close).toHaveBeenCalledTimes(1);
});
