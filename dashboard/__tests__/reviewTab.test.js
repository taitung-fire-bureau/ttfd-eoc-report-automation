import { fireEvent, render, screen, act } from '@testing-library/react';
import ReviewTab from '../components/ReviewTab';

test('blocked automatic tab has a manual retry and never submits a decision', () => {
  const close = jest.fn();
  const open = jest.spyOn(window, 'open').mockReturnValue(null);
  render(<ReviewTab onClose={close}><p>審核內容</p></ReviewTab>);
  expect(open).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '開啟／切換至人工審核分頁' }));
  expect(open).toHaveBeenCalledTimes(2);
  expect(close).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '返回正式產報頁' }));
  expect(close).toHaveBeenCalledTimes(1);
  open.mockRestore();
});

test('tab keeps React callbacks live and closes when leaving the review', () => {
  const doc = document.implementation.createHTMLDocument('A6');
  const child = { document: doc, focus: jest.fn(), close: jest.fn(), closed: false };
  const open = jest.spyOn(window, 'open').mockReturnValue(child);
  const save = jest.fn();
  const { unmount } = render(<ReviewTab><button onClick={save}>保存</button></ReviewTab>);
  act(() => doc.querySelector('button').dispatchEvent(new MouseEvent('click', { bubbles: true })));
  expect(save).toHaveBeenCalledTimes(1);
  expect(child.focus).toHaveBeenCalled();
  unmount();
  expect(child.close).toHaveBeenCalled();
  open.mockRestore();
});
