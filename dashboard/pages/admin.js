import RecordWorkspaceStyles from '../components/RecordWorkspaceStyles';
/**
 * Admin orchestrator — auth check + tab routing（audit §3.1）。
 *
 * 4 tab content 已抽到 components/admin/{Users,ActionLogs,Reviews,Kpi}Tab.js。
 * helpers / formatters 抽到 components/admin/helpers.js。
 *
 * Style block 改 <style jsx global> 讓 tab 子元件繼承樣式。
 */
import { useEffect, useMemo, useState } from 'react';
import Head from 'next/head';
import Link from 'next/link';
import { useRouter } from 'next/router';
import { useAuth } from '../contexts/AuthContext';
import { NETWORK_ERROR_MESSAGE } from '../lib/userMessages';
import { mapSessionToReviewLog } from '../components/admin/helpers';
import UsersTab from '../components/admin/UsersTab';
import ActionLogsTab from '../components/admin/ActionLogsTab';
import ReviewsTab from '../components/admin/ReviewsTab';
import KpiTab from '../components/admin/KpiTab';

const TABS = {
    users: 'users',
    logs: 'logs',
    reviews: 'reviews',
    kpi: 'kpi',
};

export default function AdminPage() {
    const { isAdmin, loading: authLoading } = useAuth();
    const router = useRouter();

    const [activeTab, setActiveTab] = useState(TABS.users);
    const [users, setUsers] = useState([]);
    const [actionLogs, setActionLogs] = useState([]);
    const [reviewLogs, setReviewLogs] = useState([]);
    const [kpiSnapshot, setKpiSnapshot] = useState(null);
    const [ledger, setLedger] = useState(null);
    const [ledgerLoading, setLedgerLoading] = useState(false);
    const [loading, setLoading] = useState(false);

    useEffect(() => {
        if (!authLoading && !isAdmin) {
            router.push('/');
        }
    }, [isAdmin, authLoading, router]);

    useEffect(() => {
        if (!isAdmin) return;
        if (activeTab === TABS.users) fetchUsers();
        if (activeTab === TABS.logs) fetchLogs();
        if (activeTab === TABS.reviews) fetchReviewLogs();
        if (activeTab === TABS.kpi) {
            fetchKpiSnapshot();
            fetchLedger();
        }
    }, [activeTab, isAdmin]);

    const reviewStats = useMemo(() => {
        return reviewLogs.reduce((stats, log) => {
            const decision = log.details?.result?.decision || 'pending';
            stats.total += 1;
            stats[decision] = (stats[decision] || 0) + 1;
            return stats;
        }, { total: 0, approved: 0, rejected: 0, modified: 0, changes_requested: 0, pending: 0 });
    }, [reviewLogs]);

    async function fetchUsers() {
        setLoading(true);
        try {
            const res = await fetch('/api/users');
            const data = await res.json();
            if (data.success) setUsers(data.users);
        } catch (err) {
            console.error('Fetch users error:', err);
        } finally {
            setLoading(false);
        }
    }

    async function fetchLogs() {
        setLoading(true);
        try {
            const res = await fetch('/api/action-log?limit=100');
            const data = await res.json();
            if (data.success) setActionLogs(data.logs);
        } catch (err) {
            console.error('Fetch logs error:', err);
        } finally {
            setLoading(false);
        }
    }

    async function fetchReviewLogs() {
        setLoading(true);
        try {
            const res = await fetch('/api/hitl/sessions?limit=100');
            const data = await res.json();
            if (data.success) {
                setReviewLogs((data.sessions || []).map(mapSessionToReviewLog));
            }
        } catch (err) {
            console.error('Fetch review logs error:', err);
        } finally {
            setLoading(false);
        }
    }

    async function fetchKpiSnapshot() {
        setLoading(true);
        try {
            const res = await fetch('/api/kpi');
            const data = await res.json();
            if (data.success) setKpiSnapshot(data);
        } catch (err) {
            console.error('Fetch KPI snapshot error:', err);
        } finally {
            setLoading(false);
        }
    }

    async function fetchLedger() {
        setLedgerLoading(true);
        try {
            const res = await fetch('/api/audit-ledger-verify');
            const data = await res.json();
            setLedger(data.success ? data : { error: data.error || '驗章失敗' });
        } catch (err) {
            setLedger({ error: NETWORK_ERROR_MESSAGE });
        } finally {
            setLedgerLoading(false);
        }
    }

    if (authLoading || !isAdmin) {
        return <div className="loading-page">載入中...</div>;
    }

    return (
        <>
            <Head>
                <title>管理後台 - EOC Dashboard</title>
            </Head>

            <div className="admin-container" data-section={activeTab}>
                <header className="admin-header">
                    <div className="header-content">
                        <Link href="/" className="back-link">回到首頁</Link>
                        <h1>管理後台</h1><span className="section-badge"><span aria-hidden="true">✦</span> EOC 管理工作區</span>
                        <p>集中管理使用者、操作記錄與 A6 人工審核狀態。</p>
                    </div>
                </header>

                <div className="admin-tabs">
                    <button data-tone="users" aria-pressed={activeTab === TABS.users} className={`tab ${activeTab === TABS.users ? 'active' : ''}`} onClick={() => setActiveTab(TABS.users)}><span aria-hidden="true">👥</span> 使用者</button>
                    <button data-tone="logs" aria-pressed={activeTab === TABS.logs} className={`tab ${activeTab === TABS.logs ? 'active' : ''}`} onClick={() => setActiveTab(TABS.logs)}><span aria-hidden="true">📋</span> 操作紀錄</button>
                    <button data-tone="reviews" aria-pressed={activeTab === TABS.reviews} className={`tab ${activeTab === TABS.reviews ? 'active' : ''}`} onClick={() => setActiveTab(TABS.reviews)}><span aria-hidden="true">📝</span> A6 人工審核</button>
                    <button data-tone="kpi" aria-pressed={activeTab === TABS.kpi} className={`tab ${activeTab === TABS.kpi ? 'active' : ''}`} onClick={() => setActiveTab(TABS.kpi)}><span aria-hidden="true">📊</span> 穩定度 KPI</button>
                </div>

                <div className="admin-content">
                    {activeTab === TABS.users && (
                        <UsersTab users={users} loading={loading} onRefresh={fetchUsers} />
                    )}
                    {activeTab === TABS.logs && (
                        <ActionLogsTab logs={actionLogs} loading={loading} onRefresh={fetchLogs} />
                    )}
                    {activeTab === TABS.reviews && (
                        <ReviewsTab logs={reviewLogs} stats={reviewStats} loading={loading} onRefresh={fetchReviewLogs} />
                    )}
                    {activeTab === TABS.kpi && (
                        <KpiTab
                            snapshot={kpiSnapshot}
                            loading={loading}
                            onRefresh={fetchKpiSnapshot}
                            ledger={ledger}
                            ledgerLoading={ledgerLoading}
                            onVerifyLedger={fetchLedger}
                        />
                    )}
                </div>
            </div>

            <style jsx global>{`
                .admin-container {
                    min-height: 100vh;
                    background: linear-gradient(135deg, #0f172a 0%, #111827 100%);
                    color: #e2e8f0;
                }
                .admin-header { padding: 2rem 2rem 1rem; }
                .header-content h1 { margin: 0.6rem 0 0.4rem; }
                .back-link { color: #93c5fd; text-decoration: none; }
                .admin-tabs { display: flex; gap: 0.75rem; padding: 0 2rem 1rem; }
                .tab, .primary-btn, .secondary-btn, .small-btn {
                    border: 1px solid #334155;
                    background: rgba(255,255,255,0.03);
                    color: #e2e8f0;
                    border-radius: 12px;
                    padding: 0.6rem 1rem;
                    cursor: pointer;
                }
                .tab.active { background: rgba(59,130,246,0.16); border-color: #60a5fa; }
                .admin-content { padding: 0 2rem 2rem; }
                .panel, .review-panel, .review-detail {
                    background: rgba(15, 23, 42, 0.72);
                    border: 1px solid #334155;
                    border-radius: 16px;
                    padding: 1rem;
                }
                .panel-header, .detail-header, .review-item-top, .detail-row {
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                    gap: 1rem;
                }
                .panel-header h2, .detail-header h2 { margin: 0; }
                .data-table { width: 100%; border-collapse: collapse; margin-top: 1rem; }
                .data-table th, .data-table td {
                    text-align: left;
                    padding: 0.85rem 0.75rem;
                    border-bottom: 1px solid rgba(148,163,184,0.12);
                }
                .badge, .decision-badge {
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    padding: 0.2rem 0.6rem;
                    border-radius: 999px;
                    font-size: 0.72rem;
                    font-weight: 700;
                    color: #fff;
                }
                .status.active { color: #4ade80; }
                .status.inactive { color: #f87171; }
                .review-layout { display: grid; grid-template-columns: 420px 1fr; gap: 1rem; }
                .stat-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0.75rem; margin: 1rem 0; }
                .stat-card, .detail-card {
                    background: rgba(255,255,255,0.03);
                    border: 1px solid #334155;
                    border-radius: 12px;
                    padding: 1rem;
                }
                .stat-label { display: block; color: #94a3b8; font-size: 0.76rem; }
                .stat-value { font-size: 1.35rem; font-weight: 700; }
                .approved-text { color: #4ade80; }
                .rejected-text { color: #f87171; }
                .modified-text { color: #93c5fd; }
                .review-list { display: flex; flex-direction: column; gap: 0.75rem; max-height: 560px; overflow-y: auto; }
                .review-item {
                    width: 100%;
                    text-align: left;
                    background: rgba(255,255,255,0.03);
                    border: 1px solid #334155;
                    border-radius: 12px;
                    padding: 0.85rem;
                    cursor: pointer;
                    color: #e2e8f0;
                }
                .review-item.active { border-color: #60a5fa; background: rgba(59,130,246,0.12); }
                .review-item-time, .review-item-target, .mono, .detail-id { font-family: Consolas, Monaco, monospace; }
                .review-item-time, .review-item-target, .detail-id, .detail-label { color: #94a3b8; font-size: 0.78rem; }
                .detail-card h3 { margin-top: 0; }
                .detail-row { padding: 0.45rem 0; border-bottom: 1px solid rgba(148,163,184,0.12); line-height: 1.45; }
                .detail-row:last-child { border-bottom: none; }
                .detail-label { min-width: 7rem; }
                .approved { background: rgba(34,197,94,0.16); color: #4ade80; }
                .rejected { background: rgba(239,68,68,0.16); color: #f87171; }
                .modified { background: rgba(96,165,250,0.16); color: #93c5fd; }
                .pending { background: rgba(250,204,21,0.16); color: #fde68a; }
                .note-box { white-space: pre-wrap; line-height: 1.6; color: #e2e8f0; }
                .loading, .empty-state, .loading-page {
                    text-align: center;
                    padding: 2rem;
                    color: #94a3b8;
                }
                .loading-page { min-height: 100vh; display: flex; align-items: center; justify-content: center; }
                .empty-state.large { min-height: 300px; display: flex; align-items: center; justify-content: center; }
                .kpi-meta { color: #94a3b8; font-size: 0.875rem; margin-bottom: 1rem; }
                .kpi-section-title {
                    color: #e2e8f0;
                    font-size: 1rem;
                    margin: 1.5rem 0 0.75rem;
                    padding-bottom: 0.5rem;
                    border-bottom: 1px solid #334155;
                }
                .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 0.75rem; }
                .kpi-card {
                    background: #0f172a;
                    border: 1px solid #334155;
                    border-radius: 10px;
                    padding: 0.85rem 1rem;
                    display: flex;
                    flex-direction: column;
                    gap: 0.35rem;
                }
                .kpi-label { color: #94a3b8; font-size: 0.825rem; }
                .kpi-value { color: #f1f5f9; font-size: 1.4rem; font-weight: 600; font-variant-numeric: tabular-nums; }
                .kpi-hint { color: #64748b; font-size: 0.75rem; }
                .kpi-counts { display: flex; flex-wrap: wrap; gap: 0.75rem; margin-top: 0.85rem; color: #cbd5e1; font-size: 0.875rem; }
                .kpi-counts span { background: #1e293b; border: 1px solid #334155; padding: 0.25rem 0.7rem; border-radius: 999px; }
                .kpi-notes { margin-top: 1.5rem; background: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 0.85rem 1rem; }
                .kpi-notes h4 { margin: 0 0 0.4rem; color: #cbd5e1; font-size: 0.85rem; }
                .kpi-notes ul { margin: 0; padding-left: 1.1rem; color: #94a3b8; font-size: 0.8rem; line-height: 1.5; }
                .modal-overlay {
                    position: fixed;
                    inset: 0;
                    background: rgba(0,0,0,0.7);
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    z-index: 1000;
                }
                .modal { background: #1e293b; border-radius: 12px; padding: 1.5rem; width: 100%; max-width: 420px; }
                .form-group { margin-bottom: 1rem; }
                .form-group label { display: block; margin-bottom: 0.25rem; color: #94a3b8; }
                .form-group input, .form-group select {
                    width: 100%;
                    padding: 0.6rem;
                    background: #0f172a;
                    border: 1px solid #334155;
                    border-radius: 6px;
                    color: white;
                }
                .modal-actions { display: flex; gap: 0.5rem; justify-content: flex-end; margin-top: 1.5rem; }
                @media (max-width: 1080px) {
                    .review-layout { grid-template-columns: 1fr; }
                    .stat-grid { grid-template-columns: repeat(2, 1fr); }
                }
                @media (max-width: 720px) {
                    .admin-tabs, .admin-content { padding-left: 1rem; padding-right: 1rem; }
                    .panel-header, .detail-header { flex-direction: column; align-items: flex-start; }
                    .stat-grid { grid-template-columns: 1fr; }
                    .data-table { display: block; overflow-x: auto; }
                }
            `}</style>
            <RecordWorkspaceStyles />
        </>
    );
}
