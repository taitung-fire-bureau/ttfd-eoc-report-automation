/**
 * TrendAnalysisService.js
 * 負責比對前後兩次資料的差異，並生成自然語言摘要
 */

export class TrendAnalysisService {
    /**
     * 比對資料並產生報告
     * @param {Object} current - 當前資料
     * @param {Object} previous - 上一次資料 (可為 null)
     * @returns {Object} { summary: string[], hasSignificantChange: boolean }
     */
    static analyze(current, previous) {
        if (!previous) {
            return {
                summary: ['🌟 系統初始化：首次建立資料基準點。'],
                hasSignificantChange: false
            };
        }

        const changes = [];
        let hasSignificantChange = false;

        // 1. 災情數量變動 (Disaster Count)
        const currDisasterCount = current.disasters?.length || 0;
        const prevDisasterCount = previous.disasters?.length || 0;
        const disasterDiff = currDisasterCount - prevDisasterCount;

        if (disasterDiff > 0) {
            changes.push(`🚨 新增 ${disasterDiff} 筆災情通報`);
            hasSignificantChange = true;
        } else if (disasterDiff < 0) {
            changes.push(`✅ 已結案/移除 ${Math.abs(disasterDiff)} 筆災情`);
        }

        // 2. 雨量變動 (Rainfall Trend - Top 1 Station)
        // 假設資料已排序，取第一名比對
        const currRain = current.rainfall?.[0];
        // 在舊資料中尋找同一個測站
        const prevRain = previous.rainfall?.find(r => r.name === currRain?.name);

        if (currRain && prevRain) {
            const currVal = parseFloat(currRain.hr3) || 0;
            const prevVal = parseFloat(prevRain.hr3) || 0;
            const diff = currVal - prevVal;

            if (diff >= 10) { // 閾值：3小時雨量增加 10mm
                changes.push(`🌧️ [${currRain.name}] 雨勢增強：3小時累積增加 ${diff.toFixed(1)}mm (目前 ${currVal}mm)`);
                hasSignificantChange = true;
            } else if (diff <= -10) {
                changes.push(`☁️ [${currRain.name}] 雨勢趨緩：3小時累積減少 ${Math.abs(diff).toFixed(1)}mm`);
            }
        }

        // 3. 風速變動 (Wind Trend)
        const currWind = current.wind?.[0];
        const prevWind = previous.wind?.find(w => w.name === currWind?.name);

        if (currWind && prevWind) {
            const currSpeed = parseFloat(currWind.gust) || 0;
            const prevSpeed = parseFloat(prevWind.gust) || 0;
            const diff = currSpeed - prevSpeed;

            if (diff >= 3) { // 閾值：陣風增加 3 m/s
                changes.push(`💨 [${currWind.name}] 風力增強：最大陣風增加 ${diff.toFixed(1)}m/s (目前 ${currSpeed}m/s)`);
                hasSignificantChange = true;
            }
        }

        // 4. 彙整
        if (changes.length === 0) {
            changes.push('📉 環境數據持平，無顯著變化。');
        }

        return {
            summary: changes,
            hasSignificantChange
        };
    }
}
