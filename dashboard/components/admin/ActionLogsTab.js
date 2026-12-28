/**
 * ActionLogsTab — 操作紀錄（audit §3.1）。
 *
 * Props:
 *   logs       Array
 *   loading    bool
 *   onRefresh  () => void
 */
import { formatDate, getRoleBadgeStyle, getActionBadgeStyle } from './helpers';

export default function ActionLogsTab({ logs = [], loading = false, onRefresh }) {
    return (
        <div className="panel">
            <div className="panel-header">
                <h2>操作紀錄 {logs.length}</h2>
                <button className="secondary-btn" onClick={onRefresh}>重新整理</button>
            </div>

            {loading ? (
                <div className="loading">載入中...</div>
            ) : (
                <div className="table-scroll"><table className="data-table">
                    <thead>
                        <tr>
                            <th>時間</th>
                            <th>使用者</th>
                            <th>角色</th>
                            <th>動作</th>
                            <th>目標</th>
                            <th>IP</th>
                        </tr>
                    </thead>
                    <tbody>
                        {logs.map((log) => (
                            <tr key={log.id}>
                                <td className="time">{formatDate(log.timestamp)}</td>
                                <td>{log.displayName || log.username}</td>
                                <td><span className="badge" style={getRoleBadgeStyle(log.role)}>{log.role}</span></td>
                                <td><span className="badge" style={getActionBadgeStyle(log.action)}>{log.action}</span></td>
                                <td>{log.target}</td>
                                <td className="mono">{log.ipAddress}</td>
                            </tr>
                        ))}
                    </tbody>
                </table></div>
            )}
        </div>
    );
}
