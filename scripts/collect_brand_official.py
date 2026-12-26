# -*- coding: utf-8 -*-
"""
collect_brand_official.py
主力手搖飲品牌官網公開最新消息／菜單頁面補充採集：
- 目的：作為「補充資訊」，協助補齊新聞標題未揭露之正式品名、活動日期或單杯參考價格。
- 嚴格遵守：僅保存實際抓到的公開標題、摘要與官方網址，失敗或未開放時明確記錄狀態，不捏造價格。
"""
import json
import re
import ssl
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_PATH = DATA_DIR / "verified_brand_official.json"
TZ_TW = timezone(timedelta(hours=8))

BRAND_SOURCES = [
    {
        "brand": "迷客夏",
        "url": "https://www.milksha.com/news.php",
        "type": "官網最新消息"
    },
    {
        "brand": "CoCo都可",
        "url": "https://www.coco-tea.com/news",
        "type": "官網最新消息"
    },
    {
        "brand": "麻古茶坊",
        "url": "https://www.macutea.com.tw/news",
        "type": "官網最新消息"
    },
    {
        "brand": "五桐號",
        "url": "https://www.wootea.com/news/",
        "type": "官網最新消息"
    },
    {
        "brand": "可不可熟成紅茶",
        "url": "https://www.kebuke.com/news/",
        "type": "官網最新消息"
    },
    {
        "brand": "龜記茗品",
        "url": "https://guiji-group.com/news/",
        "type": "官網最新消息"
    }
]


def clean_text(raw_html):
    txt = re.sub(r"<script.*?</script>", " ", raw_html, flags=re.S | re.I)
    txt = re.sub(r"<style.*?</style>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return unescape(re.sub(r"\s+", " ", txt)).strip()


def fetch_official_page(url, timeout=10):
    ctx = ssl.create_default_context()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            "Accept-Language": "zh-TW,zh;q=0.9"
        }
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.getcode(), resp.read().decode("utf-8", errors="ignore")


def extract_announcements_and_prices(html_text, brand_name):
    """從官網 HTML 中提取近期公告標題與可能的價格數字 ($XX / XX元)。"""
    # 抓取常見標題標籤 h2, h3, h4, .title, a
    candidates = re.findall(r"<(?:h2|h3|h4|a)[^>]*>(.*?)</(?:h2|h3|h4|a)>", html_text, flags=re.S | re.I)
    titles = []
    seen = set()
    for c in candidates:
        t = clean_text(c)
        if 6 <= len(t) <= 60 and not any(skip in t for skip in ["首頁", "關於我們", "門市據點", "飲品菜單", "聯絡我們", "隱私權", "Copyright", "MENU", "NEWS"]):
            if t not in seen:
                seen.add(t)
                titles.append(t)
        if len(titles) >= 6:
            break

    plain = clean_text(html_text)
    price_matches = re.findall(r"(?:\$|NT\$)\s*\d{2,3}|\d{2,3}\s*元", plain)
    unique_prices = []
    for pm in price_matches:
        p_norm = pm.replace(" ", "")
        if p_norm not in unique_prices:
            unique_prices.append(p_norm)
        if len(unique_prices) >= 6:
            break

    return titles, unique_prices


def main():
    now_str = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M:%S")
    results = []
    for src in BRAND_SOURCES:
        brand = src["brand"]
        url = src["url"]
        try:
            status, html_text = fetch_official_page(url)
            titles, prices = extract_announcements_and_prices(html_text, brand)
            results.append({
                "brand": brand,
                "url": url,
                "status": "成功取得",
                "http_status": status,
                "captured_at": now_str,
                "recent_titles": titles,
                "detected_price_samples": prices
            })
            print(f"  [官網] {brand}: HTTP {status} | 公告 {len(titles)} 則 | 價格樣本 {prices[:3]}")
        except Exception as e:
            results.append({
                "brand": brand,
                "url": url,
                "status": "無法取得",
                "error": str(e),
                "captured_at": now_str,
                "recent_titles": [],
                "detected_price_samples": []
            })
            print(f"  [官網] {brand}: 無法直接讀取 ({e})")

    payload = {
        "collection_metadata": {
            "source_name": "主力手搖飲品牌官網最新消息（補充資訊）",
            "executed_at": now_str,
            "total_brands_checked": len(results),
            "success_count": sum(1 for r in results if r["status"] == "成功取得")
        },
        "brands": results
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"[OK] 品牌官網補充資訊已儲存至 {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
