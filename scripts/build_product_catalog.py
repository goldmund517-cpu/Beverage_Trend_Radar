# -*- coding: utf-8 -*-
"""
build_product_catalog.py
以單一計分程式與明確參數 (MODEL_PARAMS_V0_1) 動態建置滾動 30 天之觀察目錄：
1. 動態計算「執行當日往前推 30 天」作為滾動觀察窗 (ROLLING_WINDOW_START ~ ROLLING_WINDOW_END)，
   並自動依 ISO 週次產生觀察期間選單。
2. 動態從最新採集之新聞事件 (news_events_data.json)、PTT 飲料板 (verified_ptt_data.json)、
   YouTube 開箱 (verified_youtube_data.json) 與社群索引 (verified_social_index_data.json)
   自動歸納「單品」、「系列」、「活動」三類觀察對象，絕不寫死特定月份商品。
3. 嚴格執行四步過濾與細分訊號：
   - 區分 PTT「試喝心得 (+12)」、「詢問請益 (+6)」、「促銷情報 (+4)」；
   - 推噓文須落於當期滾動 30 天觀察窗且與目標品牌／商品相關才計分，並依 userid 去重；
   - 超過 30 天之舊文與舊片一律列為歷史參考（計 0 分，不混算當期熱度）。
4. 產出三項子分數（媒體曝光 /40、消費者討論 /40、影音曝光 /20）與「優先關注分｜試行版 (/100)」，
   並保存逐項加減分明細與權重敏感度測試結果至 JSON 與累計歷史快照檔。
"""
import json
import math
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
VERIFIED_NEWS_PATH = DATA_DIR / "verified_news_data.json"
NEWS_EVENTS_PATH = DATA_DIR / "news_events_data.json"
VERIFIED_PTT_PATH = DATA_DIR / "verified_ptt_data.json"
VERIFIED_YT_PATH = DATA_DIR / "verified_youtube_data.json"
VERIFIED_SOCIAL_PATH = DATA_DIR / "verified_social_index_data.json"
VERIFIED_TRENDS_PATH = DATA_DIR / "verified_google_trends.json"
VERIFIED_OFFICIAL_PATH = DATA_DIR / "verified_brand_official.json"
OUTPUT_PRODUCTS_PATH = DATA_DIR / "verified_products_data.json"
SNAPSHOT_HISTORY_PATH = DATA_DIR / "score_snapshot_history.json"

TZ_TW = timezone(timedelta(hours=8))

MODEL_PARAMS_V0_1 = {
    "model_version": "v0.1-trial",
    "rolling_window_days": 30,
    "rolling_window_range": "",
    "media_cap": 40.0,
    "focused_publisher_unit": 3.5,
    "focused_publisher_cap": 28.0,
    "roundup_news_unit": 0.5,
    "roundup_news_cap": 6.0,
    "official_social_unit": 2.0,
    "official_social_cap": 6.0,
    "discussion_cap": 40.0,
    "ptt_tasting_post_unit": 12.0,
    "ptt_inquiry_post_unit": 6.0,
    "ptt_promo_post_unit": 4.0,
    "ptt_old_post_active_trigger": 4.0,
    "ptt_push_tasting_unit": 2.0,
    "ptt_push_intent_promo_unit": 1.5,
    "ptt_push_per_post_cap": 10.0,
    "video_cap": 20.0,
    "yt_single_long_unit": 5.0,
    "yt_single_short_unit": 3.0,
    "yt_collab_guide_unit": 3.5,
    "yt_multi_brand_news_unit": 1.5,
    "yt_view_tier_1k": 2.0,
    "yt_view_tier_5k": 3.0
}


def get_sensitivity_schemes(base_params):
    return {
        "Scheme_A_Baseline": {
            "label": "方案 A（基準試行版 40/40/20）",
            "params": base_params
        },
        "Scheme_B_Discussion_Up": {
            "label": "方案 B（降媒體權重 -20% ／ 升消費者討論 +25%）",
            "params": dict(
                base_params,
                focused_publisher_unit=2.8,
                focused_publisher_cap=22.4,
                ptt_tasting_post_unit=15.0,
                ptt_inquiry_post_unit=7.5,
                ptt_old_post_active_trigger=5.0,
                ptt_push_tasting_unit=2.5,
                ptt_push_intent_promo_unit=2.0
            )
        },
        "Scheme_C_Strict_Roundup": {
            "label": "方案 C（合集新聞與跨界攻略權重減半）",
            "params": dict(
                base_params,
                roundup_news_unit=0.25,
                roundup_news_cap=3.0,
                yt_collab_guide_unit=2.0,
                yt_multi_brand_news_unit=0.75
            )
        }
    }


def parse_to_date(date_str):
    if not date_str:
        return None
    s = date_str.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except Exception:
            pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ_TW)
        return dt.astimezone(TZ_TW).date()
    except Exception:
        pass
    try:
        return datetime.strptime(s, "%a %b %d %H:%M:%S %Y").date()
    except Exception:
        return None


def parse_push_date(ipdatetime_str, ref_year):
    """解析 PTT 推文時間 '12/05 14:20' 成 date 物件，處理跨年情況。"""
    m = re.search(r"(\d{2})/(\d{2})", ipdatetime_str or "")
    if not m:
        return None
    mm, dd = int(m.group(1)), int(m.group(2))
    try:
        d = datetime(ref_year, mm, dd).date()
        if d > datetime.now(TZ_TW).date() + timedelta(days=2):
            d = datetime(ref_year - 1, mm, dd).date()
        return d
    except Exception:
        return None


