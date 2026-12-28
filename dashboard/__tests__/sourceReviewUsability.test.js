import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import SourceReviewCandidates from '../components/SourceReviewCandidates';
import SourceConfirmationPanel from '../components/SourceConfirmationPanel';
import ReportSourcesPanel from '../components/ReportSourcesPanel';

afterEach(() => { delete global.fetch; });

test('zero findings distinguishes checked scope from inability to assess', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ success: true, sessionId: 's', runId: 'r', findings: [], coverage: [
    { rule: 'route_heading', label: '航線名稱', status: 'checked', finding_count: 0, limits: '只涵蓋部分航線' },
    { rule: 'multiple_dates', label: '交通日期', status: 'undetermined', limits: '日期寫法不支援' },
    { rule: 'water_count', label: '供水統計期間', status: 'no_data', limits: '缺結構資料' },
  ] }) });
  render(<SourceReviewCandidates sessionId="s" />);
  const heading = await screen.findByText('本次檢查範圍與限制（點選展開／收合）');
  expect(heading.parentElement.open).toBe(false);
  fireEvent.click(heading);
  expect(heading.parentElement.open).toBe(true);
  expect(screen.getByText(/已執行有限規則，未發現本類疑點/)).toBeTruthy();
  expect(screen.getByText(/資料或寫法未符合本規則，無法判斷/)).toBeTruthy();
  expect(screen.getByText(/缺少本類可檢查資料，無法判斷/)).toBeTruthy();
  expect(screen.getByText(/零項不代表全部正確/)).toBeTruthy();
});

test('water difference shows both source references and hands off the same candidate', async () => {
  const item = { kind: 'water_count', department: '自來水單位', evidence_id: 'E-water', quote: '曾經停水12,176戶', question: '請核對統計期間', structured_source: { value: '176', source_record_id: 'water#136', source_field: 'water.affect', observation_time: '2026-09-17' } };
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ success: true, sessionId: 's', runId: 'r', findings: [item] }) });
  const open = jest.fn();
  render(<SourceReviewCandidates sessionId="s" onReviewCandidate={open} />);
  fireEvent.click(await screen.findByText('1. 自來水單位｜供水統計期間待確認'));
  expect(screen.getByText(/結構表影響戶數：176 戶/).textContent).toContain('water#136');
  expect(screen.getByText('曾經停水12,176戶')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '前往填寫查證紀錄' }));
  expect(open).toHaveBeenCalledWith({ ...item, sessionId: 's' });
});

test('source list searches descriptions and keeps entries collapsed', () => {
  render(<ReportSourcesPanel sources={[{ evidenceId: 'E1', label: '觀光處', summary: '航線' }, { evidenceId: 'E2', label: '氣象署', summary: '雨量' }]} />);
  expect(screen.getByText('來源編號：E1').closest('details').open).toBe(false);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '雨量' } });
  expect(screen.queryByText('來源編號：E1')).toBeNull();
  expect(screen.getByText('來源編號：E2')).toBeTruthy();
});

test('linked record reduces unrecorded count and offers edit', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ success: true, sessionId: 's', runId: 'r', findings: [{ kind: 'route_heading', evidence_id: 'E1', quote: '原文', confirmation: { id: 'record' } }] }) });
  render(<SourceReviewCandidates sessionId="s" onReviewCandidate={() => {}} />);
  await screen.findByText('來源內容待確認（0 項未登錄／共 1 項）');
  fireEvent.click(screen.getByText(/航線名稱待確認/));
  expect(screen.getByRole('button', { name: '查看／修改查證紀錄' })).toBeTruthy();
});

test('save updates banner and subsequent submit updates same record', async () => {
  const candidate = { sessionId: 's', kind: 'route_heading', evidence_id: 'E1', department: '觀光處', quote: '原文' };
  const record = { id: 'record', version: 1, department: '觀光處', contact: '值勤員', result: '待回覆', evidenceIds: ['E1'] };
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ success: true, confirmation: record }) });
  render(<SourceConfirmationPanel session={{ id: 's', draftReport: { sources: [{ evidence_id: 'E1' }] } }} canRecord candidateRequest={candidate} onSaved={() => {}} />);
  fireEvent.change(screen.getByLabelText('聯繫對象'), { target: { value: '值勤員' } });
  fireEvent.change(screen.getByLabelText('確認結果／更正原因'), { target: { value: '待回覆' } });
  fireEvent.submit(screen.getByRole('button', { name: '保存查證紀錄' }).closest('form'));
  await screen.findByText('本次問題（已登錄查證紀錄）');
  fireEvent.submit(screen.getByRole('button', { name: '更新查證紀錄' }).closest('form'));
  await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(2));
  expect(JSON.parse(global.fetch.mock.calls[1][1].body).recordId).toBe('record');
});
