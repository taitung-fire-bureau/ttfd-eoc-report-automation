// ScoreTrajectoryView 渲染測試（DEVLOG-009）—— 重點在舊紀錄優雅降級 + 有資料時逐輪呈現。
import { render, screen } from '@testing-library/react';

import ScoreTrajectoryView from '../components/ScoreTrajectoryView';

describe('ScoreTrajectoryView', () => {
    test('無軌跡（舊紀錄）→ 顯示降級提示而非爆錯', () => {
        render(<ScoreTrajectoryView trajectory={[]} />);
        expect(screen.getByText(/未保留分數軌跡/)).toBeInTheDocument();
    });

    test('有軌跡 → 畫折線圖、列出每一輪、顯示狀態標籤', () => {
        const trajectory = [
            { round: 1, retry_count: 0, score: 0.84, verdict: 'FAIL' },
            { round: 2, retry_count: 1, score: 0.79, verdict: 'FAIL' },
        ];
        render(
            <ScoreTrajectoryView
                trajectory={trajectory}
                status="REGRESSED"
                summary={{ latest_score: 0.79, best_score: 0.84, best_round: 1, delta_from_best: -0.05 }}
                passingThreshold={0.85}
            />,
        );
        expect(screen.getByText(/偵測到回歸/)).toBeInTheDocument();
        expect(screen.getByRole('img', { name: '分數軌跡折線圖' })).toBeInTheDocument();
        expect(screen.getByText('0.840')).toBeInTheDocument();
        expect(screen.getByText('0.790')).toBeInTheDocument();
    });
});
