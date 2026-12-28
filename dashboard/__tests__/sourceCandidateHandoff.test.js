import { render, screen, fireEvent } from '@testing-library/react';
import SourceConfirmationPanel from '../components/SourceConfirmationPanel';

const session = { id: 's', draftReport: { sources: [{ evidence_id: 'E1', summary: '原文' }] } };
const candidate = { sessionId: 's', department: '觀光發展處', evidence_id: 'E1', quote: '航線原文', question: '請確認航線' };

test('switching an untouched autofilled candidate updates both department and evidence', () => {
  const linkedSession = { ...session, draftReport: { sources: [{ evidence_id: 'E1' }, { evidence_id: 'E3' }] } };
  const view = render(<SourceConfirmationPanel session={linkedSession} canRecord candidateRequest={candidate} />);
  view.rerender(<SourceConfirmationPanel session={linkedSession} canRecord candidateRequest={{ ...candidate, department: '交通及養護工程處', evidence_id: 'E3', quote: '第三項原文' }} />);
  expect(screen.getByLabelText('確認局處').value).toBe('交通及養護工程處');
  expect(screen.getAllByRole('checkbox').filter(box => box.checked)).toEqual([screen.getByRole('checkbox', { name: /來源編號：E3/ })]);
  expect(screen.getByRole('checkbox', { name: /來源編號：E1/ }).checked).toBe(false);
  expect(screen.getByText('第三項原文')).toBeTruthy();
  expect(screen.queryByText('航線原文')).toBeNull();
  expect(screen.getByLabelText('確認結果／更正原因').value).toBe('');
});

test('handoff opens form and selects saved source without fabricating a result or submitting', () => {
  global.fetch = jest.fn();
  render(<SourceConfirmationPanel session={session} canRecord candidateRequest={candidate} />);
  expect(screen.getByText('新增查證紀錄').parentElement.open).toBe(true);
  expect(screen.getByLabelText('確認局處').value).toBe('觀光發展處');
  expect(screen.getByLabelText('聯繫對象').value).toBe('');
  expect(screen.getByLabelText('確認結果／更正原因').value).toBe('');
  expect(screen.getByRole('checkbox', { name: /來源編號：E1/ }).checked).toBe(true);
  expect(global.fetch).not.toHaveBeenCalled();
  delete global.fetch;
});

test('another candidate preserves unsaved work', () => {
  const view = render(<SourceConfirmationPanel session={session} canRecord candidateRequest={candidate} />);
  fireEvent.change(screen.getByLabelText('確認結果／更正原因'), { target: { value: '尚未聯繫，待確認' } });
  view.rerender(<SourceConfirmationPanel session={session} canRecord candidateRequest={{ ...candidate, department: '另一局處' }} />);
  expect(screen.getByLabelText('確認局處').value).toBe('觀光發展處');
  expect(screen.getByLabelText('確認結果／更正原因').value).toBe('尚未聯繫，待確認');
  expect(screen.getByText(/原本未保存/).textContent).toContain('原本未保存');
});

test('unknown evidence is not selected, and another session request is ignored', () => {
  const view = render(<SourceConfirmationPanel session={session} canRecord candidateRequest={{ ...candidate, evidence_id: 'missing' }} />);
  expect(screen.getByRole('checkbox', { name: /來源編號：E1/ }).checked).toBe(false);
  expect(screen.getByText(/未自動連結/).textContent).toContain('未自動連結');
  view.unmount();
  render(<SourceConfirmationPanel session={session} canRecord candidateRequest={{ ...candidate, sessionId: 'other' }} />);
  expect(screen.getByLabelText('確認局處').value).toBe('');
  expect(screen.queryByText('航線原文')).toBeNull();
});

test('read-only user cannot open a recording form', () => {
  render(<SourceConfirmationPanel session={session} canRecord={false} candidateRequest={candidate} />);
  expect(screen.queryByText('新增查證紀錄')).toBeNull();
  expect(screen.getByRole('status').textContent).toContain('沒有新增查證紀錄的權限');
});
