import {
    candidateFor,
    fallbacksOf,
    isSourceDown,
    policyFor,
    policyRank,
    primaryOf,
} from '../lib/sourcePolicy';

describe('shared source policy registry', () => {
    test('出動人車固定為看板 DB→TSV→EMIC A3', () => {
        expect(policyFor('equipment_dispatch').map((item) => item.runtime_id))
            .toEqual(['db', 'tsv', 'emic']);
        expect(primaryOf('equipment_dispatch').source_system).toBe('TTFD_BOARD_DB');
        expect(fallbacksOf('equipment_dispatch').map((item) => item.source_system))
            .toEqual(['TTFD_BOARD_TSV', 'EMIC_A3']);
    });

    test('dashboard 合併順序與來源模式都從 registry 查詢', () => {
        expect(policyRank('disasters', 'db')).toBeLessThan(policyRank('disasters', 'web'));
        expect(candidateFor('disasters', { runtimeId: 'db' }).source_mode).toBe('primary');
        expect(candidateFor('disasters', { runtimeId: 'tsv' }).source_mode).toBe('fallback');
        expect(candidateFor('disasters', { runtimeId: 'web' }).source_mode).toBe('fallback');
    });

    test('來源失效判定收斂 ok/status/HTTP 三種輸入', () => {
        expect(isSourceDown({ ok: false })).toBe(true);
        expect(isSourceDown({ ok: true })).toBe(false);
        expect(isSourceDown('timeout')).toBe(true);
        expect(isSourceDown(503)).toBe(true);
        expect(isSourceDown(200)).toBe(false);
    });
});
