/**
 * Tickets dashboard page — admin / reviewer 可看 / 操作異常 ticket（TODO-B6 §9.2）。
 *
 * 三欄佈局：
 *   - 左：filter + counts 摘要
 *   - 中：tickets 列表（依 status / class 過濾）
 *   - 右：選中 ticket 詳情 + fix_actions timeline + add action form
 *
 * 對應 backend/services/ticket_store.py 的 5 status + 6 action_type 規則。
 */
import { useEffect, useMemo, useState } from 'react';
import Head from 'next/head';
import Link from 'next/link';
import { useRouter } from 'next/router';
import { useAuth } from '../contexts/AuthContext';
import { NETWORK_ERROR_MESSAGE } from '../lib/userMessages';
import {
    DataTable,
    KpiCard,
    KpiGrid,
    Panel,
    SeverityBadge,
    StatusPill,
} from '../components/ui';

const STATUS_LABELS = {
    open: '開單',
    in_progress: '處理中',
    fixed: '已修復',
    verified: '已驗證',
    closed: '結案',
};

const CLASS_LABELS = {
    A: 'A 來源',
    B: 'B 資料',
    C: 'C 流程',
    D: 'D 輸出',
};

const SOURCE_LABELS = {
    hard_gate: 'Hard Gate',
    a6_reject: 'A6 退回／不採用（舊決策）',
    a6_changes_requested: 'A6 退回修正（待訂正重產）',
    a6_modify: 'A6 修改',
    agent_b_redo: 'Agent B redo',
    manual: '手動',
};

const FIX_ACTION_TYPES = [
    { key: 'assign', label: '指派 (assign)' },
    { key: 'refetch', label: '補抓 (refetch)' },
    { key: 'correct', label: '修正 (correct)' },
    { key: 'verify', label: '驗證 (verify)' },
    { key: 'release_gate', label: '解 gate (release)' },
    { key: 'comment', label: '註記 (comment)' },
];

function formatTime(iso) {
    if (!iso) return '-';
    try {
        return new Date(iso).toLocaleString('zh-TW');
    } catch {
        return iso;
    }
}

// B6 §9.6 SLA — client-side 不能 import server lib（含 fs/path）。
// audit §3.4 修改：由 API 端附帶 sla_hours 給 client，避免在 client 寫死。
// 過渡期保留 hardcode fallback；接 API 後可移除。
const SLA_HOURS_CLIENT_FALLBACK = { P1: 2, P2: 8, P3: 48, P4: 168 };
let SLA_HOURS_CLIENT = SLA_HOURS_CLIENT_FALLBACK;

function setClientSlaHours(slaMap) {
    if (slaMap && typeof slaMap === 'object') {
        SLA_HOURS_CLIENT = slaMap;
    }
}

function isClientOverdue(ticket) {
    if (!ticket || ticket.status === 'closed' || !ticket.created_at) return false;
    const hours = SLA_HOURS_CLIENT[ticket.severity];
    if (hours === undefined) return false;
    const created = new Date(ticket.created_at).getTime();
    if (Number.isNaN(created)) return false;
    return Date.now() > created + hours * 3600_000;
}

