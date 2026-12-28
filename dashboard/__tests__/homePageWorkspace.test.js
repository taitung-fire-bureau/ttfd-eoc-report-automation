import { useEffect, useState } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import HomePageWorkspace from '../components/HomePageWorkspace';

let finishRequest;
let mounts;
function Editor() {
  const [note, setNote] = useState('');
  return <input aria-label="未儲存的修訂" value={note} onChange={event => setNote(event.target.value)} />;
}
function Home({ isPageActive, onResetWorkspace }) {
  const [data, setData] = useState('尚未採集');
  useEffect(() => { mounts += 1; }, []);
  return <main>
    <p>{data}</p><p>{isPageActive ? '首頁顯示中' : '首頁已隱藏'}</p>
    <button onClick={() => setData('已採集資料及報告')}>採集</button>
    <button onClick={() => { finishRequest = () => setData('產報完成'); }}>開始產報</button>
    <button onClick={onResetWorkspace}>重設</button>
    <Editor />
  </main>;
}
function History() { return <h1>歷史紀錄</h1>; }
function Admin() { return <h1>管理</h1>; }
const page = (Page, owner = 'user-1') => <HomePageWorkspace key={owner} Page={Page} pageProps={{}} isHome={Page === Home} />;
beforeEach(() => { mounts = 0; finishRequest = null; });

test('history/admin roundtrip retains homepage data and nested unsaved edits', () => {
  const { rerender } = render(page(Home));
  fireEvent.click(screen.getByRole('button', { name: '採集' }));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '尚未按保存的修改' } });
  rerender(page(History));
  expect(screen.getByRole('heading').textContent).toBe('歷史紀錄');
  expect(screen.queryByRole('textbox')).toBeNull();
  rerender(page(Admin)); rerender(page(Home));
  expect(screen.getByText('已採集資料及報告')).toBeTruthy();
  expect(screen.getByRole('textbox').value).toBe('尚未按保存的修改');
  expect(mounts).toBe(1);
});

test('in-flight result continues updating the retained workspace', () => {
  const { rerender } = render(page(Home));
  fireEvent.click(screen.getByRole('button', { name: '開始產報' }));
  rerender(page(History));
  act(() => finishRequest());
  rerender(page(Home));
  expect(screen.getByText('產報完成')).toBeTruthy();
  expect(mounts).toBe(1);
});

test('reset clears nested state; old asynchronous result cannot repopulate new homepage', () => {
  render(page(Home));
  fireEvent.click(screen.getByRole('button', { name: '開始產報' }));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '草稿' } });
  fireEvent.click(screen.getByRole('button', { name: '重設' }));
  act(() => finishRequest());
  expect(screen.getByText('尚未採集')).toBeTruthy();
  expect(screen.getByRole('textbox').value).toBe('');
  expect(mounts).toBe(2);
});

test('new browser document has no cache, including refresh while on history', () => {
  const first = render(page(Home));
  fireEvent.click(screen.getByRole('button', { name: '採集' }));
  first.rerender(page(History)); first.unmount();
  const fresh = render(page(History));
  expect(screen.queryByText('已採集資料及報告')).toBeNull();
  fresh.rerender(page(Home));
  expect(screen.getByText('尚未採集')).toBeTruthy();
});

test('logout/account boundary disposes of previous owner workspace', () => {
  const { rerender } = render(page(Home));
  fireEvent.click(screen.getByRole('button', { name: '採集' }));
  rerender(page(History, 'signed-out')); rerender(page(Home, 'user-2'));
  expect(screen.getByText('尚未採集')).toBeTruthy();
  expect(screen.queryByText('已採集資料及報告')).toBeNull();
});
