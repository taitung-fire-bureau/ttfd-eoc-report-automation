// pages/login.js - 登入頁面
import { useState, useEffect } from 'react';
import { useRouter } from 'next/router';
import Head from 'next/head';
import { useAuth } from '../contexts/AuthContext';

export default function LoginPage() {
    const [username, setUsername] = useState('');
    const [error, setError] = useState('');
    const [loading, setLoading] = useState(false);
    const { login, isAuthenticated, loading: authLoading } = useAuth();
    const router = useRouter();

    useEffect(() => {
        if (!authLoading && isAuthenticated) {
            router.push('/');
        }
    }, [isAuthenticated, authLoading, router]);

    const handleSubmit = async (e) => {
        e.preventDefault();
        // 密碼欄刻意不放進 React state、也不回填到畫面：只在送出當下從表單讀一次，
        // 直接交給登入 API（避免密碼停留在元件狀態或被重新寫回 DOM）。
        const typed = new FormData(e.currentTarget).get('password');
        if (typeof typed !== 'string' || !typed) {
            setError('請輸入密碼。');
            return;
        }
        setError('');
        setLoading(true);

        const result = await login(username, typed);

        if (result.success) {
            router.push('/');
        } else {
            setError(result.error);
        }

        setLoading(false);
    };

    if (authLoading) {
        return (
            <div className="login-container">
                <div className="loading">載入中...</div>
            </div>
        );
    }

    return (
        <>
            <Head>
                <title>登入 - EOC 災害處置報告系統</title>
            </Head>

            <div className="login-container">
                <div className="login-card">
                    <div className="login-header">
                        <h1>🏢 臺東縣 EOC 系統</h1>
                        <p>災害處置報告自動化系統</p>
                    </div>

                    <form onSubmit={handleSubmit} className="login-form">
                        {error && (
                            <div className="error-message">
                                ⚠️ {error}
                            </div>
                        )}

                        <div className="form-group">
                            <label htmlFor="username">帳號</label>
                            <input
                                id="username"
                                type="text"
                                value={username}
                                onChange={(e) => setUsername(e.target.value)}
                                placeholder="請輸入帳號"
                                required
                                autoFocus
                            />
                        </div>

                        <div className="form-group">
                            <label htmlFor="password">密碼</label>
                            <input
                                id="password"
                                name="password"
                                type="password"
                                autoComplete="current-password"
                                placeholder="請輸入密碼"
                                required
                            />
                        </div>

                        <button
                            type="submit"
                            className="login-button"
                            disabled={loading}
                        >
                            {loading ? '登入中...' : '登入'}
                        </button>
                    </form>

                    <div className="login-footer">
                        <p>臺東縣消防局 - 災害應變處置報告自動化生成系統</p>
                    </div>
                </div>
            </div>

            <style jsx>{`
                .login-container {
                    min-height: 100vh;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    background: linear-gradient(135deg, #0f172a 0%, #1a1a2e 50%, #16213e 100%);
                    padding: 1rem;
                }

                .loading {
                    color: #94a3b8;
                    font-size: 1.125rem;
                }

                .login-card {
                    background: rgba(30, 41, 59, 0.95);
                    border-radius: 16px;
                    padding: 2.5rem;
                    width: 100%;
                    max-width: 400px;
                    box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.5);
                    border: 1px solid rgba(255, 255, 255, 0.1);
                }

                .login-header {
                    text-align: center;
                    margin-bottom: 2rem;
                }

                .login-header h1 {
                    color: #f8fafc;
                    font-size: 1.5rem;
                    margin: 0 0 0.5rem;
                }

                .login-header p {
                    color: #94a3b8;
                    font-size: 0.875rem;
                    margin: 0;
                }

                .login-form {
                    display: flex;
                    flex-direction: column;
                    gap: 1.25rem;
                }

                .error-message {
                    background: rgba(239, 68, 68, 0.15);
                    border: 1px solid rgba(239, 68, 68, 0.3);
                    color: #fca5a5;
                    padding: 0.75rem 1rem;
                    border-radius: 8px;
                    font-size: 0.875rem;
                }

                .form-group {
                    display: flex;
                    flex-direction: column;
                    gap: 0.5rem;
                }

                .form-group label {
                    color: #94a3b8;
                    font-size: 0.875rem;
                    font-weight: 500;
                }

                .form-group input {
                    background: rgba(15, 23, 42, 0.6);
                    border: 1px solid rgba(255, 255, 255, 0.1);
                    border-radius: 8px;
                    padding: 0.75rem 1rem;
                    color: #f8fafc;
                    font-size: 1rem;
                    transition: all 0.2s;
                }

                .form-group input:focus {
                    outline: none;
                    border-color: #3b82f6;
                    box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.2);
                }

                .form-group input::placeholder {
                    color: #64748b;
                }

                .login-button {
                    background: linear-gradient(135deg, #3b82f6 0%, #2563eb 100%);
                    color: white;
                    border: none;
                    border-radius: 8px;
                    padding: 0.875rem 1.5rem;
                    font-size: 1rem;
                    font-weight: 600;
                    cursor: pointer;
                    transition: all 0.2s;
                    margin-top: 0.5rem;
                }

                .login-button:hover:not(:disabled) {
                    transform: translateY(-1px);
                    box-shadow: 0 10px 20px -10px rgba(59, 130, 246, 0.5);
                }

                .login-button:disabled {
                    opacity: 0.7;
                    cursor: not-allowed;
                }

                .login-footer {
                    text-align: center;
                    margin-top: 2rem;
                    padding-top: 1.5rem;
                    border-top: 1px solid rgba(255, 255, 255, 0.1);
                }

                .login-footer p {
                    color: #64748b;
                    font-size: 0.75rem;
                    margin: 0;
                }
            `}</style>
        </>
    );
}
