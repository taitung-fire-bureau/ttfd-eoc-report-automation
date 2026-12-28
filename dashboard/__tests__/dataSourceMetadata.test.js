import {
    annotateDisasterSources,
    mapRainfallStations,
    mapWindStations,
} from '../pages/api/data';

const FETCHED_AT = '2026-08-26T01:05:00.000Z';

function cwaStation() {
    return {
        StationId: 'C0Z200',
        StationName: '卑南測站',
        ObsTime: { DateTime: '2026-08-26T09:00:00+08:00' },
        GeoInfo: { CountyName: '臺東縣', TownName: '臺東市' },
        RainfallElement: {
            Past1hr: { Precipitation: 8.2 },
            Past3hr: { Precipitation: 42.5 },
            Past24hr: { Precipitation: 126 },
        },
        WeatherElement: {
            WindSpeed: 12.5,
            WindDirection: 270,
            GustInfo: { PeakGustSpeed: 18.6 },
        },
    };
}

describe('production data source metadata', () => {
    test('雨量與風速保留 CWA 觀測時間、抓取時間與端點', () => {
        const payload = { records: { Station: [cwaStation()] } };

        const rainfall = mapRainfallStations(payload, FETCHED_AT)[0];
        const wind = mapWindStations(payload, FETCHED_AT)[0];

        expect(rainfall._source).toMatchObject({
            label: '[CWA API] rainfall',
            sourceSystem: 'CWA_API',
            sourceMode: 'primary',
            fetchedAt: FETCHED_AT,
            obsTime: '2026-08-26T09:00:00+08:00',
            stationId: 'C0Z200',
        });
        expect(rainfall._source.endpoint).toContain('O-A0002-001');
        expect(wind._source.label).toBe('[CWA API] wind');
        expect(wind._source.endpoint).toContain('O-A0001-001');
    });

    test('災情逐筆區分 DB 直讀、TSV 快照與網頁備援', () => {
        const items = [{ category: '道路', content: '中斷', department: '建設處', timestamp: '2026-08-26 09:00:00' }];

        const db = annotateDisasterSources(items, 'db', FETCHED_AT)[0];
        const tsv = annotateDisasterSources(items, 'tsv', FETCHED_AT)[0];
        const web = annotateDisasterSources(items, 'web', FETCHED_AT, 'https://emic.ttfd.gov.tw/dspost/public/')[0];

        expect(db._source.label).toContain('database');
        expect(db._source.sourceMode).toBe('primary');
        expect(db._source.sourceSystem).toBe('TTFD_BOARD_DB');
        expect(db._source.endpoint).toContain('board_query.py');
        expect(tsv._source.label).toContain('[fallback]');
        expect(tsv._source.sourceMode).toBe('fallback');
        expect(tsv._source.sourceSystem).toBe('TTFD_BOARD_TSV');
        expect(tsv._source.fallbackReason).toBeTruthy();
        expect(tsv._source.endpoint).toContain('*.tsv');
        expect(web._source.label).toContain('web scraper');
        expect(web._source.sourceMode).toBe('fallback');
        expect(web._source.sourceSystem).toBe('TTFD_BOARD_WEB');
        expect(web._source.endpoint).toBe('https://emic.ttfd.gov.tw/dspost/public/');
        expect(web._source.obsTime).toBe('2026-08-26 09:00:00');
    });
});
