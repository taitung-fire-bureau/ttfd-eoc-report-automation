/**
 * 零相依迷你折線圖（sparkline）座標計算（DEVLOG-009）。
 *
 * 用途：把 DEVLOG-006 的分數軌跡（每一輪 overall 分數）畫成一條小折線，讓審核員一眼看出
 * 「重寫到底有沒有越改越好」。刻意不裝圖表庫——軌跡點數很少（≤4），自己算 SVG 座標即可，
 * 沿用 DEVLOG-001 textDiff「零外部相依」的精神。
 *
 * 純函式：只做數值 → 座標的映射，不碰 DOM、不碰 React，好測。
 */

const DEFAULTS = { width: 160, height: 40, pad: 5 };

/**
 * 把一個值映射成 SVG 的 y 座標（值越大 → y 越小 → 畫面越上面）。
 * domainMin === domainMax 時回中線（避免除以 0）。
 */
export function valueToY(value, domainMin, domainMax, height, pad) {
    const span = domainMax - domainMin;
    if (!(span > 0)) return height / 2;
    const ratio = (value - domainMin) / span;
    const clamped = Math.max(0, Math.min(1, ratio));
    return pad + (1 - clamped) * (height - 2 * pad);
}

/**
 * 依分數陣列算出折線各點座標 + polyline 字串。
 *
 * @param {number[]} scores  每輪分數（0..1）
 * @param {object}   opts     { width, height, pad, min, max }
 *                            min/max 可外帶（例如想把通過門檻 0.85 也納入 domain），
 *                            未給則由 scores 自身的範圍決定。
 * @returns {{ points: {x:number,y:number,score:number}[], polyline: string,
 *            domainMin:number, domainMax:number }}
 */
export function buildSparkline(scores, opts = {}) {
    const width = opts.width ?? DEFAULTS.width;
    const height = opts.height ?? DEFAULTS.height;
    const pad = opts.pad ?? DEFAULTS.pad;

    const nums = (scores || []).filter((s) => typeof s === 'number' && Number.isFinite(s));
    if (nums.length === 0) {
        return { points: [], polyline: '', domainMin: 0, domainMax: 1 };
    }

    const dataMin = Math.min(...nums);
    const dataMax = Math.max(...nums);
    let domainMin = opts.min ?? dataMin;
    let domainMax = opts.max ?? dataMax;
    if (opts.min !== undefined) domainMin = Math.min(domainMin, dataMin);
    if (opts.max !== undefined) domainMax = Math.max(domainMax, dataMax);

    const n = nums.length;
    const innerW = width - 2 * pad;
    const points = nums.map((score, i) => {
        const x = n === 1 ? pad + innerW / 2 : pad + (i * innerW) / (n - 1);
        const y = valueToY(score, domainMin, domainMax, height, pad);
        return { x: Number(x.toFixed(2)), y: Number(y.toFixed(2)), score };
    });

    return {
        points,
        polyline: points.map((p) => `${p.x},${p.y}`).join(' '),
        domainMin,
        domainMax,
    };
}
