// lib/reportSources 單元測試（DEVLOG #3：A6 審核視窗「資料從哪來」還原）。
// 重點：從 draftReport 安全抽出 sources、把 source_path 人話化、舊紀錄（空 sources）優雅降級。
import { extractReportSources, humanizeSourcePath } from '../lib/reportSources';

describe('humanizeSourcePath', () => {
    test('CWA / 氣象 關鍵字 → 中央氣象署（A1）', () => {
        expect(humanizeSourcePath('CWA OpenData / dashboard')).toEqual({ label: '中央氣象署', agent: 'A1' });
        expect(humanizeSourcePath('snapshots/2026/氣象署雨量')).toEqual({ label: '中央氣象署', agent: 'A1' });
    });

    test('TTFD / Fire / 看板關鍵字 → 災情看板（A2），EMIC 明確標示 A3', () => {
        expect(humanizeSourcePath('TTFD 看板 / dashboard')).toEqual({ label: '災情看板', agent: 'A2' });
        expect(humanizeSourcePath('Fire_Dept_Scraper')).toEqual({ label: '災情看板', agent: 'A2' });
        expect(humanizeSourcePath('EMIC系統')).toEqual({ label: 'EMIC A3', agent: 'A2' });
    });

    test('無法辨識 → 原樣標示、無 agent', () => {
        expect(humanizeSourcePath('some/unknown/path')).toEqual({ label: 'some/unknown/path', agent: '' });
    });

    test('空值 → 未標示來源', () => {
        expect(humanizeSourcePath('')).toEqual({ label: '未標示來源', agent: '' });
        expect(humanizeSourcePath(null)).toEqual({ label: '未標示來源', agent: '' });
        expect(humanizeSourcePath(undefined)).toEqual({ label: '未標示來源', agent: '' });
    });
});

describe('extractReportSources', () => {
    test('正常 draftReport → 逐筆正規化並補上人話化 label/agent', () => {
        const report = {
            body: '...',
            sources: [
                { evidence_id: 'EVD-20260526-CWA-001', source_path: 'CWA OpenData / dashboard', summary: '臺東市卑南測站雨量' },
                { evidence_id: 'EVD-20260526-FIRE-001', source_path: 'TTFD 看板 / dashboard', summary: '台9線土石流' },
            ],
        };
        const out = extractReportSources(report);
        expect(out).toEqual([
            { evidenceId: 'EVD-20260526-CWA-001', sourcePath: 'CWA OpenData / dashboard', summary: '臺東市卑南測站雨量', label: '中央氣象署', agent: 'A1', sourceMode: '', sourceSystem: '' },
            { evidenceId: 'EVD-20260526-FIRE-001', sourcePath: 'TTFD 看板 / dashboard', summary: '台9線土石流', label: '災情看板', agent: 'A2', sourceMode: '', sourceSystem: '' },
        ]);
    });

    test('空 sources（舊紀錄/此台無採集）→ 回空陣列，不爆錯', () => {
        expect(extractReportSources({ body: 'x', sources: [] })).toEqual([]);
        expect(extractReportSources({ body: 'x' })).toEqual([]);
    });

    test('null / 字串 report → 回空陣列', () => {
        expect(extractReportSources(null)).toEqual([]);
        expect(extractReportSources(undefined)).toEqual([]);
        expect(extractReportSources('純字串報告')).toEqual([]);
    });

    test('完全空白的來源項（無 id/路徑/摘要）→ 過濾掉', () => {
        const report = { sources: [{ evidence_id: '', source_path: '', summary: '' }, { evidence_id: 'EVD-1' }] };
        const out = extractReportSources(report);
        expect(out).toHaveLength(1);
        expect(out[0].evidenceId).toBe('EVD-1');
    });

    test('缺欄位的來源項 → 以空字串安全補齊（不丟 undefined）', () => {
        const out = extractReportSources({ sources: [{ evidence_id: 'EVD-2' }] });
        expect(out[0]).toEqual({ evidenceId: 'EVD-2', sourcePath: '', summary: '', label: '未標示來源', agent: '', sourceMode: '', sourceSystem: '' });
    });

    test('結構化來源正規化 sourceMode / sourceSystem', () => {
        const out = extractReportSources({ sources: [{
            evidence_id: 'EVD-3',
            source_path: 'TTFD 看板 / dashboard',
            summary: '災情',
            source: { source_mode: 'fallback', source_system: 'TTFD_BOARD_TSV' },
        }] });

        expect(out[0].sourceMode).toBe('fallback');
        expect(out[0].sourceSystem).toBe('TTFD_BOARD_TSV');
    });
});
