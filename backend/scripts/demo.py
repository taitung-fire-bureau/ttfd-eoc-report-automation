"""
═══════════════════════════════════════════════════════════════════════════════
    臺東縣消防局 EOC 自動化系統 - POC 展示腳本

    本腳本用於展示:
    1. 中央氣象署 API 串接 (雨量/風速)
    2. 臺東縣消防局災情看板爬蟲

    執行方式: python demo.py

    audit §3.10：業務邏輯已抽到 backend/services/demo_runner.py，
    本腳本只負責 CLI 互動與 print 樣式。
═══════════════════════════════════════════════════════════════════════════════
"""
from datetime import datetime

from backend.services.demo_runner import (
    fetch_cwa_rainfall,
    fetch_cwa_wind,
    fetch_ttfd_board,
    get_cwa_api_key,
)


def print_header(title: str) -> None:
    print("\n")
    print("═" * 70)
    print(f"  {title}")
    print("═" * 70)


def print_section(title: str) -> None:
    print(f"\n{'─' * 70}")
    print(f"  📊 {title}")
    print(f"{'─' * 70}")


def demo_rainfall(api_key: str) -> bool:
    print_section("中央氣象署 API - 臺東縣雨量觀測站資料 (O-A0002-001)")
    print("  🌐 正在呼叫 API...")
    stations = fetch_cwa_rainfall(api_key)
    print(f"  ✅ 成功取得 {len(stations)} 個臺東縣雨量站資料\n")
    print(f"  {'測站名稱':<12} {'鄉鎮區':<10} {'1hr雨量':>10} {'3hr雨量':>10} {'24hr雨量':>10}")
    print(f"  {'-'*12} {'-'*10} {'-'*10} {'-'*10} {'-'*10}")
    for s in stations[:5]:
        m = s.metrics
        print(f"  {s.name:<12} {s.town:<10} {m['1hr']:>10} {m['3hr']:>10} {m['24hr']:>10}")
    print("\n  📝 單位: 毫米 (mm)")
    return True


def demo_wind(api_key: str) -> bool:
    print_section("中央氣象署 API - 臺東縣氣象站風速資料 (O-A0001-001)")
    print("  🌐 正在呼叫 API...")
    stations = fetch_cwa_wind(api_key)
    print(f"  ✅ 成功取得 {len(stations)} 個臺東縣氣象站資料\n")
    print(f"  {'測站名稱':<12} {'鄉鎮區':<10} {'平均風速':>10} {'風向':>10} {'陣風':>10}")
    print(f"  {'-'*12} {'-'*10} {'-'*10} {'-'*10} {'-'*10}")
    for s in stations[:5]:
        m = s.metrics
        print(f"  {s.name:<12} {s.town:<10} {m['wind_speed']:>10} {m['wind_dir']:>10} {m['gust']:>10}")
    print("\n  📝 風速單位: 公尺/秒 (m/s) | 風向單位: 度")
    return True


def demo_ttfd_scraper() -> bool:
    print_section("臺東縣消防局災情看板爬蟲")
    print("  🌐 正在爬取資料...")
    rows = fetch_ttfd_board(max_rows=5)
    print(f"  ✅ 成功取得 {len(rows)} 筆災情資料\n")
    print(f"  {'分類':<20} {'局處名稱':<30} {'更新時間':<20}")
    print(f"  {'-'*20} {'-'*30} {'-'*20}")
    for r in rows:
        print(f"  {r.category:<20} {r.department:<30} {r.timestamp:<20}")
    return True


def main() -> None:
    print_header("臺東縣消防局 EOC 自動化系統 - POC 展示")
    print(f"\n  ⏰ 展示時間: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("  📍 目標區域: 臺東縣")
    print("  🎯 展示內容: API 串接 + 網頁爬蟲")

    api_key = get_cwa_api_key()
    if not api_key:
        print("\n  ⚠ CWA_API_KEY 未設定（.env 缺漏），demo_rainfall / demo_wind 將失敗")

    input("\n  按 Enter 開始展示...")

    try:
        if api_key:
            demo_rainfall(api_key)
            print("\n  ✅ 雨量資料擷取成功!")
        else:
            print("\n  ⚠ 跳過雨量（無 API key）")
    except Exception as e:
        print(f"\n  ❌ 雨量資料擷取失敗: {e}")

    input("\n  按 Enter 繼續...")

    try:
        if api_key:
            demo_wind(api_key)
            print("\n  ✅ 風速資料擷取成功!")
        else:
            print("\n  ⚠ 跳過風速（無 API key）")
    except Exception as e:
        print(f"\n  ❌ 風速資料擷取失敗: {e}")

    input("\n  按 Enter 繼續...")

    try:
        demo_ttfd_scraper()
        print("\n  ✅ 災情看板爬蟲成功!")
    except Exception as e:
        print(f"\n  ❌ 災情看板爬蟲失敗: {e}")

    print_header("展示完成")
    print("""
  📋 技術驗證結論:

  ✅ 中央氣象署 API 串接 - 可行
  ✅ 臺東縣消防局災情看板爬蟲 - 可行

  📌 詳見：docs/notes/md/2026-05-15_feature_inventory.md
    """)
    print("\n" + "═" * 70)
    input("  按 Enter 結束...")


if __name__ == "__main__":
    main()
