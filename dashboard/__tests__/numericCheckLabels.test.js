// 「沒檢查」不得被講成「檢查通過」——橫幅與核准按鈕必須說同一句話。
// review2 H-03：上一輪只改了橫幅，按鈕的 tooltip 還寫「自動檢核已通過」，
// 同一個畫面上兩處互相打臉。

import { approveButtonTitle, numericCheckHeadline } from '../lib/numericCheckLabels';

const passedWithBaseline = {
    publicationAllowed: true,
    numericValidation: { baseline: { status: 'found', requiredReportSeq: 10 } },
};
const passedWithoutBaseline = {
    publicationAllowed: true,
    numericValidation: { baseline: { status: 'missing', requiredReportSeq: 10 } },
};
const firstReport = {
    publicationAllowed: true,
    numericValidation: { baseline: { status: 'not_applicable' } },
};
const blocked = {
    publicationAllowed: false,
    numericValidation: { baseline: { status: 'found' } },
};

describe('numericCheckHeadline', () => {
    it('比對過才說「自動數值檢核通過」', () => {
        expect(numericCheckHeadline(passedWithBaseline)).toBe('自動數值檢核通過');
    });

    it('查不到核准基準時不得宣稱通過', () => {
        expect(numericCheckHeadline(passedWithoutBaseline)).toBe(
            '當報來源檢核通過；本報未做跨報比對',
        );
    });

    it('第一報不適用跨報比對，照常說通過', () => {
        expect(numericCheckHeadline(firstReport)).toBe('自動數值檢核通過');
    });

    it('未通過就是禁止發布', () => {
        expect(numericCheckHeadline(blocked)).toBe('禁止發布：自動數值檢核未通過');
    });
});

describe('approveButtonTitle', () => {
    it('查不到核准基準時，按鈕不得寫「自動檢核已通過」', () => {
        const title = approveButtonTitle(passedWithoutBaseline);
        expect(title).not.toBe('自動檢核已通過');
        expect(title).toContain('本報未做跨報比對');
    });

    it('按鈕與橫幅不得互相矛盾：橫幅說沒比對，按鈕就不能說通過', () => {
        for (const result of [passedWithBaseline, passedWithoutBaseline, firstReport, blocked]) {
            const headlineSaysNoComparison = numericCheckHeadline(result).includes('未做跨報比對');
            const titleSaysNoComparison = approveButtonTitle(result).includes('未做跨報比對');
            expect(titleSaysNoComparison).toBe(headlineSaysNoComparison);
        }
    });

    it('未通過時說明為什麼不能按', () => {
        expect(approveButtonTitle(blocked)).toBe('自動數值檢核未通過，禁止發布');
    });

    it('沒有檢核結果（undefined）一律當成不可核准', () => {
        expect(approveButtonTitle(undefined)).toBe('自動數值檢核未通過，禁止發布');
        expect(approveButtonTitle({})).toBe('自動數值檢核未通過，禁止發布');
    });
});
