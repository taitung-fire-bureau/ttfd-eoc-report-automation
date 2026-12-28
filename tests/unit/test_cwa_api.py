"""
中央氣象署開放資料平台 API 測試腳本
測試臺東縣氣象資料擷取功能
"""

import requests
import json
from datetime import datetime

# API 設定
import os
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("CWA_API_KEY")
BASE_URL = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"

# 資料集編號
DATASETS = {
    "hourly_weather": "O-A0001-001",    # 逐時氣象資料 (含風速、雨量、氣溫)
    "rainfall": "O-A0002-001",           # 雨量觀測站資料
    "ten_min_weather": "O-A0003-001",    # 10分鐘綜觀氣象資料
}


def fetch_cwa_data(dataset_id: str, county_name: str = "臺東縣") -> dict:
    """
    從中央氣象署 API 擷取資料
    
    Args:
        dataset_id: 資料集編號
        county_name: 縣市名稱 (預設: 臺東縣)
    
    Returns:
        API 回應的 JSON 資料
    """
    url = f"{BASE_URL}/{dataset_id}"
    
    params = {
        "Authorization": API_KEY,
        "format": "JSON",
        "CountyName": county_name
    }
    
    print(f"\n{'='*60}")
    print(f"正在呼叫 API: {dataset_id}")
    print(f"篩選條件: {county_name}")
    print(f"URL: {url}")
    print(f"{'='*60}")
    
    try:
        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        print(f"❌ API 呼叫失敗: {e}")
        return None


def print_weather_data(data: dict) -> None:
    """
    解析並印出氣象資料 (O-A0001-001)
    包含: 氣溫、風速、風向、降水量
    """
    if not data or "records" not in data:
        print("❌ 無法解析資料")
        return
    
    records = data.get("records", {})
    stations = records.get("Station", [])
    
    print(f"\n📊 成功取得 {len(stations)} 個測站資料")
    print(f"資料時間: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("-" * 80)
    
    for station in stations:
        station_name = station.get("StationName", "未知")
        station_id = station.get("StationId", "未知")
        
        # 地理資訊
        geo_info = station.get("GeoInfo", {})
        town_name = geo_info.get("TownName", "未知")
        
        # 氣象資料
        weather = station.get("WeatherElement", {})
        
        # 氣溫
        temp = weather.get("AirTemperature", "N/A")
        
        # 風速與風向
        wind_speed = weather.get("WindSpeed", "N/A")
        wind_direction = weather.get("WindDirection", "N/A")
        
        # 陣風資訊
        gust_info = weather.get("GustInfo", {})
        gust_speed = gust_info.get("PeakGustSpeed", "N/A")
        
        # 降水量
        now_precipitation = weather.get("Now", {})
        precipitation = now_precipitation.get("Precipitation", "N/A")
        
        # 天氣現象
        weather_desc = weather.get("Weather", "N/A")
        
        print(f"\n🏢 測站: {station_name} ({station_id}) - {town_name}")
        print(f"   🌡️  氣溫: {temp} °C")
        print(f"   💨 風速: {wind_speed} m/s | 風向: {wind_direction}° | 陣風: {gust_speed} m/s")
        print(f"   🌧️  降水量: {precipitation} mm")
        print(f"   ☁️  天氣: {weather_desc}")


def print_rainfall_data(data: dict) -> None:
    """
    解析並印出雨量觀測站資料 (O-A0002-001)
    包含: 10分鐘/1小時/3小時/24小時累積雨量
    """
    if not data or "records" not in data:
        print("❌ 無法解析資料")
        return
    
    records = data.get("records", {})
    stations = records.get("Station", [])
    
    print(f"\n📊 成功取得 {len(stations)} 個雨量站資料")
    print("-" * 80)
    
    for station in stations[:10]:  # 只顯示前10個
        station_name = station.get("StationName", "未知")
        station_id = station.get("StationId", "未知")
        
        # 地理資訊
        geo_info = station.get("GeoInfo", {})
        town_name = geo_info.get("TownName", "未知")
        
        # 雨量資料
        rainfall = station.get("RainfallElement", {})
        
        now = rainfall.get("Now", {}).get("Precipitation", "N/A")
        past_10min = rainfall.get("Past10Min", {}).get("Precipitation", "N/A")
        past_1hr = rainfall.get("Past1hr", {}).get("Precipitation", "N/A")
        past_3hr = rainfall.get("Past3hr", {}).get("Precipitation", "N/A")
        past_24hr = rainfall.get("Past24hr", {}).get("Precipitation", "N/A")
        
        print(f"\n🏢 測站: {station_name} ({station_id}) - {town_name}")
        print(f"   當日: {now} mm | 10分鐘: {past_10min} mm | 1小時: {past_1hr} mm | 3小時: {past_3hr} mm | 24小時: {past_24hr} mm")
    
    if len(stations) > 10:
        print(f"\n... 還有 {len(stations) - 10} 個測站資料未顯示")


def main():
    """主程式"""
    print("\n" + "=" * 60)
    print("🌤️  中央氣象署開放資料平台 API 測試")
    print("📍 目標區域: 臺東縣")
    print("=" * 60)
    
    # 測試 1: 逐時氣象資料 (O-A0001-001)
    print("\n\n📋 測試 1: 逐時氣象資料 (O-A0001-001)")
    print("   包含: 氣溫、風速、風向、降水量、天氣現象")
    weather_data = fetch_cwa_data(DATASETS["hourly_weather"])
    if weather_data:
        print_weather_data(weather_data)
        
        # 儲存原始資料供檢視
        with open("output/weather_sample.json", "w", encoding="utf-8") as f:
            json.dump(weather_data, f, ensure_ascii=False, indent=2)
        print("\n💾 已儲存原始資料至 output/weather_sample.json")
    
    # 測試 2: 雨量觀測站資料 (O-A0002-001)
    print("\n\n📋 測試 2: 雨量觀測站資料 (O-A0002-001)")
    print("   包含: 10分鐘/1小時/3小時/24小時累積雨量")
    rainfall_data = fetch_cwa_data(DATASETS["rainfall"])
    if rainfall_data:
        print_rainfall_data(rainfall_data)
        
        # 儲存原始資料
        with open("output/rainfall_sample.json", "w", encoding="utf-8") as f:
            json.dump(rainfall_data, f, ensure_ascii=False, indent=2)
        print("\n💾 已儲存原始資料至 output/rainfall_sample.json")
    
    print("\n\n" + "=" * 60)
    print("✅ API 測試完成!")
    print("=" * 60)


if __name__ == "__main__":
    main()
