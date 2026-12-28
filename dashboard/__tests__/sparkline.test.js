/**
 * 迷你折線圖座標計算測試（DEVLOG-009）。
 */
import { buildSparkline, valueToY } from '../lib/sparkline';

describe('valueToY', () => {
    test('值越大 y 越小（畫面越上面）', () => {
        const top = valueToY(1, 0, 1, 40, 5);
        const bottom = valueToY(0, 0, 1, 40, 5);
        expect(top).toBeLessThan(bottom);
    });

    test('domainMin === domainMax 回中線（不除以 0）', () => {
        expect(valueToY(0.8, 0.8, 0.8, 40, 5)).toBe(20);
    });

    test('超出 domain 會夾在邊界（clamp）', () => {
        const pad = 5, h = 40;
        expect(valueToY(2, 0, 1, h, pad)).toBe(pad);            // 上邊界
        expect(valueToY(-1, 0, 1, h, pad)).toBe(h - pad);       // 下邊界
    });
});

describe('buildSparkline', () => {
    test('空陣列 → 無點、polyline 空字串', () => {
        const s = buildSparkline([]);
        expect(s.points).toEqual([]);
        expect(s.polyline).toBe('');
    });

    test('單點 → 置於水平中央', () => {
        const s = buildSparkline([0.8], { width: 160, height: 40, pad: 5 });
        expect(s.points).toHaveLength(1);
        expect(s.points[0].x).toBeCloseTo(80, 1);   // (160-10)/2 + 5
    });

    test('多點 → x 等距、點數正確、polyline 對應', () => {
        const s = buildSparkline([0.7, 0.82, 0.79], { width: 160, height: 40, pad: 5 });
        expect(s.points).toHaveLength(3);
        expect(s.points[0].x).toBeCloseTo(5, 1);
        expect(s.points[2].x).toBeCloseTo(155, 1);
        expect(s.polyline.split(' ')).toHaveLength(3);
    });

    test('回歸：最後一點低於最高點 → 其 y 較大（在下方）', () => {
        const s = buildSparkline([0.84, 0.79]);   // 退步
        expect(s.points[1].y).toBeGreaterThan(s.points[0].y);
    });

    test('外帶 min/max 會把門檻納入 domain', () => {
        const s = buildSparkline([0.90, 0.92], { min: 0.85, max: 0.95 });
        expect(s.domainMin).toBeLessThanOrEqual(0.85);
        expect(s.domainMax).toBeGreaterThanOrEqual(0.92);
    });

    test('過濾非數值，不爆', () => {
        const s = buildSparkline([0.8, null, undefined, NaN, 0.9]);
        expect(s.points).toHaveLength(2);
    });
});
