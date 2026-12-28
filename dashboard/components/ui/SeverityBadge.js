/**
 * SeverityBadge — P1/P2/P3/P4 顏色徽章（audit §3.6）。
 *
 * 取代 tickets.js / admin.js 內重複的 severity badge inline-style。
 *
 * Props:
 *   level    'P1'|'P2'|'P3'|'P4' — 嚴重度
 */
const STYLES = {
    P1: { background: '#dc3545', color: '#fff' },
    P2: { background: '#fd7e14', color: '#fff' },
    P3: { background: '#ffc107', color: '#212529' },
    P4: { background: '#6c757d', color: '#fff' },
};

export default function SeverityBadge({ level }) {
    const style = STYLES[level] || STYLES.P4;
    return (
        <span className="severity-badge" style={style}>
            {level || '—'}
            <style jsx>{`
                .severity-badge {
                    padding: 2px 8px;
                    border-radius: 3px;
                    font-size: 0.8em;
                    font-weight: 600;
                    display: inline-block;
                }
            `}</style>
        </span>
    );
}
