import { act, fireEvent, render, screen } from '@testing-library/react';
import AlertGroup from '../components/AlertGroup';

const group = { card: 'Format Gate', label: '格式驗證', href: '#stage-Format%20Gate', items: [{}, {}] };
let observe;
beforeEach(() => {
  window.history.replaceState(null, '', '/');
  global.IntersectionObserver = jest.fn(callback => {
    observe = callback;
    return { observe: jest.fn(), disconnect: jest.fn() };
  });
  Element.prototype.scrollIntoView = jest.fn();
});
afterEach(() => { delete global.IntersectionObserver; });

test('starts collapsed and only collapses after the whole group leaves the viewport', () => {
  render(<AlertGroup group={group}><ol><li>資料時效異常</li></ol></AlertGroup>);
  const button = screen.getByRole('button');
  expect(button.getAttribute('aria-expanded')).toBe('false');
  fireEvent.click(button);
  expect(screen.getByText('資料時效異常')).toBeTruthy();
  act(() => observe([{ isIntersecting: false }]));
  expect(button.getAttribute('aria-expanded')).toBe('true');
  act(() => observe([{ isIntersecting: true }]));
  act(() => observe([{ isIntersecting: false }]));
  expect(button.getAttribute('aria-expanded')).toBe('false');
});

test('clicking the same stage destination reopens a collapsed group', () => {
  render(<><a href="#alerts-Format%20Gate">查看異常</a><AlertGroup group={group}>明細</AlertGroup></>);
  const button = screen.getByRole('button');
  fireEvent.click(screen.getByText('查看異常'));
  expect(button.getAttribute('aria-expanded')).toBe('true');
  fireEvent.click(button);
  fireEvent.click(screen.getByText('查看異常'));
  expect(button.getAttribute('aria-expanded')).toBe('true');
});