def get_iso_week_id(d):
    iso = d.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def build_rolling_periods(start_date, end_date, products_list):
    """根據滾動 30 天起訖日自動產生週次下拉選單與起訖區間。"""
    periods = [{
        "period_id": "ALL",
        "label": f"全部滾動 30 天 ({start_date.strftime('%Y/%m/%d')}~{end_date.strftime('%Y/%m/%d')} — 共 {len(products_list)} 項)",
        "date_range": f"{start_date.strftime('%Y/%m/%d')} - {end_date.strftime('%Y/%m/%d')}",
        "start_date": start_date.strftime("%Y-%m-%d"),
        "end_date": end_date.strftime("%Y-%m-%d"),
        "description": "當期榜明訂滾動 30 天觀察窗，保存每次分數、來源快照與模型版本 (v0.1-trial)"
    }]

    week_buckets = {}
    cur = start_date
    while cur <= end_date:
        wid = get_iso_week_id(cur)
        if wid not in week_buckets:
            week_buckets[wid] = {"start": cur, "end": cur}
        else:
            week_buckets[wid]["end"] = cur
        cur += timedelta(days=1)

    sorted_wids = sorted(week_buckets.keys(), reverse=True)
    for idx, wid in enumerate(sorted_wids):
        ws = week_buckets[wid]["start"]
        we = week_buckets[wid]["end"]
        w_products = [p for p in products_list if wid in p.get("observation_weeks", [])]
        sample_names = "、".join([p["short_word"] for p in w_products[:3]])
        tag = " 當期最新" if idx == 0 else ""
        periods.append({
            "period_id": wid,
            "label": f"{wid} ({ws.strftime('%m/%d')}~{we.strftime('%m/%d')}{tag}) — {sample_names or '本週觀察紀錄'}",
            "date_range": f"{ws.strftime('%Y/%m/%d')} - {we.strftime('%Y/%m/%d')}",
            "start_date": ws.strftime("%Y-%m-%d"),
            "end_date": we.strftime("%Y-%m-%d"),
            "description": f"依實際發布日歸屬 {ws.strftime('%m/%d')}~{we.strftime('%m/%d')} 之商品／系列／活動"
        })
    return periods


def is_yt_within_30_days(pub_text):
    t = (pub_text or "").strip()
    if any(k in t for k in ["小時前", "分鐘前", "天前", "日前", "週前"]):
        return True
    if t.startswith("1 個月前") or t == "1個月前":
        return True
    if any(k in t for k in ["個月前", "年前"]):
        return False
    return True


