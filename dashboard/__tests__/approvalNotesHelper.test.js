import { fireEvent, render, screen } from '@testing-library/react';
import ApprovalNotesHelper from '../components/ApprovalNotesHelper';
import { approvalBlockers } from '../lib/approvalReadiness';

function complete() {
  fireEvent.change(screen.getByLabelText('實際查證時間'), { target: { value: '2026-09-19T23:40' } });
  fireEvent.change(screen.getByLabelText('查證局處、對象及範圍'), { target: { value: '社會處／收容安置' } });
  fireEvent.click(screen.getByRole('checkbox'));
}
test('requires actual details and explicit confirmation, applies only on click', () => {
  const apply = jest.fn();
  render(<ApprovalNotesHelper onApply={apply} />);
  const button = screen.getByRole('button', { name: '帶入核准說明' });
  expect(button.disabled).toBe(true);
  complete();
  expect(apply).not.toHaveBeenCalled();
  fireEvent.click(button);
  expect(apply).toHaveBeenCalledWith(expect.stringMatching(/^已查證：於 2026-09-19 23:40/));
  expect(apply.mock.calls[0][0]).toContain('社會處／收容安置');
  fireEvent.change(screen.getByLabelText('查證方式'), { target: { value: '以電話向局處承辦人確認' } });
  expect(button.disabled).toBe(true);
});
test('existing notes are not overwritten when replacement is cancelled', () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
  const apply = jest.fn();
  render(<ApprovalNotesHelper notes="原有查證記錄" onApply={apply} />);
  complete(); fireEvent.click(screen.getByRole('button', { name: '帶入核准說明' }));
  expect(confirm).toHaveBeenCalled(); expect(apply).not.toHaveBeenCalled();
  confirm.mockRestore();
});
const passed = { publicationAllowed: true, scorecard: { overall_weighted_score: 0.95 }, formatGate: { violations: [{ requires_confirmation: true }] } };
test('approval reasons explain freshness, numeric block and closed review separately', () => {
  expect(approvalBlockers(passed, '0.0')).toEqual([expect.stringContaining('尚缺時效查證說明')]);
  expect(approvalBlockers(passed, '已查證：電話確認維持原況')).toEqual([]);
  expect(approvalBlockers({ ...passed, publicationAllowed: false }, '已查證：電話確認維持原況')).toEqual([expect.stringContaining('自動數值檢核')]);
  expect(approvalBlockers(passed, '已查證：電話確認', 'changes_requested')).toEqual([expect.stringContaining('審核已送出並結束')]);
});

test('defaults to local current time and adjacent action uses the same confirmed content', () => {
  jest.useFakeTimers().setSystemTime(new Date(2026, 8, 20, 9, 7));
  try {
    const apply = jest.fn();
    render(<ApprovalNotesHelper notesId="notes" onApply={apply} />);
    expect(screen.getByLabelText('實際查證時間').value).toBe('2026-09-20T09:07');
    const adjacent = screen.getByRole('button', { name: '帶入上方查證內容' });
    expect(adjacent.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('查證局處、對象及範圍'), { target: { value: '社會處／收容通報' } });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(adjacent);
    expect(apply).toHaveBeenCalledWith(expect.stringContaining('2026-09-20 09:07'));
    fireEvent.change(screen.getByLabelText('實際查證時間'), { target: { value: '2026-09-20T08:00' } });
    expect(adjacent.disabled).toBe(true);
    expect(screen.getByLabelText('實際查證時間').value).toBe('2026-09-20T08:00');
  } finally { jest.useRealTimers(); }
});
