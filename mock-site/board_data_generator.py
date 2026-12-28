"""
各局處災情模擬資料產生器（board.html 的 Python 版）。

用途：產生「各局處（縣政府／衛生局／消防局／台電／自來水／中華電信／交養處／
農業處／教育處／環保局／海巡署／國軍…）」的豐富災情通報，寫進
`mock-site/disaster_data.json`，供首頁 `/api/data-mock` → `/api/run-pipeline`
的測試處置報告吃到（取代原本只有 2~3 筆的備用假資料）。

兩種用法：
1. mock_server.py 的 `/api/disasters/generate` 端點呼叫 `generate_disaster_payload()`（一鍵產生）。
2. 直接當 CLI 跑（不需啟動 server，因首頁 data-mock 是直接讀檔）：
       python mock-site/board_data_generator.py --severity high --event 測試演練

注意：本檔 CATEGORIES 與 `mock-site/board.html`（第 228~273 行）為同一份範本的兩種語言版本，
兩邊若要改範本內容需「一起改」，以免漂移。
"""
from __future__ import annotations

import argparse
import json
import secrets
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ_TAIPEI = timezone(timedelta(hours=8))
BOARD_TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"  # 與 a2_fire_dept_scraper.py 的 BOARD_TIMESTAMP_FMT 一致
DEFAULT_EVENT_NAME = "模擬演練"
DEFAULT_OUT = Path(__file__).resolve().parent / "disaster_data.json"

# ── 類別資料庫（逐字對應 board.html 第 228~273 行）─────────────────
CATEGORIES: dict[str, list[dict]] = {
    "high": [
        {"category": "重要即時訊息", "department": "臺東縣政府",
         "templates": ["【{event}】{desc}，已啟動一級開設，縣長親赴現場督導。",
                       "【{event}】縣府緊急召開應變會議，各單位待命中。"]},
        {"category": "人員傷亡", "department": "臺東縣衛生局",
         "templates": ["【{event}】目前已確認{n}人受傷，{m}人送醫治療，傷況{status}。",
                       "【{event}】傷亡統計持續更新中，已調度{n}輛救護車支援。"]},
        {"category": "消防救災", "department": "臺東縣消防局",
         "templates": ["【{event}】消防局已出動{n}隊，共{m}名消防人員前往現場。",
                       "【{event}】搜救行動持續，已救出{n}名受困民眾。"]},
    ],
    "medium": [
        {"category": "停班停課", "department": "人事處",
         "templates": ["【{event}】縣府宣布明日停班停課，請各單位依規定辦理。",
                       "【{event}】停班停課期間，各機關輪值人員仍需到班。"]},
        {"category": "維生管線(電力)", "department": "台灣電力股份有限公司臺東區營業處",
         "templates": ["【{event}】台電已派遣應急發電車{n}輛支援受災區域。",
                       "【{event}】部分地區停電，預計{n}小時內恢復供電。"]},
        {"category": "維生管線(自來水)", "department": "台灣自來水股份有限公司第十區管理處",
         "templates": ["【{event}】自來水供應正常，持續監控中。",
                       "【{event}】{area}地區水壓偏低，已派員搶修中。"]},
        {"category": "維生管線(通訊)", "department": "中華電信股份有限公司臺東營運處",
         "templates": ["【{event}】通訊系統正常運作，緊急通聯無虞。",
                       "【{event}】部分基地台受損，已啟動備援系統。"]},
        {"category": "交通運輸(道路)", "department": "交通及養護工程處",
         "templates": ["【{event}】台{road}線{km}公里處{desc}，已封路並設置替代道路。",
                       "【{event}】縣道{road}號受損，工程人員正積極搶修。"]},
        {"category": "交通運輸(鐵路、公車、船班、航空)", "department": "觀光發展處",
         "templates": ["【{event}】台鐵部分班次停駛，請民眾注意最新公告。",
                       "【{event}】蘭嶼、綠島船班暫停，待海況好轉後恢復。"]},
        {"category": "土石流警戒", "department": "農業處",
         "templates": ["【{event}】縣內{n}條土石流潛勢溪流發布警戒，請民眾勿靠近。",
                       "【{event}】農業處加強巡視土石流潛勢區，必要時強制疏散。"]},
        {"category": "水位警戒", "department": "建設處",
         "templates": ["【{event}】卑南溪水位已達警戒水位，持續監控中。",
                       "【{event}】縣內主要河川水位上漲，已通報下游居民。"]},
    ],
    "low": [
        {"category": "疏散撤離", "department": "民政處",
         "templates": ["【{event}】{area}低窪地區居民已完成疏散，共計{n}人。",
                       "【{event}】收容中心已開設{n}處，容納{m}名民眾。"]},
        {"category": "收容安置", "department": "社會處",
         "templates": ["【{event}】已安置{n}名民眾於{area}避難所，生活物資供應正常。",
                       "【{event}】緊急物資已配送至各收容中心。"]},
        {"category": "學校災損情形", "department": "教育處",
         "templates": ["【{event}】縣內{n}所學校受損，已停課並啟動修復程序。",
                       "【{event}】各校災損評估作業進行中，預計{n}日完成。"]},
        {"category": "環境管理", "department": "臺東縣環境保護局",
         "templates": ["【{event}】環保局已出動清掃車{n}輛進行災後清理。",
                       "【{event}】廢棄物清運作業持續進行中。"]},
        {"category": "港口及漁船災害", "department": "農業處",
         "templates": ["【{event}】已通知漁船回港避風，無漁船在海上作業。",
                       "【{event}】{area}漁港部分設施受損，已封閉修復中。"]},
        {"category": "兵力支援", "department": "陸軍臺東地區指揮部",
         "templates": ["【{event}】已協調{n}名國軍弟兄支援救災工作。",
                       "【{event}】工兵部隊協助道路搶通作業進行中。"]},
        {"category": "海域", "department": "海巡署東部分署",
         "templates": ["【{event}】海巡已派遣{n}艘巡防艇在海域戒備。",
                       "【{event}】海面平靜，持續巡邏監控中。"]},
        {"category": "新聞發佈", "department": "國際發展及計畫處",
         "templates": ["【{event}】縣府將於{n}時舉行記者會，說明災情最新狀況。",
                       "【{event}】最新災情資訊已同步更新至縣府官網。"]},
    ],
}

