// ReportSourcesPanel 渲染測試（DEVLOG #3）—— 空來源優雅降級 + 有來源時逐筆呈現。
import { render, screen } from '@testing-library/react';

import ReportSourcesPanel from '../components/ReportSourcesPanel';

describe('ReportSourcesPanel', () => {
    test('空來源（舊紀錄）→ 顯示降級提示而非爆錯', () => {
        render(<ReportSourcesPanel sources={[]} />);
        expect(screen.getByText(/未保留結構化資料來源/)).toBeInTheDocument();
    });

    test('未傳 sources（undefined）→ 也顯示降級提示', () => {
        render(<ReportSourcesPanel />);
        expect(screen.getByText(/未保留結構化資料來源/)).toBeInTheDocument();
    });

    test('有來源 → 列出人話化 label、證據 id、摘要、來源筆數', () => {
        const sources = [
            { evidenceId: 'EVD-20260526-CWA-001', sourcePath: 'CWA OpenData / dashboard', summary: '臺東市卑南測站雨量', label: '中央氣象署', agent: 'A1', sourceMode: 'primary', sourceSystem: 'CWA_API' },
            { evidenceId: 'EVD-20260526-FIRE-001', sourcePath: 'TTFD 看板 / dashboard', summary: '台9線土石流', label: '災情看板', agent: 'A2', sourceMode: 'fallback', sourceSystem: 'TTFD_BOARD_WEB' },
        ];
        render(<ReportSourcesPanel sources={sources} />);
        expect(screen.getByText('中央氣象署')).toBeInTheDocument();
        expect(screen.getByText('災情看板')).toBeInTheDocument();
        expect(screen.getByText('來源編號：EVD-20260526-CWA-001')).toBeInTheDocument();
        expect(screen.getByText('台9線土石流')).toBeInTheDocument();
        expect(screen.getByText('直連')).toBeInTheDocument();
        expect(screen.getByText('備援')).toBeInTheDocument();
        expect(screen.getByText('系統：TTFD_BOARD_WEB')).toBeInTheDocument();
        expect(screen.getByText('共 2 筆資料來源')).toBeInTheDocument();
        expect(screen.getByText('顯示 2／2 筆')).toBeInTheDocument();
    });
});
