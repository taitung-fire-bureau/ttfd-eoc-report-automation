/**
 * KpiGrid — KPI 卡片排版容器（audit §3.6）。
 *
 * 自動 responsive grid；建議搭配 KpiCard 使用。
 *
 * Props:
 *   children — KpiCard 們
 *   title    string? — 上方區塊標題
 */
export default function KpiGrid({ children, title }) {
    return (
        <>
            {title && <h3 className="kpi-section-title">{title}</h3>}
            <div className="kpi-grid">{children}</div>
            <style jsx>{`
                .kpi-section-title {
                    color: #cbd5e1;
                    margin: 1.5rem 0 0.6rem;
                    font-size: 1rem;
                    font-weight: 600;
                }
                .kpi-grid {
                    display: grid;
                    gap: 0.8rem;
                    grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
                    margin-bottom: 0.5rem;
                }
            `}</style>
        </>
    );
}
