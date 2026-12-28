import { act, render, screen } from '@testing-library/react';
import FlowStatusPanel from '../components/FlowStatusPanel';

test('retains the final time, excludes human review waiting, and resets for the next run', () => {
  jest.useFakeTimers();
  jest.setSystemTime(100000);
  const cards = [{ id: 'Agent B', state: 'running', title: '品質評分' }];
  const { rerender } = render(<FlowStatusPanel cards={cards} running startedAt={100000} />);
  act(() => jest.advanceTimersByTime(65000));
  rerender(<FlowStatusPanel cards={cards} running={false} startedAt={100000} />);
  expect(screen.getByLabelText('本次執行總耗時').textContent).toContain('01:05');
  act(() => jest.advanceTimersByTime(120000));
  expect(screen.getByLabelText('本次執行總耗時').textContent).toContain('01:05');
  rerender(<FlowStatusPanel cards={cards} running startedAt={285000} />);
  expect(screen.getByLabelText('目前執行階段').textContent).toContain('00:00');
  rerender(<FlowStatusPanel cards={[]} running={false} startedAt={null} />);
  expect(screen.queryByLabelText('本次執行總耗時')).toBeNull();
  jest.useRealTimers();
});
