import {render,screen} from '@testing-library/react';
import RevisionFailureGuide from '../components/RevisionFailureGuide';
test('vague semantic failure provides an action without claiming fact changes',()=>{
  render(<RevisionFailureGuide reasons={['內容修改']} />);
  expect(screen.getByText('內容修改')).toBeTruthy();
  expect(screen.getByText(/系統尚未確認修改前後的事實一致/)).toBeTruthy();
  expect(screen.getByText(/不必為通過而反覆改字/)).toBeTruthy();
});
test('missing backend reason has a visible fallback',()=>{
  render(<RevisionFailureGuide />);
  expect(screen.getByText('系統未提供具體原因')).toBeTruthy();
  expect(screen.getByText(/保留本次檢核紀錄供管理者查明/)).toBeTruthy();
});
