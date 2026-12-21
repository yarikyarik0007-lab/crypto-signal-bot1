from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from news_filter import match_coin_news, parse_rss_feed


def test_rss_parser_keeps_fresh_headlines_and_filters_old_items():
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    fresh = format_datetime(now - timedelta(minutes=25))
    stale = format_datetime(now - timedelta(hours=9))
    xml = f"""<rss><channel>
      <item><title>Bitcoin exchange reports routine update</title>
        <link>https://example.com/fresh</link><pubDate>{fresh}</pubDate></item>
      <item><title>Old Bitcoin story</title>
        <link>https://example.com/old</link><pubDate>{stale}</pubDate></item>
    </channel></rss>"""
    articles = parse_rss_feed(xml, "TestSource", now)
    assert len(articles) == 1
    assert articles[0]["title"] == "Bitcoin exchange reports routine update"


def test_coin_news_flags_fresh_high_impact_headline():
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    published = (now - timedelta(minutes=10)).isoformat()
    result = match_coin_news([{
        "source": "TestSource",
        "title": "Bitcoin exchange hit by security exploit",
        "description": "BTC withdrawals halted",
        "published_at": published,
        "url": "https://example.com/alert",
    }], "BTC", now)
    assert result["block_signal"] is True
    assert result["headlines"][0]["severity"] == "HIGH"


def test_coin_news_does_not_match_unrelated_assets_or_old_items():
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    result = match_coin_news([{
        "source": "TestSource",
        "title": "Ethereum upgrade goes live",
        "description": "ETH network update",
        "published_at": (now - timedelta(minutes=5)).isoformat(),
    }, {
        "source": "TestSource",
        "title": "Bitcoin hack reported",
        "description": "",
        "published_at": (now - timedelta(hours=8)).isoformat(),
    }], "BTC", now)
    assert result["block_signal"] is False
    assert result["headlines"] == []


def test_coin_news_reports_neutral_match_without_blocking():
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    result = match_coin_news([{
        "source": "TestSource",
        "title": "Solana ecosystem developer update",
        "description": "",
        "published_at": (now - timedelta(minutes=5)).isoformat(),
    }], "SOL", now)
    assert result["block_signal"] is False
    assert result["headlines"][0]["severity"] == "INFO"



def test_severe_keyword_does_not_match_hackathon_substring():
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    result = match_coin_news([{
        "source": "TestSource",
        "title": "Bitcoin hackathon announces new developer grants",
        "description": "",
        "published_at": (now - timedelta(minutes=5)).isoformat(),
    }], "BTC", now)
    assert result["block_signal"] is False
    assert result["headlines"][0]["severity"] == "INFO"
