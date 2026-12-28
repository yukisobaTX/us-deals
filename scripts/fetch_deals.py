#!/usr/bin/env python3
"""お得情報の収集(AI なし・標準ライブラリのみ)。

RSS を取得 → 店・種類で分類 → public/data/deals.json に追記・整理する。
保存するのは見出し・リンク・掲載日・分類だけ(本文は保存しない)。

使い方:
  python3 scripts/fetch_deals.py              # 取得して保存
  python3 scripts/fetch_deals.py --dry-run    # 取得して件数だけ表示
  python3 scripts/fetch_deals.py --from-dir tests/fixtures   # ネットに出ずにファイルから読む(試験用)
"""
import argparse
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
OUT = ROOT / "public" / "data" / "deals.json"
UA = "us-deals-personal/1.0 (+personal RSS reader; github.com/yukisobaTX)"
KEEP_DAYS = 21          # これより古い記事は削除(コラボ・日付の先の催しはここまで残す)
SALE_LIFE_DAYS = 14     # 期限が読めないセール記事は掲載日から14日で消す(2026-10-27)
DEFAULT_LIFE_DAYS = 7   # 期限が読めない無料・BOGO は掲載日から7日で消す
LIMITED_LIFE_DAYS = 3   # 「先着1万名」「Hurry!」など数量限定は3日で消す
LIMITED_RE = re.compile(r"first [\d,]+|while supplies last|\bhurry\b|\brun!|just dropped|[\d,]{4,} available|limited quantit", re.I)


# ---------------- 取得 ----------------
def fetch(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url}: {last}")


def page_url(url, n):
    if n == 1:
        return url
    return url + ("&" if "?" in url else "?") + f"paged={n}"


IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)


def find_thumb(it_xml_get):
    """サムネイル画像の URL(画像そのものは保存しない)。"""
    for t in it_xml_get:
        if t and t.startswith("https://"):
            return t.strip()
    return None


# 要約済みの印(Gemini は毎時の収集、Claude は朝の定期実行 scripts/apply_summaries.py)
SUMMARIZED = ("gemini", "gemini-ev", "claude", "claude-ev")
DESC = {}   # id → 本文冒頭(この実行の間だけ。deals.json には書かない)


def desc_text(h):
    """RSS の description の冒頭(地元記事の要約にだけ使う。保存はしない)。"""
    t = re.sub(r"<[^>]+>", " ", html.unescape(h or ""))
    t = re.sub(r"\[Read More[^\]]*\]|The post .* appeared first on .*", "", t)
    return re.sub(r"\s+", " ", t).strip()[:400]


MONTH_NAMES = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}


def _md_to_iso(mon, day, year=None, today=None):
    today = today or dt.datetime.now(CT).date()
    mo = MONTH_NAMES.get(mon.lower())
    if not mo:
        return None
    y = int(year) if year else today.year + (1 if mo < today.month - 6 else 0)
    try:
        return dt.date(y, mo, int(day)).isoformat()
    except ValueError:
        return None


def parse_dbryan(text):
    """Destination Bryan(観光局)のイベント一覧(サーバー側で描画された HTML)。
    カードごとに 名前・リンク・カテゴリ・日付(次の開催日。期間なら開始〜終了)・画像。"""
    items = []
    for c in re.findall(r'<article id="id-\d+" class="card card--listing.*?</article>', text, re.S):
        href = re.search(r'href="(https://www\.destinationbryan\.com/events/[^"]+)"', c)
        name = re.search(r'data-dms-partner-name="([^"]*)"', c)
        if not href or not name:
            continue
        cat = re.search(r'data-dms-category-name="([^"]*)"', c)
        d = re.search(r'card__date-heading[^>]*>(.*?)</span>', c, re.S)
        dtext = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", d.group(1)))).strip() if d else ""
        dates = re.findall(r"([A-Z][a-z]+)\s+(\d{1,2})(?:,\s*(\d{4}))?", dtext)
        start = _md_to_iso(*dates[0]) if dates else None
        end = _md_to_iso(*dates[1]) if len(dates) > 1 else None
        rec = re.search(r"\|\s*(Every[^<|]{2,60})", re.sub(r"<[^>]+>", " ", c))
        img = re.search(r'data-srcset="(https://[^" ,]+)', c)
        items.append({"title": html.unescape(name.group(1)).strip(), "link": href.group(1), "date": "",
                      "cats": [html.unescape(cat.group(1))] if cat else [], "thumb": img.group(1).replace("&amp;", "&") if img else None,
                      "start": start, "end": end, "recurring": bool(rec)})
    return items


def parse_bryangov(text):
    """ブライアン市の催し(events.bryantx.gov の今月の一覧)。詳細ページの URL に日時と題名が入っている。"""
    items, seen = [], set()
    for m in re.finditer(r'href="(?:https://events\.bryantx\.gov)?(/default/Detail/(\d{4}-\d{2}-\d{2})-(\d{4})-([^"]+))"', text):
        path, day, hhmm, slug = m.groups()
        if path in seen:
            continue
        seen.add(path)
        title = re.sub(r"\bamp\b", "&", slug.replace("-", " "))
        title = re.sub(r"\bA ?&M\b|\bAampM\b", "A&M", title)
        items.append({"title": title, "link": "https://events.bryantx.gov" + path, "date": "", "cats": ["City of Bryan"],
                      "thumb": None, "start": day, "end": None, "time": None if hhmm == "0000" else f"{int(hhmm[:2])}:{hhmm[2:]}"})
    return items


HTML_PARSERS = {"dbryan": parse_dbryan, "bryangov": parse_bryangov}

# ---------------- お出かけ先の分類(カレッジステーション周辺) ----------------
# A&M のスポーツ(試合・ゲームデー・Midnight Yell など)は不要(本人指定 10/26)
AGGIE_SPORTS_RE = re.compile(
    r"(?:aggie|aggies|texas a&m|texas a ?& ?m|\btamu\b|a&m)\b.*?(?:football|basketball|baseball|softball|volleyball|soccer|"
    r"golf|tennis|track|swim|equestrian|\bvs\.?\b|game\b|gameday|tailgate|yell)|"
    r"(?:\bvs\.?\b|game ?day|gameday on main|tailgate|midnight yell|kyle field|reed arena|blue bell park|davis diamond|"
    r"ellis field|olsen field).*?(?:aggie|a&m|texas a)|gameday|midnight yell|kyle field|tailgate", re.I)
# 大人向けの夜の店の定例(バーのオープンマイク・カラオケ等)と、市の会議・高齢者向けは外す
ADULT_NIGHT_RE = re.compile(
    r"\bbar\b|bar and grill|\bpub\b|saloon|happy hour|mixology|singo|man cave|open mic|karaoke|trivia|bingo|"
    r"wine tasting|beer|brew(?:ery|ing)?\b|cocktail|21\+|comedy night|drag\b", re.I)
