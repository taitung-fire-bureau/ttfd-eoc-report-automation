/**
 * StatusPill — ticket / session / runtime 狀態色票（audit §3.6）。
 *
 * Props:
 *   status   string — 狀態 key（如 'open' / 'closed' / 'pending'）
 *   label    string? — 顯示文字（缺則用 status）
 *   palette  'ticket'|'session'|'runtime'  — 用哪一組配色
 */
const PALETTES = {
    ticket: {
        open:        { background: '#6c757d', color: '#fff', label: '開單' },
        in_progress: { background: '#0d6efd', color: '#fff', label: '處理中' },
        fixed:       { background: '#20c997', color: '#fff', label: '已修復' },
        verified:    { background: '#198754', color: '#fff', label: '已驗證' },
        closed:      { background: '#212529', color: '#fff', label: '結案' },
    },
    session: {
        approved:    { background: '#198754', color: '#fff', label: '核准' },
        rejected:    { background: '#dc3545', color: '#fff', label: '退回／不採用（舊決策）' },
        changes_requested: { background: '#fd7e14', color: '#fff', label: '退回修正' },
        modified:    { background: '#fd7e14', color: '#fff', label: '人工修改' },
        pending:     { background: '#6c757d', color: '#fff', label: '待審核' },
    },
    runtime: {
        running:     { background: '#0d6efd', color: '#fff', label: 'running' },
        completed:   { background: '#198754', color: '#fff', label: 'completed' },
        error:       { background: '#dc3545', color: '#fff', label: 'error' },
        not_started: { background: '#6c757d', color: '#fff', label: 'not started' },
    },
};

export default function StatusPill({ status, label, palette = 'ticket' }) {
    const map = PALETTES[palette] || PALETTES.ticket;
    const meta = map[status] || { background: '#6c757d', color: '#fff', label: status || '—' };
    return (
        <span className="status-pill" style={{ background: meta.background, color: meta.color }}>
            {label || meta.label || status}
            <style jsx>{`
                .status-pill {
                    padding: 2px 10px;
                    border-radius: 12px;
                    font-size: 0.8em;
                    font-weight: 500;
                    display: inline-block;
                }
            `}</style>
        </span>
    );
}
