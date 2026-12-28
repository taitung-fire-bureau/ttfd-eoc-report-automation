// components/ui 純展示元件的單元測試（R2）。
import { render, screen } from '@testing-library/react';

import KpiCard from '../components/ui/KpiCard';
import SeverityBadge from '../components/ui/SeverityBadge';
import StatusPill from '../components/ui/StatusPill';

describe('KpiCard', () => {
    test('渲染 label 與 value', () => {
        render(<KpiCard label="雨量欄位" value={12} />);
        expect(screen.getByText('雨量欄位')).toBeInTheDocument();
        expect(screen.getByText('12')).toBeInTheDocument();
    });

    test('value 為空時顯示破折號', () => {
        render(<KpiCard label="x" value={null} />);
        expect(screen.getByText('—')).toBeInTheDocument();
    });
});

describe('StatusPill', () => {
    test('session palette 將 decision 對應為中文標籤', () => {
        render(<StatusPill status="approved" palette="session" />);
        expect(screen.getByText('核准')).toBeInTheDocument();
    });

    test('明確 label 覆寫預設對應', () => {
        render(<StatusPill status="pending" palette="session" label="待人工審核" />);
        expect(screen.getByText('待人工審核')).toBeInTheDocument();
    });
});

describe('SeverityBadge', () => {
    test('渲染嚴重度', () => {
        render(<SeverityBadge level="P1" />);
        expect(screen.getByText('P1')).toBeInTheDocument();
    });

    test('未知 level fallback 顯示破折號', () => {
        render(<SeverityBadge level={undefined} />);
        expect(screen.getByText('—')).toBeInTheDocument();
    });
});
