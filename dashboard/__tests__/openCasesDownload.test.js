import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import QuickReportDraft from '../components/QuickReportDraft';
import handler from '../pages/api/report-open-cases';
import { getUserFromRequest, canCreateHitlSession } from '../lib/auth';
import { runBoardQuery } from '../lib/boardQueryRunner';

jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canCreateHitlSession: jest.fn() }));
jest.mock('../lib/boardQueryRunner', () => ({ runBoardQuery: jest.fn() }));
const snapshotId = `LAYOUT-${'a'.repeat(32)}`;
const draft = { ok: true, md: '# 草稿', event: '測試', seq: 1, snapshotId, warnings: [], sources: [],
  caseSelection: { download_available: true, mode: 'snapshot' } };
const response = () => {
  const res = {};
  for (const method of ['status', 'json', 'send', 'setHeader']) res[method] = jest.fn(() => res);
  return res;
};
beforeEach(() => {
  jest.clearAllMocks();
  getUserFromRequest.mockReturnValue({ role: 'editor' });
  canCreateHitlSession.mockReturnValue(true);
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});

test('downloads the displayed snapshot beside Word even after editing the draft', async () => {
  global.URL.createObjectURL = jest.fn(() => 'blob:test');
  global.URL.revokeObjectURL = jest.fn();
  global.fetch = jest.fn().mockResolvedValueOnce({ ok: true, json: async () => draft }).mockResolvedValueOnce({
    ok: true, blob: async () => new Blob(['test']), headers: { get: () => "attachment; filename*=UTF-8''%E7%B8%BD%E8%A1%A8.xlsx" },
  });
  const click = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  render(<QuickReportDraft user={{ role: 'editor' }} />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  await screen.findByText('草稿');
  const button = screen.getByRole('button', { name: '下載未結案件總表' });
  expect(button.previousElementSibling).toHaveTextContent('下載 Word 草稿');
  fireEvent.click(screen.getByRole('button', { name: '編輯內容' }));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '# 修改數字' } });
  fireEvent.click(button);
  await waitFor(() => expect(click).toHaveBeenCalled());
  expect(fetch.mock.calls[1][0]).toBe('/api/report-open-cases');
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ snapshotId });
  click.mockRestore();
});

test('no valid case source disables download with explanation', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ ...draft, caseSelection: { download_available: false } }) });
  render(<QuickReportDraft user={{ role: 'editor' }} />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  await screen.findByText('草稿');
  expect(screen.getByRole('button', { name: '下載未結案件總表' })).toBeDisabled();
  expect(screen.getByText(/本報未取得有效案件資料/)).toBeTruthy();
});

test.each([[null, true, 401], [{ role: 'viewer' }, false, 403]])('API authenticates before reading snapshot', async (user, allowed, code) => {
  getUserFromRequest.mockReturnValue(user);
  canCreateHitlSession.mockReturnValue(allowed);
  const res = response();
  await handler({ method: 'POST', body: { snapshotId } }, res);
  expect(res.status).toHaveBeenCalledWith(code);
  expect(runBoardQuery).not.toHaveBeenCalled();
});

test('API rejects traversal and only runs fixed export action', async () => {
  let res = response();
  await handler({ method: 'POST', body: { snapshotId: '../../secrets' } }, res);
  expect(res.status).toHaveBeenCalledWith(400);
  expect(runBoardQuery).not.toHaveBeenCalled();
  runBoardQuery.mockResolvedValue({ status: 0, stdout: JSON.stringify({ ok: true, file_name: '總表.xlsx', file_base64: Buffer.from('xlsx').toString('base64') }) });
  res = response();
  await handler({ method: 'POST', body: { snapshotId, action: 'render_docx', filePath: 'secret' } }, res);
  expect(runBoardQuery).toHaveBeenCalledWith({ action: 'export_open_cases', snapshotId }, 30000);
  expect(res.setHeader).toHaveBeenCalledWith('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
  expect(res.setHeader).toHaveBeenCalledWith('Cache-Control', 'private, no-store');
  expect(res.send).toHaveBeenCalledWith(Buffer.from('xlsx'));
});

test('missing snapshot and timeout remain errors, never empty downloads', async () => {
  runBoardQuery.mockResolvedValue({ status: 0, stdout: JSON.stringify({ ok: false, error: '資料未取得' }) });
  let res = response();
  await handler({ method: 'POST', body: { snapshotId } }, res);
  expect(res.status).toHaveBeenCalledWith(409);
  expect(res.send).not.toHaveBeenCalled();
  runBoardQuery.mockResolvedValue({ timedOut: true });
  res = response();
  await handler({ method: 'POST', body: { snapshotId } }, res);
  expect(res.status).toHaveBeenCalledWith(504);
});