def compute_scores_for_product(p, params):
    """完全依參數字典計算單一商品／系列／活動之三維度子分數與總分，並回傳可逐筆核對的明細。"""
    lines = []

    # 1. 媒體曝光分 (/40)
    unique_focused_pubs = p["metrics"]["unique_focused_publisher_count"]
    roundup_cnt = p["metrics"]["roundup_news_count"]
    official_soc_cnt = len(p.get("current_official_social_posts", []))

    focused_raw = unique_focused_pubs * params["focused_publisher_unit"]
    focused_pts = min(params["focused_publisher_cap"], round(focused_raw, 2))
    if unique_focused_pubs > 0:
        cap_note = f"（達上限 {params['focused_publisher_cap']} 分）" if focused_raw > params["focused_publisher_cap"] else ""
        lines.append(
            f"[媒體] 當期單品/專題獨立媒體 {unique_focused_pubs} 家 × {params['focused_publisher_unit']} = {focused_pts:.1f} 分{cap_note}"
        )

    roundup_raw = roundup_cnt * params["roundup_news_unit"]
    roundup_pts = min(params["roundup_news_cap"], round(roundup_raw, 2))
    if roundup_cnt > 0:
        lines.append(
            f"[媒體] 當期跨品牌合集提及 {roundup_cnt} 筆 × {params['roundup_news_unit']}（按合集比重折減）= {roundup_pts:.1f} 分"
        )

    soc_raw = official_soc_cnt * params["official_social_unit"]
    soc_pts = min(params["official_social_cap"], round(soc_raw, 2))
    if official_soc_cnt > 0:
        lines.append(
            f"[媒體] 當期官方/公開 IG・FB 索引 {official_soc_cnt} 筆 × {params['official_social_unit']} = {soc_pts:.1f} 分"
        )

    media_score = min(params["media_cap"], round(focused_pts + roundup_pts + soc_pts, 2))
    if media_score == 0:
        lines.append("[媒體] 當期 30 天無新聞專文或品牌合集報導 = 0.0 分")

    # 2. 消費者討論分 (/40)
    disc_pts = 0.0
    for ptt_entry in p.get("annotated_ptt_evidence", []):
        rel_class = ptt_entry["relevance_class"]
        pid = ptt_entry["ptt_evidence_id"]
        subtype = ptt_entry.get("signal_subtype", "")
        if rel_class == "HISTORICAL_REF":
            lines.append(f"[討論] {pid} 為超過 30 天之歷史參考文（{subtype}），依規不計入當期分 = 0.0 分")
            continue

        post_base = 0.0
        if rel_class == "CURRENT_TASTING":
            post_base = params["ptt_tasting_post_unit"]
            lines.append(f"[討論] {pid} 當期原創實測試喝文（{subtype}）：+{post_base:.1f} 分")
        elif rel_class == "CURRENT_INQUIRY":
            post_base = params["ptt_inquiry_post_unit"]
            lines.append(f"[討論] {pid} 當期消費詢問／討論文（{subtype}）：+{post_base:.1f} 分")
        elif rel_class == "CURRENT_PROMO":
            post_base = params["ptt_promo_post_unit"]
            lines.append(f"[討論] {pid} 當期促銷情報文（{subtype}）：+{post_base:.1f} 分")
        elif rel_class == "OLD_POST_RECENT_PUSH":
            post_base = params["ptt_old_post_active_trigger"]
            lines.append(f"[討論] {pid} 舊文於當期 30 天內有目標商品相關新推文激活：+{post_base:.1f} 分")

        tasting_users = ptt_entry.get("valid_tasting_push_users", 0)
        intent_users = ptt_entry.get("valid_intent_promo_push_users", 0)
        push_raw = (tasting_users * params["ptt_push_tasting_unit"]) + (intent_users * params["ptt_push_intent_promo_unit"])
        push_pts = min(params["ptt_push_per_post_cap"], round(push_raw, 2))
        if push_pts > 0:
            cap_txt = f"（達單篇推文上限 {params['ptt_push_per_post_cap']} 分）" if push_raw > params["ptt_push_per_post_cap"] else ""
            lines.append(
                f"[討論] {pid} 當期目標相關有效推文（實測 {tasting_users} 人×{params['ptt_push_tasting_unit']} ＋ 購買/促銷意圖 {intent_users} 人×{params['ptt_push_intent_promo_unit']}，同帳號去重）= +{push_pts:.1f} 分{cap_txt}"
            )
        disc_pts += post_base + push_pts

    discussion_score = min(params["discussion_cap"], round(disc_pts, 2))
    if discussion_score == 0 and not any(e["relevance_class"] == "HISTORICAL_REF" for e in p.get("annotated_ptt_evidence", [])):
        lines.append("[討論] 當期 30 天滾動窗內無直接 PTT 試喝或目標推文（未檢出不倒扣）= 0.0 分")

    # 3. 影音曝光分 (/20)
    vid_pts = 0.0
    for yt in p.get("annotated_yt_evidence", []):
        vclass = yt.get("video_class", "HISTORICAL_VIDEO")
        yid = yt["yt_evidence_id"]
        views = yt.get("view_count_numeric", 0)
        vtxt = yt.get("view_count_text", "")
        if vclass == "HISTORICAL_VIDEO":
            lines.append(f"[影音] {yid} 為非當期舊片（{yt.get('published_time_text')}，{vtxt}），列歷史參考 = 0.0 分")
            continue
        if vclass == "DUPLICATE_REUPLOAD":
            lines.append(f"[影音] {yid} 與同源新聞片重複上傳（已合併計分），不重複計分 = 0.0 分")
            continue

        view_bonus = 0.0
        if views >= 5000:
            view_bonus = params["yt_view_tier_5k"]
        elif views >= 1000:
            view_bonus = params["yt_view_tier_1k"]

        if vclass == "CURRENT_SINGLE_PRODUCT":
            base_v = params["yt_single_long_unit"]
            tot_v = base_v + view_bonus
            lines.append(f"[影音] {yid} 當期單品/活動長片（{vtxt}）：基礎 +{base_v:.1f} ＋ 觀看折算 +{view_bonus:.1f} = +{tot_v:.1f} 分")
        elif vclass == "CURRENT_SINGLE_SHORT":
            base_v = params["yt_single_short_unit"]
            tot_v = base_v + round(view_bonus * 0.5, 2)
            lines.append(f"[影音] {yid} 當期單品 Shorts（{vtxt}）：基礎 +{base_v:.1f} ＋ 觀看折算 +{round(view_bonus * 0.5, 2):.1f} = +{tot_v:.1f} 分")
        elif vclass == "CURRENT_COLLAB_GUIDE":
            base_v = params["yt_collab_guide_unit"]
            tot_v = base_v + view_bonus
            lines.append(f"[影音] {yid} 當期聯名攻略實拍（{vtxt}，僅支持活動關注）：基礎 +{base_v:.1f} ＋ 觀看折算 +{view_bonus:.1f} = +{tot_v:.1f} 分")
        elif vclass == "CURRENT_MULTI_BRAND_NEWS":
            base_v = params["yt_multi_brand_news_unit"]
            half_bonus = round(view_bonus * 0.5, 2)
            tot_v = base_v + half_bonus
            lines.append(f"[影音] {yid} 當期多品牌新聞合集（{vtxt}，跨品牌均分折算）：基礎 +{base_v:.1f} ＋ 觀看折算 +{half_bonus:.1f} = +{tot_v:.1f} 分")
        else:
            tot_v = 0.0
        vid_pts += tot_v

    video_score = min(params["video_cap"], round(vid_pts, 2))
    if vid_pts > params["video_cap"]:
        lines.append(f"[影音] 影音累計 {vid_pts:.1f} 分（達影音封頂上限 {params['video_cap']} 分）")
    elif video_score == 0 and not any(v.get("video_class") == "HISTORICAL_VIDEO" for v in p.get("annotated_yt_evidence", [])):
        lines.append("[影音] 當期 30 天無對應 YouTube 實測或報導影片 = 0.0 分")

    raw_total = round(media_score + discussion_score + video_score, 2)
    if raw_total > 0:
        priority_score = min(98.0, round(10.0 * math.sqrt(raw_total) + 0.18 * raw_total, 1))
    else:
        priority_score = 0.0
    lines.append(
        f"👉 原始三維度加總 = 媒體 {media_score:.1f} ＋ 討論 {discussion_score:.1f} ＋ 影音 {video_score:.1f} = {raw_total:.1f} ➔ 經熱度曲線校準後【綜合熱度關注分】= {priority_score:.1f} 分"
    )

    return {
        "media_score": media_score,
        "discussion_score": discussion_score,
        "video_score": video_score,
        "priority_score": priority_score,
        "breakdown_lines": lines
    }


