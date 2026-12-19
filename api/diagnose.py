from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

KST = timezone(timedelta(hours=9))

HEADERS_WEB = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.naver.com/",
}

STOP_WORDS = {
    "후기", "만들기", "안내", "수업", "진행", "일상", "오늘", "추천", "방법", "정리",
    "프로그램", "체험", "이야기", "리뷰", "소개", "포스팅", "블로그", "모집", "신청",
    "강의", "특강", "수강생", "아이들", "어린이", "함께", "우리", "맞춤형", "겨울방학",
    "여름방학", "연말", "새해", "주말", "무료", "할인", "이벤트", "정보", "공유",
}


def http_get_text(url: str, timeout: float = 4.5) -> tuple[int, str]:
    req = Request(url, headers=HEADERS_WEB)
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000)
        return resp.status, raw.decode("utf-8", errors="replace")


def extract_blog_id(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" not in text and "/" not in text and "?" not in text:
        return re.sub(r"[^a-zA-Z0-9_-]", "", text)
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    qs = parse_qs(parsed.query)
    if "blogId" in qs and qs["blogId"]:
        return re.sub(r"[^a-zA-Z0-9_-]", "", qs["blogId"][0])
    parts = [p for p in parsed.path.split("/") if p]
    if parts:
        candidate = parts[0]
        if candidate.lower() in {"postview.naver", "postlist.naver", "blog"} and len(parts) > 1:
            candidate = parts[1]
        return re.sub(r"[^a-zA-Z0-9_-]", "", candidate)
    return ""


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def fetch_rss(blog_id: str) -> dict:
    url = f"https://rss.blog.naver.com/{blog_id}.xml"
    status, body = http_get_text(url, timeout=4.5)
    if status != 200 or "<rss" not in body[:500].lower():
        raise ValueError("블로그 RSS를 불러올 수 없습니다. 네이버 블로그 주소가 맞는지 확인해 주세요.")
    root = ET.fromstring(body)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("블로그 정보를 찾을 수 없습니다.")

    blog_title = (channel.findtext("title") or blog_id).strip()
    blog_desc = strip_html(channel.findtext("description") or "")
    items = []
    now = datetime.now(KST)

    for item in channel.findall("item"):
        title = strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()
        category = strip_html(item.findtext("category") or "")
        desc = strip_html(item.findtext("description") or "")
        dt = None
        if pub_raw:
            try:
                dt = parsedate_to_datetime(pub_raw).astimezone(KST)
            except Exception:
                dt = None
        items.append({
            "title": title,
            "link": link,
            "date": dt.strftime("%Y-%m-%d") if dt else "",
            "dt": dt,
            "category": category,
            "desc": desc,
        })

    recent_30d = sum(1 for it in items if it["dt"] and (now - it["dt"]).days <= 30)
    days_since_last = (now - items[0]["dt"]).days if items and items[0]["dt"] else None

    intervals = []
    for i in range(min(10, len(items) - 1)):
        if items[i]["dt"] and items[i + 1]["dt"]:
            diff = abs((items[i]["dt"] - items[i + 1]["dt"]).total_seconds()) / 86400.0
            intervals.append(diff)
    avg_interval = round(sum(intervals) / len(intervals), 1) if intervals else None

    return {
        "blog_id": blog_id,
        "blog_title": blog_title,
        "blog_desc": blog_desc,
        "blog_url": f"https://m.blog.naver.com/{blog_id}",
        "total_fetched": len(items),
        "recent_30d_count": recent_30d,
        "latest_date": items[0]["date"] if items else "",
        "days_since_last": days_since_last,
        "avg_interval_days": avg_interval,
        "items": items,
    }


def auto_extract_keywords(items: list[dict], blog_title: str) -> list[str]:
    pair_counter: Counter[str] = Counter()
    word_counter: Counter[str] = Counter()

    for it in items[:15]:
        tokens = re.findall(r"[가-힣A-Za-z0-9]{2,}", it["title"])
        clean = [t for t in tokens if t not in STOP_WORDS and not t.isdigit()]
        for t in clean:
            word_counter[t] += 1
        for i in range(len(clean) - 1):
            pair = f"{clean[i]} {clean[i+1]}"
            pair_counter[pair] += 1

    picked: list[str] = []
    for pair, _ in pair_counter.most_common(10):
        if pair not in picked:
            picked.append(pair)
        if len(picked) >= 4:
            break

    if len(picked) < 4:
        top_words = [w for w, _ in word_counter.most_common(8)]
        for i in range(len(top_words) - 1):
            cand = f"{top_words[i]} {top_words[i+1]}"
            if cand not in picked:
                picked.append(cand)
            if len(picked) >= 4:
                break

    if not picked and blog_title:
        title_tokens = [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", blog_title) if t not in STOP_WORDS]
        if title_tokens:
            picked = [" ".join(title_tokens[:2])]

    return picked[:4]


def check_keyword_rank(keyword: str, blog_id: str) -> dict:
    try:
        qs = urlencode({"ssc": "tab.blog.all", "sm": "tab_jum", "query": keyword})
        status, html = http_get_text(f"https://search.naver.com/search.naver?{qs}", timeout=4.0)
        if status != 200:
            return {"keyword": keyword, "rank": None, "status": "조회 지연", "matched_url": ""}
        seen: list[tuple[str, str]] = []
        for bid, pid in re.findall(r"https?://blog\.naver\.com/([a-zA-Z0-9_-]+)/(\d+)", html):
            if (bid, pid) not in seen:
                seen.append((bid, pid))
        for idx, (bid, pid) in enumerate(seen[:30], start=1):
            if bid.lower() == blog_id.lower():
                return {
                    "keyword": keyword,
                    "rank": idx,
                    "status": f"{idx}위",
                    "matched_url": f"https://m.blog.naver.com/{bid}/{pid}",
                }
        return {"keyword": keyword, "rank": None, "status": "30위 밖", "matched_url": ""}
    except Exception:
        return {"keyword": keyword, "rank": None, "status": "조회 실패", "matched_url": ""}


def build_analysis(rss: dict, ranks: list[dict]) -> tuple[list[str], list[str], str]:
    strengths: list[str] = []
    improvements: list[str] = []
    items = rss["items"]
    recent_30d = rss["recent_30d_count"]
    days_last = rss["days_since_last"]

    if days_last is not None and days_last <= 5 and recent_30d >= 8:
        strengths.append(f"최근 30일간 {recent_30d}건 발행(최근 글 {days_last}일 전)으로 블로그 활동성이 매우 꾸준합니다.")
    elif days_last is not None and days_last <= 10 and recent_30d >= 4:
        strengths.append(f"최근 30일간 {recent_30d}건이 발행되어 기본적인 운영 리듬이 유지되고 있습니다.")
    elif days_last is not None and days_last >= 14:
        improvements.append(f"마지막 글 이후 {days_last}일간 발행 공백이 있습니다. 주 2~3회 발행 리듬을 되살려야 지수 회복에 유리합니다.")
    elif recent_30d < 4:
        improvements.append(f"최근 30일 발행량이 {recent_30d}건으로 적은 편입니다. 최소 주 2회 이상 꾸준한 발행이 필요합니다.")

    top10 = [r for r in ranks if r["rank"] is not None and r["rank"] <= 10]
    top30 = [r for r in ranks if r["rank"] is not None]
    missed = [r for r in ranks if r["rank"] is None and r["status"] == "30위 밖"]

    if top10:
        kw_list = ", ".join(f"‘{r['keyword']}’({r['rank']}위)" for r in top10[:2])
        strengths.append(f"{kw_list} 등 핵심·세부 키워드가 네이버 블로그 10위권 안에 노출되고 있습니다.")
    elif top30:
        best = min(top30, key=lambda x: x["rank"])
        strengths.append(f"‘{best['keyword']}’ 키워드에서 {best['rank']}위로 검색 색인과 노출이 확인됩니다.")

    if missed:
        kw_miss = ", ".join(f"‘{r['keyword']}’" for r in missed[:2])
        improvements.append(f"{kw_miss} 키워드는 30위권 밖입니다. 제목 앞 15자 안에 메인 키워드를 배치하고 본문 소제목에 반복해 보세요.")

    cats = [it["category"] for it in items[:20] if it["category"]]
    if cats:
        cat_counts = Counter(cats)
        top_cat, top_cnt = cat_counts.most_common(1)[0]
        ratio = round(top_cnt / len(cats) * 100)
        if len(cat_counts) <= 3 and ratio >= 60:
            strengths.append(f"최근 글의 {ratio}%가 ‘{top_cat}’ 등 주력 분야에 집중되어 전문 블로그 신뢰도가 높습니다.")
        elif len(cat_counts) >= 5:
            improvements.append(f"최근 글 카테고리가 {len(cat_counts)}개 주제로 분산되어 있습니다. 비관련 일상·잡다한 글 비중을 줄이고 핵심 주제에 집중하세요.")

    contact_hits = 0
    for it in items[:10]:
        text = it["desc"] + " " + rss["blog_desc"]
        if re.search(r"010[-\s]?\d{3,4}[-\s]?\d{4}|문의|카카오|톡톡|오픈채팅|네이버\s*폼|신청", text):
            contact_hits += 1
    if contact_hits >= 3 or re.search(r"010|문의|카카오|메일|@", rss["blog_desc"]):
        strengths.append("블로그 소개나 본문에 문의·상담 연결 안내가 확인되어 유입 고객의 전환 동선이 갖춰져 있습니다.")
    else:
        improvements.append("글 요약·블로그 소개에 바로 연락할 수 있는 문의 문구(전화·오픈채팅·폼)가 잘 드러나지 않습니다. 글 하단 고정 문의 배너를 통일해 두세요.")

    long_titles = sum(1 for it in items[:10] if len(it["title"]) > 38)
    if long_titles >= 4:
        improvements.append("글 제목이 긴 편(38자 초과)이 많아 모바일 검색 화면에서 뒷부분이 잘릴 수 있습니다. 핵심 키워드는 제목 앞쪽에 배치하세요.")
    elif items and len(strengths) < 3:
        strengths.append("제목에 구체적인 활동·대상 키워드가 담겨 있어 검색 의도와 잘 맞물립니다.")

    if not strengths:
        strengths.append("블로그가 정상적으로 운영·색인되고 있어 기본적인 검색 노출 기반이 마련되어 있습니다.")
    if not improvements:
        improvements.append("현재 상위 노출 중인 세부 키워드를 바탕으로, 유입이 큰 대표 키워드용 정보성 글을 월 2편 이상 더해 보세요.")

    if len(top10) >= 2 and (days_last or 99) <= 7:
        summary = "발행 리듬과 세부 키워드 노출이 탄탄합니다. 대표 키워드 확장만 보강하면 문의 전환이 더 커질 계정입니다."
    elif top30:
        summary = "세부 키워드 노출은 잡혀 있습니다. 제목 앞단 키워드 배치와 주제 집중도를 높이면 1페이지 안착이 빨라집니다."
    else:
        summary = "검색 노출 기반을 다지는 단계입니다. 핵심 키워드 2~3개를 정해 제목·본문 구조를 맞추고 주 2~3회 발행을 권장합니다."

    return strengths[:4], improvements[:4], summary


def run_diagnosis(blog_url: str, raw_keywords: str) -> tuple[int, dict]:
    blog_id = extract_blog_id(blog_url)
    if not blog_id:
        return 400, {"ok": False, "error": "네이버 블로그 주소 또는 아이디를 입력해 주세요."}

    custom_keywords = [k.strip() for k in re.split(r"[,\n]+", raw_keywords or "") if k.strip()][:5]

    try:
        rss = fetch_rss(blog_id)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except Exception:
        return 502, {"ok": False, "error": "네이버 블로그 정보를 불러오는 중 일시적인 오류가 발생했습니다."}

    keywords = custom_keywords if custom_keywords else auto_extract_keywords(rss["items"], rss["blog_title"])
    with ThreadPoolExecutor(max_workers=5) as pool:
        ranks = list(pool.map(lambda kw: check_keyword_rank(kw, blog_id), keywords))

    strengths, improvements, summary = build_analysis(rss, ranks)

    report = {
        "blog_id": rss["blog_id"],
        "blog_title": rss["blog_title"],
        "blog_url": rss["blog_url"],
        "latest_date": rss["latest_date"],
        "days_since_last": rss["days_since_last"],
        "recent_30d_count": rss["recent_30d_count"],
        "avg_interval_days": rss["avg_interval_days"],
        "auto_keywords": not bool(custom_keywords),
        "keywords": ranks,
        "strengths": strengths,
        "improvements": improvements,
        "summary": summary,
        "recent_posts": [
            {"title": it["title"], "date": it["date"], "category": it["category"], "link": it["link"]}
            for it in rss["items"][:5]
        ],
        "checked_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
    }
    return 200, {"ok": True, "report": report}


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(min(length, 65536))
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {}
        status, payload = run_diagnosis(body.get("blog_url", ""), body.get("keywords", ""))
        self._send_json(status, payload)
