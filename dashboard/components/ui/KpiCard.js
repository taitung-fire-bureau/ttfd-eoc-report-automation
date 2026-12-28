/**
 * KpiCard — 統一 KPI 卡片元件（audit §3.6）。
 *
 * 取代 admin.js / tickets.js 等頁面內重複的 .kpi-card 結構。
 *
 * Props:
 *   label    string — 上方標籤
 *   value    string|number|node — 主要數值
 *   hint     string?    — 下方說明（可選）
 *   tone     'default'|'warning'|'danger'|'success'?  — 顏色語意
 */
export default function KpiCard({ label, value, hint, tone = 'default' }) {
    return (
        <div className={`kpi-card kpi-card-${tone}`}>
            <div className="kpi-label">{label}</div>
            <div className="kpi-value">{value ?? '—'}</div>
            {hint && <div className="kpi-hint">{hint}</div>}
            <style jsx>{`
                .kpi-card {
                    padding: 1rem 1.2rem;
                    border-radius: 8px;
                    background: rgba(255, 255, 255, 0.04);
                    border: 1px solid rgba(255, 255, 255, 0.08);
                    min-width: 140px;
                }
                .kpi-card-warning { border-color: rgba(255, 193, 7, 0.4); }
                .kpi-card-danger  { border-color: rgba(220, 53, 69, 0.5); }
                .kpi-card-success { border-color: rgba(40, 167, 69, 0.4); }
                .kpi-label {
                    font-size: 0.85rem;
                    color: #94a3b8;
                    margin-bottom: 0.3rem;
                }
                .kpi-value {
                    font-size: 1.4rem;
                    font-weight: 600;
                    color: #e2e8f0;
                }
                .kpi-hint {
                    font-size: 0.75rem;
                    color: #64748b;
                    margin-top: 0.3rem;
                }
            `}</style>
        </div>
    );
}