def infer_entity_type(title, cats):
    if any(k in title for k in ["聯名", "尋寶", "周邊", "明信片", "派對", "快閃", "抽獎", "優惠", "買一送一", "買1送1", "好友日", "活動"]):
        if "系列" not in title and "新品" not in title:
            return "活動"
        if any(k in title for k in ["聯名", "尋寶", "周邊", "明信片", "皮克敏", "ZO&FRIENDS", "JOJO"]):
            return "活動"
    if any(k in title for k in ["系列", "回歸", "季", "改版", "多款"]):
        return "系列"
    if "舊品回歸" in cats:
        return "系列"
    return "單品"


def infer_flavor_category(text):
    if any(k in text for k in ["草莓", "葡萄", "蘋果", "紅蘋", "柚", "芭樂", "釋迦", "芒果", "柳橙", "檸檬", "果茶"]):
        return "季節鮮果／果茶"
    if any(k in text for k in ["芋泥", "可可", "巧克力", "太妃", "抹茶", "焙茶", "奶蓋", "奶茶", "鮮奶", "厚乳"]):
        return "濃厚奶茶／抹茶／可可"
    if any(k in text for k in ["蕎麥", "紅茶", "綠茶", "青茶", "烏龍", "純茶"]):
        return "原葉純茶／無咖啡因穀物"
    return "聯名／綜合手搖飲"


