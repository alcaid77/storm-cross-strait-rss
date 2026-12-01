
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from datetime import datetime, timezone
from email.utils import format_datetime
import re
import html
import xml.etree.ElementTree as ET
from collections import Counter

BASE = "https://www.storm.mg/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"
}
MAX_ITEMS = 40

session = requests.Session()
session.headers.update(HEADERS)


def get_soup(url):
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")


def clean_text(text):
    text = html.unescape(text or "")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def discover_category():
    soup = get_soup(BASE)

    # 从首页导航及栏目链接中寻找「兩岸」栏目
    candidates = []
    for a in soup.find_all("a", href=True):
        label = clean_text(a.get_text(" ", strip=True))
        href = urljoin(BASE, a["href"])

        if "兩岸" in label or "两岸" in label:
            if urlparse(href).netloc.endswith("storm.mg"):
                candidates.append(href)

    # 优先选择栏目页面，避免选中专题或文章链接
    for url in candidates:
        if "/category/" in url or "/categories/" in url:
            return url

    if candidates:
        return candidates[0]

    raise RuntimeError("首页暂时找不到「两岸」栏目链接，请检查网站结构")


def get_article_links(category_url):
    soup = get_soup(category_url)
    found = []

    for a in soup.find_all("a", href=True):
        href = urljoin(category_url, a["href"])
        title = clean_text(a.get_text(" ", strip=True))

        if not title or len(title) < 8:
            continue

        if urlparse(href).netloc not in ("www.storm.mg", "storm.mg"):
            continue

        # 排除栏目、首页、分页等非新闻链接
        if "/article/" not in href:
            continue

        if href not in [x["link"] for x in found]:
            found.append({"title": title, "link": href})

    return found[:MAX_ITEMS]


def extract_native_summary(soup):
    # 优先使用网页原生摘要/导语
    selectors = [
        'meta[name="description"]',
        'meta[property="og:description"]',
        'meta[name="twitter:description"]',
        '[class*="summary"]',
        '[class*="intro"]',
        '[class*="lead"]',
        '[class*="description"]',
        '[class*="excerpt"]'
    ]

    for selector in selectors:
        for element in soup.select(selector):
            if element.name == "meta":
                text = clean_text(element.get("content", ""))
            else:
                text = clean_text(element.get_text(" ", strip=True))

            if text and len(text) >= 35:
                return text[:500]

    return ""


def extract_article_body(soup):
    selectors = [
        "article",
        '[class*="article-content"]',
        '[class*="article_content"]',
        '[class*="content-body"]',
        '[class*="story"]',
        '[class*="articleBody"]'
    ]

    for selector in selectors:
        container = soup.select_one(selector)
        if container:
            paragraphs = []
            for p in container.find_all(["p", "h2", "h3"]):
                text = clean_text(p.get_text(" ", strip=True))
                if len(text) > 30:
                    paragraphs.append(text)

            if paragraphs:
                return paragraphs

    # 兜底：从页面所有段落提取
    paragraphs = []
    for p in soup.find_all("p"):
        text = clean_text(p.get_text(" ", strip=True))
        if len(text) > 40:
            paragraphs.append(text)

    return paragraphs


def split_sentences(text):
    parts = re.split(r'(?<=[。！？!?；;])\s*', text)
    return [clean_text(x) for x in parts if len(clean_text(x)) >= 18]


def summarize_body(paragraphs):
    # 不直接复制正文单句，尝试从多个段落提炼重点
    text = " ".join(paragraphs[:15])
    sentences = split_sentences(text)

    if not sentences:
        return text[:300]

    # 计算词语频率，用于评估句子主题相关性
    words = re.findall(r'[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{3,}', text)
    freq = Counter(words)

    scored = []
    for i, sentence in enumerate(sentences):
        terms = re.findall(r'[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{3,}', sentence)
        score = sum(freq[t] for t in terms)
        # 适度考虑前段信息，同时避免只选开头一句
        score += max(0, 10 - i) * 0.3
        scored.append((score, i, sentence))

    # 从不同位置选出相关句子，尽量覆盖不同内容
    scored.sort(reverse=True)
    chosen = []
    for _, idx, sentence in scored:
        if all(abs(idx - old_idx) > 1 for old_idx, _ in chosen):
            chosen.append((idx, sentence))
        if len(chosen) >= 3:
            break

    chosen.sort(key=lambda x: x[0])
    summary = " ".join(sentence for _, sentence in chosen)

    if len(summary) > 450:
        summary = summary[:450].rsplit("。", 1)[0] + "。"

    return summary or text[:300]


def get_article_info(link, fallback_title):
    soup = get_soup(link)

    title = ""
    for selector in [
        'meta[property="og:title"]',
        'meta[name="twitter:title"]',
        "h1"
    ]:
        element = soup.select_one(selector)
        if element:
            title = clean_text(
                element.get("content", "") if element.name == "meta"
                else element.get_text(" ", strip=True)
            )
            if title:
                break

    title = title or fallback_title

    summary = extract_native_summary(soup)
    if not summary:
        paragraphs = extract_article_body(soup)
        summary = summarize_body(paragraphs)

    # 取得文章發布日期
    pubdate = None
    for selector in [
        'meta[property="article:published_time"]',
        'meta[name="pubdate"]',
        'meta[name="publishdate"]',
        'time[datetime]'
    ]:
        el = soup.select_one(selector)
        if el:
            value = el.get("content") or el.get("datetime")
            if value:
                try:
                    pubdate = datetime.fromisoformat(
                        value.replace("Z", "+00:00")
                    )
                    if pubdate.tzinfo is None:
                        pubdate = pubdate.replace(tzinfo=timezone.utc)
                    break
                except Exception:
                    pass

    if not pubdate:
        pubdate = datetime.now(timezone.utc)

    return title, summary, pubdate


def build_feed(items):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = "風傳媒－兩岸 RSS"
    ET.SubElement(channel, "link").text = BASE
    ET.SubElement(channel, "description").text = "風傳媒兩岸新聞自動更新 RSS"
    ET.SubElement(channel, "language").text = "zh-TW"
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(
        datetime.now(timezone.utc)
    )

    for item in items:
        entry = ET.SubElement(channel, "item")
        ET.SubElement(entry, "title").text = item["title"]
        ET.SubElement(entry, "link").text = item["link"]
        ET.SubElement(entry, "guid", isPermaLink="true").text = item["link"]
        ET.SubElement(entry, "description").text = item["summary"]
        ET.SubElement(entry, "pubDate").text = format_datetime(item["date"])

    tree = ET.ElementTree(rss)
    tree.write("feed.xml", encoding="utf-8", xml_declaration=True)


def main():
    print("正在寻找风传媒「两岸」栏目...")
    category_url = discover_category()
    print("找到栏目:", category_url)

    links = get_article_links(category_url)
    print(f"栏目中找到 {len(links)} 篇新闻")

    items = []
    for i, article in enumerate(links, 1):
        try:
            print(f"[{i}/{len(links)}] 正在处理：{article['title']}")
            title, summary, pubdate = get_article_info(
                article["link"], article["title"]
            )
            items.append({
                "title": title,
                "link": article["link"],
                "summary": summary,
                "date": pubdate
            })
        except Exception as e:
            print(f"处理失败，跳过：{e}")

    if not items:
        raise RuntimeError("没有成功取得新闻，停止生成 RSS，避免产生空订阅")

    build_feed(items)
    print(f"RSS 生成成功，共 {len(items)} 篇新闻")


if __name__ == "__main__":
    main()