MEETING_RE = re.compile(r"commission|council|meeting|board of|\bboard\b|hearing|senior social|walk with a doc|ribbon cutting", re.I)
# ニュース(病院・訴訟・行政)はお出かけ先ではない(例:「Children's Hospital」で子供向けと誤判定、10/27)
NEWS_NG_RE = re.compile(r"hospital|clinic|lawsuit|settlement|attorney general|\bAG'?s?\b|arrest|court\b", re.I)
OUTING_KINDS = [
    ("公園・屋外", re.compile(r"\bparks?\b|lake walk|lake\b|trail|nature|garden|outdoor|pumpkin patch|corn maze|hayride|farm|"
                              r"picnic|splash|playground|fishing|camp ?out|star party|astronomy|hike|bike", re.I)),
    ("動物", re.compile(r"\bzoo\b|safari|animal|petting|pony|horse|rodeo|livestock|aquarium|wildlife|reptile|"
                         r"giraffe|bird|butterfl|dog\b|puppy|\bcat\b", re.I)),
    ("エンタメ", re.compile(r"concert|music|festival|\bfest\b|movie|film|theat(?:er|re)|show\b|circus|magic|carnival|fair\b|"
                            r"parade|fireworks|lights?\b|museum|exhibit|art\b|market|first friday|car show|cruise|"
                            r"trunk|trick|halloween|christmas|santa|holiday|tree lighting|easter|egg hunt|ghost walk", re.I)),
    ("スポーツ", re.compile(r"\brun\b|5k|10k|marathon|race\b|bombers|baseball|soccer|hockey|skate|bowling|golf|"
                             r"climb|trampoline|swim|fitness|yoga|sports?\b|tournament|games?\b", re.I)),
    ("子供向け", re.compile(r"\bkids?\b|children|child\b|famil(?:y|ies)|story ?time|toddler|teen|youth|lego|craft|"
                            r"science|stem\b|puppet|book sale", re.I)),
]


def outing_kinds(title, cats=()):
    text = title + " | " + " | ".join(cats)
    kinds = [k for k, rx in OUTING_KINDS if rx.search(text)]
    if any(c.lower() in ("family-friendly", "fairs & festivals", "outdoors", "lake walk", "holiday events",
                         "rodeos & ag events", "market", "sports") for c in cats) and not kinds:
        kinds = ["エンタメ"]
    return kinds


def outing_ng(title, cats=()):
    """お出かけ先として載せないもの(A&M のスポーツ・夜の店・会議)。"""
    if any(c.lower() in ("aggie sports", "nightlife") for c in cats):
        return True
    return bool(AGGIE_SPORTS_RE.search(title) or ADULT_NIGHT_RE.search(title) or MEETING_RE.search(title)
                or NEWS_NG_RE.search(title))


def parse_rss(text):
    """RSS 2.0 を読む。壊れた XML でも <item> 単位で拾えるだけ拾う。"""
    items = []
    try:
        root = ET.fromstring(text)
        nodes = root.iter("item")
        ns_media = "{http://search.yahoo.com/mrss/}"
        ns_content = "{http://purl.org/rss/1.0/modules/content/}encoded"
        for it in nodes:
            html_parts = (it.findtext(ns_content) or "") + (it.findtext("description") or "")
            m = IMG_RE.search(html_parts)
            mt = it.find(ns_media + "thumbnail") if it.find(ns_media + "thumbnail") is not None else it.find(ns_media + "content")
            items.append({
                "title": (it.findtext("title") or "").strip(),
                "link": (it.findtext("link") or "").strip(),
                "date": (it.findtext("pubDate") or "").strip(),
                "cats": [(c.text or "").strip() for c in it.findall("category") if c.text],
                "desc": desc_text(it.findtext("description") or ""),
                "thumb": find_thumb([(it.findtext("thumbnail-image") or "").strip(),
                                     mt.get("url") if mt is not None else None,
                                     m.group(1) if m else None]),
            })
        if not items:   # Atom(<entry>)。Sporked は robots.txt で Atom だけ許可
            A = "{http://www.w3.org/2005/Atom}"
            for it in root.iter(A + "entry"):
                lk = next((l.get("href") for l in it.findall(A + "link") if l.get("rel") in (None, "alternate")), "")
                summ = it.findtext(A + "summary") or it.findtext(A + "content") or ""
                m = IMG_RE.search(summ)
                items.append({
                    "title": (it.findtext(A + "title") or "").strip(), "link": (lk or "").strip(),
                    "date": (it.findtext(A + "published") or it.findtext(A + "updated") or "").strip(),
                    "cats": [c.get("term") for c in it.findall(A + "category") if c.get("term")],
                    "desc": desc_text(summ), "thumb": find_thumb([m.group(1) if m else None]),
                })
        return items
    except ET.ParseError:
        pass
    for block in re.findall(r"<item\b.*?</item>", text, flags=re.S):
        def tag(name):
            m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, flags=re.S)
            return m.group(1) if m else ""
        def unc(s):
            return re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", s.strip(), flags=re.S)
        items.append({
            "title": unc(tag("title")),
            "link": unc(tag("link")),
            "date": unc(tag("pubDate")),
            "cats": [unc(c) for c in re.findall(r"<category[^>]*>(.*?)</category>", block, flags=re.S)],
            "desc": desc_text(unc(tag("description"))),
            "thumb": find_thumb([unc(tag("thumbnail-image")),
                                 (IMG_RE.search(html.unescape(block)) or [None, None])[1]]),
        })
    return items


# ---------------- 分類 ----------------
def kw_regex(words):
    parts = []
    for w in words:
        e = re.escape(w).replace(r"\'", "'").replace("'", "['’]")   # 見出しの ’(曲がった引用符)にも当てる
        parts.append(rf"(?<![A-Za-z0-9]){e}(?![A-Za-z0-9])")
    return re.compile("|".join(parts), re.I)


def build_matchers(stores_cfg):
    stores = []
    for cat in stores_cfg["categories"]:
        for s in cat["stores"]:
            stores.append((cat["id"], s["name"], kw_regex(s["keywords"])))
    types = [(t["id"], kw_regex(t["keywords"])) for t in stores_cfg["types"] if t["id"] != "free"]
    food = [w for cat in stores_cfg["categories"] if cat["id"] == "food" for s in cat["stores"] for w in s["keywords"]]
    FOOD_STORE[:] = [kw_regex(food)] if food else []
    other = [w for cat in stores_cfg["categories"] if cat["id"] != "food" for s in cat["stores"] for w in s["keywords"]]
    SHOP_STORE[:] = [kw_regex(other)] if other else []
    GROCERY_STORE[:] = [s["name"] for cat in stores_cfg["categories"] if cat["id"] == "grocery" for s in cat["stores"]]
    EVENTS[:] = [(e["id"], kw_regex(e["keywords"])) for e in stores_cfg.get("events", [])]
    build_collab(stores_cfg)
    return stores, types


EVENTS = []
FOOD_STORE = []   # レストラン・カフェの店名(BOGO を「もらえる」扱いにするかの判定)
SHOP_STORE = []   # スーパー・雑貨・通販の店名(ここでの BOGO は通常のセール扱い)
# 大型セールの「日程発表・開始・チラシ公開」記事(即時通知の対象)
EVENT_NEWS_RE = re.compile(
    r"announc|dates?\b|starts?|kicks? off|is (?:now )?live|now live|early access|ad scan|ad leak|leaked|"
    r"\bad\b.*(?:released|is here|out)|preview|sneak peek|begins?|coming|countdown|when is", re.I)


def event_of(title):
    for eid, rx in EVENTS:
        if rx.search(title):
            return eid
    return None


