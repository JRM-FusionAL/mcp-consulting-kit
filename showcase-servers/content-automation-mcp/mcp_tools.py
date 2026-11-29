import io

import feedparser
from pydantic import BaseModel
from scraper import extract_article, extract_links, extract_tables

import safe_fetch

MAX_FEED_ENTRIES = 100
FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"


class ScrapeRequest(BaseModel):
    url: str

class RSSRequest(BaseModel):
    url: str
    limit: int = 20

def scrape_article(payload: ScrapeRequest):
    return extract_article(payload.url)

def scrape_links(payload: ScrapeRequest):
    return {"url": payload.url, "links": extract_links(payload.url)}

def scrape_tables(payload: ScrapeRequest):
    return {"url": payload.url, "tables": extract_tables(payload.url)}

def parse_rss(payload: RSSRequest):
    # Fetch bytes through the shared fetcher, then parse the bytes. Never pass the
    # URL to feedparser: it would fetch it itself, bypassing the destination policy.
    body = safe_fetch.fetch_bytes(payload.url, accept=FEED_ACCEPT).content
    feed = feedparser.parse(io.BytesIO(body))
    limit = max(1, min(payload.limit, MAX_FEED_ENTRIES))
    entries = []
    for entry in feed.entries[:limit]:
        entries.append(
            {
                "title": getattr(entry, "title", ""),
                "link": getattr(entry, "link", ""),
                "summary": getattr(entry, "summary", ""),
                "published": getattr(entry, "published", ""),
            }
        )
    return {"feed_title": getattr(feed.feed, "title", ""), "entries": entries}