export default function TicketsPage() {
    const { user, isAdmin, loading: authLoading } = useAuth();
    const router = useRouter();

    const [tickets, setTickets] = useState([]);
    const [counts, setCounts] = useState(null);
    const [selectedId, setSelectedId] = useState(null);
    const [filters, setFilters] = useState({ status: '', source: '', classCode: '' });
    const [loading, setLoading] = useState(false);
    const [actionForm, setActionForm] = useState({ action_type: 'comment', description: '' });
    const [submitting, setSubmitting] = useState(false);
    const [errorMsg, setErrorMsg] = useState('');

    const canAct = useMemo(
        () => !!user && ['admin', 'reviewer'].includes(user.role),
        [user]
    );

    useEffect(() => {
        if (!authLoading && !canAct) {
            router.push('/');
        }
    }, [authLoading, canAct, router]);

    useEffect(() => {
        if (canAct) fetchTickets();
        // eslint-disable-next-line react-hooks/exhaustive-deps -- 依 canAct/filters 觸發；fetchTickets 不入 deps
    }, [canAct, filters.status, filters.source, filters.classCode]);

    async function fetchTickets() {
        setLoading(true);
        setErrorMsg('');
        try {
            const params = new URLSearchParams({ includeCounts: '1' });
            if (filters.status) params.set('status', filters.status);
            if (filters.source) params.set('source', filters.source);
            if (filters.classCode) params.set('classCode', filters.classCode);
            const res = await fetch(`/api/tickets?${params.toString()}`);
            const data = await res.json();
            if (data.success) {
                setTickets(data.tickets || []);
                setCounts(data.counts || null);
                // audit §3.4：從 API 同步 SLA_HOURS，client 不再 hardcode
                if (data.slaHours) {
                    setClientSlaHours(data.slaHours);
                }
                if (data.tickets?.length && !selectedId) {
                    setSelectedId(data.tickets[0].id);
                }
            } else {
                setErrorMsg(data.error || '載入失敗');
            }
        } catch (err) {
            setErrorMsg(NETWORK_ERROR_MESSAGE);
        } finally {
            setLoading(false);
        }
    }

    const selectedTicket = useMemo(
        () => tickets.find((t) => t.id === selectedId) || null,
        [tickets, selectedId]
    );

    async function submitAction(e) {
        e.preventDefault();
        if (!selectedTicket) return;
        setSubmitting(true);
        setErrorMsg('');
        try {
            const res = await fetch(`/api/tickets/${selectedTicket.id}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(actionForm),
            });
            const data = await res.json();
            if (data.success) {
                setActionForm({ action_type: 'comment', description: '' });
                await fetchTickets();
            } else {
                setErrorMsg(data.error || '送出失敗');
            }
        } catch (err) {
            setErrorMsg(NETWORK_ERROR_MESSAGE);
        } finally {
            setSubmitting(false);
        }
    }

    if (authLoading) {
        return <div className="loading-page">載入中...</div>;
    }
    if (!canAct) return null;

    return (
        <>
            <Head>
                <title>異常 Ticket 系統 - TTFD</title>
            </Head>
            <div className="admin-container">
                <header className="admin-header">
                    <div className="header-content">
                        <Link href="/" className="back-link">回到首頁</Link>
                        <h1>異常 Ticket 系統</h1>
                        <p style={{ color: '#666', fontSize: '0.9em' }}>
                            修復流程 5 階段：open → in_progress → fixed → verified → closed
                        </p>
                    </div>
                </header>

                {errorMsg && (
                    <div style={{ padding: 12, margin: 12, background: '#f8d7da', color: '#721c24', borderRadius: 4 }}>
                        {errorMsg}
                    </div>
                )}

                {counts && (
                    <div style={{ padding: '12px 16px' }}>
                        <KpiGrid>
                            <KpiCard label="總 ticket 數" value={counts.total} />
                            {Object.entries(counts.byStatus || {}).map(([s, n]) => (
                                <KpiCard key={s} label={STATUS_LABELS[s] || s} value={n} />
                            ))}
                            {counts.overdueCount > 0 && (
                                <KpiCard
                                    label="逾期"
                                    value={counts.overdueCount}
                                    tone="danger"
                                    hint="未結案且超過 SLA"
                                />
                            )}
                        </KpiGrid>
                    </div>
                )}

                <div style={{ display: 'flex', gap: 8, padding: '0 16px 12px', flexWrap: 'wrap' }}>
                    <select value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
                        <option value="">所有狀態</option>
                        {Object.entries(STATUS_LABELS).map(([k, v]) => (
                            <option key={k} value={k}>{v}</option>
                        ))}
                    </select>
                    <select value={filters.source} onChange={(e) => setFilters({ ...filters, source: e.target.value })}>
                        <option value="">所有來源</option>
                        {Object.entries(SOURCE_LABELS).map(([k, v]) => (
                            <option key={k} value={k}>{v}</option>
                        ))}
                    </select>
                    <select value={filters.classCode} onChange={(e) => setFilters({ ...filters, classCode: e.target.value })}>
                        <option value="">所有分類</option>
                        {Object.entries(CLASS_LABELS).map(([k, v]) => (
                            <option key={k} value={k}>{v}</option>
                        ))}
                    </select>
                    <button onClick={fetchTickets} disabled={loading}>{loading ? '載入中...' : '重新整理'}</button>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, padding: '0 16px 16px' }}>
                    <Panel title={`Tickets（${tickets.length}）`} bare>
                        <DataTable
                            columns={[
                                {
                                    key: 'id',
                                    label: 'ID',
                                    render: (t) => {
                                        const overdue = isClientOverdue(t);
                                        return (
                                            <>
                                                <code style={{ fontSize: '0.85em' }}>{t.id}</code><br/>
                                                <span style={{ fontSize: '0.85em', color: '#94a3b8' }}>{t.title}</span>
                                                {overdue && (
                                                    <span style={{ marginLeft: 6, padding: '1px 6px', background: '#dc3545', color: '#fff', borderRadius: 3, fontSize: '0.75em' }}>
                                                        逾期
                                                    </span>
                                                )}
                                            </>
                                        );
                                    },
                                },
                                { key: 'severity', label: '嚴重度', render: (t) => <SeverityBadge level={t.severity} /> },
                                { key: 'class_', label: '分類', render: (t) => CLASS_LABELS[t.class_] || t.class_ },
                                { key: 'status', label: '狀態', render: (t) => <StatusPill status={t.status} palette="ticket" /> },
                                { key: 'created_at', label: '建立', render: (t) => <span style={{ fontSize: '0.85em' }}>{formatTime(t.created_at)}</span> },
                            ]}
                            rows={tickets}
                            rowKey="id"
                            selectedKey={selectedId}
                            onRowClick={(t) => setSelectedId(t.id)}
                            rowStyle={(t) => isClientOverdue(t) ? { background: 'rgba(255, 243, 205, 0.15)' } : {}}
                            empty={<div style={{ padding: 24, color: '#666' }}>無符合條件的 ticket</div>}
                        />
                    </Panel>

                    <Panel title="Ticket 詳情">
                        {!selectedTicket ? (
                            <div style={{ padding: 24, color: '#666' }}>請從左側選一張 ticket</div>
                        ) : (
                            <div>
                                <p><strong>{selectedTicket.id}</strong> — {selectedTicket.title}</p>
                                <p style={{ color: '#94a3b8' }}>{selectedTicket.description}</p>
                                <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', margin: '12px 0', fontSize: '0.9em', alignItems: 'center' }}>
                                    <div>來源：{SOURCE_LABELS[selectedTicket.source] || selectedTicket.source}</div>
                                    <div>嚴重度：<SeverityBadge level={selectedTicket.severity} /></div>
                                    <div>分類：{CLASS_LABELS[selectedTicket.class_] || selectedTicket.class_}</div>
                                    <div>狀態：<StatusPill status={selectedTicket.status} palette="ticket" /></div>
                                </div>
                                {selectedTicket.run_id && <p>Run：<code>{selectedTicket.run_id}</code></p>}
                                {selectedTicket.error_codes?.length > 0 && (
                                    <p>錯誤碼：{selectedTicket.error_codes.join(', ')}</p>
                                )}
                                {selectedTicket.assignees?.length > 0 && (
                                    <p>處理人：{selectedTicket.assignees.join(', ')}</p>
                                )}
                                <p style={{ fontSize: '0.85em', color: '#666' }}>
                                    建立 {formatTime(selectedTicket.created_at)} ／ 更新 {formatTime(selectedTicket.updated_at)}
                                    {selectedTicket.closed_at && ` ／ 結案 ${formatTime(selectedTicket.closed_at)}`}
                                </p>

                                <h3 style={{ marginTop: 20 }}>修復歷程（{(selectedTicket.fix_actions || []).length}）</h3>
                                {(selectedTicket.fix_actions || []).length === 0 ? (
                                    <p style={{ color: '#999' }}>尚無紀錄</p>
                                ) : (
                                    <ul style={{ paddingLeft: 16 }}>
                                        {selectedTicket.fix_actions.map((a, i) => (
                                            <li key={i} style={{ marginBottom: 8 }}>
                                                <strong>[{a.action_type}]</strong> {a.actor || 'unknown'} — {a.description || '(無描述)'}
                                                <br/>
                                                <span style={{ fontSize: '0.8em', color: '#999' }}>{formatTime(a.timestamp)}</span>
                                                {(a.evidence_before || a.evidence_after) && (
                                                    <div style={{ fontSize: '0.85em', color: '#666' }}>
                                                        {a.evidence_before && <div>前：{a.evidence_before}</div>}
                                                        {a.evidence_after && <div>後：{a.evidence_after}</div>}
                                                    </div>
                                                )}
                                            </li>
                                        ))}
                                    </ul>
                                )}

                                {selectedTicket.status !== 'closed' && (
                                    <form onSubmit={submitAction} style={{ marginTop: 20, padding: 12, background: '#f8f9fa', borderRadius: 4 }}>
                                        <h3 style={{ marginTop: 0 }}>新增動作</h3>
                                        <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
                                            <select
                                                value={actionForm.action_type}
                                                onChange={(e) => setActionForm({ ...actionForm, action_type: e.target.value })}
                                            >
                                                {FIX_ACTION_TYPES.map(({ key, label }) => (
                                                    <option key={key} value={key}>{label}</option>
                                                ))}
                                            </select>
                                        </div>
                                        <textarea
                                            placeholder="描述（必填）"
                                            value={actionForm.description}
                                            onChange={(e) => setActionForm({ ...actionForm, description: e.target.value })}
                                            rows={3}
                                            style={{ width: '100%', boxSizing: 'border-box' }}
                                            required
                                        />
                                        <button
                                            type="submit"
                                            disabled={submitting || !actionForm.description}
                                            className="primary-btn"
                                            style={{ marginTop: 8 }}
                                        >
                                            {submitting ? '送出中...' : '送出'}
                                        </button>
                                    </form>
                                )}
                            </div>
                        )}
                    </Panel>
                </div>
            </div>
        </>
    );
}
