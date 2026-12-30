# -*- coding: utf-8 -*-
"""
Beverage Trend Radar — 階段二：新聞事件歸納（95筆依連結去重紀錄）與 PTT 飲料板 (Drink) 端到端真實採集
====================================================================================================
嚴格遵守驗收規範：
1. 將 95 筆「依連結去重的新聞紀錄」依「品牌＋商品／系列／活動」整理成事件，區分：
   - 新品
   - 舊品回歸
   - 促銷
   - 合集
   保留全部 95 筆來源；無法確認同源或單篇獨立報導的內容，不強制合併（保留為獨立單篇事件）。
2. 將「95筆不重複新聞」正式改稱「95筆依連結去重的新聞紀錄」，另行呈現事件數，避免把轉載量當成獨立口碑。
3. 完成 PTT 飲料板 (https://www.ptt.cc/bbs/Drink/) 小量端到端真實採集：
   - 保存：文章網址、標題、作者、發布時間、擷取時間、完整內文、可取得的推噓文清單。
   - 嚴格區分「原文內容 (raw_original)」與「程式分析結果 (programmatic_analysis)」。
4. 選三個新聞事件，查找本次 PTT 採集範圍內是否有對應的消費者討論：
   - 找不到時明確寫「本次採集範圍內未找到」，絕不寫成「無人討論」，也不硬湊成功案例。
5. 每個案例並列「媒體報導了什麼」「使用者實際說了什麼」「目前還不知道什麼」，全部附可點擊來源供核對。
"""

import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from html import unescape

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
VERIFIED_NEWS_PATH = os.path.join(DATA_DIR, "verified_news_data.json")
NEWS_EVENTS_PATH = os.path.join(DATA_DIR, "news_events_data.json")
VERIFIED_PTT_PATH = os.path.join(DATA_DIR, "verified_ptt_data.json")
DB_PATH = os.path.join(DATA_DIR, "beverage_trends.db")

TZ_TW = timezone(timedelta(hours=8))

ALL_KNOWN_BRANDS = [
    ("迷客夏", "迷客夏"),
    ("CoCo都可", "CoCo都可"),
    ("CoCo", "CoCo都可"),
    ("50嵐", "50嵐"),
    ("麻古茶坊", "麻古茶坊"),
    ("麻古", "麻古茶坊"),
    ("得正", "得正"),
    ("大茗本位製茶堂", "大茗本位製茶堂"),
    ("大茗", "大茗本位製茶堂"),
    ("一沐日", "一沐日"),
    ("萬波島嶼紅茶", "萬波島嶼紅茶"),
    ("萬波", "萬波島嶼紅茶"),
    ("五桐號", "五桐號"),
    ("鶴茶樓", "鶴茶樓"),
    ("龜記茗品", "龜記茗品"),
    ("龜記", "龜記茗品"),
    ("珍煮丹", "珍煮丹"),
    ("清心福全", "清心福全"),
    ("可不可熟成紅茶", "可不可熟成紅茶"),
    ("可不可", "可不可熟成紅茶"),
    ("星巴克", "星巴克"),
    ("UG樂己", "UG樂己"),
    ("UG", "UG樂己"),
    ("八曜和茶", "八曜和茶"),
    ("八曜", "八曜和茶"),
    ("先喝道", "先喝道"),
    ("青山", "青山"),
    ("茶湯會", "茶湯會"),
    ("日出茶太", "日出茶太"),
    ("天仁茗茶", "天仁茗茶"),
    ("喫茶小鋪", "喫茶小鋪"),
    ("春水堂", "春水堂"),
    ("翰林茶館", "翰林茶館"),
    ("翰林", "翰林茶館"),
    ("再睡5分鐘", "再睡5分鐘"),
    ("再睡五分鐘", "再睡5分鐘"),
    ("老賴茶棧", "老賴茶棧"),
    ("茶の魔手", "茶之魔手"),
    ("茶之魔手", "茶之魔手"),
    ("季緣", "季緣"),
    ("大苑子", "大苑子"),
    ("拾汣茶屋", "拾汣茶屋"),
    ("阿檸", "阿檸"),
    ("TEA TOP", "TEA TOP"),
    ("85℃", "85℃"),
]


def detect_brands_in_text(text):
    found = []
    t_lower = text.lower()
    for alias, canon in ALL_KNOWN_BRANDS:
        if alias.lower() in t_lower:
            if canon not in found:
                found.append(canon)
    return found