FREE_RE = re.compile(r"(?<![A-Za-z])FREE(?![A-Za-z])(?!\s+(shipping|same[- ]day|pickup|delivery|returns?|trial|w/|with\b|people\b))", re.I)
ENDED_RE = re.compile(r"has ended|offer ended|expired", re.I)
FREE_CAT_RE = re.compile(r"freebie", re.I)
PCT_RE = re.compile(r"(\d{2})\s*%\s*off", re.I)
PRICE_RE = re.compile(r"\$(\d+(?:\.\d{1,2})?)")
REG_RE = re.compile(r"\(\s*reg\.?\s*\$(\d+(?:\.\d{1,2})?)", re.I)
REGION_RE = re.compile(r"^\s*\[([^\]]+)\]")
TODAY_RE = re.compile(r"today only|1[- ]day only|ends tonight|today \(\d|\btoday\b|\btonight\b", re.I)
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
# 「October 23 – October 25」「Oct 23-25」→ 終わりの日。「on October 26th」「on 10/25」→ その日
RANGE_RE = re.compile(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\s*[–—-]\s*(?:" + _MON + r"\s+)?(\d{1,2})\b", re.I)
UNTIL_MON_RE = re.compile(r"(?:thru|through|until|ends?|valid (?:thru|through))\s+" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)
HOLIDAY_RE = {"halloween": (10, 31), "veterans day": (11, 11)}   # 当日に配る無料が多い祝日は、その日を期限に
ON_RE = re.compile(r"\bon\s+(?:" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b|(\d{1,2})/(\d{1,2})\b)", re.I)
NUM_RANGE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})\s*[–—-]\s*(\d{1,2})/(\d{1,2})\b")   # (10/21 – 11/3) → 11/3
UNTIL_RE = re.compile(r"(?:thru|through|until|ends?|by|valid (?:thru|through)?)\s+(\d{1,2})/(\d{1,2})", re.I)


# ---------------- 地域(カレッジステーション・ヒューストン) ----------------
# 見出しに地名があれば地域の印を付ける(どの情報源でも)。地元の情報源(region 付き)はその地域。
REGION_KW = [
    ("College Station", re.compile(r"College Station|Bryan[- /]College Station|\bBCS\b|Brazos (?:Valley|County)|Aggieland|"
                                   r"Downtown Bryan|City of Bryan|Bryan,? (?:TX|Texas)|Navasota", re.I)),
    ("Houston", re.compile(r"Houston|\bKaty\b|Sugar Land|The Woodlands|Pearland|Galveston|Kemah|Cypress,? TX|"
                           r"\bConroe\b|Clear Lake|Baytown|League City|Friendswood|Tomball", re.I)),
]
# 地元ニュース局(WTAW など)は事件・スポーツが多いので、催し・無料・お得の見出しだけ拾う
LOCAL_EVENT_RE = re.compile(
    r"\bfree\b|festival|\bfair\b|parade|farmers'? market|market days|trunk[- ]or[- ]treat|halloween|"
    r"christmas|holiday|lights|tree lighting|fireworks|celebrat|giveaway|give away|giving away|grand opening|"
    r"open house|family|kids?\b|children|story ?time|library|concert|movie night|movies? in the park|"
    r"things to do|this weekend|events?\b|food drive|food truck|shred|recycl|hazardous|clean ?up|"
    r"museum|zoo|\bparks?\b|discount|deal", re.I)
LOCAL_NG_RE = re.compile(
    r"arrest|indict|charged|shoot|stabb|murder|kill|dead|death|dies|crash|police|sheriff|jail|theft|robbery|"
    r"assault|lawsuit|court|election|vote|voting|candidate|council|commission|\bbond\b|tax rate|"
    r"football|basketball|baseball|softball|volleyball|soccer|golf|equestrian|swim|track|tennis|\bSEC\b|"
    r"what we.re reading|writing contest|podcast|ribbon cutting|card sign-up|stream(?:ing)?\b|channel", re.I)


# 家族・子供向け(家族のお出かけ案)。地域の印がある記事だけに付ける
FAMILY_RE = re.compile(
    r"\bkids?\b|kid-friendly|children|child\b|famil(?:y|ies)|toddler|\bteens?\b|youth|story ?time|"
    r"trunk[- ]or[- ]tre|trick[- ]or[- ]treat|pumpkin|petting|\bzoo\b|aquarium|museum|santa|playground|splash pad|"
    r"\bcamps?\b|puppet|crafts?\b|lego|science|\bSTEM\b|book sale|hometown heroes|big rigs|touch[- ]a[- ]truck|"
    r"holiday lights|light show|parade|festival|\bfair\b|carnival|hayride|corn maze|farm", re.I)


def region_of(title):
    for name, rx in REGION_KW:
        if rx.search(title):
            return name
    return None


def classify(title, cats, stores, types, skip_regions):
    text = title + " | " + " | ".join(cats)
    # 地域限定(Doctor of Credit の [MA, NH] など)で、テキサス・全国でないものは除外
    m = REGION_RE.match(title)
    if m and not any(r.lower() in m.group(1).lower() for r in skip_regions):
        return None
    hit_stores, hit_cats = [], []
    for cid, name, rx in stores:
        if rx.search(text):
            if name not in hit_stores:
                hit_stores.append(name)
            if cid not in hit_cats:
                hit_cats.append(cid)
    tset = []
    if FREE_RE.search(title) or any(FREE_CAT_RE.search(c) for c in cats):
        tset.append("free")
    for tid, rx in types:
        if rx.search(title):
            tset.append(tid)
    pct = None
    m = PCT_RE.search(title)
    if m:
        pct = int(m.group(1))
    reg = REG_RE.search(title)
    prices = [float(p) for p in PRICE_RE.findall(title)]
    price = None
    if reg and prices:
        regv = float(reg.group(1))
        cand = [p for p in prices if p < regv]
        if cand:
            price = min(cand)
            calc = round((1 - price / regv) * 100)
            pct = max(pct or 0, calc)
    if len(hit_stores) > 1 and "レストラン全般" in hit_stores:
        hit_stores.remove("レストラン全般")
    if ENDED_RE.search(title):
        return None
    ev = event_of(title)
    if not hit_stores and "free" not in tset and not ev:
        return None   # 対象の店でも無料でも大型セールでもないものは載せない
    if not hit_cats:
        hit_cats = ["other"]
    if not tset:
        tset.append("sale")
    return {"stores": hit_stores, "cats": hit_cats, "types": tset, "pct": pct, "price": price,
            "event": ev, "eventNews": bool(ev and EVENT_NEWS_RE.search(title))}


# ---------------- 無料でもらえるもの(ギフト・店頭配布) ----------------
GIFT_FREE_RE = re.compile(r"(?<![A-Za-z-])FREE(?![A-Za-z-])", re.I)
# 「無料」でも、もらえる物ではないもの(送料・受け取り・アプリ・〜フリー製品 など)
NOT_GIFT_RE = re.compile(
    r"free\s+(?:[\w'’-]+\s+){0,2}(?:shipping|delivery|pickup|returns?)\b"
    r"|free\s+\w+\s+app\b|better than free|free or cheap|print this free"
    r"|bogo\s+\d+\s*%|buy\s*(?:1|one),?\s*get\s*(?:1|one)\s*\d+\s*%"   # BOGO 50% Off は無料ではない
    r"|\bwin\b|enter now|sweepstakes|giveaway entry|instant win"
    r"|try (?:out )?.*for free|free trial|membership"
    r"|after (?:cash ?back|fetch|ibotta|rebate|walmart cash|.*rebate)|ibotta|fetch rewards|rebate"
    r"|for (?:veterans|military|active service|teachers|nurses|healthcare|first responders)"
    r"|veterans day"
    r"|\d+\s+free\s+months?|free\s+months?|audiobooks?|e-?books?|kindle|my new book|bonuses|earn free|ways to (?:earn|get)"
    r"|free printables?|free (?:download|webinar|course|class online)", re.I)
