import { fireEvent, render, screen } from '@testing-library/react';
import LoginPage from '../pages/login';
import UsersTab from '../components/admin/UsersTab';
import { useAuth } from '../contexts/AuthContext';
jest.mock('next/router', () => ({ useRouter: () => ({ push: jest.fn() }) }));
jest.mock('../contexts/AuthContext', () => ({ useAuth: jest.fn() }));

test.each([null, '', new Blob(['x'])])('missing or non-text login password is rejected before API call', value => {
    const login = jest.fn(); useAuth.mockReturnValue({ login, isAuthenticated: false, loading: false });
    const field = jest.spyOn(FormData.prototype, 'get').mockReturnValue(value);
    try {
        render(<LoginPage />);
        fireEvent.submit(screen.getByPlaceholderText('請輸入密碼').closest('form'));
        expect(screen.getByText(/請輸入密碼。/)).toBeTruthy(); expect(login).not.toHaveBeenCalled();
    } finally { field.mockRestore(); }
});

test('missing user-creation password cannot become an empty payload', () => {
    const field = jest.spyOn(FormData.prototype, 'get').mockReturnValue(null);
    const alert = jest.spyOn(window, 'alert').mockImplementation(() => {});
    const oldFetch = global.fetch; global.fetch = jest.fn();
    try {
        render(<UsersTab />);
        fireEvent.click(screen.getByRole('button', { name: '新增使用者' }));
        fireEvent.submit(document.querySelector('form'));
        expect(alert).toHaveBeenCalledWith('請輸入密碼。'); expect(global.fetch).not.toHaveBeenCalled();
    } finally { field.mockRestore(); alert.mockRestore(); global.fetch = oldFetch; }
});
