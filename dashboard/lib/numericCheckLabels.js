// lib/numericCheckLabels.js — 「自動檢核到底通過了什麼」的**單一說法**
//
// ## 為什麼要有這個檔
//
// W3 把 NV-B001（查不到 N-1 核准基準）從「阻擋」改成「標示」之後，
// `publicationAllowed` 在**沒做跨報比對**的情況下也會是 `true`。
// 只看這個布林值的顯示點，就會把「這一報沒有跟上一報比過」講成「自動檢核通過」。
//
// 上一輪（review H-04）只改了橫幅那一處，核准按鈕的 tooltip 仍寫「自動檢核已通過」
// ——同一個畫面上，橫幅說「本報未做跨報比對」、按鈕說「已通過」，自相矛盾。
// review2 H-03 抓到的就是這個沒改完的半邊。
//
// 所以把說法收成純函式：兩個顯示點都從這裡取字，不可能再各自漂移。
// 專案原則是「不得把沒檢查的講成檢查通過」，而原則要靠一處實作，不是靠兩處自律。

/** 基準狀態：`found`（有核准的 N-1）/ `not_applicable`（第一報）/ `missing`（查不到）。 */
function baselineStatus(pipelineResult) {
    return pipelineResult?.numericValidation?.baseline?.status ?? null;
}

/**
 * 三種狀態刻意分開，`missing` 不併進 `passed`：
 * - 未通過 → 禁止發布
 * - 通過，但沒有跨報基準 → **只**能說當報來源檢核通過
 * - 通過，且比過了 → 自動數值檢核通過
 */
export function numericCheckHeadline(pipelineResult) {
    if (pipelineResult?.publicationAllowed !== true) {
        return '禁止發布：自動數值檢核未通過';
    }
    if (baselineStatus(pipelineResult) === 'missing') {
        return '當報來源檢核通過；本報未做跨報比對';
    }
    return '自動數值檢核通過';
}

/** 核准按鈕的 tooltip。與橫幅同一套判斷，只是加上「可以核准／不能核准」的語氣。 */
export function approveButtonTitle(pipelineResult) {
    if (pipelineResult?.publicationAllowed !== true) {
        return '自動數值檢核未通過，禁止發布';
    }
    if (baselineStatus(pipelineResult) === 'missing') {
        return '當報來源檢核通過；本報未做跨報比對（查不到上一報的核准基準）';
    }
    return '自動檢核已通過';
}