STORE_RE = re.compile(
    r"\bevent\b|workshop|in[- ]store|today\b|this weekend|tonight|get there early|first [\d,]+"
    r"|@ ?\d|\b\d{1,2}(?::\d\d)? ?(?:am|pm)\b|\bon \d{1,2}/\d{1,2}|\bon (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d"
    r"|photos? with santa|haircut|while supplies last|plushie|\bat (?:target|lowe'?s|home depot|walmart|macy'?s|petco|petsmart|tractor supply|bass pro|barnes|kroger|h-e-b|heb)\b",
    re.I)
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def event_date(title, posted):
    """見出しから「いつもらえるか」を読む(開始日)。読めなければ None。"""
    ct = posted.astimezone(CT).date()
    if re.search(r"\btoday\b|tonight|today only", title, re.I):
        return ct.isoformat()
    if re.search(r"this weekend", title, re.I):
        return (ct + dt.timedelta(days=max(0, 5 - ct.weekday()))).isoformat()
    m = re.search(r"(\d{1,2})/(\d{1,2})", title)
    mo = d = None
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2})(?:st|nd|rd|th)?\b", title, re.I)
        if m:
            mo, d = MONTHS[m.group(1).lower()], int(m.group(2))
    if not mo:
        return None
    y = ct.year + (1 if mo < ct.month - 6 else 0)
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def local_date(title, posted):
    """地元の催しの日付:見出しの日付(10/30・Nov. 6)→ 曜日(Friday's など、掲載日以降の最初のその曜日)。"""
    d = event_date(title, posted)
    if d:
        return d
    m = re.search(r"\b(" + "|".join(WEEKDAYS) + r")(?:'s|’s)?\b", title, re.I)
    if m:
        ct = posted.astimezone(CT).date()
        wd = WEEKDAYS.index(m.group(1).lower())
        return (ct + dt.timedelta(days=(wd - ct.weekday()) % 7)).isoformat()
    return None


ROUNDUP_RE = re.compile(r"\bfreebies\b", re.I)   # 「Restaurant Deals & Freebies」などのまとめ記事
# 1つ買うと1つ無料(BOGO)。レストラン・カフェの飲食物だけを「もらえる」扱いにする(スーパーの BOGO は対象外)
BOGO_RE = re.compile(
    r"\bbogo\b|\bb1g1\b|buy\s*(?:1|one|a|any)\b.{0,40}?\bget\s*(?:1|one|a|another|second|2nd)\b.{0,30}?\bfree\b"
    r"|\b2[- ]for[- ]1\b|\btwo[- ]for[- ]one\b|free\s+(?:second|2nd)\b", re.I)
FOOD_WORD_RE = re.compile(
    r"coffee|latte|espresso|frappuccino|refresher|cold brew|\bdrinks?\b|\btea\b|boba|smoothie|lemonade|shake"
    r"|donuts?|doughnuts?|kolaches?|cookies?|cupcakes?|bagels?|pastr(?:y|ies)|croissants?|cinnamon rolls?|pretzels?"
    r"|burgers?|pizzas?|tacos?|burritos?|sandwich(?:es)?|subs?\b|footlongs?|wings|nuggets|fries|entr[eé]es?|meals?|bowls?"
    r"|ice cream|frosty|blizzard|custard|sundae", re.I)
# 「無料」の言い換え
FREE_ALT_RE = re.compile(r"on the house|complimentary|\bon us\b", re.I)


def is_food(title):
    """レストラン・カフェの飲食物か。スーパー・雑貨の店名だけがある見出しは除く。"""
    if any(rx.search(title) for rx in FOOD_STORE):
        return True
    if any(rx.search(title) for rx in SHOP_STORE):
        return False
    return bool(FOOD_WORD_RE.search(title))


# ---------------- キャラコラボ(2026-10-27 本人指定) ----------------
COLLAB = {"core": [], "broad": []}   # [(日本語名, 正規表現)]
# 「コラボ」を示す語(グッズ・飲食どちらでも)
COLLAB_WORD_RE = re.compile(
    r"collab|collaboration|\s[x×]\s|teams? up|partner(?:ship|s with)|crossover|limited[- ]edition|"
    r"exclusive|themed|inspired|capsule|\bdrop\b|\bedition\b|\blaunch|\bunveil|\bdebut|\breturns?\b|\bcollection\b", re.I)
# 飲食のコラボ(キッズミールのおもちゃ、限定カップ・バケツ、限定メニュー・お菓子)
COLLAB_FOOD_RE = re.compile(
    r"happy meal|kids'? meal|boo buckets?|popcorn buckets?|\bmenu\b|\bmeal\b|\bdrinks?\b|frapp|latte|sundae|"
    r"donuts?|doughnuts?|pizza|burger|fries|shake|cereal|oreo|cookies?|candy|snacks?|ice cream|cups?\b", re.I)
# グッズのコラボ(ボトル・タンブラー・ぬいぐるみ・コスメ・服など)
COLLAB_GOODS_RE = re.compile(
    r"tumblers?|bottles?|\bcups?\b|\bmugs?\b|drinkware|stanley|owala|yeti|hydro ?flask|simple modern|"
    r"plush|backpacks?|crocs|sneakers|shoes|makeup|cosmetics|lip|nail|apparel|pajamas|merch", re.I)
# 拾わないもの:LEGO などのライセンス玩具の値下げ、カードの箱、抽選・懸賞、ソニック(ドライブイン)
COLLAB_NG_RE = re.compile(r"\blego\b|\breplac(?:e|es|ed|ing)\b|sweepstakes|\bdrawing\b|enter to win|\bwin\b|giveaway", re.I)
# カード商品(ポケカの箱など)の値下げは拾わない。ただし飲食店のコラボ(ハッピーセットのカードなど)は拾う
CARD_RE = re.compile(r"trainer box|booster|\btcg\b|trading cards?|\bcards?\b|\bpacks?\b|\bbinder|\bsleeves", re.I)


def build_collab(stores_cfg):
    cfg = stores_cfg.get("collab") or {}
    for tier in ("core", "broad"):
        COLLAB[tier] = [(name, kw_regex(words)) for name, words in (cfg.get(tier) or {}).items()]


def collab_info(title):
    """キャラコラボの記事なら {"chars": [日本語名], "kind": "food"|"goods"}。
    core(ポケモン・サンリオなど)はキャラ名+(飲食・グッズ・コラボの語)、
    broad(ディズニー・マーベルなど広い IP)は飲食店・キッズミール・明示のコラボ語・ボトル類のときだけ。"""
    if COLLAB_NG_RE.search(title):
        return None
    core = [n for n, rx in COLLAB["core"] if rx.search(title)]
    broad = [n for n, rx in COLLAB["broad"] if rx.search(title)]
    if not core and not broad:
        return None
    food_store = any(rx.search(title) for rx in FOOD_STORE)
    if CARD_RE.search(title) and not food_store and not re.search(r"happy meal|kids'? meal", title, re.I):
        return None
    food = food_store or bool(COLLAB_FOOD_RE.search(title))
    goods = bool(COLLAB_GOODS_RE.search(title))
    word = bool(COLLAB_WORD_RE.search(title))
    strong = bool(re.search(r"collab|collaboration|\s[x×]\s|teams? up|crossover|happy meal|kids'? meal|boo bucket|popcorn bucket", title, re.I))
    ok = (core and (food or goods or word)) or (broad and (food_store or strong or COLLAB_GOODS_RE.search(title) and re.search(r"tumbler|bottle|cup|mug|stanley|owala", title, re.I)))
    if not ok:
        return None
    return {"chars": (core + broad)[:3], "kind": "food" if (food_store or (food and not goods)) else "goods"}


