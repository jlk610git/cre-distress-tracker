"""Public CRE Tickers Tracker — Office REITs, Mortgage REITs, Hotel/Retail REITs & CRE Banks.

Pulls recent SEC EDGAR 8-K / 10-Q / 10-K filings via data.sec.gov/submissions
for 24 publicly traded CRE-exposed tickers and flags distress-related events.
"""

from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

SEC_HEADERS = {
    "User-Agent": os.environ.get(
        "SEC_USER_AGENT", "CREDistressRadar contact@credistressradar.org"
    ),
    "Accept-Encoding": "identity",
}

# Curated watchlist of public CRE equity REITs, commercial mortgage REITs, and CRE-heavy banks
PUBLIC_CRE_WATCHLIST: list[dict[str, str]] = [
    # Commercial Mortgage REITs (highest beta to CMBS/CRE defaults)
    {"ticker": "BXMT", "name": "Blackstone Mortgage Trust", "sector": "Mortgage REIT", "cik": "0001061630"},
    {"ticker": "STWD", "name": "Starwood Property Trust", "sector": "Mortgage REIT", "cik": "0001465128"},
    {"ticker": "KREF", "name": "KKR Real Estate Finance Trust", "sector": "Mortgage REIT", "cik": "0001631596"},
    {"ticker": "LADR", "name": "Ladder Capital Corp", "sector": "Mortgage REIT", "cik": "0001577670"},
    {"ticker": "ACRE", "name": "Ares Commercial Real Estate", "sector": "Mortgage REIT", "cik": "0001533743"},
    {"ticker": "GPMT", "name": "Granite Point Mortgage Trust", "sector": "Mortgage REIT", "cik": "0001703644"},
    {"ticker": "TRTX", "name": "TPG RE Finance Trust", "sector": "Mortgage REIT", "cik": "0001630472"},
    {"ticker": "CMTG", "name": "Claros Mortgage Trust", "sector": "Mortgage REIT", "cik": "0001666291"},
    # Office REITs
    {"ticker": "BXP", "name": "BXP Inc. (Boston Properties)", "sector": "Office REIT", "cik": "0001037540"},
    {"ticker": "VNO", "name": "Vornado Realty Trust", "sector": "Office REIT", "cik": "0000899689"},
    {"ticker": "SLG", "name": "SL Green Realty Corp", "sector": "Office REIT", "cik": "0001040971"},
    {"ticker": "KRC", "name": "Kilroy Realty Corp", "sector": "Office REIT", "cik": "0001025996"},
    {"ticker": "DEI", "name": "Douglas Emmett Inc.", "sector": "Office REIT", "cik": "0001364250"},
    {"ticker": "PDM", "name": "Piedmont Office Realty Trust", "sector": "Office REIT", "cik": "0001042776"},
    {"ticker": "HIW", "name": "Highwoods Properties", "sector": "Office REIT", "cik": "0000921082"},
    {"ticker": "BDN", "name": "Brandywine Realty Trust", "sector": "Office REIT", "cik": "0000790816"},
    # Hotel & Retail REITs
    {"ticker": "PK", "name": "Park Hotels & Resorts", "sector": "Hotel / Retail REIT", "cik": "0001617406"},
    {"ticker": "PEB", "name": "Pebblebrook Hotel Trust", "sector": "Hotel / Retail REIT", "cik": "0001474098"},
    {"ticker": "DRH", "name": "DiamondRock Hospitality", "sector": "Hotel / Retail REIT", "cik": "0001298946"},
    {"ticker": "MAC", "name": "Macerich Company", "sector": "Hotel / Retail REIT", "cik": "0000912242"},
    # CRE-Heavy Regional Banks
    {"ticker": "FLG", "name": "Flagstar Financial (fka NYCB)", "sector": "CRE Regional Bank", "cik": "0000910073"},
    {"ticker": "OZK", "name": "Bank OZK", "sector": "CRE Regional Bank", "cik": "0001569650"},
    {"ticker": "WAL", "name": "Western Alliance Bancorp", "sector": "CRE Regional Bank", "cik": "0001212545"},
    {"ticker": "VLY", "name": "Valley National Bancorp", "sector": "CRE Regional Bank", "cik": "0000314377"},
]

ITEM_DESCRIPTIONS = {
    "1.01": "Material Agreement",
    "1.02": "Termination of Agreement",
    "2.02": "Earnings / Results",
    "2.03": "Direct Financial Obligation / Debt",
    "2.04": "Triggering Event / Acceleration / Default",
    "2.05": "Exit / Restructuring Costs",
    "2.06": "Material Impairment",
    "4.02": "Non-Reliance on Financials",
    "5.02": "Executive / Board Change",
    "7.01": "Reg FD Disclosure",
    "8.01": "Other Events",
}

