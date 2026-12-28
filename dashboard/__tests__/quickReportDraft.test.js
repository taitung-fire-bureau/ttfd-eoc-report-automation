import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import QuickReportDraft from '../components/QuickReportDraft';
import handler from '../pages/api/report-layout-preview';
import { getUserFromRequest, canCreateHitlSession } from '../lib/auth';
import { runBoardQuery } from '../lib/boardQueryRunner';
import { issueArtifactToken } from '../lib/artifactTokens';

jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canCreateHitlSession: jest.fn() }));
jest.mock('../lib/boardQueryRunner', () => ({ runBoardQuery: jest.fn() }));
jest.mock('../lib/artifactTokens', () => ({ issueArtifactToken: jest.fn(() => 'draft-token') }));

beforeEach(() => {
  jest.clearAllMocks();
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});

const result = { ok: true, md: '# 測試草稿\n\n## 災害基本資料\n\n### 停電資訊\n', event: '測試', seq: 2, sources: [], snapshotId: 'LAYOUT-test', warnings: [], sourceUsed: 'db' };

test('one click generates; edit and download uses current text and draft mode', async () => {
  global.fetch = jest.fn().mockResolvedValueOnce({ ok: true, json: async () => result })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ ok: true, downloadToken: 'fresh-draft' }) });
  const click = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  render(<QuickReportDraft user={{ role: 'editor' }} event="測試" seq={2} />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  await screen.findByText('測試草稿');
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ event: '測試', seq: 2 });
  fireEvent.click(screen.getByRole('button', { name: '編輯內容' }));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '# 調整後草稿\n<script>bad</script>' } });
  fireEvent.click(screen.getByRole('button', { name: '下載 Word 草稿' }));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toMatchObject({ md: '# 調整後草稿\n<script>bad</script>', draftType: 'layout' });
  await waitFor(() => expect(click).toHaveBeenCalled());
  fireEvent.click(screen.getByRole('button', { name: '預覽' }));
  expect(document.querySelector('.draft-paper script')).toBeNull();
  expect(screen.getByText('<script>bad</script>')).toBeTruthy();
  click.mockRestore();
});

test('network failure is shown and no download is enabled', async () => {
  global.fetch = jest.fn().mockRejectedValue(new Error('測試連線失敗'));
  render(<QuickReportDraft user={{ role: 'editor' }} />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('連線失敗或伺服器暫時無法回應，請稍後再試。');
  expect(screen.getByRole('button', { name: '下載 Word 草稿' })).toBeDisabled();
});

test('backup source and unavailable board are visibly identified', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ ...result,
    boardAvailable: false, seq: null, riverSelection: { mode: 'snapshot', reason_text: '看板資料未取得',
      live_count: 7, cache_count: 1, unavailable_count: 1, alert_count: 2, scope_complete: false } }) });
  render(<QuickReportDraft user={{ role: 'editor' }} event="測試" />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  expect(await screen.findByText(/章節骨架（未取得看板報次）/)).toBeTruthy();
  expect(screen.getByRole('status')).toHaveTextContent('已啟動保存快照備援');
  expect(screen.getByRole('status')).toHaveTextContent('即時 7 站／快照備援 1 站／無有效資料 1 站');
  expect(screen.getByRole('status')).toHaveTextContent('有效觀測達警戒 2 站');
  expect(screen.getByRole('status')).toHaveTextContent('目前測站名單未完整取得');
  expect(screen.queryByText(/第 null 報/)).toBeNull();
});

function response() { const res = {}; res.status = jest.fn(() => res); res.json = jest.fn(() => res); return res; }

test('quick draft shows eight personnel/vehicle groups without changing body cells', async () => {
  const headers = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)', ...['消防', '義消', '民間', '警察', '義警', '民防', '國軍', '海巡'].flatMap(name => [`${name}(人)`, `${name}(車)`])];
  const row = ['臺東市', ...Array(18).fill('未提供'), '0'];
  const md = [headers, headers.map(() => '---'), row].map(cells => `| ${cells.join(' | ')} |`).join('\n');
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ ...result, md }) });
  render(<QuickReportDraft user={{ role: 'editor' }} />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  await screen.findByRole('columnheader', { name: '其他（海巡）' });
  const table = document.querySelector('.dispatch-report-table');
  expect(table.querySelectorAll('thead tr')).toHaveLength(3);
  expect(table.querySelectorAll('th[colspan="2"]')).toHaveLength(8);
  expect([...table.querySelectorAll('tbody td')].map(cell => cell.textContent)).toEqual(row);
});

test('API enforces auth and validation before running data collection', async () => {
  let res = response();
  getUserFromRequest.mockReturnValue(null);
  await handler({ method: 'POST', body: {} }, res);
  expect(res.status).toHaveBeenCalledWith(401);
  getUserFromRequest.mockReturnValue({ role: 'editor' });
  canCreateHitlSession.mockReturnValue(true);
  res = response();
  await handler({ method: 'POST', body: { seq: -1 } }, res);
  expect(res.status).toHaveBeenCalledWith(400);
  expect(runBoardQuery).not.toHaveBeenCalled();
});

test('API ignores forged publication fields and only issues draft token', async () => {
  getUserFromRequest.mockReturnValue({ role: 'editor' });
  canCreateHitlSession.mockReturnValue(true);
  runBoardQuery.mockResolvedValue({ status: 0, stdout: JSON.stringify({ ok: true, md: 'body', docx_path: 'draft.docx', artifact_sha256: 'hash', publication_allowed: true,
    board_available: false, river_selection: { mode: 'snapshot', cache_count: 9 } }) });
  const res = response();
  await handler({ method: 'POST', body: { event: '測試', seq: 1, action: 'render_docx', draft: false, publicationAllowed: true } }, res);
  expect(runBoardQuery).toHaveBeenCalledWith({ action: 'layout_preview', event: '測試', seq: 1 }, 90000);
  expect(issueArtifactToken).toHaveBeenCalledWith({ filePath: 'draft.docx', kind: 'draft', sha256: 'hash' });
  expect(res.json).toHaveBeenCalledWith(expect.objectContaining({ isDraft: true, publicationAllowed: false, comparisonStatus: 'not_run' }));
  expect(res.json).toHaveBeenCalledWith(expect.objectContaining({ boardAvailable: false, riverSelection: { mode: 'snapshot', cache_count: 9 } }));
});

test('quick draft distinguishes refreshed sources from saved import versions', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ ...result,
    refreshStatus: [
      { label: '中央氣象署雨量', status: '已重新擷取', source_time: '2026-10-23T21:00:00+08:00', detail: '' },
      { label: 'EMIC A3a', status: '沿用人工選定匯入版本', source_time: '2026-10-23T17:19:00+08:00', detail: '請匯入新報並選用。' },
    ] }) });
  render(<QuickReportDraft user={{ role: 'editor' }} event="測試" />);
  fireEvent.click(screen.getByRole('button', { name: '快速產報（不比對）' }));
  expect(await screen.findByText('中央氣象署雨量：已重新擷取')).toBeTruthy();
  expect(screen.getByText('EMIC A3a：沿用人工選定匯入版本')).toBeTruthy();
  expect(screen.getByText(/請匯入新報並選用/)).toHaveTextContent('17:19');
});
