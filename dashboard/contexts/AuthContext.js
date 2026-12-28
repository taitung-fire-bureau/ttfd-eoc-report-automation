import { serverErrorMessage } from '../lib/userMessages';
// contexts/AuthContext.js - 全域認證狀態管理
import { createContext, useContext, useState, useEffect, useCallback } from 'react';
import { useRouter } from 'next/router';

const AuthContext = createContext(null);

// 不需要登入的頁面（/guide：成果發表影片製作說明，公開頁）
const PUBLIC_PATHS = ['/login', '/guide'];

export function AuthProvider({ children }) {
    const [user, setUser] = useState(null);
    const [loading, setLoading] = useState(true);
    const router = useRouter();

    // 檢查登入狀態
    const checkAuth = useCallback(async () => {
        try {
            const res = await fetch('/api/auth/me');
            if (res.ok) {
                const data = await res.json();
                setUser(data.user);
            } else {
                setUser(null);
            }
        } catch (error) {
            console.error('Auth check failed:', error);
            setUser(null);
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        checkAuth();
    }, [checkAuth]);

    // 登入
    const login = async (username, password) => {
        const res = await fetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, password }),
        });

        const data = await res.json();

        if (res.ok) {
            setUser(data.user);
            return { success: true };
        } else {
            return { success: false, error: serverErrorMessage(data, '登入失敗，請確認帳號密碼。') };
        }
    };

    // 登出
    const logout = async () => {
        try {
            await fetch('/api/auth/logout', { method: 'POST' });
        } catch (error) {
            console.error('Logout error:', error);
        }
        setUser(null);
        router.push('/login');
    };

    // 路由保護
    useEffect(() => {
        if (!loading) {
            const isPublicPath = PUBLIC_PATHS.includes(router.pathname);

            if (!user && !isPublicPath) {
                router.push('/login');
            } else if (user && router.pathname === '/login') {
                router.push('/');
            }
        }
    }, [user, loading, router]);

    const value = {
        user,
        loading,
        login,
        logout,
        checkAuth,
        isAuthenticated: !!user,
        isAdmin: user?.role === 'admin',
        isEditor: user?.role === 'editor' || user?.role === 'admin',
        isReviewer: user?.role === 'reviewer' || user?.role === 'admin',
    };

    return (
        <AuthContext.Provider value={value}>
            {children}
        </AuthContext.Provider>
    );
}

export function useAuth() {
    const context = useContext(AuthContext);
    if (!context) {
        throw new Error('useAuth must be used within an AuthProvider');
    }
    return context;
}

export default AuthContext;
