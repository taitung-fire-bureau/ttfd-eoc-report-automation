// Mock Site API - 提供 JSON 資料給 Dashboard 抓取
// 這個檔案透過 localStorage 讀取模擬站的資料

const mockData = window.mockDisasterData || [];

document.addEventListener('DOMContentLoaded', () => {
    // 如果是 API 請求，返回 JSON
    if (window.location.search.includes('api=json')) {
        const saved = localStorage.getItem('mockDisasterData');
        const data = saved ? JSON.parse(saved) : defaultData;
        document.body.innerHTML = '<pre>' + JSON.stringify(data, null, 2) + '</pre>';
    }
});