COLLABS = ROOT / "public" / "data" / "collabs.json"
US_RE = re.compile(r"\bU\.?S\.?\b|\bUSA\b|America|North America|United States", re.I)


def update_collab_calendar(items, now, path=None):
    """キャラコラボ(飲食店)の記事で、見出しに開始日があるものを collabs.json の予定に足す。
    手で入れた予定(auto なし)と同じ店・キャラ・開始日±21日なら、新しい日付で上書きせず「報道」として出典だけ足す。
    終わった予定は自動で消す:終了日 + 3日。終了日が不明なら、自動は開始日 + 14日、手入力は開始日 + 42日
    (12/28:手入力の「開催中・終了日未定」が2週間で消えていたため)。"""
    path = Path(path or COLLABS)
    cal = json.loads(path.read_text()) if path.exists() else {"collabs": []}
    today = now.astimezone(CT).date()
    rows = cal.get("collabs", [])
    for x in items:
        c = x.get("collab")
        if not c or x.get("dup") or c.get("kind") != "food":
            continue
        start = event_date(x["title"], parse_date_iso(x["posted"]))
        store = next((s for s in x.get("stores", []) if s != "レストラン全般"), "")
        if not start or not store or start < today.isoformat():
            continue
        char = c["chars"][0]
        near = [e for e in rows if e.get("store") == store and char in e.get("chars", [])
                and abs((dt.date.fromisoformat(e["start"]) - dt.date.fromisoformat(start)).days) <= 21]
        src = {"name": x["source"], "url": x["link"], "date": start}
        if near:
            e = near[0]
            if all(s.get("url") != x["link"] for s in e.setdefault("sources", [])):
                e["sources"].append(src)
            if e.get("auto"):
                e["start"] = min(e["start"], start)
            continue
        rows.append({"id": f"{store}-{char}-{start}", "store": store, "chars": c["chars"], "kind": "food",
                     "title": x["title"], "itemId": x["id"], "start": start, "end": None,
                     "status": "報道", "sources": [src], "auto": True,
                     "firstSeen": now.isoformat(timespec="minutes").replace("+00:00", "Z")})

    def alive(e):
        last = dt.date.fromisoformat(e.get("end") or e["start"])
        return last + dt.timedelta(days=(3 if e.get("end") else 14 if e.get("auto") else 42)) >= today
    cal["collabs"] = sorted([e for e in rows if alive(e)], key=lambda e: e["start"])
    cal["updated"] = now.isoformat(timespec="minutes").replace("+00:00", "Z")
    path.write_text(json.dumps(cal, ensure_ascii=False, indent=1) + "\n")


def freebie_info(title, posted):
    """無料でもらえるものなら {"kind": "store"|"coupon", "when": 日付} を返す。"""
    if NOT_GIFT_RE.search(title) or ENDED_RE.search(title):
        return None
    if BOGO_RE.search(title):
        if not is_food(title):
            return None   # 飲食以外の BOGO(スーパー・雑貨)は通常のセール扱い
        kind = "store" if STORE_RE.search(title) else "coupon"
        return {"kind": kind, "when": event_date(title, posted), "bogo": True}
    if FREE_ALT_RE.search(title) and is_food(title):
        kind = "store" if STORE_RE.search(title) else "coupon"
        return {"kind": kind, "when": event_date(title, posted)}
    if not GIFT_FREE_RE.search(title):
        if ROUNDUP_RE.search(title):
            return {"kind": "coupon", "when": event_date(title, posted), "roundup": True}
        return None
    kind = "store" if STORE_RE.search(title) else "coupon"
    return {"kind": kind, "when": event_date(title, posted)}


# ---------------- 💳 ギフトカードをお得に買う(2026-11-01 本人指定:特にスーパー・Kroger など) ----------------
GC_WORD_RE = re.compile(r"gift\s?cards?|e-?gift\s?cards?|\bGCs?\b", re.I)
# 「ギフトカードを買うこと」自体が得になる型だけ拾う(商品を買うとギフトカードが付く・懸賞・アンケートは除く)
GC_DEAL_RE = re.compile(
    r"fuel points?|fuel rewards?"                                            # Kroger の 4倍燃料ポイント
    r"|\$\d+(?:\.\d\d)?\s+(?:[\w&'’.-]+\s+){0,4}e?-?gift\s?cards?\s+(?:for|only)\s+\$"   # $120 Amtrak eGiftcards For $99.99
    r"|gift\s?cards?\s+(?:for\s+)?only\s+\$|gift\s?cards?\s+for\s+\$\d"     # $100 PetSmart Gift Card For Only $85
    r"|\d{1,2}\s*%\s*off\s+(?:[\w&'’-]+\s+){0,3}gift\s?cards?|gift\s?cards?\s+\d{1,2}\s*%\s*off"   # 20% Off Gift Cards
    r"|\$\d+\s+off\s+\$\d+\s+(?:[\w&'’-]+\s+){0,3}gift\s?cards?"             # $20 Off $100 On Selected Giftcards
    r"|(?:purchase|activation)\s+fees?\s+(?:waived|free)|fee[- ]free|no (?:purchase |activation )?fees?"   # 購入手数料なし
    r"|(?:buy|purchas\w*|when you buy)\s+\$\d+\s+(?:in\s+)?(?:[\w&'’/,.-]+\s+){0,6}gift\s?cards?"   # $100 分買うと $20 の HEB カード
    r"|with\s+\$\d+\s+(?:select(?:ed)?\s+)?(?:[\w&'’/-]+\s+){0,3}gift\s?cards?\s+purchase"
    r"|savings on gift cards|discounted gift\s?cards?|gift\s?card (?:deals?|hack|sale)|extrabucks", re.I)
GC_NG_RE = re.compile(r"\bwin\b|giveaway|sweepstakes|enter to|opinions?|survey|lifepoints|earn free gift"
                      r"|\blimits?\s+(?:select|gift|purchases?)|stops? allowing|no longer|draining|scam|fraud", re.I)


def giftcard_info(title, stores):
    """ギフトカードを安く・ポイント付きで買える記事なら {"grocery": スーパーか} を返す。"""
    if "Sam's Club" in stores:
        return None   # Sam's Club のギフトカード情報は不要(2026-11-01 本人指定)
    if not GC_WORD_RE.search(title) or not GC_DEAL_RE.search(title) or GC_NG_RE.search(title) or ENDED_RE.search(title):
        return None
    return {"grocery": any(s in GROCERY_STORE for s in stores)}


GROCERY_STORE = []   # スーパーの店名(ギフトカード欄でスーパーを先に出す)


def parse_date(s):
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except Exception:  # noqa: BLE001
        pass
    try:   # Atom の ISO 形式(2026-10-27T12:00:00-05:00)
        d = dt.datetime.fromisoformat((s or "").strip().replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)
    except ValueError:
        return None


