"""Versioned report explanations; never a live warning or an approval."""

RAIN_REFERENCE = 'https://www.cwa.gov.tw/V8/C/P/Warning/W26.html'
WIND_REFERENCE = 'https://www.cwa.gov.tw/V8/C/P/Warning/W25.html'
RAIN_NOTE = '（達豪雨標準：24小時累積雨量達200毫米以上，或3小時累積達100毫米以上。資料來源：中央氣象署）'
WIND_NOTE = '（陸上強風黃色燈號門檻：平均風六級以上或陣風八級以上；本表為測站觀測，不代表氣象署已發布特報。資料來源：中央氣象署）'
OLD_WIND_NOTE = '（風力達七級風或陣風達十級風列為警戒。資料來源：中央氣象署）'


def road_summary(units):
    names = '、'.join(dict.fromkeys(unit for unit in units if unit))
    note = f'（{names}；詳見陸、三交通災情）' if names else '（詳見陸、三交通災情）'
    return f'道路：已取得各單位道路災情通報{note}；實際封閉或管制路段詳見交通災情明細。'
