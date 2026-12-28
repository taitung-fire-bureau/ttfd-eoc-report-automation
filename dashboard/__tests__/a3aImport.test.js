import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import A3aImportDialog from '../components/A3aImportDialog';
import QuickReportDraft from '../components/QuickReportDraft';
import handler from '../pages/api/emic-a3a-import';
import layoutHandler from '../pages/api/report-layout-preview';
import { getUserFromRequest, canCreateHitlSession } from '../lib/auth';
import { runBoardQuery } from '../lib/boardQueryRunner';
import { a3aSelectionKey } from '../lib/useA3aSelection';

jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canCreateHitlSession: jest.fn() }));
jest.mock('../lib/boardQueryRunner', () => ({ runBoardQuery: jest.fn() }));
jest.mock('../lib/artifactTokens', () => ({ issueArtifactToken: jest.fn(() => 'draft-token') }));

const importId = `A3A-${'a'.repeat(64)}`;
const record = { import_id: importId, target_event: '測試颱風應變中心', file_name: 'A3a.xlsx',
  metadata: { source_event: '測試颱風', report_no: '第 3 報', source_time: '2026-10-23T18:00:00+08:00' },
  imported_at: '2026-10-23T20:00:00+08:00', coverage: { town_count: 16 }, warnings: [] };
const preview = { headers: ['鄉鎮市', '消防(人)'], rows: [{ town: '臺東市', values: { '消防(人)': 0 } }],
  metadata: record.metadata, coverage: { town_count: 16, mapped_field_count: 19, missing_cell_count: 1 },
  warnings: ['1 格未提供，不代表無出動。'] };
const ok = value => ({ ok: true, json: async () => ({ ok: true, ...value }) });
function response() { const res = {}; res.setHeader = jest.fn(); res.status = jest.fn(() => res); res.json = jest.fn(() => res); return res; }

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  getUserFromRequest.mockReturnValue({ id: 'editor-1', role: 'editor' });
  canCreateHitlSession.mockReturnValue(true);
});

test('preview retains zero; source metadata is read-only; confirmation saves and selects one version', async () => {
  global.fetch = jest.fn().mockResolvedValueOnce(ok({ records: [] })).mockResolvedValueOnce(ok({ preview })).mockResolvedValueOnce(ok({ record }));
  const selected = jest.fn();
  render(<A3aImportDialog event={record.target_event} allowed onSelect={selected} />);
  fireEvent.click(screen.getByRole('button', { name: '匯入／選擇 EMIC A3a' }));
  await screen.findByText('此事件尚無已保存的匯入版本。');
  fireEvent.change(screen.getByLabelText(/A3a Excel／ODS 檔案/), { target: { files: [new File(['fixture'], 'A3a.xlsx')] } });
  await screen.findByRole('cell', { name: '0' });
  expect(screen.getByLabelText('來源事件')).toHaveAttribute('readonly');
  const save = screen.getByRole('button', { name: '保存並選用此版本' });
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(save);
  await waitFor(() => expect(selected).toHaveBeenCalledWith(record));
  expect(JSON.parse(fetch.mock.calls[2][1].body)).toMatchObject({ operation: 'save', targetEvent: record.target_event,
    reviewConfirmed: true, metadata: record.metadata });
});

test('selected import goes into quick generation and is cleared on event switch', async () => {
  global.fetch = jest.fn().mockResolvedValueOnce(ok({ records: [record] })).mockResolvedValue(ok({ md: '# 草稿',
    event: record.target_event, seq: 1, sources: [], warnings: [], snapshotId: 'LAYOUT-test', dispatchImport: record }));
  const view = render(<QuickReportDraft event={record.target_event} seq={1} user={{ role: 'editor' }} />);
  fireEvent.click(screen.getByRole('button', { name: '匯入／選擇 EMIC A3a' }));
  fireEvent.click(await screen.findByRole('button', { name: '引用此版本' }));
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  await screen.findByText('草稿');
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ event: record.target_event, seq: 1, a3aImportId: importId });
  view.rerender(<QuickReportDraft event="另一颱風" seq={2} user={{ role: 'editor' }} />);
  fireEvent.click(screen.getByRole('button', { name: '重新產生' }));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3));
  expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual({ event: '另一颱風', seq: 2 });
});