def guess_expiry(title, posted, strict=False):
    """見出しから期限を推定する。読めなければ None(画面では掲載日+7日を目安にする)。"""
    ct = posted.astimezone(CT)
    if TODAY_RE.search(title):
        return ct.date().isoformat()
    mo = d = None
    m = UNTIL_RE.search(title)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
    elif (m := NUM_RANGE_RE.search(title)):
        mo, d = int(m.group(3)), int(m.group(4))
    elif (m := UNTIL_MON_RE.search(title)):
        mo, d = MONTHS[m.group(1).lower()[:3]], int(m.group(2))
    elif strict:
        pass   # コラボは「on Nov 10」が開始日のことが多いので、終わりが書いてあるものだけ
    elif (m := RANGE_RE.search(title)):
        mo, d = MONTHS[(m.group(3) or m.group(1)).lower()[:3]], int(m.group(4))
    elif (m := ON_RE.search(title)):
        if m.group(1):
            mo, d = MONTHS[m.group(1).lower()[:3]], int(m.group(2))
        else:
            mo, d = int(m.group(3)), int(m.group(4))
    if not mo:
        low = title.lower()
        hit = next((v for k, v in HOLIDAY_RE.items() if k in low), None)
        if not hit or strict:
            return None
        mo, d = hit
    y = ct.year + (1 if mo < ct.month - 6 else 0)
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# 「For Tuesday!」「T-Mobile Tuesdays」など曜日だけの無料(2026-10-28 本人指摘)。Black Friday などの行事名は除く
WEEKDAY_RE = re.compile(r"(?<!black )(?<!cyber )(?<!giving )(?<!business )(?<!good )\b(" + "|".join(WEEKDAYS) + r")s?\b", re.I)
SUM_DATE_RE = re.compile(r"(?:(\d{4})[-/])?(\d{1,2})[/-](\d{1,2})")


def _ymd(y, mo, d, posted):
    ct = posted.astimezone(CT)
    y = int(y) if y else ct.year + (1 if mo < ct.month - 6 else 0)
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def sum_expiry(when, posted):
    """日本語要約の日時(sum.when)から期限を読む。「10/24」「10/31(土)まで」「〜11/2」「10/30〜11/2」→ 最後の日付。
    「11/1〜」(開始だけ)・「毎週〜」・「11月」などは読まない(None)。"""
    if not when or "毎週" in when:
        return None
    ds = list(SUM_DATE_RE.finditer(when))
    if not ds:
        return None
    last = ds[-1]
    if re.match(r"\s*(?:\([^)]*\))?\s*(?:[〜~]|から)", when[last.end():]):
        return None   # 「11/1〜」「11/1から」=開始日だけ
    return _ymd(last.group(1), int(last.group(2)), int(last.group(3)), posted)


def last_day_expiry(title, posted):
    """「Last Day to …」=掲載日が最終日(12/28)"""
    return posted.astimezone(CT).date().isoformat() if re.match(r"\W*(?:hurry\W+)?last day (?:to|for)\b", title, re.I) else None


def weekday_expiry(title, posted):
    """見出しの曜日 → 掲載日以降で最初のその曜日(当日を含む)"""
    m = WEEKDAY_RE.search(title)
    if not m:
        return None
    ct = posted.astimezone(CT).date()
    wd = WEEKDAYS.index(m.group(1).lower())
    return (ct + dt.timedelta(days=(wd - ct.weekday()) % 7)).isoformat()


def life_days(x):
    """期限が読めない記事を掲載日から何日残すか(2026-10-27:古い無料情報が残る問題の対策)"""
    if x.get("collab"):
        return KEEP_DAYS
    if x.get("freebie") or "free" in x.get("types", []) or "bogo" in x.get("types", []):
        return LIMITED_LIFE_DAYS if LIMITED_RE.search(x["title"]) else DEFAULT_LIFE_DAYS
    return SALE_LIFE_DAYS


