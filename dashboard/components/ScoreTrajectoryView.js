/**
 * ScoreTrajectoryView — 逐 session 分數軌跡迷你折線圖（DEVLOG-009）。
 *
 * 把 DEVLOG-006 蓋在 scorecard 的 score_trajectory 畫成 sparkline，讓 A6 審核員一眼看出
 * 「Agent B 退回重寫後，分數是越改越好（收斂）還是越改越差（回歸）」。
 * 與 DEVLOG-001 的 diff highlight 互補：diff 看「改了什麼」、本圖看「改得更好還更差」。
 *
 * 零相依（自算 SVG 座標，見 lib/sparkline.js）；舊紀錄無軌跡時優雅降級。
 */
import { buildSparkline, valueToY } from '../lib/sparkline';

const STATUS_META = {
    NO_REGRESSION: { label: '無回歸（收斂）', color: '#4ade80' },
    REGRESSED: { label: '偵測到回歸（越改越差）', color: '#f87171' },
    INSUFFICIENT: { label: '樣本不足（僅一輪）', color: '#94a3b8' },
};

const W = 200;
const H = 48;
const PAD = 6;

export default function ScoreTrajectoryView({ trajectory = [], status = null, summary = null, passingThreshold = 0.85 }) {
    const points = Array.isArray(trajectory) ? trajectory : [];

    if (points.length === 0) {
        return (
            <div style={{ color: '#94a3b8', fontSize: '0.85rem' }}>
                此筆未保留分數軌跡（DEVLOG-006 上線前的舊紀錄，或評分未產生分數）。
            </div>
        );
    }

    const scores = points.map((p) => p.score);
    const hasThreshold = typeof passingThreshold === 'number';
    const spark = buildSparkline(scores, {
        width: W, height: H, pad: PAD,
        // 把通過門檻一起納入 domain，門檻線才不會被截在圖外
        min: hasThreshold ? Math.min(passingThreshold, ...scores) : undefined,
        max: hasThreshold ? Math.max(passingThreshold, ...scores) : undefined,
    });
    const meta = STATUS_META[status] || { label: status || '—', color: '#94a3b8' };
    const thresholdY = hasThreshold
        ? valueToY(passingThreshold, spark.domainMin, spark.domainMax, H, PAD)
        : null;

    return (
        <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
                <span style={{
                    display: 'inline-flex', padding: '0.2rem 0.6rem', borderRadius: 999,
                    fontSize: '0.72rem', fontWeight: 700, color: '#0f172a', background: meta.color,
                }}>
                    {meta.label}
                </span>
                {summary && (
                    <span style={{ color: '#94a3b8', fontSize: '0.78rem' }}>
                        最新 {fmt(summary.latest_score)} · 最佳 {fmt(summary.best_score)}（第 {summary.best_round ?? '—'} 輪）
                        {typeof summary.delta_from_best === 'number' && summary.delta_from_best < 0
                            ? ` · 較最佳 ${summary.delta_from_best.toFixed(3)}`
                            : ''}
                    </span>
                )}
            </div>

            <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="分數軌跡折線圖"
                style={{ width: '100%', maxWidth: 360, height: 'auto', background: '#0f172a', border: '1px solid #334155', borderRadius: 8 }}>
                {thresholdY !== null && (
                    <line x1={PAD} y1={thresholdY} x2={W - PAD} y2={thresholdY}
                        stroke="#fbbf24" strokeWidth="1" strokeDasharray="3 3" opacity="0.7" />
                )}
                {spark.points.length > 1 && (
                    <polyline points={spark.polyline} fill="none" stroke={meta.color} strokeWidth="1.8" />
                )}
                {spark.points.map((p, i) => {
                    const isLast = i === spark.points.length - 1;
                    return (
                        <circle key={i} cx={p.x} cy={p.y} r={isLast ? 3.5 : 2.5}
                            fill={isLast ? meta.color : '#cbd5e1'} />
                    );
                })}
            </svg>
            {thresholdY !== null && (
                <div style={{ color: '#64748b', fontSize: '0.72rem', marginTop: 2 }}>
                    虛線 = 通過門檻 {passingThreshold}
                </div>
            )}

            <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 10, fontSize: '0.8rem' }}>
                <thead>
                    <tr style={{ color: '#94a3b8', textAlign: 'left' }}>
                        <th style={cellStyle}>輪次</th>
                        <th style={cellStyle}>分數</th>
                        <th style={cellStyle}>retry</th>
                        <th style={cellStyle}>判定</th>
                    </tr>
                </thead>
                <tbody>
                    {points.map((p, i) => (
                        <tr key={i}>
                            <td style={cellStyle}>{p.round ?? i + 1}</td>
                            <td style={{ ...cellStyle, fontVariantNumeric: 'tabular-nums' }}>{fmt(p.score)}</td>
                            <td style={cellStyle}>{p.retry_count ?? '—'}</td>
                            <td style={cellStyle}>{p.verdict || '—'}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}

const cellStyle = { padding: '0.3rem 0.5rem', borderBottom: '1px solid rgba(148,163,184,0.12)', color: '#e2e8f0' };

function fmt(v) {
    return typeof v === 'number' ? v.toFixed(3) : '—';
}
