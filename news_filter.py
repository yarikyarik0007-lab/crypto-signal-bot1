"""Best-effort crypto headline context and conservative high-impact event filter."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import html
import re
import xml.etree.ElementTree as ET


FEEDS = (
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
)
MAX_AGE = timedelta(hours=6)
CACHE_TTL_SECONDS = 300
SEVERE_TERMS = (
    "hack", "hacked", "exploit", "exploited", "breach", "breached", "compromised", "attack", "attacked", "stolen", "security incident",
    "delist", "delisted", "delisting", "trading suspended", "suspension",
    "outage", "withdrawals halted", "insolvency", "bankruptcy", "lawsuit",
    "sued", "regulator probe", "investigation", "frozen funds",
)
COIN_NAMES = {
    "BTC": ("bitcoin",),
    "ETH": ("ethereum", "ether"),
    "SOL": ("solana",),
    "XRP": ("ripple",),
    "BNB": ("binance coin", "binance token"),
    "DOGE": ("dogecoin",),
    "ADA": ("cardano",),
    "AVAX": ("avalanche",),
    "LINK": ("chainlink",),
    "SUI": ("sui network", "sui blockchain", "sui"),
    "ZEC": ("zcash",),
}

_feed_cache: list[dict] = []
_feed_cache_at: datetime | None = None
_feed_lock = asyncio.Lock()


def _clean(value: str) -> str:
    value = re.sub(r"<[^>]*>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            return None


def parse_rss_feed(xml_text: str, source: str, now: datetime | None = None) -> list[dict]:
    """Parse RSS/Atom items, keeping only timestamped headlines inside six hours."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    entries = root.findall(".//item")
    if not entries:
        entries = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "entry"]
    output = []
    for item in entries:
        fields = {}
        for node in list(item):
            key = node.tag.rsplit("}", 1)[-1].lower()
            fields[key] = (node.text or "").strip()
        title = _clean(fields.get("title", ""))
        if not title:
            continue
        published = _parse_date(fields.get("pubdate") or fields.get("published") or fields.get("updated"))
        if published is None or published > now + timedelta(minutes=5) or now - published > MAX_AGE:
            continue
        link = fields.get("link", "")
        if not link:
            link_node = next((node for node in list(item) if node.tag.rsplit("}", 1)[-1] == "link"), None)
            if link_node is not None:
                link = link_node.attrib.get("href", "") or (link_node.text or "")
        description = _clean(fields.get("description", "") or fields.get("summary", ""))
        output.append({
            "source": source,
            "title": title[:240],
            "description": description[:400],
            "url": link[:500],
            "published_at": published.isoformat(),
        })
    return output


def _has_severe_term(text: str) -> bool:
    for term in SEVERE_TERMS:
        pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
        if re.search(pattern, text):
            return True
    return False


def match_coin_news(articles: list[dict], coin: str, now: datetime | None = None) -> dict:
    """Match coin-specific headlines; only severe, fresh headlines raise a risk flag."""
    now = now or datetime.now(timezone.utc)
    ticker = str(coin).upper()
    names = COIN_NAMES.get(ticker, ())
    matched = []
    for article in articles:
        raw_text = f"{article.get('title', '')} {article.get('description', '')}"
        text = raw_text.lower()
        name_match = any(
            re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text)
            for name in names
        )
        # Tickers use case-sensitive uppercase matching to avoid common-word collisions (e.g. LINK).
        ticker_match = bool(re.search(r"(?<![A-Z0-9])" + re.escape(ticker) + r"(?![A-Z0-9])", raw_text))
        if not (name_match or ticker_match):
            continue
        published = _parse_date(article.get("published_at"))
        if published is None or now - published > MAX_AGE or published > now + timedelta(minutes=5):
            continue
        severe = _has_severe_term(text)
        matched.append({**article, "severity": "HIGH" if severe else "INFO"})
    matched.sort(key=lambda item: item["published_at"], reverse=True)
    return {
        "status": "ok" if matched else "no_match",
        "block_signal": any(item["severity"] == "HIGH" for item in matched),
        "headlines": matched[:5],
        "note": (
            "Найден свежий заголовок с потенциально критичным событием; сетап остановлен."
            if any(item["severity"] == "HIGH" for item in matched)
            else "Критичных совпадений в доступных заголовках не найдено."
        ),
    }


async def _load_feeds(session) -> list[dict]:
    global _feed_cache, _feed_cache_at
    now = datetime.now(timezone.utc)
    if _feed_cache_at and now - _feed_cache_at < timedelta(seconds=CACHE_TTL_SECONDS):
        return list(_feed_cache)
    async with _feed_lock:
        now = datetime.now(timezone.utc)
        if _feed_cache_at and now - _feed_cache_at < timedelta(seconds=CACHE_TTL_SECONDS):
            return list(_feed_cache)

        async def fetch_one(source: str, url: str) -> list[dict]:
            try:
                async with session.get(url, timeout=4) as response:
                    if response.status != 200:
                        return []
                    body = await response.text()
                    return parse_rss_feed(body, source, now)
            except Exception:
                return []

        batches = await asyncio.gather(*(fetch_one(source, url) for source, url in FEEDS))
        _feed_cache = [article for batch in batches for article in batch]
        _feed_cache_at = now
        return list(_feed_cache)


async def fetch_coin_news(session, coin: str) -> dict:
    """Fetch cached RSS headlines. Feed failure is reported as unknown, never as clean."""
    if session is None or getattr(session, "closed", False):
        return {"status": "unavailable", "block_signal": False, "headlines": [],
                "note": "Новостные источники недоступны; проверка не подтверждена."}
    articles = await _load_feeds(session)
    if not articles:
        return {"status": "unavailable", "block_signal": False, "headlines": [],
                "note": "Не удалось получить свежие RSS-заголовки; проверка не подтверждена."}
    result = match_coin_news(articles, coin)
    if result["status"] == "no_match":
        result["note"] = "Свежих совпадений по монете в подключённых RSS не найдено; это не доказывает отсутствие новостей."
    return result
