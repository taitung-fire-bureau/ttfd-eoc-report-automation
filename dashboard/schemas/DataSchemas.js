import { z } from 'zod';

// --- 基礎欄位定義 ---
const StationBase = {
    name: z.string().describe('測站名稱'),
    town: z.string().describe('鄉鎮市區'),
};

const SourceInfoSchema = z.object({
    label: z.string(),
    fetchedAt: z.string(),
    obsTime: z.string().optional(),
    endpoint: z.string().optional(),
    stationId: z.string().optional(),
    sourceSystem: z.string().optional(),
    sourceMode: z.enum(['primary', 'fallback', 'manual']).optional(),
    sourceLocator: z.string().optional(),
    fallbackReason: z.string().nullable().optional(),
    // DEVLOG-059：資料新鮮度。live=即時、fallback=歷史備援（門檻內）、stale=過期備援。
    // ⚠ zod 預設 strip 未宣告鍵——漏列這行，備援標記會靜默消失，畫面就變回全綠。
    freshness: z.enum(['live', 'fallback', 'stale']).optional(),
});

// --- 雨量資料 Schema ---
export const RainfallStationSchema = z.object({
    ...StationBase,
    hr1: z.number().or(z.string()).describe('1小時累積雨量'),
    hr3: z.number().or(z.string()).describe('3小時累積雨量'),
    hr24: z.number().or(z.string()).describe('24小時累積雨量'),
    _source: SourceInfoSchema.optional(),
});

// --- 風速資料 Schema ---
export const WindStationSchema = z.object({
    ...StationBase,
    windSpeed: z.number().or(z.string()).describe('平均風速'),
    windDir: z.number().or(z.string()).describe('風向 (角度)'),
    gust: z.number().or(z.string()).describe('最大陣風'),
    _source: SourceInfoSchema.optional(),
});

// --- 災情看板資料 Schema ---
export const DisasterItemSchema = z.object({
    category: z.string().describe('災情分類'),
    content: z.string().describe('災情內容'),
    department: z.string().describe('負責單位'),
    timestamp: z.string().describe('發生/通報時間'),
    _source: SourceInfoSchema.optional(),
});

// --- 稽核資訊 Schema ---
export const AuditInfoSchema = z.object({
    aiVersion: z.string().optional(),
    reportTimestamp: z.string(), // 寬容處理 datetime（任意字串皆可）
    // 各來源的資料截止時間；fallback / 無觀測時間時資料端會送 null（非 undefined），
    // 故用 nullish（接受 string | null | undefined），否則 null 會被 .optional() 判為違規。
    dataCutoffTime: z.object({
        rainfall: z.string().nullish(),
        wind: z.string().nullish(),
        disasters: z.string().nullish(),
    }).nullish(),
    dataSources: z.record(z.string(), z.any()).optional(), // 暫時允許任意結構，後續可精細化
});

// --- 完整 API 回應 Schema ---
export const DashboardDataSchema = z.object({
    rainfall: z.array(RainfallStationSchema).default([]),
    wind: z.array(WindStationSchema).default([]),
    disasters: z.array(DisasterItemSchema).default([]),
    audit: AuditInfoSchema.optional(),
    // A1/A2 來源狀態（degraded 訊息、A2 來源 db/db+web/web……）。zod 預設 strip 未列
    // 鍵——先前沒列導致驗證成功時 dataStatus 被整個剝掉、前端顯示不到（DEVLOG-044）。
    // 寬鬆 record 即可；zod v4 的 record 必須給 key+value 兩個參數。
    dataStatus: z.object({
        a1: z.record(z.string(), z.any()).optional(),
        a2: z.record(z.string(), z.any()).optional(),
    }).optional(),
});

/**
 * 驗證並清洗資料
 * @param {any} data - 原始資料
 * @returns {object} - { success: boolean, data: object, errors: array }
 */
export function validateData(data) {
    const result = DashboardDataSchema.safeParse(data);

    if (result.success) {
        return { success: true, data: result.data, errors: null };
    } else {
        const issues = result.error?.issues || result.error?.errors || [];
        const formattedErrors = issues.map(err => ({
            path: err.path.join('.'),
            message: err.message,
            code: err.code
        }));
        console.warn('Data Validation Failed:', formattedErrors);
        return { success: false, data: data, errors: formattedErrors }; // 即使失敗仍回傳原始資料供顯示，但附帶錯誤資訊
    }
}
