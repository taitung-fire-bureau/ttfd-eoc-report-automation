import { useState } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import EvidencePicker from '../components/EvidencePicker';

const sources = [
  { evidenceId: 'CWA-001', label: '中央氣象署', summary: '成功鎮雨量 2 mm' },
  { evidenceId: 'FIRE-002', label: '社會處', summary: '收容安置資料' },
];
function Harness() {
  const [value, onChange] = useState([]);
  return <EvidencePicker sources={sources} value={value} onChange={onChange} />;
}
test('searching preserves selection and supports selecting across filtered results', () => {
  render(<Harness />);
  fireEvent.click(screen.getByRole('checkbox', { name: /中央氣象署/ }));
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '收容' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /社會處/ }));
  expect(screen.getByRole('status').textContent).toContain('已選 2 筆');
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } });
  expect(screen.getAllByRole('checkbox').every(input => input.checked)).toBe(true);
  fireEvent.click(screen.getByRole('checkbox', { name: /中央氣象署/ }));
  fireEvent.click(screen.getByRole('button', { name: '只看已選來源' }));
  expect(screen.getAllByRole('checkbox')).toHaveLength(1);
  expect(screen.getByRole('checkbox').checked).toBe(true);
});

test('disabled prop disables checkboxes, search and toggle', () => {
  render(<EvidencePicker sources={sources} value={[]} onChange={() => {}} disabled />);
  screen.getAllByRole('checkbox').forEach(box => expect(box.matches(':disabled')).toBe(true));
  expect(screen.getByRole('searchbox').matches(':disabled')).toBe(true);
  expect(screen.getByRole('button', { name: '只看已選來源' }).matches(':disabled')).toBe(true);
});

test('legend depends on required', () => {
  const view = render(<EvidencePicker sources={sources} value={[]} onChange={() => {}} required />);
  expect(screen.getByText('查證來源（可複選，至少一筆）')).toBeTruthy();
  view.unmount();
  render(<EvidencePicker sources={sources} value={[]} onChange={() => {}} />);
  expect(screen.getByText('參考來源（可複選；純文字排版可不選）')).toBeTruthy();
});

test('empty and duplicate evidence ids are dropped and total reflects dedupe', () => {
  const dirty = [...sources, { evidenceId: 'CWA-001', label: '重複來源', summary: 'dup' }, { evidenceId: '', label: '無編號' }, { label: '缺編號' }];
  render(<EvidencePicker sources={dirty} value={[]} onChange={() => {}} />);
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  expect(screen.getAllByText(/來源編號：CWA-001/)).toHaveLength(1);
  expect(screen.queryByText('重複來源')).toBeNull();
  expect(screen.queryByText('無編號')).toBeNull();
  expect(screen.getByRole('status').textContent).toContain('顯示 2／2 筆');
});

test('Enter in the search box does not submit the enclosing form', () => {
  const submit = jest.fn(event => event.preventDefault());
  render(<form onSubmit={submit}><Harness /><button type="submit">送出</button></form>);
  const notPrevented = fireEvent.keyDown(screen.getByRole('searchbox'), { key: 'Enter', code: 'Enter' });
  expect(notPrevented).toBe(false); // default (implicit form submission) was prevented
  expect(submit).not.toHaveBeenCalled();
});

test('parent disabled fieldset prevents editing during save', () => {
  render(<fieldset disabled><Harness /></fieldset>);
  expect(screen.getByRole('checkbox', { name: /中央氣象署/ }).matches(':disabled')).toBe(true);
  expect(screen.getByRole('searchbox').matches(':disabled')).toBe(true);
});
