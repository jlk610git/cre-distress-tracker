"""CRE Distress News Wire — Bing News RSS + Trade Press RSS."""

from __future__ import annotations

import email.utils
import hashlib
import html
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

BING_QUERIES = [
    ("Bing: Office Foreclosure", "office tower foreclosure"),
    ("Bing: Hotel Foreclosure", "hotel foreclosure commercial mortgage"),
    ("Bing: Special Servicing", "commercial mortgage special servicing"),
    ("Bing: CRE Receivership", "commercial real estate receivership"),
    ("Bing: UCC Foreclosure", "UCC foreclosure real estate"),
    ("Bing: Commercial Auctions", "Ten-X OR RealINSIGHT OR Crexi commercial auction"),
    ("Bing: Distressed Note Sale", "commercial mortgage note sale distressed"),
    ("Bing: CRE Chapter 11", "Chapter 11 bankruptcy office tower OR hotel OR mall"),
    ("Bing: REIT / mREIT Distress", "BXMT OR KREF OR VNO OR SLG OR BXP foreclosure OR impairment OR default"),
]

TRADE_FEEDS = [
    ("Commercial Observer", "https://commercialobserver.com/feed/"),
    ("TreppTalk", "https://www.trepp.com/trepptalk/rss.xml"),
    ("ConnectCRE", "https://www.connectcre.com/feed/"),
]

DISTRESS_KEYWORDS = (
    "foreclos",
    "special servic",
    "receivership",
    "receiver",
    "ucc ",
    "deed-in-lieu",
    "deed in lieu",
    "delinquen",
    "default",
    "bankrupt",
    "chapter 11",
    "handing back",
    "hands back",
    "keys back",
    "jingle mail",
    "distress",
    "reo ",
    "appraisal cut",
    "slashed value",
    "auction",
    "seize",
    "lender takes",
    "cmbs",
    "maturity default",
    "write-down",
    "workout",
)

STAGE_RULES = [
    ("Auction / Note Sale", ("ten-x", "realinsight", "crexi", "note sale", "auction", "sheriff sale")),
    ("Foreclosure", ("foreclos", "seize", "courthouse")),
    ("UCC / Mezzanine", ("ucc ", "mezzanine")),
    ("Receivership", ("receivership", "receiver")),
    ("Bankruptcy", ("bankrupt", "chapter 11")),
    ("Deed-in-Lieu", ("deed-in-lieu", "deed in lieu", "handing back", "hands back", "keys back")),
    ("Special Servicing", ("special servic", "cmbs", "delinquen", "maturity default", "default", "impairment")),
]

# Major US cities -> state code for quick geo-tagging of news headlines
CITY_TO_STATE = {
    "new york": "NY", "manhattan": "NY", "brooklyn": "NY", "midtown": "NY", "soho": "NY",
    "chicago": "IL", "los angeles": "CA", "san francisco": "CA", "san diego": "CA",
    "san jose": "CA", "oakland": "CA", "sacramento": "CA", "miami": "FL", "tampa": "FL",
    "orlando": "FL", "jacksonville": "FL", "fort lauderdale": "FL", "dallas": "TX",
    "houston": "TX", "austin": "TX", "san antonio": "TX", "fort worth": "TX",
    "atlanta": "GA", "boston": "MA", "philadelphia": "PA", "pittsburgh": "PA",
    "washington": "DC", "seattle": "WA", "bellevue": "WA", "denver": "CO",
    "phoenix": "AZ", "scottsdale": "AZ", "minneapolis": "MN", "st. paul": "MN",
    "detroit": "MI", "cleveland": "OH", "columbus": "OH", "cincinnati": "OH",
    "st. louis": "MO", "kansas city": "MO", "charlotte": "NC", "raleigh": "NC",
    "nashville": "TN", "memphis": "TN", "indianapolis": "IN", "milwaukee": "WI",
    "portland": "OR", "las vegas": "NV", "salt lake city": "UT", "baltimore": "MD",
    "new orleans": "LA", "richmond": "VA", "hartford": "CT", "stamford": "CT",
    "newark": "NJ", "jersey city": "NJ", "honolulu": "HI", "albuquerque": "NM",
    "tucson": "AZ", "omaha": "NE", "oklahoma city": "OK", "tulsa": "OK",
    "louisville": "KY", "birmingham": "AL", "charleston": "SC", "des moines": "IA",
}