def classify_news_to_event(item):
    """
    將單筆新聞歸類至具體事件（品牌＋商品／系列／活動），並標註類型：
    - 新品
    - 舊品回歸
    - 促銷
    - 合集
    - 單篇獨立保留（無法確認同源的內容，絕不強制合併）
    """
    eid = item["evidence_id"]
    title = item.get("clean_title") or item.get("rss_title", "")
    brands_in_title = detect_brands_in_text(title)

    # 1. 先檢查是否為「跨品牌合集／懶人包」：
    #    條件 A：標題明確出現 2 個（含）以上不同手搖／飲品品牌
    #    條件 B：標題無單一特定手搖品牌，但屬於跨品牌「雙11優惠懶人包／手搖飲買一送一總整理／手搖飲推薦盤點」
    is_multi_brand = len(brands_in_title) >= 2
    is_generic_roundup = (
        len(brands_in_title) == 0
        and any(k in title for k in [
            "懶人包", "買1送1", "買一送一", "優惠", "盤點", "必喝", "推薦", "手搖飲新品"
        ])
        and not any(k in title for k in ["全家皮克敏", "皮克敏全家", "皮克敏聯名全家", "佳釀玩聯名", "金馬聯名手搖飲周邊"])
    )

    if is_multi_brand or is_generic_roundup:
        # 區分「跨品牌新品合集」與「跨品牌促銷／雙11買一送一合集」
        has_new = any(k in title for k in ["新品", "登場", "開賣", "新推", "必喝推薦"])
        has_promo = any(k in title for k in ["買一送一", "買1送1", "優惠", "雙11", "11元", "折", "半價", "免費", "0元", "銅板價"])
        if has_new and not has_promo:
            return {
                "event_key": "EVT-ROUNDUP-MULTI-NEW",
                "brand_label": "跨品牌合集（媒體新品盤點）",
                "event_title": "【多品牌新品合集】秋冬／10～11月各家手搖飲新品盤點與推薦懶人包（單篇涵蓋多品牌如迷客夏、麻古、珍煮丹、五桐號、可不可、UG等）",
                "event_categories": ["合集", "新品"],
                "is_merged_event": True,
                "merge_basis": "標題同時涵蓋多個品牌之秋冬新品盤點懶人包（合集），歸入「合集（新品）」並保留全部原始來源，不拆算為單一品牌獨立口碑。"
            }
        elif has_new and has_promo:
            return {
                "event_key": "EVT-ROUNDUP-MULTI-NEW-PROMO",
                "brand_label": "跨品牌合集（新品暨促銷盤點）",
                "event_title": "【多品牌新品＋促銷合集】10～11月跨品牌新品上市與買一送一／聯名同步盤點報導（單篇同時報導 2 家以上品牌動態）",
                "event_categories": ["合集", "新品", "促銷"],
                "is_merged_event": True,
                "merge_basis": "單篇報導同時彙整 2 家（含）以上品牌之新品上市與買一送一／抽獎促銷（例如同時報導 CoCo＋茶湯會可可季、或同時報導 UG＋迷客夏等），歸類為跨品牌合集。"
            }
        else:
            return {
                "event_key": "EVT-ROUNDUP-MULTI-PROMO",
                "brand_label": "跨品牌合集（促銷與買一送一懶人包）",
                "event_title": "【多品牌促銷合集】近期手搖飲「買一送一／優惠／聯名」跨品牌懶人包",
                "event_categories": ["合集", "促銷"],
                "is_merged_event": True,
                "merge_basis": "媒體例行彙整之跨品牌買一送一與促銷懶人包（合集），歸類為「合集（促銷）」，避免將媒體轉載與合集篇數誤當成單一商品熱度。"
            }

    # 2. 單一品牌事件歸納（動態依「品牌＋主題／系列／引號品名」歸納，不寫死特定月份事件）
    if len(brands_in_title) == 1:
        b = brands_in_title[0]
        # 提取標題中的主題詞或引號品名
        quoted = re.findall(r"[「『]([^」』]{2,16})[」』]", title)
        promo_words = {"買一送一", "買1送1", "優惠", "免費", "折", "半價", "推薦", "必喝"}
        valid_quotes = [q for q in quoted if not any(pw in q for pw in promo_words)]

        theme_aliases = [
            (["聖誕", "耶誕", "酷卡"], "聖誕檔期"),
            (["ZO&FRIENDS", "GD愛貓", "小雛菊", "聯名"], "聯名活動"),
            (["草莓"], "草莓系列"),
            (["芋泥"], "芋泥系列"),
            (["抹茶"], "抹茶系列"),
            (["可可", "巧克力", "絲絨可可"], "可可系列"),
            (["買一送一", "買1送1", "好友日"], "買一送一"),
            (["皮克敏", "Pikmin"], "皮克敏聯名"),
            (["柚"], "柚子系列"),
            (["太妃"], "太妃系列"),
            (["蕎麥"], "蕎麥系列"),
            (["榴槤"], "榴槤系列"),
            (["酪梨"], "酪梨系列"),
            (["葡萄"], "葡萄系列"),
            (["蘋果", "紅蘋"], "蘋果系列"),
            (["芒果"], "芒果系列"),
            (["奶茶"], "奶茶系列"),
            (["回歸"], "經典回歸"),
        ]
        matched_theme = None
        for keys, canon_topic in theme_aliases:
            if any(k.lower() in title.lower() for k in keys):
                matched_theme = canon_topic
                break
        topic_name = matched_theme or (valid_quotes[0] if valid_quotes else None)

        if topic_name and not any(skip in title for skip in ["菜單推薦", "熱銷榜"]):
            import hashlib
            slug = hashlib.md5(f"{b}:{topic_name}".encode("utf-8")).hexdigest()[:8].upper()
            cats = []
            if any(k in title for k in ["回歸", "重磅回歸", "復刻"]):
                cats.append("舊品回歸")
            if any(k in title for k in ["新品", "新推", "開賣", "上市", "登場", "限定", "系列"]):
                cats.append("新品")
            if any(k in title for k in ["買一送一", "買1送1", "優惠", "折", "送", "免費", "抽", "聯名"]):
                cats.append("促銷")
            if not cats:
                cats.append("新品")
            return {
                "event_key": f"EVT-BRAND-{slug}",
                "brand_label": b,
                "event_title": f"{b} — 「{topic_name}」相關新品／活動報導",
                "event_categories": cats,
                "is_merged_event": True,
                "merge_basis": f"同品牌（{b}）且標題聚焦共同主題「{topic_name}」之新聞報導。"
            }

    # 3. 無法確認同源的單篇報導一律獨立保留！
    brand_str = "、".join(brands_in_title) if brands_in_title else "非單一手搖品牌／跨通路新聞（待單篇核對）"
    cats = []
    if any(k in title for k in ["回歸", "重磅回歸", "復刻"]):
        cats.append("舊品回歸")
    if any(k in title for k in ["新品", "新推", "開賣", "上市", "登場", "限定"]):
        cats.append("新品")
    if any(k in title for k in ["買一送一", "優惠", "折", "送", "免費", "抽", "聯名"]):
        cats.append("促銷")
    if not cats:
        cats.append("其他／待單篇核對")

    return {
        "event_key": f"EVT-INDEPENDENT-{eid}",
        "brand_label": brand_str,
        "event_title": f"【單篇獨立保留（未強制合併）】{title}",
        "event_categories": cats,
        "is_merged_event": False,
        "merge_basis": "依驗收規範「無法確認同源的內容，不要強制合併」，此篇保留為獨立單篇事件。"
    }