# ── 隨機工具（對應 board.html 第 279~292 行）────────────────────────
AREAS = ["市區", "卑南", "關山", "池上", "成功", "鹿野", "太麻里", "大武", "達仁", "金峰"]
STATUSES = ["穩定", "良好", "需持續觀察", "危急"]
ROADS = ["9", "11", "197", "20", "198"]
DESCS = ["道路坍方", "路面積水", "落石封路", "橋面受損"]

# severity → 採用的 pool（對應 board.html 第 312~315 行）
SEVERITY_POOLS: dict[str, list[str]] = {
    "high": ["high", "medium", "low"],
    "medium": ["medium", "low"],
    "low": ["low"],
}


def _rand_int(low: int, high: int) -> int:
    """low~high（含）的整數；模擬資料也一律用 secrets（作業系統的密碼學安全亂數）。"""
    return low + secrets.randbelow(high - low + 1)


def _fill_template(tmpl: str, event: str) -> str:
    """把範本內的佔位符填掉（語意對齊 board.html 的 fillTemplate：每個佔位符整則共用一個隨機值）。"""
    return (
        tmpl.replace("{event}", event)
        .replace("{n}", str(_rand_int(2, 20)))
        .replace("{m}", str(_rand_int(10, 100)))
        .replace("{area}", secrets.choice(AREAS))
        .replace("{status}", secrets.choice(STATUSES))
        .replace("{km}", str(_rand_int(50, 200)))
        .replace("{road}", secrets.choice(ROADS))
        .replace("{desc}", secrets.choice(DESCS))
    )


def _pool_for(severity: str) -> list[dict]:
    keys = SEVERITY_POOLS.get(severity, SEVERITY_POOLS["high"])
    pool: list[dict] = []
    for key in keys:
        pool.extend(CATEGORIES[key])
    return pool


def generate_disaster_payload(
    severity: str = "high",
    event_name: str = DEFAULT_EVENT_NAME,
) -> dict:
    """產生各局處災情 payload（結構與 board.html POST / mock_server `_save_data` 一致）。

    Args:
        severity: high / medium / low；決定採用的類別 pool（high=全部、medium=medium+low、low=low）。
        event_name: 事件名稱，填入每筆 content 的「【事件】」前綴。
    Returns:
        {"disasters": [{category, content, department, timestamp}, ...],
         "generated_at": ISO8601, "event_name": str, "severity": str}
    """
    event_name = (event_name or DEFAULT_EVENT_NAME).strip() or DEFAULT_EVENT_NAME
    ts = datetime.now(TZ_TAIPEI).strftime(BOARD_TIMESTAMP_FMT)

    disasters = []
    for item in _pool_for(severity):
        disasters.append({
            "category": item["category"],
            "content": _fill_template(secrets.choice(item["templates"]), event_name),
            "department": item["department"],
            "timestamp": ts,
        })

    return {
        "disasters": disasters,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "event_name": event_name,
        "severity": severity,
    }


def _main() -> int:
    parser = argparse.ArgumentParser(description="產生各局處災情模擬資料並寫進 disaster_data.json")
    parser.add_argument("--severity", choices=["high", "medium", "low"], default="high",
                        help="災情嚴重度，決定產生的局處筆數（high≈19 / medium≈16 / low=8）")
    parser.add_argument("--event", default=DEFAULT_EVENT_NAME, help="事件名稱（預設：模擬演練）")
    parser.add_argument("--out", default=str(DEFAULT_OUT),
                        help="輸出檔路徑（預設：mock-site/disaster_data.json）")
    args = parser.parse_args()

    payload = generate_disaster_payload(severity=args.severity, event_name=args.event)
    out_path = Path(args.out)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] 已產生 {len(payload['disasters'])} 筆各局處災情（severity={args.severity}，"
          f"event={payload['event_name']}）→ {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