US_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}


def _strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", text or "")
    clean = html.unescape(clean)
    return re.sub(r"\s+", " ", clean).strip()


def _parse_pubdate(raw: str) -> str:
    if not raw:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
    except Exception:
        return raw[:10]


def _extract_dollar_amount(text: str) -> float | None:
    m = re.search(r"\$(\d+(?:\.\d+)?)\s*(B|billion|M|million)\b", text, re.IGNORECASE)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("b"):
        return round(num * 1_000_000_000, 2)
    return round(num * 1_000_000, 2)


def _classify_stage(text: str) -> str:
    low = text.lower()
    for stage, terms in STAGE_RULES:
        if any(t in low for t in terms):
            return stage
    return "CRE Distress"


def _infer_location(text: str) -> tuple[str, str]:
    low = text.lower()
    for city, st in CITY_TO_STATE.items():
        if re.search(rf"\b{re.escape(city)}\b", low):
            return city.title(), st
    for st_name, st_code in US_STATE_NAMES.items():
        if re.search(rf"\b{re.escape(st_name)}\b", low):
            return "", st_code
    # Check uppercase 2-letter state abbreviations preceded by comma/space
    m = re.search(r"\b(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b", text)
    if m:
        return "", m.group(1)
    return "", ""


def _fetch_rss(url: str, timeout: int = 12) -> list[ET.Element]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    root = ET.fromstring(raw)
    return root.findall(".//item")


def fetch_cre_news_wire(max_items: int = 60) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch CRE distress headlines from Bing News RSS and CRE trade press feeds."""
    articles: dict[str, dict[str, Any]] = {}
    feed_stats: dict[str, int] = {}

    all_feeds: list[tuple[str, str, bool]] = []
    for label, q in BING_QUERIES:
        url = f"https://www.bing.com/news/search?q={urllib.parse.quote(q)}&format=rss"
        all_feeds.append((label, url, False))
    for label, url in TRADE_FEEDS:
        all_feeds.append((label, url, True))

    for label, url, require_keyword in all_feeds:
        count = 0
        try:
            items = _fetch_rss(url)
        except Exception:
            feed_stats[label] = -1
            continue

        for item in items:
            title = _strip_html(item.findtext("title", ""))
            link = (item.findtext("link", "") or "").strip()
            desc = _strip_html(item.findtext("description", ""))
            pub_date = _parse_pubdate(item.findtext("pubDate", ""))
            source_el = item.find("source")
            publisher = (
                (source_el.text or "").strip()
                if source_el is not None and source_el.text
                else label.replace("Bing: ", "")
            )

            combined = f"{title} {desc}"
            if require_keyword and not any(k in combined.lower() for k in DISTRESS_KEYWORDS):
                continue
            if not title or not link:
                continue

            norm_title = re.sub(r"[^a-z0-9]+", "", title.lower())[:60]
            aid = "news_" + hashlib.sha1(norm_title.encode()).hexdigest()[:12]
            if aid in articles:
                continue

            city, state = _infer_location(combined)
            amount = _extract_dollar_amount(combined)
            stage = _classify_stage(combined)

            articles[aid] = {
                "id": aid,
                "title": title,
                "summary": desc[:260],
                "url": link,
                "publisher": publisher,
                "feed": label,
                "pub_date": pub_date,
                "stage": stage,
                "city": city,
                "state": state,
                "amount": amount,
            }
            count += 1

        feed_stats[label] = count
        time.sleep(0.1)

    sorted_articles = sorted(
        articles.values(),
        key=lambda x: (x["pub_date"], x["amount"] or 0),
        reverse=True,
    )[:max_items]

    return sorted_articles, {"feeds": feed_stats, "total_articles": len(sorted_articles)}
