import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
import fs from 'fs';
import path from 'path';

import { createLogger } from '../../lib/logger';

const log = createLogger('api/data-mock');

const CWA_API_KEY = process.env.CWA_API_KEY;
const CWA_BASE_URL = 'https://opendata.cwa.gov.tw/api/v1/rest/datastore';
const TARGET_COUNTY = '\u81fa\u6771\u7e23';
const DISASTER_DATA_PATH = path.join(process.cwd(), '..', 'mock-site', 'disaster_data.json');
const MOCK_TTFD_URL = 'http://localhost:8081/api/disasters';

const FALLBACK_RAINFALL = [
    { name: '\u5351\u5357\u6e2c\u7ad9', town: '\u81fa\u6771\u5e02', hr1: 8.2, hr3: 42.5, hr24: 126.0 },
    { name: '\u9e7f\u91ce\u6e2c\u7ad9', town: '\u9e7f\u91ce\u9109', hr1: 3.1, hr3: 18.3, hr24: 88.6 },
    { name: '\u592a\u9ebb\u91cc\u6e2c\u7ad9', town: '\u592a\u9ebb\u91cc\u9109', hr1: 12.4, hr3: 67.0, hr24: 154.2 },
];

const FALLBACK_WIND = [
    { name: '\u81fa\u6771\u6e2c\u7ad9', town: '\u81fa\u6771\u5e02', windSpeed: 12.5, windDir: 270, gust: 18.6 },
    { name: '\u6210\u529f\u6e2c\u7ad9', town: '\u6210\u529f\u93ae', windSpeed: 9.3, windDir: 240, gust: 14.2 },
    { name: '\u5927\u6b66\u6e2c\u7ad9', town: '\u5927\u6b66\u9109', windSpeed: 11.1, windDir: 220, gust: 16.4 },
];

function formatValue(value) {
    const parsed = parseFloat(value);
    return Number.isNaN(parsed) || parsed < 0 ? '-' : parsed;
}

function buildSource(label, extra = {}) {
    return {
        label,
        fetchedAt: new Date().toISOString(),
        ...extra,
    };
}

function getFallbackWeatherData() {
    return {
        rainfall: FALLBACK_RAINFALL.map((station) => ({
            ...station,
            _source: buildSource('[mock fallback] local rainfall sample', {
                sourceSystem: 'CWA_API', sourceMode: 'fallback',
                sourceLocator: 'dashboard/pages/api/data-mock.js',
                fallbackReason: 'CWA API 不可用，改用本機示範資料',
            }),
        })),
        wind: FALLBACK_WIND.map((station) => ({
            ...station,
            _source: buildSource('[mock fallback] local wind sample', {
                sourceSystem: 'CWA_API', sourceMode: 'fallback',
                sourceLocator: 'dashboard/pages/api/data-mock.js',
                fallbackReason: 'CWA API 不可用，改用本機示範資料',
            }),
        })),
    };
}

async function fetchCwaDataset(datasetId, mapper) {
    if (!CWA_API_KEY) {
        throw new Error('CWA_API_KEY is not configured');
    }

    const response = await fetch(
        `${CWA_BASE_URL}/${datasetId}?Authorization=${CWA_API_KEY}&format=JSON`,
        { headers: { Accept: 'application/json' } }
    );

    if (!response.ok) {
        throw new Error(`CWA dataset ${datasetId} failed with ${response.status}`);
    }

    const payload = await response.json();
    return mapper(payload);
}

function normalizeDisasterPayload(payload) {
    if (Array.isArray(payload)) {
        return payload;
    }
    if (Array.isArray(payload?.disasters)) {
        return payload.disasters;
    }
    return [];
}

async function loadMockDisasters() {
    if (fs.existsSync(DISASTER_DATA_PATH)) {
        const fileContent = fs.readFileSync(DISASTER_DATA_PATH, 'utf-8');
        const jsonData = normalizeDisasterPayload(JSON.parse(fileContent));
        return {
            source: 'local-file',
            disasters: jsonData.map((item) => ({
                category: item.category,
                content: item.content,
                department: item.department,
                timestamp: item.timestamp,
                _source: buildSource('[mock] local disaster file', {
                    sourceSystem: 'TTFD_BOARD_WEB',
                    sourceMode: 'fallback',
                    sourceLocator: 'mock-site/disaster_data.json',
                    fallbackReason: '示範模式採用本機災情檔',
                    endpoint: 'mock-site/disaster_data.json',
                }),
            })),
        };
    }

    const response = await fetch(MOCK_TTFD_URL, {
        headers: { Accept: 'application/json', 'Cache-Control': 'no-cache' },
    });

    if (!response.ok) {
        throw new Error(`Mock disaster endpoint failed with ${response.status}`);
    }

    const jsonData = normalizeDisasterPayload(await response.json());
    return {
        source: 'http-mock-server',
        disasters: jsonData.map((item) => ({
            category: item.category,
            content: item.content,
            department: item.department,
            timestamp: item.timestamp,
            _source: buildSource('[mock] http disaster file', {
                sourceSystem: 'TTFD_BOARD_WEB',
                sourceMode: 'fallback',
                sourceLocator: 'localhost:8080/disaster_data.json',
                fallbackReason: '示範模式採用 mock server',
                endpoint: 'localhost:8080/disaster_data.json',
            }),
        })),
    };
}

