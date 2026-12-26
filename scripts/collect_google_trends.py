# -*- coding: utf-8 -*-
"""
collect_google_trends.py
抓取台灣地區公開搜尋熱度與即時搜尋意圖：
1. Google Trends 台灣每日熱搜榜 RSS (https://trends.google.com/trending/rss?geo=TW)：檢查是否有手搖飲品牌／聯名衝上全台熱搜。
2. Google 台灣即時搜尋建議 (suggestqueries.google.com)：取得台灣網友針對各大手搖飲品牌當下最常搜尋的延伸關鍵字（例如新品名、聯名、買一送一）。
"""
import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_PATH = DATA_DIR / "verified_google_trends.json"
TZ_TW = timezone(timedelta(hours=8))

TARGET_BRANDS = [
    "迷客夏", "CoCo都可", "麻古茶坊", "五桐號", "龜記",
    "八曜和茶", "大茗", "得正", "一沐日", "可不可",
    "鶴茶樓", "萬波", "先喝道", "珍煮丹", "再睡5分鐘"
]

BEVERAGE_KEYWORDS = [
    "迷客夏", "CoCo", "麻古", "五桐號", "龜記", "八曜", "大茗", "得正",
    "一沐日", "可不可", "鶴茶樓", "萬波", "先喝道", "珍煮丹", "再睡5分鐘",
    "大苑子", "清心", "50嵐", "手搖飲", "買一送一"
]


def fetch_tw_daily_trends_rss():
    url = "https://trends.google.com/trending/rss?geo=TW"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    items = root.findall("./channel/item")
    all_trends = []
    matched_beverage = []
    for it in items:
        title = (it.findtext("title") or "").strip()
        traffic = (it.findtext("{https://trends.google.com/trending/rss}approx_traffic") or "").strip()
        all_trends.append({"title": title, "approx_traffic": traffic})
        if any(bk.lower() in title.lower() for bk in BEVERAGE_KEYWORDS):
            matched_beverage.append({"title": title, "approx_traffic": traffic})
    return all_trends, matched_beverage


def fetch_google_tw_autocomplete(brand):
    q = urllib.parse.quote(f"{brand} ")
    url = f"https://suggestqueries.google.com/complete/search?client=firefox&hl=zh-TW&gl=TW&q={q}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    return data[1] if isinstance(data, list) and len(data) > 1 else []


def main():
    now_str = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M:%S")
    all_trends, matched_bev = [], []
    rss_status = "已成功取得"
    try:
        all_trends, matched_bev = fetch_tw_daily_trends_rss()
        print(f"[Google Trends RSS TW] 取得全台今日熱搜 {len(all_trends)} 筆，其中命中手搖飲：{len(matched_bev)} 筆")
    except Exception as e:
        rss_status = f"RSS 取得失敗 ({e})"
        print(f"[Google Trends RSS TW] {rss_status}")

    brand_suggestions = {}
    for b in TARGET_BRANDS:
        try:
            sugs = fetch_google_tw_autocomplete(b)
            brand_suggestions[b] = sugs[:8]
            time.sleep(0.15)
        except Exception:
            brand_suggestions[b] = []

    print(f"[Google 台灣熱搜建議] 已取得 {len(brand_suggestions)} 家品牌之即時搜尋聯想詞")
    for b in TARGET_BRANDS[:5]:
        print(f"  - {b}: {brand_suggestions.get(b, [])[:4]}")

    payload = {
        "collection_metadata": {
            "source_name": "Google Trends 台灣每日熱搜 RSS ＋ Google 台灣即時搜尋意圖",
            "executed_at": now_str,
            "rss_status": rss_status,
            "total_daily_trends_checked": len(all_trends),
            "beverage_hits_on_daily_trends": len(matched_bev),
            "brands_autocomplete_count": len(brand_suggestions)
        },
        "daily_trends_beverage_hits": matched_bev,
        "brand_search_intents": brand_suggestions
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"[OK] Google 搜尋趨勢資料已儲存至 {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