test('explicit A3a selection survives remount and is verified before generation', async () => {
  const user = { id: 'editor-1', role: 'editor' };
  global.fetch = jest.fn().mockResolvedValueOnce(ok({ records: [record] })).mockResolvedValueOnce(ok({ records: [record] }))
    .mockResolvedValue(ok({ md: '# 草稿', event: record.target_event, seq: 1, warnings: [], dispatchImport: record }));
  const first = render(<QuickReportDraft event={record.target_event} seq={1} user={user} />);
  fireEvent.click(screen.getByRole('button', { name: '匯入／選擇 EMIC A3a' }));
  fireEvent.click(await screen.findByRole('button', { name: '引用此版本' }));
  expect(localStorage.getItem(a3aSelectionKey(user.id, record.target_event))).toBe(importId);
  first.unmount();
  render(<QuickReportDraft event={record.target_event} seq={1} user={user} />);
  expect(screen.getByRole('button', { name: '快速產報（不比對）' })).toBeDisabled();
  await screen.findByText(/已恢復此帳號在本瀏覽器/);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  await screen.findByText('草稿');
  expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual({ event: record.target_event, seq: 1, a3aImportId: importId });
});

test('saved selection is isolated by account and event and never defaults to newest', async () => {
  localStorage.setItem(a3aSelectionKey('editor-1', record.target_event), importId);
  global.fetch = jest.fn().mockResolvedValue(ok({ records: [record] }));
  const view = render(<QuickReportDraft event={record.target_event} user={{ id: 'editor-2', role: 'editor' }} />);
  expect(screen.getByText(/柒章尚未選用 A3a/)).toBeInTheDocument();
  view.rerender(<QuickReportDraft event="另一事件" user={{ id: 'editor-1', role: 'editor' }} />);
  expect(screen.getByText(/柒章尚未選用 A3a/)).toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
  view.rerender(<QuickReportDraft event={record.target_event} user={{ id: 'editor-1', role: 'editor' }} />);
  await screen.findByText(/已恢復此帳號在本瀏覽器/);
  fireEvent.click(screen.getByRole('button', { name: '取消引用，使用看板資料' }));
  expect(localStorage.getItem(a3aSelectionKey('editor-1', record.target_event))).toBeNull();
});

test('unavailable saved version blocks silent empty report and supports explicit cancellation', async () => {
  const key = a3aSelectionKey('editor-1', record.target_event);
  localStorage.setItem(key, importId);
  global.fetch = jest.fn().mockResolvedValue(ok({ records: [{ ...record, import_id: `A3A-${'b'.repeat(64)}` }] }));
  render(<QuickReportDraft event={record.target_event} user={{ id: 'editor-1', role: 'editor' }} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('先前選用的 A3a 版本目前不可用');
  expect(screen.getByRole('button', { name: '快速產報（不比對）' })).toBeDisabled();
  expect(localStorage.getItem(key)).toBe(importId);
  fireEvent.click(screen.getByRole('button', { name: '取消先前引用，使用看板資料' }));
  expect(localStorage.getItem(key)).toBeNull();
  expect(screen.getByRole('button', { name: '快速產報（不比對）' })).toBeEnabled();
});

test('failed restore retains selection for retry and does not silently generate without it', async () => {
  const key = a3aSelectionKey('editor-1', record.target_event);
  localStorage.setItem(key, importId);
  global.fetch = jest.fn().mockRejectedValue(new Error('連線失敗'));
  render(<QuickReportDraft event={record.target_event} user={{ id: 'editor-1', role: 'editor' }} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('連線失敗');
  expect(screen.getByRole('button', { name: '快速產報（不比對）' })).toBeDisabled();
  expect(localStorage.getItem(key)).toBe(importId);
});

test('late response from previous event cannot restore that event selection', async () => {
  localStorage.setItem(a3aSelectionKey('editor-1', record.target_event), importId);
  let finish;
  global.fetch = jest.fn(() => new Promise(resolve => { finish = resolve; }));
  const user = { id: 'editor-1', role: 'editor' };
  const view = render(<QuickReportDraft event={record.target_event} user={user} />);
  view.rerender(<QuickReportDraft event="另一事件" user={user} />);
  finish(ok({ records: [record] }));
  await waitFor(() => expect(screen.getByText(/柒章尚未選用 A3a/)).toBeInTheDocument());
  expect(screen.queryByText(/柒章採用：/)).toBeNull();
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true);
});

test('parse failure is visible and cannot be saved', async () => {
  global.fetch = jest.fn().mockResolvedValueOnce(ok({ records: [] })).mockResolvedValueOnce({ ok: false, json: async () => ({ ok: false, errorType: 'business', errorCode: 'VALIDATION_ERROR', error: '表頭無法辨識' }) });
  render(<A3aImportDialog event={record.target_event} allowed onSelect={jest.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: '匯入／選擇 EMIC A3a' }));
  await screen.findByText('此事件尚無已保存的匯入版本。');
  fireEvent.change(screen.getByLabelText(/A3a Excel／ODS 檔案/), { target: { files: [new File(['bad'], 'A3a.ods')] } });
  expect(await screen.findByRole('alert')).toHaveTextContent('表頭無法辨識');
  expect(screen.queryByRole('button', { name: '保存並選用此版本' })).toBeNull();
});

