import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// API Route: /api/logic-check
// 邏輯一致性檢查 - 確保多源資料與結論不發生衝突
import { getUserFromRequest } from '../../lib/auth';
import { LogicCheckBodySchema } from '../../schemas/ApiSchemas';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/logic-check');

async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }

    if (!getUserFromRequest(req)) {
        return res.status(401).json(publicResponse({ ...publicMessage('未授權') }));
    }

    try {
        const parsed = LogicCheckBodySchema.safeParse(req.body);
        if (!parsed.success) {
            return res.status(400).json(publicResponse({ ...publicMessage('Invalid request body') }));
        }
        const { data, report } = parsed.data;
        const warnings = [];
        const passed = [];

        // ========== 邏輯規則定義 ==========

        // 規則 1: 雨量與淹水一致性檢查
        const maxRainfall3hr = Math.max(
            ...((data?.rainfall || []).map(s => parseFloat(s.hr3) || 0))
        );

        if (report) {
            const mentionsFlooding = /淹水|積水|水災/.test(report);
            if (mentionsFlooding && maxRainfall3hr < 50) {
                warnings.push({
                    id: 'RAIN_FLOOD_MISMATCH',
                    severity: 'high',
                    category: '雨量與淹水',
                    message: `⚠️ 邏輯異常：3小時累積雨量最高僅 ${maxRainfall3hr}mm，未達淹水門檻(50mm)，但報告提及淹水狀況`,
                    suggestion: '請確認淹水描述是否正確，或補充其他資料來源',
                    action: 'REQUIRE_HUMAN_REVIEW'
                });
            } else if (mentionsFlooding && maxRainfall3hr >= 50) {
                passed.push({
                    id: 'RAIN_FLOOD_MATCH',
                    category: '雨量與淹水',
                    message: `✅ 雨量數據 (${maxRainfall3hr}mm) 支持淹水描述`
                });
            }

            // 規則 2: 風速與颱風/強風一致性檢查
            const maxWindSpeed = Math.max(
                ...((data?.wind || []).map(s => parseFloat(s.windSpeed) || 0))
            );

            const mentionsStrongWind = /颱風|強風|暴風/.test(report);
            if (mentionsStrongWind && maxWindSpeed < 10) {
                warnings.push({
                    id: 'WIND_TYPHOON_MISMATCH',
                    severity: 'medium',
                    category: '風速與颱風',
                    message: `⚠️ 邏輯異常：最大風速僅 ${maxWindSpeed}m/s，但報告描述強風狀況`,
                    suggestion: '請確認強風描述是否正確，或檢查風速資料來源',
                    action: 'REQUIRE_HUMAN_REVIEW'
                });
            } else if (mentionsStrongWind && maxWindSpeed >= 10) {
                passed.push({
                    id: 'WIND_TYPHOON_MATCH',
                    category: '風速與颱風',
                    message: `✅ 風速數據 (${maxWindSpeed}m/s) 支持強風描述`
                });
            }

            // 規則 3: 災情數量與緊急程度一致性
            const disasterCount = data?.disasters?.length || 0;
            const mentionsEmergency = /緊急|嚴重|重大|一級/.test(report);

            if (mentionsEmergency && disasterCount < 3) {
                warnings.push({
                    id: 'DISASTER_EMERGENCY_MISMATCH',
                    severity: 'medium',
                    category: '災情與緊急程度',
                    message: `⚠️ 邏輯異常：僅 ${disasterCount} 筆災情，但報告描述緊急狀況`,
                    suggestion: '請確認緊急程度描述是否適當',
                    action: 'SUGGEST_REVIEW'
                });
            }
        }

        // 規則 4: 資料新鮮度檢查
        const now = new Date();
        const rainfallCutoff = data?.audit?.dataCutoffTime?.rainfall;
        if (rainfallCutoff) {
            const cutoffTime = new Date(rainfallCutoff);
            const diffMinutes = (now - cutoffTime) / 1000 / 60;

            if (diffMinutes > 60) {
                warnings.push({
                    id: 'STALE_RAINFALL_DATA',
                    severity: 'low',
                    category: '資料新鮮度',
                    message: `⚠️ 雨量資料已超過 ${Math.round(diffMinutes)} 分鐘未更新`,
                    suggestion: '建議重新擷取最新資料',
                    action: 'INFO_ONLY'
                });
            }
        }

        // 規則 5: 雨量警戒值檢查
        if (maxRainfall3hr >= 80) {
            warnings.push({
                id: 'RAINFALL_ALERT',
                severity: 'high',
                category: '雨量警戒',
                message: `🚨 警戒：3小時累積雨量 ${maxRainfall3hr}mm 已達一級警戒門檻`,
                suggestion: '建議啟動防災應變機制',
                action: 'ALERT'
            });
        } else if (maxRainfall3hr >= 50) {
            warnings.push({
                id: 'RAINFALL_WARNING',
                severity: 'medium',
                category: '雨量警戒',
                message: `⚠️ 注意：3小時累積雨量 ${maxRainfall3hr}mm 已達二級警戒門檻`,
                suggestion: '請持續關注雨量變化',
                action: 'WARNING'
            });
        }

        // 計算整體風險等級
        const highCount = warnings.filter(w => w.severity === 'high').length;
        const mediumCount = warnings.filter(w => w.severity === 'medium').length;

        let riskLevel = 'LOW';
        let riskColor = '#10b981';
        if (highCount > 0) {
            riskLevel = 'HIGH';
            riskColor = '#ef4444';
        } else if (mediumCount > 1) {
            riskLevel = 'MEDIUM';
            riskColor = '#f59e0b';
        }

        res.status(200).json(publicResponse({
            success: true,
            timestamp: new Date().toISOString(),
            summary: {
                totalChecks: warnings.length + passed.length,
                warnings: warnings.length,
                passed: passed.length,
                riskLevel,
                riskColor
            },
            warnings,
            passed,
            requiresHumanReview: warnings.some(w => w.action === 'REQUIRE_HUMAN_REVIEW')
        }));

    } catch (error) {
        log.error('Logic check error', error);
        res.status(500).json(publicResponse({ ...internalError(error) }));
    }
}

export default withApiErrors(handler);