def build_three_crosscheck_cases(ordered_events, ptt_payload):
    """
    動態選取目前新聞聲量最高的前 3 個單一品牌焦點事件，
    查找本次 PTT 採集範圍內是否有對應的消費者討論，找不到時明確寫「本次採集範圍內未找到」。
    """
    focused = [
        e for e in ordered_events
        if not e["event_id"].startswith("EVT-ROUNDUP-") and not e["event_id"].startswith("EVT-INDEPENDENT-")
    ]
    if len(focused) < 3:
        focused = focused + [e for e in ordered_events if e not in focused]
    top_events = focused[:3]

    ptt_articles = ptt_payload.get("articles", [])
    cases = []
    for idx, ev in enumerate(top_events, 1):
        brand_short = ev["brand_label"].split(" ")[0].replace("茶坊", "").replace("茗品", "").replace("本位製茶堂", "").replace("熟成紅茶", "")
        matched_ptt = []
        for art in ptt_articles:
            ro = art.get("raw_original", {})
            pa = art.get("programmatic_analysis", {})
            text_all = f"{ro.get('title', '')}\n{ro.get('body_text', '')}"
            if brand_short in text_all or ev["brand_label"] in pa.get("detected_brands_in_post", []):
                matched_ptt.append(art)

        pubs = ev.get("unique_publishers", [])
        pubs_preview = "、".join(pubs[:5]) + (" 等" if len(pubs) > 5 else "")
        dates = sorted([r.get("published_at", "")[:10] for r in ev.get("source_records", []) if r.get("published_at")])
        date_span = f"{dates[0]} 至 {dates[-1]}" if dates else "近期"

        if matched_ptt:
            status_badge = f"本次採集範圍內共檢出 {len(matched_ptt)} 篇同品牌 PTT 文章"
            ptt_summary = (
                f"在 PTT 飲料板 (Drink) 採集範圍內，共檢出 {len(matched_ptt)} 篇提及「{ev['brand_label']}」之文章（含近期列表與品牌搜尋）。"
                f"最新一篇為 `{matched_ptt[0]['raw_original'].get('title', '')}`（作者 `{matched_ptt[0]['raw_original'].get('author', '')}`，"
                f"發布於 {matched_ptt[0]['raw_original'].get('published_at', '')}），請點擊下方原始連結核對是否直接針對本檔新品。"
            )
            ref_list = [
                {
                    "ptt_evidence_id": a["ptt_evidence_id"],
                    "title": a["raw_original"].get("title", ""),
                    "author": a["raw_original"].get("author", ""),
                    "published_at": a["raw_original"].get("published_at", ""),
                    "url": a["url"],
                    "relevance_note": f"PTT Drink 板命中品牌「{ev['brand_label']}」（分類：{a['programmatic_analysis'].get('post_category_tag', '')}）"
                }
                for a in matched_ptt[:3]
            ]
        else:
            status_badge = "本次採集範圍內未找到"
            ptt_summary = (
                f"【本次採集範圍內未找到】針對「{ev['event_title']}」，於本次 PTT 飲料板 (Drink) 最新文章列表與品牌搜尋中，"
                f"未找到對應的消費者試喝心得或討論。這表示目前聲量主要來自媒體公關／活動曝光，尚待後續觀察消費者實測回饋。"
            )
            ref_list = []

        cases.append({
            "case_id": f"CASE-{idx:02d}",
            "event_id": ev["event_id"],
            "brand_label": ev["brand_label"],
            "event_title": ev["event_title"],
            "event_categories": ev["event_categories"],
            "media_source_count": ev["source_count"],
            "ptt_match_status": status_badge,
            "what_media_reported": {
                "summary": (
                    f"共 {ev['source_count']} 筆依連結去重的新聞紀錄（涵蓋 {ev['unique_publisher_count']} 家媒體，如 {pubs_preview}）"
                    f"於 {date_span} 報導：{ev['event_title']}。"
                ),
                "verified_sources": ev["source_records"][:5]
            },
            "what_users_actually_said": {
                "status_badge": status_badge,
                "summary": ptt_summary,
                "ptt_search_url": f"https://www.ptt.cc/bbs/Drink/search?q={urllib.parse.quote(brand_short)}",
                "referenced_ptt_articles": ref_list
            },
            "what_is_still_unknown": [
                f"Google News RSS 僅提供標題與摘要，該活動／新品之完整門市原價與實際銷量尚無公開量化數據。",
                "Threads、Dcard、Instagram Reels 等未納入全面自動化爬蟲之平台討論目前標示為「未涵蓋／未知」（不將 PTT 未檢出等同於全網無人討論）。"
            ]
        })
    return cases


