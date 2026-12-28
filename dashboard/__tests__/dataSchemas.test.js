/**
 * DataSchemas.validateData 測試。
 * 重點回歸：fallback 資料的 audit.dataCutoffTime 會帶 null（無觀測時間），
 * 不可被判為 schema 違規（否則「執行採集 Pipeline」會跳 schema 錯誤）。
 */
import { validateData } from '../schemas/DataSchemas';

const baseMockResponse = {
    rainfall: [{ name: '卑南測站', town: '臺東市', hr1: 8.2, hr3: 42.5, hr24: 126 }],
    wind: [{ name: '臺東測站', town: '臺東市', windSpeed: 12.5, windDir: 270, gust: 18.6 }],
    disasters: [{ category: '土石流', content: '道路中斷', department: '卑南鄉公所', timestamp: '2026-04-09 10:30:38' }],
    audit: {
        reportTimestamp: '2026-05-25T14:07:51.356Z',
        dataCutoffTime: { rainfall: null, wind: null, disasters: '2026-04-09 10:30:38' },
    },
};

describe('validateData', () => {
    test('fallback 資料（dataCutoffTime 帶 null）應通過驗證', () => {
        const result = validateData(baseMockResponse);
        expect(result.success).toBe(true);
        expect(result.errors).toBeNull();
    });

    test('dataCutoffTime 三者皆 null 也通過', () => {
        const data = { ...baseMockResponse, audit: { reportTimestamp: 't', dataCutoffTime: { rainfall: null, wind: null, disasters: null } } };
        expect(validateData(data).success).toBe(true);
    });

    test('完全無 audit 也通過（audit 為 optional）', () => {
        const { audit, ...noAudit } = baseMockResponse;
        expect(validateData(noAudit).success).toBe(true);
    });

    test('真正壞資料仍被擋（wind 缺 windSpeed）', () => {
        const bad = { ...baseMockResponse, wind: [{ name: 'x', town: 'y', windDir: 1, gust: 2 }] };
        const result = validateData(bad);
        expect(result.success).toBe(false);
        expect(result.errors.length).toBeGreaterThan(0);
    });

    test('_source 結構會通過 schema 並保留給後端追溯', () => {
        const data = {
            ...baseMockResponse,
            rainfall: [{
                ...baseMockResponse.rainfall[0],
                _source: {
                    label: '[CWA API] rainfall',
                    fetchedAt: '2026-08-26T09:05:00.000Z',
                    obsTime: '2026-08-26T09:00:00+08:00',
                    endpoint: 'https://opendata.cwa.gov.tw/O-A0002-001',
                },
            }],
        };

        const result = validateData(data);

        expect(result.success).toBe(true);
        expect(result.data.rainfall[0]._source.label).toBe('[CWA API] rainfall');
        expect(result.data.rainfall[0]._source.obsTime).toBe('2026-08-26T09:00:00+08:00');
    });
});