test('import endpoint requires role, validates bounded files and ignores client actor/action', async () => {
  let res = response();
  getUserFromRequest.mockReturnValue(null);
  await handler({ method: 'POST', body: { operation: 'list', targetEvent: 'x' } }, res);
  expect(res.status).toHaveBeenCalledWith(401);
  getUserFromRequest.mockReturnValue({ id: 'editor-1', role: 'editor' });
  canCreateHitlSession.mockReturnValue(false);
  res = response();
  await handler({ method: 'POST', body: { operation: 'list', targetEvent: 'x' } }, res);
  expect(res.status).toHaveBeenCalledWith(403);
  canCreateHitlSession.mockReturnValue(true);
  res = response();
  await handler({ method: 'POST', body: { operation: 'preview', fileName: '../x.xlsx', fileBase64: 'AAAA' } }, res);
  expect(res.status).toHaveBeenCalledWith(400);
  expect(runBoardQuery).not.toHaveBeenCalled();
  runBoardQuery.mockResolvedValue({ status: 0, stdout: JSON.stringify({ ok: true, record }) });
  res = response();
  await handler({ method: 'POST', body: { operation: 'save', fileName: 'A3a.xlsx', fileBase64: 'AAAA',
    targetEvent: 'x', metadata: record.metadata, reviewConfirmed: true, action: 'generate', actor: { id: 'admin' } } }, res);
  expect(runBoardQuery).toHaveBeenCalledWith(expect.objectContaining({ action: 'a3a_import', actor: { id: 'editor-1', role: 'editor' } }), 30000);
  expect(res.status).toHaveBeenCalledWith(200);
});

test('quick API rejects invalid import and forwards only a valid selection', async () => {
  let res = response();
  await layoutHandler({ method: 'POST', body: { event: 'x', a3aImportId: '../escape' } }, res);
  expect(res.status).toHaveBeenCalledWith(400);
  expect(runBoardQuery).not.toHaveBeenCalled();
  runBoardQuery.mockResolvedValue({ status: 0, stdout: JSON.stringify({ ok: true, docx_path: 'draft.docx', artifact_sha256: 'sha', dispatch_import: record }) });
  res = response();
  await layoutHandler({ method: 'POST', body: { event: 'x', seq: 1, a3aImportId: importId } }, res);
  expect(runBoardQuery).toHaveBeenCalledWith({ action: 'layout_preview', event: 'x', seq: 1, a3aImportId: importId }, 90000);
  expect(res.json).toHaveBeenCalledWith(expect.objectContaining({ dispatchImport: record, comparisonStatus: 'not_run', publicationAllowed: false }));
});
