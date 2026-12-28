/**
 * QaKbCard — 教育訓練 QA 知識庫版本治理卡（T4，DEVLOG-035）。
 *
 * 自包覆：掛載時抓 /api/qa-meta（admin only）顯示目前 KB 來源手冊、嵌入模型、
 * ingest 版本、頁數、建置時間。沿用 KpiTab 既有 kpi-card/kpi-grid 全域樣式。
 */
import { useEffect, useState } from 'react';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../../lib/userMessages';

function shortHash(h) {
    return h ? String(h).slice(0, 8) : '—';
}

export default function QaKbCard() {
    const [meta, setMeta] = useState(null);
    const [error, setError] = useState(null);

    useEffect(() => {
        let alive = true;
        fetch('/api/qa-meta')
            .then((r) => r.json())
            .then((d) => {
                if (!alive) return;
                if (d.success) setMeta(d.meta);
                else setError(serverErrorMessage(d, '讀取失敗'));
            })
            .catch((e) => { if (alive) setError(NETWORK_ERROR_MESSAGE); });
        return () => { alive = false; };
    }, []);

    return (
        <>
            <h3 className="kpi-section-title">教育訓練 QA 知識庫（DEVLOG-034）</h3>
            <div className="kpi-grid">
                {error ? (
                    <div className="kpi-card">
                        <div className="kpi-label">KB 狀態</div>
                        <div className="kpi-value">—</div>
                        <div className="kpi-hint">{error}</div>
                    </div>
                ) : !meta ? (
                    <div className="kpi-card">
                        <div className="kpi-label">KB 狀態</div>
                        <div className="kpi-value">載入中…</div>
                    </div>
                ) : (
                    <>
                        <div className="kpi-card">
                            <div className="kpi-label">手冊來源</div>
                            <div className="kpi-value" style={{ fontSize: '0.95em' }}>{meta.source || '—'}</div>
                            <div className="kpi-hint">PPTX 指紋 {shortHash(meta.source_file_hash)}</div>
                        </div>
                        <div className="kpi-card">
                            <div className="kpi-label">嵌入模型</div>
                            <div className="kpi-value" style={{ fontSize: '0.9em' }}>{meta.embedding_model || meta.model || '—'}</div>
                        </div>
                        <div className="kpi-card">
                            <div className="kpi-label">頁數 / ingest 版本</div>
                            <div className="kpi-value">{meta.chunkCount ?? '—'} 頁 / v{meta.ingest_version ?? '—'}</div>
                        </div>
                        <div className="kpi-card">
                            <div className="kpi-label">建置時間</div>
                            <div className="kpi-value" style={{ fontSize: '0.9em' }}>{meta.built_at || '—'}</div>
                        </div>
                    </>
                )}
            </div>
        </>
    );
}
