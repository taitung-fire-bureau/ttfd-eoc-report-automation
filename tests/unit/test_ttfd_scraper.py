"""
臺東縣消防局災情看板爬蟲測試腳本
目標網址: https://emic.ttfd.gov.tw/dspost/public/
"""

import requests
from bs4 import BeautifulSoup
from datetime import datetime

TARGET_URL = "https://emic.ttfd.gov.tw/dspost/public/"

def fetch_disaster_posts(limit: int = 5) -> list:
    """
    爬取臺東縣消防局災情看板資料
    
    Args:
        limit: 要抓取的資料筆數
    
    Returns:
        災情資料列表
    """
    print(f"\n{'='*60}")
    print("🔍 正在爬取臺東縣消防局災情看板...")
    print(f"📍 目標網址: {TARGET_URL}")
    print(f"{'='*60}")
    
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        
        response = requests.get(TARGET_URL, headers=headers, timeout=30)
        response.raise_for_status()
        response.encoding = 'utf-8'
        
        print(f"✅ HTTP 狀態碼: {response.status_code}")
        print(f"📄 內容長度: {len(response.text)} 字元")
        
        soup = BeautifulSoup(response.text, 'lxml')
        
        # 儲存原始 HTML 供分析
        with open("output/ttfd_page.html", "w", encoding="utf-8") as f:
            f.write(response.text)
        print("💾 已儲存原始 HTML 至 output/ttfd_page.html")
        
        # 嘗試尋找表格或列表元素
        posts = []
        
        # 方法1: 尋找表格
        tables = soup.find_all('table')
        print(f"\n📊 找到 {len(tables)} 個表格")
        
        # 方法2: 尋找 div 或 tr 元素
        rows = soup.find_all('tr')
        print(f"📋 找到 {len(rows)} 個表格行")
        
        # 方法3: 尋找常見的列表結構
        list_items = soup.find_all(['li', 'article', 'div'], class_=lambda x: x and ('post' in x.lower() or 'item' in x.lower() or 'list' in x.lower() if x else False))
        print(f"📝 找到 {len(list_items)} 個可能的列表項目")
        
        # 解析表格資料
        if rows:
            for i, row in enumerate(rows[:limit + 1]):  # +1 for header
                cells = row.find_all(['td', 'th'])
                if cells:
                    row_data = [cell.get_text(strip=True) for cell in cells]
                    if row_data and any(row_data):  # 確保不是空行
                        posts.append({
                            "index": i,
                            "data": row_data
                        })
        
        return posts
        
    except requests.exceptions.RequestException as e:
        print(f"❌ 請求失敗: {e}")
        return []


def main():
    """主程式"""
    print("\n" + "=" * 60)
    print("🏢 臺東縣消防局災情看板爬蟲測試")
    print(f"⏰ 測試時間: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)
    
    posts = fetch_disaster_posts(limit=5)
    
    if posts:
        print(f"\n\n📋 成功擷取 {len(posts)} 筆資料:")
        print("-" * 80)
        
        for post in posts:
            print(f"\n📌 第 {post['index']} 筆:")
            for j, cell in enumerate(post['data']):
                print(f"   欄位{j+1}: {cell[:100]}{'...' if len(cell) > 100 else ''}")
    else:
        print("\n⚠️ 未能解析出資料，請檢查 output/ttfd_page.html 分析頁面結構")
    
    print("\n\n" + "=" * 60)
    print("✅ 爬蟲測試完成!")
    print("=" * 60)


if __name__ == "__main__":
    main()