# ---------------- 本体 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from-dir", help="feed id ごとの XML(<id>.xml)を読む。試験用")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--no-translate", action="store_true", help="日本語化しない(試験用)")
    a = ap.parse_args()

    sources = json.loads((CONFIG / "sources.json").read_text())
    stores_cfg = json.loads((CONFIG / "stores.json").read_text())
    stores, types = build_matchers(stores_cfg)
    out = Path(a.out)
    db = json.loads(out.read_text()) if out.exists() else {"items": []}
    by_id = {x["id"]: x for x in db.get("items", [])}
    now = dt.datetime.now(dt.timezone.utc)
    errors, stats = [], {}

    for f in sources["feeds"]:
        raw_items = []
        parser = HTML_PARSERS.get(f.get("html")) or parse_rss
        # 間隔:everyHours を付けた情報源(イベント一覧の HTML など)は、その時間ごとにだけ取りに行く
        if not a.from_dir and f.get("everyHours") and now.astimezone(CT).hour % f["everyHours"] != 0 \
                and any(x.get("source") == f["name"] for x in by_id.values()):
            stats[f["id"]] = {"skipped": f"{f['everyHours']}時間ごと"}
            continue
        for n in range(1, f.get("pages", 1) + 1):
            try:
                if a.from_dir:
                    p = Path(a.from_dir) / f"{f['id']}.{'html' if f.get('html') else 'xml'}"
                    text = p.read_text() if (n == 1 and p.exists()) else ""
                else:
                    url = f["url"] if n == 1 else (f["url"] + ("&" if "?" in f["url"] else "?") + f"page={n}"
                                                   if f.get("html") else page_url(f["url"], n))
                    text = fetch(url)
                    time.sleep(f.get("delay", 2))   # 相手に負担をかけない(robots.txt の Crawl-delay に合わせる)
            except Exception as e:  # noqa: BLE001
                if n == 1:
                    errors.append(f"{f['name']}: {e}")
                break
            got = parser(text) if text else []
            if not got:
                break
            raw_items += got
        added = 0
        excl = {c.lower() for c in f.get("excludeCategories", [])}
        for it in raw_items:
            title = html.unescape(re.sub(r"<[^>]+>", "", it["title"])).strip()
            link = it["link"].strip()
            if not title or not link.startswith("http"):
                continue
            if excl and any(c.lower() in excl for c in it["cats"]):
                continue
            iid = hashlib.sha1(link.split("?")[0].rstrip("/").encode()).hexdigest()[:12]
            if it.get("desc"):
                DESC[iid] = it["desc"]   # 既にある記事も、配信に残っている間は要約の材料にする
            if iid in by_id:
                if it.get("thumb") and not by_id[iid].get("thumb"):
                    by_id[iid]["thumb"] = it["thumb"]   # 既存の記事にもサムネを補う
                if it.get("start"):   # イベント一覧:次の開催日が進むので毎回更新する
                    by_id[iid]["localDate"] = it["start"]
                    by_id[iid]["expires"] = it.get("end") or it["start"]
                continue
            posted = parse_date(it["date"]) or now
            if f.get("html"):
                # イベント一覧:A&M のスポーツ・夜の店・会議は外す。掲載日は「見つけた時」
                if outing_ng(title, it["cats"]):
                    continue
                posted = now
            if (now - posted).days > KEEP_DAYS:
                continue
            if f.get("localOnly") and (not LOCAL_EVENT_RE.search(title) or LOCAL_NG_RE.search(title)):
                continue   # 地元ニュース局は催し・無料・お得の見出しだけ
            col = collab_info(title)
            if f.get("collabOnly") and not col:
                continue
            if f.get("usOnly") and not (US_RE.search(title) or any(rx.search(title) for _, _, rx in stores)):
                continue   # 日本だけのコラボは外す(米国の店名か US の語があるものだけ)   # 新商品・ファストフード全般の情報源は、キャラコラボの記事だけ拾う
            c = classify(title, it["cats"], stores, types, stores_cfg.get("skipRegionsNotIn", []))
            if not c and col:
                # キャラコラボは店名・値引きの語がなくても載せる(本人指定 10/27)
                c = {"stores": [], "cats": ["food" if col["kind"] == "food" else "other"], "types": ["sale"],
                     "pct": None, "price": None, "event": None, "eventNews": False}
            if not c and f.get("region"):
                # 地元の情報源は、店名・無料の語がなくても催しとして載せる
                c = {"stores": [], "cats": ["other"], "types": ["sale"], "pct": None, "price": None,
                     "event": None, "eventNews": False}
            if not c:
                continue
            by_id[iid] = {
                "id": iid, "title": title, "link": link, "source": f["name"],
                "posted": posted.isoformat(timespec="minutes").replace("+00:00", "Z"),
                "firstSeen": now.isoformat(timespec="minutes").replace("+00:00", "Z"),
                "expires": guess_expiry(title, posted),
                "thumb": it.get("thumb"),
                **({"noAlert": True} if f.get("alert") is False else {}),
                **({"region": f["region"]} if f.get("region") else {}),
                **({"localDate": it["start"], "calendar": True, "expires": it.get("end") or it["start"]}
                   if it.get("start") else {}),
                **({"time": it["time"]} if it.get("time") else {}),
                "hot": ("free" in c["types"]) or (c["pct"] or 0) >= 70,
                **c,
            }
            added += 1
        stats[f["id"]] = {"read": len(raw_items), "added": added}

    # 無料判定・大型セール判定は毎回すべての記事にかけ直す(ルール変更を過去分にも反映)
    for x in by_id.values():
        x["region"] = next((f["region"] for f in sources["feeds"] if f["name"] == x["source"] and f.get("region")), None) \
            or (x.get("region") if x.get("calendar") else None) or region_of(x["title"])   # 取り込んだ催しは地域を保つ
        if not x["region"]:
            x.pop("region")
        if x.get("region"):
            kinds = outing_kinds(x["title"], x.get("cats", []) + ([x["source"]] if x.get("calendar") else []))
            if kinds and not outing_ng(x["title"]):
                x["outing"] = kinds
            else:
                x.pop("outing", None)
        x["family"] = bool(x.get("region") and not outing_ng(x["title"]) and (FAMILY_RE.search(x["title"]) or x.get("outing")))
        if not x["family"]:
            x.pop("family")
        if x.get("region") and not x.get("calendar"):
            ld = local_date(x["title"], parse_date_iso(x["posted"]))
            if ld:
                x["localDate"] = ld
        x["collab"] = collab_info(x["title"])
        if not x["collab"]:
            x.pop("collab")
        x["event"] = event_of(x["title"])
        x["eventNews"] = bool(x["event"] and EVENT_NEWS_RE.search(x["title"]))
        x["freebie"] = freebie_info(x["title"], parse_date_iso(x["posted"]))
        x["gift"] = giftcard_info(x["title"], x.get("stores", []))   # 💳 ギフトカードをお得に(2026-11-01)
        if not x["gift"]:
            x.pop("gift")
        if not x.get("calendar"):   # 期限の読み方を直したら過去の記事にも反映する
            x["expires"] = guess_expiry(x["title"], parse_date_iso(x["posted"]), strict=bool(x.get("collab")))
        if x["freebie"] and x["freebie"]["when"] and not x.get("expires") and x["freebie"]["kind"] == "store":
            x["expires"] = x["freebie"]["when"]
        if not x.get("expires") and not x.get("calendar") and not x.get("collab"):
            # 見出しに日付がなくても、日本語要約の日時や曜日(For Tuesday 等)から期限を補う(2026-10-28)
            p_ = parse_date_iso(x["posted"])
            x["expires"] = sum_expiry((x.get("sum") or {}).get("when"), p_) or last_day_expiry(x["title"], p_) \
                or (weekday_expiry(x["title"], p_) if (x["freebie"] or "bogo" in x.get("types", [])) else None)

    # 日本語化:
    # - 無料でもらえるもの → Gemini で4項目に要約(無料枠は1日20回なので、1回の実行で最大1回・1日15回まで)
    #   Gemini が使えないときは MyMemory の機械翻訳(次の回にまた Gemini を試す)
    # - セール記事 → MyMemory の機械翻訳(1回20件まで、新しい順)
    if not (a.no_translate or a.from_dir):
        import translate_ja as tj
        gem = bool(os.environ.get("GEMINI_API_KEY"))
        usage_p = OUT.parent / "gemini-usage.json"
        today = now.astimezone(CT).date().isoformat()
        usage = json.loads(usage_p.read_text()) if usage_p.exists() else {}
        if usage.get("date") != today:
            usage = {"date": today, "count": 0}
        rows = lambda xs: [(x["id"], parse_date_iso(x["posted"]).astimezone(CT).strftime("%Y-%m-%d"), x["title"]) for x in xs]
        free_todo = [x for x in by_id.values() if (x.get("freebie") or x.get("event")) and not x.get("region")
                     and (x.get("jaVia") not in SUMMARIZED or not (x.get("sum") or {}).get("what"))]
        # 朝のメールの「今日・明日」に載るもの(配布日が今日・明日)を先に、あとは新しい順
        _t = now.astimezone(CT).date()
        _soon = {_t.isoformat(), (_t + dt.timedelta(days=1)).isoformat()}
        free_todo.sort(key=lambda x: x["posted"], reverse=True)
        free_todo.sort(key=lambda x: ((x.get("freebie") or {}).get("when") or x.get("expires")) not in _soon)
        done = {}
        if gem and free_todo and usage["count"] < 15:
            usage["count"] += 1
            for k, v in tj.gemini_once(rows(free_todo[:25])).items():
                done[k] = (v, "gemini")
            usage_p.write_text(json.dumps(usage) + "\n")
        # 地元・家族の記事 → 「何のイベントか・場所・日時・費用」に要約(家族向け・日付の近いものから)
        ev_todo = [x for x in by_id.values() if x.get("region")
                   and (x.get("jaVia") not in ("gemini-ev", "claude-ev") or not (x.get("sum") or {}).get("what"))]
        ev_todo.sort(key=lambda x: (not x.get("family"), x.get("localDate") or "9999", x["posted"]))
        if gem and ev_todo and usage.get("ev", 0) < 5 and usage["count"] < 19:
            usage["count"] += 1
            usage["ev"] = usage.get("ev", 0) + 1
            ev_rows = [(i, d, t, DESC.get(i, "")) for i, d, t in rows(ev_todo[:25])]
            for k, v in tj.gemini_once(ev_rows, tj.EV_PROMPT).items():
                done[k] = (v, "gemini-ev")
            usage_p.write_text(json.dumps(usage) + "\n")
        need_mt = [x for x in free_todo if x["id"] not in done and not x.get("ja")]
        # 地元・家族の催しを先に訳す(朝のメールに載るため)。あとは新しい順
        rest = sorted([x for x in by_id.values() if not x.get("freebie") and not x.get("ja")],
                      key=lambda x: x["posted"], reverse=True)
        need_mt += [x for x in rest if x.get("region")] + [x for x in rest if not x.get("region")]
        for k, v in tj.mymemory_many(rows(need_mt), limit=25).items():
            done[k] = (v, "mymemory")
        for x in by_id.values():
            if x["id"] in done:
                v, how = done[x["id"]]
                if isinstance(v, dict):
                    # 空の項目は前の要約を残す(what・where だけ返ってきた場合など)
                    v = {**(x.get("sum") or {}), **{k2: v2 for k2, v2 in v.items() if v2}}
                    x["sum"], x["ja"] = v, v.get("item") or x.get("ja") or x["title"]
                else:
                    x["ja"] = v
                    x.pop("sum", None)
                x["jaVia"] = how
        stats["ja"] = {"gemini": sum(1 for v in done.values() if v[1] == "gemini"),
                       "geminiEvent": sum(1 for v in done.values() if v[1] == "gemini-ev"),
                       "mymemory": sum(1 for v in done.values() if v[1] == "mymemory"),
                       "geminiToday": usage["count"], "model": tj.GEMINI_MODEL,
                       **{f"{k}Error": v[:300] for k, v in tj.LAST_ERROR.items()}}

    # 「店舗名:もらえるもの:日時:条件」の形に(Gemini 以外は分かる範囲で組み立てる)
    for x in by_id.values():
        if x.get("jaVia") in SUMMARIZED:
            continue
        if x.get("region"):
            ld = x.get("localDate")
            x["sum"] = {"store": "", "item": x.get("ja") or x["title"],
                        "when": f"{int(ld[5:7])}/{int(ld[8:10])}({WD[dt.date.fromisoformat(ld).weekday()]})" if ld else "",
                        "cond": ""}
        else:
            x["sum"] = fallback_sum(x)

    # 今回付いた要約の日時からも期限を読む(12/28:期限の計算が要約より先のため、次の収集まで期限切れが残っていた)
    for x in by_id.values():
        if not x.get("expires") and not x.get("calendar") and not x.get("collab") and x.get("jaVia") in SUMMARIZED:
            x["expires"] = sum_expiry((x.get("sum") or {}).get("when"), parse_date_iso(x["posted"]))

    # 🧸 コラボ予定(public/data/collabs.json):飲食店のコラボで見出しに日付があれば自動で予定に入れる(本人指定 10/27)
    if not a.from_dir:
        update_collab_calendar(by_id.values(), now)

    # 別の情報源の同じ話題(例:Tiff's Treats の無料アイス)を重複として印を付ける(先に見つけた方を残す)
    mark_duplicates(by_id.values())

    # 並べ替え用の日付:無料の配布日 → 要約の日時(M/D) → 期限
    for x in by_id.values():
        x["date"] = sort_date(x)

    # 古いもの・期限切れを削除
    keep = []
    today_ct = now.astimezone(CT).date().isoformat()
    local_only = {f["name"] for f in sources["feeds"] if f.get("localOnly")}
    for x in by_id.values():
        posted = parse_date_iso(x["posted"])
        if (now - posted).days > KEEP_DAYS and not x.get("calendar"):
            continue   # イベント一覧の催しは掲載日でなく開催日(expires)で消す
        if x.get("region") == "Houston":
            continue   # HS の情報は見ないので載せない(2026-10-28 本人指定)
        if x["source"] in local_only and LOCAL_NG_RE.search(x["title"]):
            continue   # 除外の語を後から足したときも、既にある記事から外す
        if x.get("calendar") and outing_ng(x["title"], x.get("cats", [])):
            continue
        if x.get("expires") and x["expires"] < today_ct:
            continue   # 期限の翌日に消す(以前は2日残していた)
        if not x.get("expires") and not x.get("calendar") and (now - posted).days > life_days(x) \
                and not (x.get("localDate") and x["localDate"] >= today_ct):
            continue   # 期限が読めないものは種類ごとの日数で消す(日付の先の地元の催しは残す)
        keep.append(x)
    keep.sort(key=lambda x: x["posted"], reverse=True)
    result = {"updated": now.isoformat(timespec="minutes").replace("+00:00", "Z"),
              "count": len(keep), "stats": stats, "errors": errors, "items": keep}

    print(json.dumps({"count": len(keep), "stats": stats, "errors": errors}, ensure_ascii=False))
    if not a.dry_run:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    # すべての取得先が失敗したときだけ異常終了(1つの失敗では止めない)
    if errors and len(errors) == len(sources["feeds"]):
        sys.exit(1)