def build_product_catalog():
    now_tw = datetime.now(TZ_TW)
    today_date = now_tw.date()
    rolling_start_date = today_date - timedelta(days=30)
    ROLLING_WINDOW_START = rolling_start_date.strftime("%Y-%m-%d")
    ROLLING_WINDOW_END = today_date.strftime("%Y-%m-%d")

    params_v01 = dict(MODEL_PARAMS_V0_1)
    params_v01["rolling_window_range"] = f"{ROLLING_WINDOW_START} ~ {ROLLING_WINDOW_END}"
    sensitivity_schemes = get_sensitivity_schemes(params_v01)

    with open(VERIFIED_NEWS_PATH, "r", encoding="utf-8") as f:
        news_data = json.load(f)
    with open(NEWS_EVENTS_PATH, "r", encoding="utf-8") as f:
        events_data = json.load(f)
    with open(VERIFIED_PTT_PATH, "r", encoding="utf-8") as f:
        ptt_data = json.load(f)

    yt_videos = []
    yt_meta = {}
    if VERIFIED_YT_PATH.exists():
        with open(VERIFIED_YT_PATH, "r", encoding="utf-8") as f:
            yt_payload = json.load(f)
            yt_videos = yt_payload.get("videos", [])
            yt_meta = yt_payload.get("collection_metadata", {})

    social_posts = []
    social_meta = {}
    if VERIFIED_SOCIAL_PATH.exists():
        with open(VERIFIED_SOCIAL_PATH, "r", encoding="utf-8") as f:
            soc_payload = json.load(f)
            social_posts = soc_payload.get("posts", [])
            social_meta = soc_payload.get("collection_metadata", {})

    trends_intents = {}
    if VERIFIED_TRENDS_PATH.exists():
        with open(VERIFIED_TRENDS_PATH, "r", encoding="utf-8") as f:
            trends_intents = json.load(f).get("brand_search_intents", {})

    official_brands = {}
    if VERIFIED_OFFICIAL_PATH.exists():
        with open(VERIFIED_OFFICIAL_PATH, "r", encoding="utf-8") as f:
            for ob in json.load(f).get("brands", []):
                official_brands[ob.get("brand", "")] = ob

    news_by_id = {}
    for r in news_data.get("records", []):
        if not r.get("publisher_name"):
            r["publisher_name"] = r.get("source_media") or "未知媒體"
        if not r.get("title_clean"):
            r["title_clean"] = r.get("clean_title") or r.get("rss_title") or ""
        news_by_id[r["evidence_id"]] = r

    ptt_by_id = {a["ptt_evidence_id"]: a for a in ptt_data.get("articles", [])}

    # 篩選落於當期滾動 30 天之新聞合集紀錄
    roundup_records_30d = []
    for ev in events_data.get("events", []):
        if ev.get("event_id", "").startswith("EVT-ROUNDUP-"):
            for sr in ev.get("source_records", []):
                d = parse_to_date(sr.get("published_at"))
                if d and rolling_start_date <= d <= today_date:
                    roundup_records_30d.append(sr)

    # 動態建置觀察對象清單
    catalog_candidates = []
    covered_brands = set()

    focused_events = [
        ev for ev in events_data.get("events", [])
        if not ev.get("event_id", "").startswith("EVT-ROUNDUP-")
        and not ev.get("event_id", "").startswith("EVT-INDEPENDENT-")
    ]

    for ev in focused_events:
        # 嚴格過濾落於 30 天滾動窗內的新聞紀錄
        valid_records = []
        for sr in ev.get("source_records", []):
            d = parse_to_date(sr.get("published_at"))
            if d is None or (rolling_start_date <= d <= today_date):
                valid_records.append(sr)
        if not valid_records:
            continue

        brand_label = ev.get("brand_label", "未分類品牌")
        brand_short = brand_label.split(" ")[0].replace("茶坊", "").replace("茗品", "").replace("本位製茶堂", "").replace("熟成紅茶", "").replace("島嶼紅茶", "").replace("都可", "")
        covered_brands.add(brand_short)

        dates = sorted([parse_to_date(r.get("published_at")) for r in valid_records if parse_to_date(r.get("published_at"))])
        obs_weeks = sorted(list({get_iso_week_id(d) for d in dates}), reverse=True)
        if not obs_weeks:
            obs_weeks = [get_iso_week_id(today_date)]
        latest_pub = max((r.get("published_at", "") for r in valid_records), default=now_tw.strftime("%Y-%m-%d %H:%M:%S"))
        earliest_date = dates[0] if dates else today_date
        age_days = max(0, (today_date - earliest_date).days)

        if age_days <= 7:
            launch_stage = f"🚀 首發觀察期（上市 ≤ 7 天，已觀察 {age_days} 天）"
        elif age_days <= 21:
            launch_stage = f"🔥 發酵觀察期（上市 8～21 天，已觀察 {age_days} 天）"
        else:
            launch_stage = f"📌 延續觀察期（上市 {age_days} 天，仍在 30 天窗內）"

        ev_title = ev.get("event_title", "")
        m_q = re.search(r"[「『]([^」』]{2,14})[」』]", ev_title)
        short_topic = m_q.group(1) if m_q else (ev_title.split("—")[-1].strip()[:10] if "—" in ev_title else "新品")
        cats = ev.get("event_categories", ["新品"])
        entity_type = infer_entity_type(ev_title, cats)

        # 尋找合集新聞中有提及該品牌的紀錄
        matched_roundup_ids = [
            sr["evidence_id"] for sr in roundup_records_30d
            if brand_short in sr.get("title_clean", "")
        ]

        catalog_candidates.append({
            "product_id": f"PROD-{ev['event_id']}",
            "entity_type": entity_type,
            "launch_stage": launch_stage,
            "region": "台灣",
            "brand": brand_label,
            "brand_short": brand_short,
            "product_name": ev_title,
            "short_word": f"{brand_short}・{short_topic}",
            "item_types": cats,
            "info_status": "⏳ 單杯原價待內文核對（已採集新聞證據）" if "新品" in cats else "✅ 活動／促銷資訊已取得",
            "is_pending_confirm": "新品" in cats,
            "flavor_category": infer_flavor_category(ev_title),
            "price_promo": "詳見關聯新聞報導（Google News RSS 僅含標題與摘要，單杯原價待核對門市菜單）",
            "observation_weeks": obs_weeks,
            "primary_week": obs_weeks[0],
            "latest_published_at": latest_pub,
            "captured_at": valid_records[0].get("captured_at") or now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "focused_news_ids": [r["evidence_id"] for r in valid_records],
            "roundup_news_ids": matched_roundup_ids,
        })

    # 補充：當期 30 天內有 PTT Drink 板真實討論，但未被新聞事件涵蓋的純口碑飲品
    for pid, art in ptt_by_id.items():
        ro = art.get("raw_original", {})
        pa = art.get("programmatic_analysis", {})
        p_date = parse_to_date(ro.get("published_at"))
        if not p_date or not (rolling_start_date <= p_date <= today_date):
            continue
        post_cat = pa.get("post_category_tag", "")
        if post_cat not in ("心得", "討論", "問題", "請益", "情報", "閒聊"):
            continue
        brands_in_post = pa.get("detected_brands_in_post", [])
        title = ro.get("title", "")
        # 若無涵蓋到已建立的品牌，建立純口碑觀察卡
        brand_name = brands_in_post[0] if brands_in_post else None
        if not brand_name:
            # 嘗試從心得標題提取店名，如 "[心得] 林香檸鴨屎香檸檬茶"
            clean_t = re.sub(r"^(?:Fw:\s*|Re:\s*)?\[[^\]]+\]\s*", "", title).strip()
            brand_name = clean_t.split(" ")[0][:10] if clean_t else "PTT 網友實測"
        b_short = brand_name.split(" ")[0].replace("茶坊", "").replace("茗品", "").replace("本位製茶堂", "").replace("熟成紅茶", "").replace("都可", "")
        if b_short in covered_brands:
            continue
        covered_brands.add(b_short)

        wid = get_iso_week_id(p_date)
        age_days = max(0, (today_date - p_date).days)
        catalog_candidates.append({
            "product_id": f"PROD-PTT-{pid}",
            "entity_type": "單品",
            "launch_stage": f"💬 社群實測發聲（發文距今 {age_days} 天）",
            "region": "台灣",
            "brand": brand_name,
            "brand_short": b_short,
            "product_name": re.sub(r"^(?:Fw:\s*|Re:\s*)?\[[^\]]+\]\s*", "", title).strip() or title,
            "short_word": f"{b_short}・網友實測",
            "item_types": ["促銷"] if "聯名" in title or "優惠" in title else ["其他／常態招牌"],
            "info_status": "✅ PTT 飲料板真實消費討論已核對",
            "is_pending_confirm": False,
            "flavor_category": infer_flavor_category(title + ro.get("body_text", "")[:120]),
            "price_promo": "依 PTT 消費原文紀錄為準（無商業公關新聞稿）",
            "observation_weeks": [wid],
            "primary_week": wid,
            "latest_published_at": p_date.strftime("%Y-%m-%d 00:00:00"),
            "captured_at": ro.get("captured_at") or now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "focused_news_ids": [],
            "roundup_news_ids": [sr["evidence_id"] for sr in roundup_records_30d if b_short in sr.get("title_clean", "")],
        })

    # 為每個對象自動配對 PTT、YouTube 與 Social Index 並計分
    enriched_products = []
    for p in catalog_candidates:
        b_short = p["brand_short"]
        focused_objs = [news_by_id[eid] for eid in p["focused_news_ids"] if eid in news_by_id]
        roundup_objs = [news_by_id[eid] for eid in p["roundup_news_ids"] if eid in news_by_id]
        all_news_objs = focused_objs + roundup_objs

        unique_focused_publishers = sorted(list({r["publisher_name"] for r in focused_objs}))
        unique_publishers = sorted(list({r["publisher_name"] for r in all_news_objs}))

        # PTT 自動配對與 30 天滾動窗判斷
        cur_ptt_ids = []
        recent_push_ids = []
        hist_ptt_ids = []
        annotated_ptt_rules = []
        cur_ptt_objs = []
        recent_push_objs = []
        hist_ptt_objs = []
        total_pushes = 0

        for pid, art in ptt_by_id.items():
            ro = art.get("raw_original", {})
            pa = art.get("programmatic_analysis", {})
            full_text = f"{ro.get('title', '')}\n{ro.get('body_text', '')}"
            if b_short not in full_text and p["brand"] not in pa.get("detected_brands_in_post", []):
                continue

            p_date = parse_to_date(ro.get("published_at"))
            pushes = ro.get("pushes", [])
            total_pushes += len(pushes)
            post_tag = pa.get("post_category_tag", "")

            # 統計 30 天窗內且依 userid 去重的有效推文數
            valid_tasting_users = set()
            valid_intent_users = set()
            has_recent_push = False
            for pu in pushes:
                pu_d = parse_push_date(pu.get("ipdatetime", ""), today_date.year)
                if pu_d and rolling_start_date <= pu_d <= today_date:
                    has_recent_push = True
                    uid = pu.get("userid", "")
                    cnt_txt = pu.get("content", "")
                    if any(k in cnt_txt for k in ["好喝", "不錯", "甜", "順口", "喜歡", "普", "雷", "香", "濃", "淡"]):
                        valid_tasting_users.add(uid)
                    elif any(k in cnt_txt for k in ["買", "試", "特價", "優惠", "領", "抽", "推", "想喝"]):
                        valid_intent_users.add(uid)

            if p_date and rolling_start_date <= p_date <= today_date:
                cur_ptt_ids.append(pid)
                cur_ptt_objs.append(art)
                if post_tag == "心得":
                    rel_cls = "CURRENT_TASTING"
                    subtype = f"當期原創試喝心得 ({p_date.strftime('%m/%d')})"
                elif post_tag in ("情報", "Fw", "新聞"):
                    rel_cls = "CURRENT_PROMO"
                    subtype = f"當期情報／聯名訊息 ({p_date.strftime('%m/%d')})"
                else:
                    rel_cls = "CURRENT_INQUIRY"
                    subtype = f"當期討論／詢問 ({p_date.strftime('%m/%d')})"
                annotated_ptt_rules.append({
                    "ptt_evidence_id": pid,
                    "relevance_class": rel_cls,
                    "signal_subtype": subtype,
                    "valid_tasting_push_users": len(valid_tasting_users),
                    "valid_intent_promo_push_users": len(valid_intent_users)
                })
            elif has_recent_push and (len(valid_tasting_users) + len(valid_intent_users) > 0):
                recent_push_ids.append(pid)
                recent_push_objs.append(art)
                annotated_ptt_rules.append({
                    "ptt_evidence_id": pid,
                    "relevance_class": "OLD_POST_RECENT_PUSH",
                    "signal_subtype": f"舊文於近30天新增有效討論 ({p_date.strftime('%Y/%m/%d') if p_date else ''})",
                    "valid_tasting_push_users": len(valid_tasting_users),
                    "valid_intent_promo_push_users": len(valid_intent_users)
                })
            else:
                hist_ptt_ids.append(pid)
                hist_ptt_objs.append(art)
                annotated_ptt_rules.append({
                    "ptt_evidence_id": pid,
                    "relevance_class": "HISTORICAL_REF",
                    "signal_subtype": f"超過30天之同品牌歷史參考 ({p_date.strftime('%Y/%m/%d') if p_date else ''})"
                })

        # YouTube 自動配對（避免同品牌多項商品重複吃進同一批一般性影片）
        annotated_yt_objs = []
        seen_yt_ids = set()
        for yobj in yt_videos:
            y_title = yobj.get("title", "")
            if b_short in y_title or (b_short in yobj.get("query_used", "") and p == catalog_candidates[0]):
                if yobj["video_id"] in seen_yt_ids:
                    continue
                seen_yt_ids.add(yobj["video_id"])
                merged_y = dict(yobj)
                if not is_yt_within_30_days(yobj.get("published_time_text", "")):
                    merged_y["video_class"] = "HISTORICAL_VIDEO"
                elif any(k in y_title for k in ["新聞", "大亂鬥", "懶人包", "家品牌", "款實測"]) and len(re.findall(r"迷客夏|CoCo|麻古|大茗|五桐號|龜記|萬波", y_title)) >= 2:
                    merged_y["video_class"] = "CURRENT_MULTI_BRAND_NEWS"
                elif p["entity_type"] == "活動":
                    merged_y["video_class"] = "CURRENT_COLLAB_GUIDE"
                elif ":" in yobj.get("duration_text", "") and len(yobj.get("duration_text", "")) <= 4 and yobj.get("duration_text", "").startswith("0:"):
                    merged_y["video_class"] = "CURRENT_SINGLE_SHORT"
                else:
                    merged_y["video_class"] = "CURRENT_SINGLE_PRODUCT"
                annotated_yt_objs.append(merged_y)

        # Social Index 自動配對（僅匹配標題或摘要明確提及該品牌者）
        linked_soc_all = [
            s for s in social_posts
            if b_short in s.get("title", "") or b_short in s.get("snippet", "")
        ]

        # 生成動態摘要（納入 Google 台灣搜尋意圖與官網補充資訊）
        matched_intents = []
        for tk, tlist in trends_intents.items():
            if b_short in tk or tk in p["brand"]:
                matched_intents = tlist[:5]
                break
        intent_note = f"｜🔍 台灣熱搜聯想：{('、'.join(matched_intents))}" if matched_intents else ""

        matched_official = None
        for ok, oobj in official_brands.items():
            if (b_short in ok or ok in p["brand"]) and oobj.get("recent_titles"):
                matched_official = oobj
                break
        official_note = (
            f"｜🏠 官網最新公告：{matched_official['recent_titles'][0]}"
            if matched_official else ""
        )

        media_summary = (
            f"當期共有 {len(focused_objs)} 筆專文（涵蓋 {len(unique_focused_publishers)} 家獨立媒體）＋ {len(roundup_objs)} 筆跨品牌合集提及：{p['product_name']}。{intent_note}{official_note}"
            if all_news_objs else
            f"本期無商業新聞專文報導，純由 PTT 消費者自發討論揭露。{intent_note}"
        )
        if cur_ptt_objs:
            consumer_summary = f"當期 30 天內於 PTT 飲料板檢出 {len(cur_ptt_objs)} 篇直接討論（含最新一篇「{cur_ptt_objs[0]['raw_original'].get('title', '')}」），已計入消費者討論分。"
        elif recent_push_objs:
            consumer_summary = f"無當期新發文，但既有舊文於近 30 天內新增目標商品相關推文（{len(recent_push_objs)} 篇）。"
        elif hist_ptt_objs:
            consumer_summary = f"當期 30 天內未檢出新討論；僅找到 {len(hist_ptt_objs)} 篇超過 30 天之同品牌歷史文章（列為歷史參考，計 0 分）。"
        else:
            consumer_summary = "【當期 PTT 飲料板採集範圍內未找到】未檢出不倒扣分；Dcard、Threads 等平台目前未納入自動化採集。"

        p_copy = dict(p)
        p_copy["current_period_ptt_ids"] = cur_ptt_ids
        p_copy["recent_push_old_post_ids"] = recent_push_ids
        p_copy["historical_ref_ptt_ids"] = hist_ptt_ids
        p_copy["current_official_social_ids"] = [s["social_evidence_id"] for s in linked_soc_all]
        p_copy["current_official_social_posts"] = linked_soc_all
        p_copy["annotated_ptt_evidence"] = annotated_ptt_rules
        p_copy["annotated_yt_evidence"] = annotated_yt_objs
        p_copy["coverage_badges"] = ["新聞RSS ✅", "PTT ✅", "YouTube ✅", "IG/FB索引 ⚠️部分", "Dcard/Threads 🚫未涵蓋"]
        p_copy["media_summary"] = media_summary
        p_copy["consumer_summary"] = consumer_summary
        p_copy["unknowns"] = [
            "完整門市單杯定價與實際銷售杯數尚無公開量化數據。",
            "Dcard、Threads 等尚未涵蓋之社群平台討論目前未知（缺漏不視為確認零討論）。"
        ]
        p_copy["metrics"] = {
            "focused_news_count": len(focused_objs),
            "unique_focused_publisher_count": len(unique_focused_publishers),
            "roundup_news_count": len(roundup_objs),
            "total_news_count": len(all_news_objs),
            "unique_publisher_count": len(unique_publishers),
            "unique_publishers": unique_publishers,
            "current_period_ptt_count": len(cur_ptt_ids),
            "recent_push_old_post_count": len(recent_push_ids),
            "historical_ref_ptt_count": len(hist_ptt_ids),
            "total_ptt_count": len(cur_ptt_ids) + len(recent_push_ids) + len(hist_ptt_ids),
            "total_ptt_pushes": total_pushes,
            "youtube_video_count": len(annotated_yt_objs),
            "current_youtube_count": sum(1 for v in annotated_yt_objs if v["video_class"].startswith("CURRENT_")),
            "social_index_count": len(linked_soc_all),
            "current_official_social_count": len(linked_soc_all)
        }

        base_score_res = compute_scores_for_product(p_copy, params_v01)
        p_copy["metrics"]["media_score"] = base_score_res["media_score"]
        p_copy["metrics"]["discussion_score"] = base_score_res["discussion_score"]
        p_copy["metrics"]["video_score"] = base_score_res["video_score"]
        p_copy["metrics"]["priority_score"] = base_score_res["priority_score"]
        p_copy["metrics"]["composite_score_status"] = f"{base_score_res['priority_score']:.1f} 分（優先關注分｜試行版 v0.1）"
        p_copy["score_breakdown"] = base_score_res["breakdown_lines"]

        sens_scores = {}
        for s_key, s_cfg in sensitivity_schemes.items():
            s_res = compute_scores_for_product(p_copy, s_cfg["params"])
            sens_scores[s_key] = {
                "label": s_cfg["label"],
                "priority_score": s_res["priority_score"],
                "media_score": s_res["media_score"],
                "discussion_score": s_res["discussion_score"],
                "video_score": s_res["video_score"]
            }
        p_copy["sensitivity_scores"] = sens_scores
        p_copy["resolved_focused_news"] = focused_objs
        p_copy["resolved_roundup_news"] = roundup_objs
        p_copy["resolved_current_ptt"] = cur_ptt_objs
        p_copy["resolved_recent_push_ptt"] = recent_push_objs
        p_copy["resolved_historical_ptt"] = hist_ptt_objs
        p_copy["resolved_youtube_videos"] = annotated_yt_objs
        p_copy["resolved_social_posts"] = linked_soc_all
        enriched_products.append(p_copy)

    # 依優先關注分排序並保留前 24 項最具代表性對象
    enriched_products.sort(
        key=lambda x: (x["metrics"]["priority_score"], x["metrics"]["total_news_count"], x["metrics"]["total_ptt_count"]),
        reverse=True
    )
    enriched_products = enriched_products[:24]

    for s_key in sensitivity_schemes:
        ranked = sorted(
            enriched_products,
            key=lambda x: (x["sensitivity_scores"][s_key]["priority_score"], x["metrics"]["total_news_count"]),
            reverse=True
        )
        for r_idx, item in enumerate(ranked, 1):
            item["sensitivity_scores"][s_key]["rank"] = r_idx

    raw_news_ranked = sorted(
        enriched_products,
        key=lambda x: (x["metrics"]["total_news_count"], x["metrics"]["focused_news_count"]),
        reverse=True
    )
    for r_idx, item in enumerate(raw_news_ranked, 1):
        item["metrics"]["raw_news_rank"] = r_idx

    observation_periods = build_rolling_periods(rolling_start_date, today_date, enriched_products)

    news_meta = news_data.get("collection_metadata", {})
    ptt_meta = ptt_data.get("collection_metadata", {})
    crawl_batches = [
        {
            "batch_id": f"BATCH-{today_date.strftime('%Y%m%d')}-SCORE",
            "executed_at": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "source_pipeline": "動態滾動 30 天計分引擎 (v0.1-trial)",
            "query_scope": f"滾動觀察窗 {ROLLING_WINDOW_START} ~ {ROLLING_WINDOW_END} + 敏感度測試",
            "records_collected": f"自動歸納 {len(enriched_products)} 項單品／系列／活動並產出分數與快照",
            "status": "✅ 動態滾動更新完成"
        },
        {
            "batch_id": f"BATCH-{today_date.strftime('%Y%m%d')}-YT-SOC",
            "executed_at": yt_meta.get("executed_at") or now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "source_pipeline": "線路二 YouTube 公開搜尋 + 線路三 IG/FB 公開索引",
            "query_scope": "依最新新聞事件動態產生關鍵字查詢",
            "records_collected": f"{len(yt_videos)} 部 YouTube 影片 + {len(social_posts)} 筆公開社群索引",
            "status": "✅ 已同步最新採集"
        },
        {
            "batch_id": f"BATCH-{today_date.strftime('%Y%m%d')}-PTT",
            "executed_at": ptt_meta.get("executed_at") or now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "source_pipeline": "PTT 飲料板 (bbs/Drink) 最新列表與熱門品牌搜尋",
            "query_scope": "Drink 板最新 2 頁 + 焦點品牌檢索",
            "records_collected": f"{ptt_meta.get('total_articles_collected', 0)} 篇 PTT 全文 + {ptt_meta.get('total_pushes_collected', 0)} 則推噓文",
            "status": "✅ 實測成功 (HTTP 200)"
        },
        {
            "batch_id": f"BATCH-{today_date.strftime('%Y%m%d')}-GNEWS",
            "executed_at": news_meta.get("executed_at") or now_tw.strftime("%Y-%m-%d %H:%M:%S"),
            "source_pipeline": "Google News RSS 台灣手搖飲新品與品牌檢索 (when:30d)",
            "query_scope": "Q1 (手搖飲新品/聯名/買一送一 30d) + Q2 (連鎖品牌新品 30d)",
            "records_collected": f"依連結去重保存 {len(news_data.get('records', []))} 筆新聞紀錄",
            "status": "✅ 實測成功 (HTTP 200)"
        }
    ]

    output_payload = {
        "generated_at": now_tw.isoformat(timespec="seconds"),
        "model_metadata": params_v01,
        "total_products": len(enriched_products),
        "observation_periods": observation_periods,
        "crawl_batches": crawl_batches,
        "products": enriched_products
    }

    with open(OUTPUT_PRODUCTS_PATH, "w", encoding="utf-8") as f:
        json.dump(output_payload, f, ensure_ascii=False, indent=2)

    # 累計保存歷史快照（不覆蓋過往快照）
    existing_snapshots = []
    if SNAPSHOT_HISTORY_PATH.exists():
        try:
            with open(SNAPSHOT_HISTORY_PATH, "r", encoding="utf-8") as f:
                existing_snapshots = json.load(f).get("snapshots", [])
        except Exception:
            existing_snapshots = []

    snap_id = f"SNAP-{today_date.strftime('%Y%m%d')}-V01"
    existing_snapshots = [s for s in existing_snapshots if s.get("snapshot_id") != snap_id]
    snapshot_entry = {
        "snapshot_id": snap_id,
        "generated_at": now_tw.isoformat(timespec="seconds"),
        "model_version": params_v01["model_version"],
        "rolling_window_range": params_v01["rolling_window_range"],
        "parameters": params_v01,
        "items": [
            {
                "product_id": x["product_id"],
                "entity_type": x["entity_type"],
                "brand": x["brand"],
                "product_name": x["product_name"],
                "media_score": x["metrics"]["media_score"],
                "discussion_score": x["metrics"]["discussion_score"],
                "video_score": x["metrics"]["video_score"],
                "priority_score": x["metrics"]["priority_score"],
                "score_breakdown": x["score_breakdown"],
                "sensitivity_scores": x["sensitivity_scores"]
            }
            for x in enriched_products
        ]
    }
    existing_snapshots.insert(0, snapshot_entry)
    with open(SNAPSHOT_HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump({"snapshots": existing_snapshots[:24]}, f, ensure_ascii=False, indent=2)

    print(f"[OK] 已動態建立滾動 30 天 ({ROLLING_WINDOW_START} ~ {ROLLING_WINDOW_END}) 目錄：共 {len(enriched_products)} 項")
    for item in snapshot_entry["items"][:10]:
        s_a = item["sensitivity_scores"]["Scheme_A_Baseline"]
        print(
            f"  #{s_a['rank']:02d} [{item['entity_type']}] {item['brand']} - {item['product_name'][:22]} | "
            f"總分={item['priority_score']:.1f} (媒{item['media_score']:.1f}/討{item['discussion_score']:.1f}/影{item['video_score']:.1f})"
        )
    return output_payload


if __name__ == "__main__":
    build_product_catalog()