async function handler(req, res) {
    try {
        let rainfall = [];
        let wind = [];
        let weatherSource = 'cwa';

        try {
            rainfall = await fetchCwaDataset('O-A0002-001', (payload) =>
                (payload?.records?.Station || [])
                    .filter((station) => station.GeoInfo?.CountyName === TARGET_COUNTY)
                    .map((station) => ({
                        name: station.StationName,
                        town: station.GeoInfo?.TownName,
                        hr1: formatValue(station.RainfallElement?.Past1hr?.Precipitation),
                        hr3: formatValue(station.RainfallElement?.Past3hr?.Precipitation),
                        hr24: formatValue(station.RainfallElement?.Past24hr?.Precipitation),
                        _source: buildSource('[CWA API] rainfall', {
                            sourceSystem: 'CWA_API', sourceMode: 'primary',
                            sourceLocator: 'O-A0002-001',
                            stationId: station.StationId,
                            obsTime: station.ObsTime?.DateTime,
                        }),
                    }))
                    .sort((a, b) => (parseFloat(b.hr3) || 0) - (parseFloat(a.hr3) || 0))
                    .slice(0, 5)
            );

            wind = await fetchCwaDataset('O-A0001-001', (payload) =>
                (payload?.records?.Station || [])
                    .filter((station) => station.GeoInfo?.CountyName === TARGET_COUNTY)
                    .map((station) => ({
                        name: station.StationName,
                        town: station.GeoInfo?.TownName,
                        windSpeed: formatValue(station.WeatherElement?.WindSpeed),
                        windDir: formatValue(station.WeatherElement?.WindDirection),
                        gust: formatValue(station.WeatherElement?.GustInfo?.PeakGustSpeed),
                        _source: buildSource('[CWA API] wind', {
                            sourceSystem: 'CWA_API', sourceMode: 'primary',
                            sourceLocator: 'O-A0001-001',
                            stationId: station.StationId,
                            obsTime: station.ObsTime?.DateTime,
                        }),
                    }))
                    .sort((a, b) => (parseFloat(b.windSpeed) || 0) - (parseFloat(a.windSpeed) || 0))
                    .slice(0, 5)
            );
        } catch (weatherError) {
            weatherSource = 'fallback';
            const fallbackWeather = getFallbackWeatherData();
            rainfall = fallbackWeather.rainfall;
            wind = fallbackWeather.wind;
            log.warn('Mock weather fallback enabled', { reason: weatherError.message });
        }

        let disasters = [];
        let disasterSource = 'local-file';

        try {
            const mockDisasterData = await loadMockDisasters();
            disasters = mockDisasterData.disasters;
            disasterSource = mockDisasterData.source;
        } catch (disasterError) {
            log.error('Mock disaster fetch failed', { reason: disasterError.message });
            disasterSource = 'error';
            disasters = [
                {
                    category: '\u7cfb\u7d71\u63d0\u793a',
                    content: '\u76ee\u524d\u7121\u6cd5\u8b80\u53d6 mock \u707d\u60c5\u8cc7\u6599\uff0c\u8acb\u6aa2\u67e5 mock-site/disaster_data.json\u3002',
                    department: '\u7cfb\u7d71',
                    timestamp: new Date().toLocaleString('zh-TW'),
                },
            ];
        }

        const rainfallCutoff = rainfall[0]?._source?.obsTime || null;
        const windCutoff = wind[0]?._source?.obsTime || null;
        const disasterCutoff = disasters[0]?.timestamp || null;

        res.status(200).json(publicResponse({
            rainfall,
            wind,
            disasters,
            source: 'mock',
            audit: {
                reportTimestamp: new Date().toISOString(),
                dataCutoffTime: {
                    rainfall: rainfallCutoff,
                    wind: windCutoff,
                    disasters: disasterCutoff,
                },
                dataSources: {
                    rainfall: {
                        type: 'auto',
                        method: weatherSource === 'cwa' ? 'API' : 'fallback',
                        source: weatherSource === 'cwa' ? 'CWA OpenData API' : 'Local mock fallback',
                        endpoint: weatherSource === 'cwa' ? 'O-A0002-001' : 'dashboard/pages/api/data-mock.js',
                        confirmedBy: 'System (Auto-fetch)',
                        confirmedAt: new Date().toISOString(),
                    },
                    wind: {
                        type: 'auto',
                        method: weatherSource === 'cwa' ? 'API' : 'fallback',
                        source: weatherSource === 'cwa' ? 'CWA OpenData API' : 'Local mock fallback',
                        endpoint: weatherSource === 'cwa' ? 'O-A0001-001' : 'dashboard/pages/api/data-mock.js',
                        confirmedBy: 'System (Auto-fetch)',
                        confirmedAt: new Date().toISOString(),
                    },
                    disasters: {
                        type: 'auto',
                        method: disasterSource === 'local-file' ? 'file' : disasterSource === 'http-mock-server' ? 'http' : 'fallback',
                        source: disasterSource === 'local-file' ? 'Local File' : disasterSource === 'http-mock-server' ? 'Mock Server' : 'Fallback',
                        endpoint: disasterSource === 'local-file' ? 'mock-site/disaster_data.json' : 'localhost:8080/disaster_data.json',
                        confirmedBy: 'System (Auto-fetch)',
                        confirmedAt: new Date().toISOString(),
                    },
                },
                aiVersion: '1.0.0',
                humanModifications: [],
            },
        }));
    } catch (error) {
        log.error('Mock API error', error);
        res.status(500).json(publicResponse({ ...internalError(error) }));
    }
}

export default withApiErrors(handler);
