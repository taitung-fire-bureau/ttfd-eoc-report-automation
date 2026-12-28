import { serverErrorMessage } from '../../lib/userMessages';
/**
 * UsersTab — 使用者列表 + 新增 + 啟停（audit §3.1）。
 *
 * Props:
 *   users        Array — 使用者陣列
 *   loading      bool
 *   onRefresh    () => void — 通常用於 add/toggle 後重新撈
 */
import { useState } from 'react';
import { formatDate, getRoleBadgeStyle } from './helpers';

const EMPTY_NEW_USER = Object.freeze({ username: '', displayName: '', role: 'editor' });

export default function UsersTab({ users = [], loading = false, onRefresh }) {
    const [showAddUser, setShowAddUser] = useState(false);
    // 密碼欄刻意不放進 state（也就不會被回填到畫面）：送出當下才從表單讀一次。
    const [newUser, setNewUser] = useState(EMPTY_NEW_USER);

    async function handleAddUser(e) {
        e.preventDefault();
        const typed = new FormData(e.currentTarget).get('password');
        if (typeof typed !== 'string' || !typed) {
            alert('請輸入密碼。');
            return;
        }
        try {
            const res = await fetch('/api/users', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ...newUser, password: typed }),
            });
            const data = await res.json();
            if (data.success) {
                setShowAddUser(false);
                setNewUser(EMPTY_NEW_USER);
                onRefresh?.();
            } else {
                alert(serverErrorMessage(data, '新增使用者失敗，請稍後再試。'));
            }
        } catch (err) {
            console.error('Add user error:', err);
        }
    }

    async function toggleUserActive(userId, currentActive) {
        try {
            await fetch('/api/users', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id: userId, active: !currentActive }),
            });
            onRefresh?.();
        } catch (err) {
            console.error('Toggle user error:', err);
        }
    }

    return (
        <div className="panel">
            <div className="panel-header">
                <h2>使用者列表 {users.length}</h2>
                <button className="primary-btn" onClick={() => setShowAddUser(true)}>新增使用者</button>
            </div>

            {loading ? (
                <div className="loading">載入中...</div>
            ) : (
                <div className="table-scroll"><table className="data-table">
                    <thead>
                        <tr>
                            <th>帳號</th>
                            <th>顯示名稱</th>
                            <th>角色</th>
                            <th>狀態</th>
                            <th>建立時間</th>
                            <th>操作</th>
                        </tr>
                    </thead>
                    <tbody>
                        {users.map((user) => (
                            <tr key={user.id}>
                                <td>{user.username}</td>
                                <td>{user.displayName}</td>
                                <td><span className="badge" style={getRoleBadgeStyle(user.role)}>{user.role}</span></td>
                                <td><span className={`status ${user.active ? 'active' : 'inactive'}`}>{user.active ? '啟用' : '停用'}</span></td>
                                <td>{formatDate(user.createdAt)}</td>
                                <td><button className="small-btn" onClick={() => toggleUserActive(user.id, user.active)}>{user.active ? '停用' : '啟用'}</button></td>
                            </tr>
                        ))}
                    </tbody>
                </table></div>
            )}

            {showAddUser && (
                <div className="modal-overlay" onClick={() => setShowAddUser(false)}>
                    <div className="modal" onClick={(e) => e.stopPropagation()}>
                        <h3>新增使用者</h3>
                        <form onSubmit={handleAddUser}>
                            <div className="form-group">
                                <label>帳號</label>
                                <input value={newUser.username} onChange={(e) => setNewUser({ ...newUser, username: e.target.value })} required />
                            </div>
                            <div className="form-group">
                                <label>密碼</label>
                                <input type="password" name="password" autoComplete="new-password" required />
                            </div>
                            <div className="form-group">
                                <label>顯示名稱</label>
                                <input value={newUser.displayName} onChange={(e) => setNewUser({ ...newUser, displayName: e.target.value })} required />
                            </div>
                            <div className="form-group">
                                <label>角色</label>
                                <select value={newUser.role} onChange={(e) => setNewUser({ ...newUser, role: e.target.value })}>
                                    <option value="editor">editor</option>
                                    <option value="reviewer">reviewer</option>
                                    <option value="admin">admin</option>
                                </select>
                            </div>
                            <div className="modal-actions">
                                <button type="button" onClick={() => setShowAddUser(false)}>取消</button>
                                <button type="submit" className="primary-btn">建立</button>
                            </div>
                        </form>
                    </div>
                </div>
            )}
        </div>
    );
}
