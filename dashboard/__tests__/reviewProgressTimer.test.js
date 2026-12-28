import {render, screen, act} from '@testing-library/react';
import ReviewProgressTimer from '../components/ReviewProgressTimer';

test('timer advances, cleans up and resets for the next check', () => {
  jest.useFakeTimers();
  try {
    const view=render(<ReviewProgressTimer />);
    expect(view.container.querySelectorAll('animateTransform')).toHaveLength(4);
    expect(view.container.querySelector('animateTransform').getAttribute('repeatCount')).toBe('indefinite');
    expect(screen.getByRole('timer').textContent).toContain('00:00');
    act(()=>jest.advanceTimersByTime(65000));
    expect(screen.getByRole('timer').textContent).toContain('01:05');
    view.unmount();
    expect(jest.getTimerCount()).toBe(0);
    render(<ReviewProgressTimer />);
    expect(screen.getByRole('timer').textContent).toContain('00:00');
  } finally {jest.useRealTimers();}
});