ALERT_ITEMS = {"2.04", "2.05", "2.06", "1.02", "4.02"}

DISTRESS_SNIPPET_PATTERNS = (
    "impairment",
    "non-accrual",
    "nonaccrual",
    "foreclosure",
    "deed-in-lieu",
    "deed in lieu",
    "special servicing",
    "receivership",
    "credit loss",
    "cecl",
    "write-down",
    "default",
    "dividend",
)


def _extract_8k_snippet(filing_url: str) -> str:
    """Fetch an 8-K primary document and extract the most relevant distress/credit sentence."""
    try:
        req = urllib.request.Request(filing_url, headers=SEC_HEADERS)
        with urllib.request.urlopen(req, timeout=12) as r:
            raw = r.read(160_000).decode("utf-8", errors="replace")
        # Strip HTML tags & scripts/styles
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
        text = re.sub(r"\s+", " ", text).strip()
        # Split into sentences and find first matching a distress/credit keyword
        for sent in re.split(r"(?<=[.!?])\s+", text):
            s_clean = sent.strip()
            if len(s_clean) < 40 or len(s_clean) > 320:
                continue
            low = s_clean.lower()
            if any(k in low for k in DISTRESS_SNIPPET_PATTERNS):
                return s_clean[:240]
    except Exception:
        pass
    return ""


def fetch_public_cre_tickers(lookback_days: int = 90) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch recent 8-K, 10-Q, and 10-K SEC filings for all 24 CRE-exposed public tickers."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    results: list[dict[str, Any]] = []
    filings_total = 0
    alert_count = 0

    for entry in PUBLIC_CRE_WATCHLIST:
        cik = entry["cik"]
        url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        recent_filings: list[dict[str, Any]] = []
        has_alert = False

        try:
            req = urllib.request.Request(url, headers=SEC_HEADERS)
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode("utf-8", errors="replace"))
            rec = data.get("filings", {}).get("recent", {})
            forms = rec.get("form", [])
            dates = rec.get("filingDate", [])
            accs = rec.get("accessionNumber", [])
            docs = rec.get("primaryDocument", [])
            items_list = rec.get("items", [])

            for form, fdate, acc, doc, items in zip(forms, dates, accs, docs, items_list):
                if fdate < cutoff:
                    break
                if form not in ("8-K", "8-K/A", "10-Q", "10-K"):
                    continue
                acc_nodash = acc.replace("-", "")
                cik_int = str(int(cik))
                filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"

                item_codes = items if isinstance(items, list) else ([items] if items else [])
                item_labels = [
                    f"{c} ({ITEM_DESCRIPTIONS[c]})" if c in ITEM_DESCRIPTIONS else c
                    for c in item_codes
                    if c and c != "9.01"
                ]
                is_alert = any(c in ALERT_ITEMS for c in item_codes)
                if is_alert:
                    has_alert = True

                recent_filings.append(
                    {
                        "form": form,
                        "date": fdate,
                        "items": item_labels[:3],
                        "is_alert": is_alert,
                        "url": filing_url,
                    }
                )
                if len(recent_filings) >= 5:
                    break
        except Exception:
            pass

        filings_total += len(recent_filings)
        if has_alert:
            alert_count += 1

        latest_filing = recent_filings[0] if recent_filings else None
        # Auto-extract an 8-K distress/credit snippet from the most recent 8-K filing
        snippet = ""
        for rf in recent_filings:
            if rf["form"].startswith("8-K"):
                snippet = _extract_8k_snippet(rf["url"])
                if snippet:
                    break

        results.append(
            {
                "ticker": entry["ticker"],
                "name": entry["name"],
                "sector": entry["sector"],
                "cik": cik,
                "has_distress_item": has_alert,
                "latest_filing_date": latest_filing["date"] if latest_filing else "",
                "latest_form": latest_filing["form"] if latest_filing else "",
                "latest_items": latest_filing["items"] if latest_filing else [],
                "latest_snippet": snippet,
                "latest_url": latest_filing["url"] if latest_filing else f"https://www.sec.gov/edgar/browse/?CIK={cik}",
                "edgar_page": f"https://www.sec.gov/edgar/browse/?CIK={cik}",
                "recent_filings": recent_filings,
            }
        )
        time.sleep(0.12)

    results.sort(
        key=lambda x: (x["has_distress_item"], x["latest_filing_date"]),
        reverse=True,
    )
    meta = {
        "tickers_tracked": len(results),
        "recent_filings_found": filings_total,
        "distress_item_alerts": alert_count,
    }
    return results, meta