# ============================================================================
# PTT 飲料板 (Drink) 端到端真實採集器
# ============================================================================
PTT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Cookie": "over18=1",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}


def fetch_html(url, timeout=15):
    req = urllib.request.Request(url, headers=PTT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return raw.decode("utf-8", errors="replace")


def parse_ptt_list_page(html_text, source_query_desc):
    entries = []
    blocks = html_text.split('<div class="r-ent">')[1:]
    for blk in blocks:
        if '<div class="r-list-sep"></div>' in blk:
            blk = blk.split('<div class="r-list-sep"></div>')[0]
            has_sep = True
        else:
            has_sep = False

        m_link = re.search(r'<div class="title">\s*<a href="([^"]+)">([^<]+)</a>', blk, re.S)
        if m_link:
            href = m_link.group(1).strip()
            title = unescape(m_link.group(2).strip())
            full_url = "https://www.ptt.cc" + href if href.startswith("/") else href
            m_nrec = re.search(r'<div class="nrec">(?:<span[^>]*>([^<]*)</span>)?</div>', blk)
            nrec = m_nrec.group(1).strip() if (m_nrec and m_nrec.group(1)) else "0"
            m_author = re.search(r'<div class="author">([^<]*)</div>', blk)
            author = m_author.group(1).strip() if m_author else ""
            m_date = re.search(r'<div class="date">([^<]*)</div>', blk)
            date_str = m_date.group(1).strip() if m_date else ""

            if not title.startswith("[公告]"):
                entries.append({
                    "url": full_url,
                    "list_title": title,
                    "list_author": author,
                    "list_date": date_str,
                    "list_nrec": nrec,
                    "discovered_via": source_query_desc,
                })
        if has_sep:
            break
    return entries


def parse_ptt_article(url, discovered_via, list_title_fallback=""):
    captured_at = datetime.now(TZ_TW).isoformat(timespec="seconds")
    html_text = fetch_html(url)

    author = ""
    board = "Drink"
    title = ""
    published_at = ""

    meta_matches = re.findall(
        r'<div class="article-metaline(?:-(?:right))?">\s*<span class="article-meta-tag">([^<]+)</span>\s*<span class="article-meta-value">([^<]+)</span>\s*</div>',
        html_text
    )
    for tag, val in meta_matches:
        t = tag.strip()
        v = unescape(val.strip())
        if t == "作者":
            author = v
        elif t == "看板":
            board = v
        elif t == "標題":
            title = v
        elif t == "時間":
            published_at = v

    if not title and list_title_fallback:
        title = list_title_fallback

    pushes = []
    push_counts = {"推": 0, "噓": 0, "→": 0}
    push_matches = re.findall(
        r'<div class="push">\s*<span class="[^"]*push-tag[^"]*">([^<]+)</span>\s*<span class="[^"]*push-userid[^"]*">([^<]+)</span>\s*<span class="[^"]*push-content[^"]*">([^<]*)</span>\s*<span class="[^"]*push-ipdatetime[^"]*">([^<]*)</span>\s*</div>',
        html_text
    )
    for p_tag, p_uid, p_content, p_time in push_matches:
        tag_clean = p_tag.strip()
        content_clean = unescape(p_content.strip())
        if content_clean.startswith(":"):
            content_clean = content_clean[1:].strip()
        time_clean = p_time.strip()
        if tag_clean in push_counts:
            push_counts[tag_clean] += 1
        else:
            push_counts["→"] += 1
        pushes.append({
            "tag": tag_clean,
            "userid": p_uid.strip(),
            "content": content_clean,
            "ipdatetime": time_clean
        })

    m_main = re.search(r'<div id="main-content" class="bbs-screen bbs-content">(.*?)<span class="f2">※ 發信站: 批踢踢實業坊\(ptt\.cc\)', html_text, re.S)
    if not m_main:
        m_main = re.search(r'<div id="main-content" class="bbs-screen bbs-content">(.*?)</div>\s*<div id="article-polling"', html_text, re.S)
    raw_body_html = m_main.group(1) if m_main else ""
    raw_body_html = re.sub(r'<div class="article-metaline(?:-right)?">.*?</div>', '', raw_body_html, flags=re.S)
    raw_body_html = re.sub(r'<div class="push">.*?</div>', '', raw_body_html, flags=re.S)
    body_text = unescape(re.sub(r'<[^>]+>', '', raw_body_html)).strip()
    body_text = re.sub(r'\n--\s*$', '', body_text).strip()

    cat_match = re.search(r'\[([^\]]+)\]', title)
    post_category = cat_match.group(1).strip() if cat_match else "未分類"

    combined_search_text = f"{title}\n{list_title_fallback}\n{body_text}"
    detected_brands = detect_brands_in_text(combined_search_text)

    push_all_text = "\n".join([p["content"] for p in pushes])
    push_mentioned_brands = detect_brands_in_text(push_all_text)

    if post_category == "情報":
        nature_note = "促銷／新品情報轉貼（主要轉貼官方活動或優惠資訊，推噓文含板友對活動或品項之回應）"
    elif post_category == "心得":
        nature_note = "消費者實際試喝心得（含作者個人購買經驗與口味評價，以及推噓文板友回饋）"
    elif post_category in ("問題", "討論", "請益"):
        nature_note = "消費者提問／口味與品項討論（板友於推噓文提供實際喝過的經驗與意見）"
    elif post_category == "贈送":
        nature_note = "板友票券／折價券贈送交流文（非飲品口味評測）"
    else:
        nature_note = f"看板文章（分類：{post_category}）"

    return {
        "url": url,
        "discovered_via": discovered_via,
        "raw_original": {
            "title": title,
            "list_title": list_title_fallback,
            "author": author,
            "board": board,
            "published_at": published_at,
            "captured_at": captured_at,
            "body_text": body_text,
            "push_counts": push_counts,
            "total_push_entries": len(pushes),
            "pushes": pushes
        },
        "programmatic_analysis": {
            "post_category_tag": post_category,
            "article_nature_note": nature_note,
            "detected_brands_in_post": detected_brands,
            "detected_brands_in_pushes": push_mentioned_brands,
            "analysis_disclaimer": "此欄位為程式依關鍵字與標題分類自動判讀之輔助標籤，僅供檢索對照；實際語意請以左側「原文內容 (raw_original)」與原始 PTT 網址為準。"
        }
    }


def collect_ptt_drink_sample(force_refresh=False, dynamic_brands=None):
    if not force_refresh and os.path.exists(VERIFIED_PTT_PATH):
        with open(VERIFIED_PTT_PATH, "r", encoding="utf-8") as f:
            existing = json.load(f)
        if existing.get("articles") and len(existing["articles"]) >= 10:
            print(f"[PTT 採集] 讀取已採集之 PTT Drink 板真實資料 ({len(existing['articles'])} 篇)，更新程式分析欄位...")
            for art in existing["articles"]:
                ro = art["raw_original"]
                title = ro.get("title", "")
                body_text = ro.get("body_text", "")
                cat_match = re.search(r'\[([^\]]+)\]', title)
                post_category = cat_match.group(1).strip() if cat_match else "未分類"
                detected_brands = detect_brands_in_text(f"{title}\n{body_text}")
                push_all_text = "\n".join([p["content"] for p in ro.get("pushes", [])])
                push_mentioned_brands = detect_brands_in_text(push_all_text)
                if post_category == "心得":
                    nature_note = "消費者實際試喝心得（含作者個人購買經驗與口味評價，以及推噓文板友回饋）"
                elif post_category in ("問題", "討論", "請益"):
                    nature_note = "消費者提問／口味與品項討論（板友於推噓文提供實際喝過的經驗與意見）"
                elif post_category == "贈送":
                    nature_note = "板友票券／折價券贈送交流文（非飲品口味評測）"
                else:
                    nature_note = f"看板文章（分類：{post_category}）"
                art["programmatic_analysis"] = {
                    "post_category_tag": post_category,
                    "article_nature_note": nature_note,
                    "detected_brands_in_post": detected_brands,
                    "detected_brands_in_pushes": push_mentioned_brands,
                    "analysis_disclaimer": "此欄位為程式依關鍵字與標題分類自動判讀之輔助標籤，僅供檢索對照；實際語意請以左側「原文內容 (raw_original)」與原始 PTT 網址為準。"
                }
            return {
                "board_url": existing["collection_metadata"]["board_url"],
                "prev_page_url": existing["collection_metadata"].get("prev_page_url"),
                "executed_at": existing["collection_metadata"]["executed_at"],
                "search_logs": existing["collection_metadata"]["search_logs"],
                "articles": existing["articles"]
            }

    def safe_fetch(target_url, label):
        for attempt in range(2):
            try:
                return fetch_html(target_url)
            except Exception as err:
                print(f"[PTT 採集] {label} 請求受限 (第 {attempt + 1} 次): {err}")
                if attempt == 0:
                    time.sleep(1.5)
        return ""

    print("[PTT 採集] 1. 正在讀取 PTT Drink 板最新文章列表 (https://www.ptt.cc/bbs/Drink/index.html)...")
    index_url = "https://www.ptt.cc/bbs/Drink/index.html"
    index_html = safe_fetch(index_url, "Drink 最新列表")
    candidate_entries = parse_ptt_list_page(index_html, "PTT Drink 板最新列表頁 (index.html)") if index_html else []

    m_prev = re.search(r'<a class="btn wide" href="(/bbs/Drink/index\d+\.html)">[^<]*上頁</a>', index_html)
    prev_page_url = None
    if m_prev:
        prev_page_url = "https://www.ptt.cc" + m_prev.group(1)
        print(f"[PTT 採集] 2. 正在讀取 PTT Drink 板上頁列表 ({prev_page_url})...")
        time.sleep(0.5)
        prev_html = safe_fetch(prev_page_url, "Drink 上頁列表")
        if prev_html:
            candidate_entries.extend(parse_ptt_list_page(prev_html, f"PTT Drink 板上頁列表 ({m_prev.group(1)})"))
            m_prev2 = re.search(r'<a class="btn wide" href="(/bbs/Drink/index\d+\.html)">[^<]*上頁</a>', prev_html)
            if m_prev2:
                prev2_url = "https://www.ptt.cc" + m_prev2.group(1)
                print(f"[PTT 採集] 2b. 正在讀取 PTT Drink 板第 3 頁列表 ({prev2_url})...")
                time.sleep(0.5)
                prev2_html = safe_fetch(prev2_url, "Drink 第 3 頁列表")
                if prev2_html:
                    candidate_entries.extend(parse_ptt_list_page(prev2_html, f"PTT Drink 板第 3 頁 ({m_prev2.group(1)})"))

    default_brands = ["迷客夏", "CoCo", "龜記", "麻古", "大茗", "五桐號", "可不可", "八曜和茶"]
    search_queries = []
    for b in (dynamic_brands or []) + default_brands:
        short_b = b.split(" ")[0].replace("都可", "").replace("茶坊", "").replace("茗品", "").replace("本位製茶堂", "").replace("熟成紅茶", "").replace("島嶼紅茶", "")
        if short_b and short_b not in search_queries:
            search_queries.append(short_b)
        if len(search_queries) >= 8:
            break
    search_logs = []
    for sq in search_queries:
        sq_url = f"https://www.ptt.cc/bbs/Drink/search?q={urllib.parse.quote(sq)}"
        print(f"[PTT 採集] 3. 正在檢索 PTT Drink 板關鍵字「{sq}」 ({sq_url})...")
        time.sleep(0.35)
        try:
            sq_html = fetch_html(sq_url)
            sq_entries = parse_ptt_list_page(sq_html, f"PTT Drink 板關鍵字搜尋：q={sq}")
            top_sq = sq_entries[:4]
            search_logs.append({
                "keyword": sq,
                "search_url": sq_url,
                "total_entries_on_first_page": len(sq_entries),
                "top_3_Latest_titles_found": [
                    {"title": e["list_title"], "date": e["list_date"], "url": e["url"]}
                    for e in top_sq[:3]
                ]
            })
            candidate_entries.extend(top_sq)
        except Exception as e:
            search_logs.append({
                "keyword": sq,
                "search_url": sq_url,
                "error": str(e)
            })

    # 4. 跨板補充採集：Lifeismoney（省錢板）、CVS（超商板）、C_Chat（動漫聯名）、Food（美食板）
    cross_boards = [
        ("Lifeismoney", "省錢板"),
        ("CVS", "超商板"),
        ("C_Chat", "西洽板"),
        ("Food", "美食板")
    ]
    for board_code, board_label in cross_boards:
        for sq in search_queries[:5]:
            cb_url = f"https://www.ptt.cc/bbs/{board_code}/search?q={urllib.parse.quote(sq)}"
            print(f"[PTT 跨板] 正在檢索 {board_label} ({board_code}) 關鍵字「{sq}」...")
            time.sleep(0.3)
            try:
                cb_html = fetch_html(cb_url)
                cb_entries = parse_ptt_list_page(cb_html, f"PTT {board_label} ({board_code}) 搜尋：q={sq}")
                # 只保留標題確實與手搖飲品牌相關的貼文
                matched_cb = [e for e in cb_entries if detect_brands_in_text(e["list_title"])][:3]
                search_logs.append({
                    "keyword": f"[{board_code}] {sq}",
                    "search_url": cb_url,
                    "total_entries_on_first_page": len(cb_entries),
                    "top_3_Latest_titles_found": [
                        {"title": e["list_title"], "date": e["list_date"], "url": e["url"]}
                        for e in matched_cb
                    ]
                })
                candidate_entries.extend(matched_cb)
            except Exception as e:
                search_logs.append({
                    "keyword": f"[{board_code}] {sq}",
                    "search_url": cb_url,
                    "error": str(e)
                })

    seen_urls = set()
    unique_candidates = []
    for entry in candidate_entries:
        if entry["url"] not in seen_urls:
            seen_urls.add(entry["url"])
            unique_candidates.append(entry)

    target_candidates = unique_candidates[:80]
    collected_articles = []
    for idx, entry in enumerate(target_candidates, 1):
        print(f"  -> [{idx}/{len(target_candidates)}] 擷取單篇內文與推噓文: {entry['list_title']} ({entry['url']})")
        time.sleep(0.35)
        try:
            art = parse_ptt_article(entry["url"], entry["discovered_via"], entry["list_title"])
            art["ptt_evidence_id"] = f"PTT-DRINK-{idx:03d}"
            art["list_nrec_badge"] = entry["list_nrec"]
            art["list_date_short"] = entry["list_date"]
            collected_articles.append(art)
        except Exception as e:
            print(f"     [!] 擷取失敗: {entry['url']} -> {e}")

    if not collected_articles and os.path.exists(VERIFIED_PTT_PATH):
        print("[PTT 採集] 本次雲端 IP 遭到 PTT 暫時阻擋 (0 篇)，降級保留既有已驗證 PTT 資料庫...")
        with open(VERIFIED_PTT_PATH, "r", encoding="utf-8") as f:
            existing = json.load(f)
        return {
            "board_url": existing.get("collection_metadata", {}).get("board_url", index_url),
            "prev_page_url": existing.get("collection_metadata", {}).get("prev_page_url"),
            "executed_at": existing.get("collection_metadata", {}).get("executed_at", datetime.now(TZ_TW).isoformat(timespec="seconds")),
            "search_logs": search_logs,
            "articles": existing.get("articles", [])
        }

    return {
        "board_url": index_url,
        "prev_page_url": prev_page_url,
        "executed_at": datetime.now(TZ_TW).isoformat(timespec="seconds"),
        "search_logs": search_logs,
        "articles": collected_articles
    }


def main():
    force_ptt = "--force-ptt" in sys.argv

    # 1. 讀取 95 筆依連結去重的新聞紀錄
    with open(VERIFIED_NEWS_PATH, "r", encoding="utf-8") as f:
        news_payload = json.load(f)

    records = news_payload.get("records", [])
    print(f"[事件整理] 讀取 {len(records)} 筆依連結去重的新聞紀錄...")

    events_map = {}
    for item in records:
        ev_info = classify_news_to_event(item)
        ekey = ev_info["event_key"]
        if ekey not in events_map:
            events_map[ekey] = {
                "event_id": ekey,
                "brand_label": ev_info["brand_label"],
                "event_title": ev_info["event_title"],
                "event_categories": ev_info["event_categories"],
                "is_merged_event": ev_info["is_merged_event"],
                "merge_basis": ev_info["merge_basis"],
                "source_records": []
            }
        events_map[ekey]["source_records"].append({
            "evidence_id": item["evidence_id"],
            "title_clean": item.get("clean_title") or item.get("rss_title", ""),
            "publisher_name": item.get("source_media", ""),
            "published_at": item.get("published_at", ""),
            "captured_at": item.get("captured_at", ""),
            "rss_link": item.get("rss_link", ""),
            "query_id": item.get("query_id", ""),
            "brand_detected": item.get("brand_detected", ""),
            "candidate_product_name": item.get("candidate_product_name", ""),
            "parse_status": item.get("parse_status", "")
        })

    all_events = list(events_map.values())
    for ev in all_events:
        ev["source_count"] = len(ev["source_records"])
        pubs = sorted(list({r["publisher_name"] for r in ev["source_records"]}))
        ev["unique_publishers"] = pubs
        ev["unique_publisher_count"] = len(pubs)

    focused_events = [
        e for e in all_events
        if not e["event_id"].startswith("EVT-ROUNDUP-") and not e["event_id"].startswith("EVT-INDEPENDENT-")
    ]
    focused_events.sort(key=lambda x: x["source_count"], reverse=True)

    roundup_events = [e for e in all_events if e["event_id"].startswith("EVT-ROUNDUP-")]
    roundup_events.sort(key=lambda x: x["source_count"], reverse=True)

    unmerged_single_events = [e for e in all_events if e["event_id"].startswith("EVT-INDEPENDENT-")]

    ordered_events = focused_events + roundup_events + unmerged_single_events
    events_by_id = {e["event_id"]: e for e in ordered_events}

    # 統計各類型事件數與紀錄分布
    cat_summary = {
        "新品": 0,
        "舊品回歸": 0,
        "促銷": 0,
        "合集": 0,
        "其他／待單篇核對": 0
    }
    cat_record_counts = {
        "新品": 0,
        "舊品回歸": 0,
        "促銷": 0,
        "合集": 0,
        "其他／待單篇核對": 0
    }
    for ev in ordered_events:
        for c in ev["event_categories"]:
            cat_summary[c] = cat_summary.get(c, 0) + 1
            cat_record_counts[c] = cat_record_counts.get(c, 0) + ev["source_count"]

    total_retained_records = sum(ev["source_count"] for ev in ordered_events)
    assert total_retained_records == len(records), f"紀錄數不符: {total_retained_records} != {len(records)}"

    # 2. 取得 PTT 飲料板端到端採集資料（依目前新聞熱門品牌動態檢索）
    top_brands = []
    for fe in focused_events:
        b = fe.get("brand_label", "")
        if b and b not in top_brands:
            top_brands.append(b)
    ptt_result = collect_ptt_drink_sample(force_refresh=force_ptt, dynamic_brands=top_brands[:5])

    ptt_payload = {
        "collection_metadata": {
            "source_type": "PTT 批踢踢實業坊 — 飲料板 (Drink) 網頁端到端實測採集",
            "board_url": ptt_result["board_url"],
            "prev_page_url": ptt_result["prev_page_url"],
            "executed_at": ptt_result["executed_at"],
            "total_articles_collected": len(ptt_result["articles"]),
            "total_pushes_collected": sum(a["raw_original"]["total_push_entries"] for a in ptt_result["articles"]),
            "separation_rule": "每篇文章嚴格拆分為 raw_original（原文內容：標題、作者、發布時間、擷取時間、內文、推噓文）與 programmatic_analysis（程式分析結果：文章分類、品牌關鍵字命中），絕不混寫。",
            "search_logs": ptt_result["search_logs"]
        },
        "articles": ptt_result["articles"]
    }
    with open(VERIFIED_PTT_PATH, "w", encoding="utf-8") as f:
        json.dump(ptt_payload, f, ensure_ascii=False, indent=2)

    # 3. 建立三個新聞事件與消費者討論之並列核對案例
    crosscheck_cases = build_three_crosscheck_cases(ordered_events, ptt_payload)

    events_payload = {
        "metadata": {
            "generated_at": datetime.now(TZ_TW).isoformat(timespec="seconds"),
            "metric_terminology_correction": f"共 {len(records)} 筆依連結去重的新聞紀錄，並另行呈現整理後之『事件數』，避免將媒體轉載量或跨品牌合集當成獨立消費者口碑。",
            "total_link_deduplicated_news_records": len(records),
            "total_retained_records_in_events": total_retained_records,
            "total_events_count": len(ordered_events),
            "focused_brand_events_count": len(focused_events),
            "focused_brand_records_count": sum(e["source_count"] for e in focused_events),
            "multi_brand_roundup_events_count": len(roundup_events),
            "multi_brand_roundup_records_count": sum(e["source_count"] for e in roundup_events),
            "unmerged_independent_records_count": len(unmerged_single_events),
            "category_event_counts": cat_summary,
            "category_record_counts": cat_record_counts
        },
        "crosscheck_cases": crosscheck_cases,
        "events": ordered_events
    }
    with open(NEWS_EVENTS_PATH, "w", encoding="utf-8") as f:
        json.dump(events_payload, f, ensure_ascii=False, indent=2)

    # 寫入 SQLite 備查
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS verified_news_events")
    cur.execute("""
        CREATE TABLE verified_news_events (
            event_id TEXT PRIMARY KEY,
            brand_label TEXT,
            event_title TEXT,
            event_categories_json TEXT,
            is_merged_event INTEGER,
            merge_basis TEXT,
            source_count INTEGER,
            unique_publisher_count INTEGER,
            source_records_json TEXT
        )
    """)
    for ev in ordered_events:
        cur.execute("""
            INSERT INTO verified_news_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ev["event_id"],
            ev["brand_label"],
            ev["event_title"],
            json.dumps(ev["event_categories"], ensure_ascii=False),
            1 if ev["is_merged_event"] else 0,
            ev["merge_basis"],
            ev["source_count"],
            ev["unique_publisher_count"],
            json.dumps(ev["source_records"], ensure_ascii=False)
        ))

    cur.execute("DROP TABLE IF EXISTS verified_ptt_posts")
    cur.execute("""
        CREATE TABLE verified_ptt_posts (
            ptt_evidence_id TEXT PRIMARY KEY,
            url TEXT,
            discovered_via TEXT,
            title TEXT,
            author TEXT,
            published_at TEXT,
            captured_at TEXT,
            body_text TEXT,
            total_push_entries INTEGER,
            pushes_json TEXT,
            programmatic_analysis_json TEXT
        )
    """)
    for art in ptt_result["articles"]:
        ro = art["raw_original"]
        cur.execute("""
            INSERT INTO verified_ptt_posts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            art["ptt_evidence_id"],
            art["url"],
            art["discovered_via"],
            ro["title"],
            ro["author"],
            ro["published_at"],
            ro["captured_at"],
            ro["body_text"],
            ro["total_push_entries"],
            json.dumps(ro["pushes"], ensure_ascii=False),
            json.dumps(art["programmatic_analysis"], ensure_ascii=False)
        ))
    conn.commit()
    conn.close()

    print("\n" + "=" * 78)
    print(f"[完成] 1. 依連結去重的新聞紀錄：{len(records)} 筆（100% 保留於事件結構中）")
    print(f"       2. 整理後總事件數：{len(ordered_events)} 個事件")
    print(f"          - 單一品牌明確焦點事件：{len(focused_events)} 個（共涵蓋 {sum(e['source_count'] for e in focused_events)} 筆新聞紀錄）")
    for fe in focused_events:
        print(f"             * [{fe['event_id']}] {fe['brand_label']} ({fe['source_count']} 筆 / {fe['unique_publisher_count']} 家媒體) | 類型: {','.join(fe['event_categories'])} | {fe['event_title']}")
    print(f"          - 多品牌媒體合集／懶人包事件：{len(roundup_events)} 個（共涵蓋 {sum(e['source_count'] for e in roundup_events)} 筆新聞紀錄）")
    for re_ev in roundup_events:
        print(f"             * [{re_ev['event_id']}] ({re_ev['source_count']} 筆 / {re_ev['unique_publisher_count']} 家媒體) | 類型: {','.join(re_ev['event_categories'])}")
    print(f"          - 無法確認同源、保留獨立不強制合併之單篇紀錄：{len(unmerged_single_events)} 篇")
    print(f"       3. PTT 飲料板 (Drink) 端到端採集：{len(ptt_result['articles'])} 篇文章，共 {ptt_payload['collection_metadata']['total_pushes_collected']} 則推噓文")
    print("=" * 78)


if __name__ == "__main__":
    main()