WD = "月火水木金土日"
COND_RULES = [
    (r"rewards? members?|members? only|\bmembers\b", "会員限定"), (r"w/ (?:any )?purchase|with (?:any )?purchase|\bw/ .*meal|with any .*meal", "購入時"),
    (r"first ([\d,]+)", "先着{0}名"), (r"register|rsvp|sign up", "要登録"), (r"promo code|code\b", "コード入力"),
    (r"\bapp\b", "アプリ"), (r"while supplies last|get there early", "なくなり次第終了"), (r"kids?\b", "子ども向け"),
]


def fallback_sum(x):
    """Gemini がないとき:店・日時・条件は見出しから機械的に、もらえるものは翻訳文。"""
    store = "・".join(n for n in x.get("stores", [])[:2] if n != "レストラン全般")
    if not store:   # 「at Petco」「with Jimmy John’s ...」の大文字の語を店名とみなす(at を優先)
        for kw in ("at", "with"):
            m = re.search(rf"\b{kw}\s+((?:[A-Z][\w'’&.-]*(?:\s+(?:&|and)\s+|\s+)?){{1,4}})", x["title"])
            if not m:
                continue
            cand = re.sub(r"\s+(?:Triple|Kids|Holiday|Any|Today|On|January|February|March|April|May|June|July|"
                          r"August|September|October|November|December)\b.*$", "", m.group(1)).strip(" &")
            if cand and cand.split()[0] not in ("Santa", "Noon", "Purchase", "Any", "Free", "FREE"):
                store = cand
                break
    when = ""
    fb = x.get("freebie") or {}
    d = fb.get("when") or x.get("expires")
    if d:
        dd = dt.date.fromisoformat(d)
        when = f"{dd.month}/{dd.day}({WD[dd.weekday()]})" + ("" if fb.get("when") else "まで")
        m = re.search(r"(\d{1,2})(?::(\d\d))?\s*-\s*(\d{1,2})(?::\d\d)?\s*(am|pm)|@ ?(\d{1,2})(?::(\d\d))? ?(am|pm)|(\d{1,2})(?::(\d\d))? ?(am|pm)", x["title"], re.I)
        if m:
            when += " " + m.group(0).replace(" ", "").replace("@", "")
    conds = []
    for rx, lab in COND_RULES:
        m = re.search(rx, x["title"], re.I)
        if m:
            lab = lab.format(*m.groups()) if m.groups() else lab
            if lab not in conds:
                conds.append(lab)
    return {"store": store, "item": x.get("ja") or "", "when": when, "cond": "・".join(conds[:3])}


STOP = {"free", "the", "a", "an", "and", "or", "for", "at", "on", "with", "of", "to", "in", "get", "score",
        "your", "this", "today", "only", "just", "new", "&", "+", "-", "|", "–"}


def _tokens(t):
    return {w for w in re.findall(r"[a-z0-9’']+", t.lower()) if w not in STOP and len(w) > 2}


def mark_duplicates(items):
    items = sorted(items, key=lambda x: x["firstSeen"])
    kept = []
    for x in items:
        x.pop("dup", None)
        tx = _tokens(x["title"])
        for y in kept:
            if y["source"].split("(")[0] == x["source"].split("(")[0]:
                continue
            ty = y["_t"]
            if tx and ty and len(tx & ty) / len(tx | ty) >= 0.45:
                x["dup"] = y["id"]
                break
        if "dup" not in x:
            x["_t"] = tx
            kept.append(x)
    for x in items:
        x.pop("_t", None)


def sort_date(x):
    fb = x.get("freebie") or {}
    if fb.get("when"):
        return fb["when"]
    w = (x.get("sum") or {}).get("when") or ""
    m = re.search(r"(\d{1,2})/(\d{1,2})", w)
    if m:
        posted = parse_date_iso(x["posted"]).astimezone(CT).date()
        mo, d = int(m.group(1)), int(m.group(2))
        y = posted.year + (1 if mo < posted.month - 6 else 0)
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            pass
    return x.get("localDate") or x.get("expires")


def parse_date_iso(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


if __name__ == "__main__":
    main()
