/**
 * DataTable — 統一 table 元件（audit §3.6）。
 *
 * 取代 admin.js / history.js / tickets.js 各自重複的 <table className="data-table"> 結構。
 *
 * Props:
 *   columns  Array<{ key, label, render?, width? }> — 欄位定義；render(row) 自訂渲染
 *   rows     Array<object>  — 資料列
 *   rowKey   string|fn(row)  — 唯一 key（預設 row.id）
 *   onRowClick (row) => void  — row 點擊 handler
 *   selectedKey  any  — 選中列高亮（與 rowKey 比對）
 *   rowStyle  (row) => object?  — 客製單列樣式
 *   empty    node  — 無資料時顯示
 */
export default function DataTable({
    columns,
    rows = [],
    rowKey = 'id',
    onRowClick,
    selectedKey,
    rowStyle,
    empty = <div style={{ padding: 24, color: '#666' }}>無資料</div>,
}) {
    if (!rows.length) return empty;

    const getKey = typeof rowKey === 'function' ? rowKey : (r) => r[rowKey];

    return (
        <table className="data-table">
            <thead>
                <tr>
                    {columns.map((c) => (
                        <th key={c.key} style={c.width ? { width: c.width } : undefined}>
                            {c.label}
                        </th>
                    ))}
                </tr>
            </thead>
            <tbody>
                {rows.map((row) => {
                    const key = getKey(row);
                    const isSel = selectedKey !== undefined && key === selectedKey;
                    const extra = rowStyle ? rowStyle(row) : {};
                    return (
                        <tr
                            key={key}
                            onClick={onRowClick ? () => onRowClick(row) : undefined}
                            style={{
                                cursor: onRowClick ? 'pointer' : 'default',
                                background: isSel ? 'rgba(13, 110, 253, 0.15)' : extra.background,
                                ...extra,
                            }}
                        >
                            {columns.map((c) => (
                                <td key={c.key}>
                                    {c.render ? c.render(row) : row[c.key]}
                                </td>
                            ))}
                        </tr>
                    );
                })}
            </tbody>
            <style jsx>{`
                .data-table {
                    width: 100%;
                    border-collapse: collapse;
                    color: #cbd5e1;
                }
                .data-table th {
                    text-align: left;
                    padding: 0.6rem 0.8rem;
                    background: rgba(255, 255, 255, 0.04);
                    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
                    font-size: 0.85rem;
                    color: #94a3b8;
                    font-weight: 600;
                }
                .data-table td {
                    padding: 0.5rem 0.8rem;
                    border-bottom: 1px solid rgba(255, 255, 255, 0.04);
                    font-size: 0.9rem;
                }
                .data-table tbody tr:hover {
                    background: rgba(255, 255, 255, 0.03);
                }
            `}</style>
        </table>
    );
}
