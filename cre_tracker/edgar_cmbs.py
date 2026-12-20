"""SEC EDGAR Form ABS-EE (CMBS Loan-Level XML) discovery and parser."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SEC_HEADERS = {
    "User-Agent": os.environ.get(
        "SEC_USER_AGENT", "CREDistressRadar contact@credistressradar.org"
    ),
    "Accept-Encoding": "identity",
}

PROPERTY_TYPE_MAP = {
    "OF": "Office",
    "RT": "Retail",
    "MF": "Multifamily",
    "LO": "Hotel / Lodging",
    "IN": "Industrial",
    "MU": "Mixed-Use",
    "SS": "Self Storage",
    "MH": "Manufactured Housing",
    "HC": "Healthcare",
    "WH": "Warehouse",
    "OT": "Other",
    "98": "Other",
}

PAYMENT_STATUS_MAP = {
    "0": ("Current", 0),
    "A": ("Grace Period (<30d)", 1),
    "B": ("Late (<30d)", 1),
    "1": ("30 Days Delinquent", 2),
    "2": ("60 Days Delinquent", 3),
    "3": ("90+ Days Delinquent", 4),
    "4": ("Performing Matured Balloon", 2),
    "5": ("Non-Performing Matured Balloon", 4),
    "6": ("121+ Days / Foreclosure", 5),
}

PROPERTY_STATUS_MAP = {
    "1": "In Foreclosure",
    "2": "REO (Lender Owned)",
    "3": "Defeased",
    "4": "Partial Release",
    "5": "Substituted",
    "6": "Active / Special Servicing",
    "7": "Same as at Securitization",
}

WORKOUT_STRATEGY_MAP = {
    "1": "Modification",
    "2": "Foreclosure",
    "3": "Bankruptcy",
    "4": "Extension",
    "5": "Note Sale",
    "6": "Discounted Payoff (DPO)",
    "7": "REO",
    "8": "Resolved",
    "9": "Pending Return to Master Servicer",
    "10": "Deed-in-Lieu of Foreclosure",
    "11": "Full Payoff",
    "12": "Reps & Warranties",
    "13": "TBD",
    "98": "Other / In Workout",
}

# Filter out obvious non-CRE ABS filers (auto, equipment, consumer loans)
NON_CRE_KEYWORDS = (
    "AUTO",
    "AUTOMOBILE",
    "CAR ",
    "CARMAX",
    "VEHICLE",
    "FLEET",
    "MOTOR",
    "HONDA",
    "TOYOTA",
    "FORD ",
    "GM FINANCIAL",
    "NISSAN",
    "HYUNDAI",
    "BMW ",
    "MERCEDES",
    "VOLKSWAGEN",
    "WORLD OMNI",
    "SANTANDER DRIVE",
    "AMERICREDIT",
    "ALLY AUTO",
    "ALLY MASTER",
    "CAPITAL ONE PRIME AUTO",
    "EQUIPMENT",
    "JOHN DEERE",
    "CNH ",
    "VERIZON",
    "CREDIT CARD",
    "STUDENT",
    "RESIDENTIAL",
    "HOME EQUITY",
)

CRE_POSITIVE_KEYWORDS = (
    "MORTGAGE TRUST",
    "COMMERCIAL MORTGAGE",
    "CMBS",
    "BMARK",
    "BBCMS",
    "WFCM",
    "BANK 20",
    "GSMS",
    "JPMCC",
    "JPMDB",
    "MSBAM",
    "MSC 20",
    "CGCMT",
    "CSAIL",
    "CD 20",
    "UBSCM",
    "FIVE 20",
    "BENCHMARK",
    "BARCLAYS",
    "CITIGROUP COMMERCIAL",
    "WELLS FARGO COMMERCIAL",
    "MORGAN STANLEY",
    "GOLDMAN SACHS",
    "J.P. MORGAN",
    "DEUTSCHE",
    "COMM 20",
    "BX 20",
    "BPR ",
    "TRUST 20",
)


def _fetch_bytes(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers=SEC_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _is_likely_cmbs(title: str) -> bool:
    upper = title.upper()
    if any(bad in upper for bad in NON_CRE_KEYWORDS):
        return False
    if any(good in upper for good in CRE_POSITIVE_KEYWORDS):
        return True
    return "TRUST" in upper and "MORTGAGE" in upper


def discover_recent_cmbs_filings(
    max_filings: int = 200,
    pages: int = 3,
    sleep_sec: float = 0.12,
    lookback_days: int = 25,
) -> list[dict[str, str]]:
    """Discover recent CMBS Form ABS-EE filings via SEC EDGAR daily-index + Atom feed."""
    filings: list[dict[str, str]] = []
    seen_ciks: set[str] = set()

    # 1. SEC EDGAR Daily Index (covers last N trading days reliably, even on weekends)
    now = datetime.now(timezone.utc)
    qtr = (now.month - 1) // 3 + 1
    qtr_url = f"https://www.sec.gov/Archives/edgar/daily-index/{now.year}/QTR{qtr}/index.json"
    try:
        qtr_idx = json.loads(_fetch_bytes(qtr_url, timeout=20).decode("utf-8", errors="replace"))
        master_files = [
            it["name"]
            for it in qtr_idx.get("directory", {}).get("item", [])
            if re.match(r"^master\.\d{8}\.idx$", it.get("name", ""))
        ]
        master_files.sort(reverse=True)
    except Exception:
        master_files = []

    for mfile in master_files[:lookback_days]:
        if len(filings) >= max_filings:
            break
        url = f"https://www.sec.gov/Archives/edgar/daily-index/{now.year}/QTR{qtr}/{mfile}"
        try:
            text = _fetch_bytes(url, timeout=20).decode("latin-1", errors="replace")
        except Exception:
            continue

        for line in text.splitlines():
            if "|ABS-EE|" not in line:
                continue
            parts = line.split("|")
            if len(parts) < 5:
                continue
            cik, company, form_type, date_filed, filename = (
                parts[0].strip(),
                parts[1].strip(),
                parts[2].strip(),
                parts[3].strip(),
                parts[4].strip(),
            )
            if not _is_likely_cmbs(company):
                continue
            if cik in seen_ciks:
                continue
            # filename looks like edgar/data/1693368/0001888524-26-022507.txt
            acc_dashed = filename.rsplit("/", 1)[-1].replace(".txt", "")
            accession = acc_dashed.replace("-", "")
            if not accession.isdigit():
                continue

            seen_ciks.add(cik)
            filings.append(
                {
                    "cik": cik,
                    "accession": accession,
                    "trust_name": company,
                    "filing_date": date_filed,
                    "index_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{acc_dashed}-index.htm",
                    "base_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}",
                }
            )
            if len(filings) >= max_filings:
                break
        time.sleep(sleep_sec)

    # 2. Supplement with real-time Atom feed for intraday filings
    if len(filings) < max_filings:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for page in range(pages):
            if len(filings) >= max_filings:
                break
            start = page * 100
            url = (
                "https://www.sec.gov/cgi-bin/browse-edgar"
                f"?action=getcurrent&type=ABS-EE&company=&dateb=&owner=include&start={start}&count=100&output=atom"
            )
            try:
                raw = _fetch_bytes(url, timeout=20)
                root = ET.fromstring(raw)
            except Exception:
                break

            entries = root.findall("atom:entry", ns)
            if not entries:
                break

            for entry in entries:
                title = (entry.findtext("atom:title", "", ns) or "").strip()
                if not _is_likely_cmbs(title):
                    continue
                link_el = entry.find("atom:link", ns)
                href = link_el.attrib.get("href", "") if link_el is not None else ""
                updated = (entry.findtext("atom:updated", "", ns) or "")[:10]
                m = re.search(r"/Archives/edgar/data/(\d+)/(\d+)/", href)
                if not m:
                    continue
                cik, accession = m.group(1), m.group(2)
                if cik in seen_ciks:
                    continue
                seen_ciks.add(cik)
                trust_name = re.sub(r"^ABS-EE(?:/A)?\s*-\s*", "", title)
                trust_name = re.sub(r"\s*\(\d+\)\s*\(Filer\)\s*$", "", trust_name).strip()
                filings.append(
                    {
                        "cik": cik,
                        "accession": accession,
                        "trust_name": trust_name,
                        "filing_date": updated,
                        "index_url": href,
                        "base_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}",
                    }
                )
                if len(filings) >= max_filings:
                    break
            time.sleep(sleep_sec)

    return filings


def _child_text(el: ET.Element | None, tag_name: str) -> str:
    if el is None:
        return ""
    for c in el:
        if c.tag.split("}")[-1] == tag_name:
            return (c.text or "").strip()
    return ""


def _parse_float(val: str) -> float | None:
    if not val:
        return None
    try:
        return float(val)
    except ValueError:
        return None


def _parse_date_mmddyyyy(val: str) -> str:
    val = (val or "").strip()
    if not val:
        return ""
    for fmt in ("%m-%d-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(val, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return val


def _classify_distress(
    pay_code: str,
    prop_status_code: str,
    workout_code: str,
    ss_date: str,
    ara: float | None,
    haircut_pct: float | None,
    dscr: float | None,
) -> tuple[str, int]:
    """Return (distress_stage, severity_rank 1..5). Returns ('', 0) if healthy."""
    # Highest severity: REO or Active Foreclosure
    if prop_status_code == "2" or workout_code == "7":
        return "REO (Lender Owned)", 5
    if prop_status_code == "1" or workout_code in ("2", "10") or pay_code == "6":
        return "Foreclosure", 5
    if workout_code == "3":
        return "Bankruptcy", 5
    if pay_code in ("3", "5"):
        return "90+ Days / Matured Default", 4
    if pay_code == "2":
        return "60 Days Delinquent", 3
    if ss_date:
        return "Special Servicing", 3
    if pay_code in ("1", "4"):
        return "30 Days / Matured Balloon", 2
    if (ara and ara > 0) or (haircut_pct is not None and haircut_pct >= 25.0):
        return "Appraisal Reduction / Watch", 2
    if dscr is not None and 0 < dscr < 1.0:
        return "Sub-1.0x DSCR Watchlist", 1
    return "", 0


def parse_cmbs_filing(
    filing: dict[str, str],
    min_balance: float = 10_000_000.0,
) -> list[dict[str, Any]]:
    """Fetch a filing's EX-102 XML and extract distressed commercial properties >= min_balance."""
    base_url = filing["base_url"]
    try:
        idx_raw = _fetch_bytes(f"{base_url}/index.json", timeout=20)
        idx = json.loads(idx_raw.decode("utf-8", errors="replace"))
    except Exception:
        return []

    items = [
        it
        for it in idx.get("directory", {}).get("item", [])
        if it.get("name", "").lower().endswith(".xml")
        and "primary" not in it.get("name", "").lower()
    ]
    if not items:
        return []

    # Largest XML file is the EX-102 loan-level data exhibit
    items.sort(key=lambda x: int(x.get("size") or 0), reverse=True)
    xml_name = items[0]["name"]
    xml_size = int(items[0].get("size") or 0)
    # Skip gigantic files > 35MB to keep daily runs snappy
    if xml_size > 35_000_000:
        return []

    try:
        xml_bytes = _fetch_bytes(f"{base_url}/{xml_name}", timeout=30)
        root = ET.fromstring(xml_bytes)
    except Exception:
        return []

    # Verify this is truly a CMBS assetData XML (not auto/equipment ABS)
    if "cmbs" not in root.tag.lower():
        return []

    results: list[dict[str, Any]] = []
    for asset in root:
        if asset.tag.split("}")[-1] != "assets":
            continue

        end_bal = _parse_float(_child_text(asset, "reportPeriodEndScheduledLoanBalanceAmount")) or 0.0
        orig_bal = _parse_float(_child_text(asset, "originalLoanAmount")) or 0.0
        if end_bal < min_balance:
            continue

        pay_code = _child_text(asset, "paymentStatusLoanCode")
        ss_date = _parse_date_mmddyyyy(_child_text(asset, "mostRecentSpecialServicerTransferDate"))
        workout_code = _child_text(asset, "workoutStrategyCode")
        ara = _parse_float(_child_text(asset, "appraisalReductionAmount"))
        maturity_date = _parse_date_mmddyyyy(_child_text(asset, "maturityDate"))
        paid_through = _parse_date_mmddyyyy(_child_text(asset, "paidThroughDate"))
        servicer = _child_text(asset, "primaryServicerName")
        asset_num = _child_text(asset, "assetNumber")
        report_end = _parse_date_mmddyyyy(_child_text(asset, "reportingPeriodEndDate"))

        props = [c for c in asset if c.tag.split("}")[-1] == "property"]
        if not props:
            continue

        # Use the primary property (or aggregate if multi-property portfolio)
        p = props[0]
        prop_name = _child_text(p, "propertyName")
        if not prop_name:
            continue
        if len(props) > 1 and "portfolio" not in prop_name.lower():
            prop_name = f"{prop_name} (+{len(props) - 1} props)"

        address = _child_text(p, "propertyAddress")
        city = _child_text(p, "propertyCity")
        state = _child_text(p, "propertyState").upper()
        zip_code = _child_text(p, "propertyZip")[:5]
        ptype_code = _child_text(p, "propertyTypeCode").upper()
        prop_type = PROPERTY_TYPE_MAP.get(ptype_code, ptype_code or "Commercial")
        prop_status_code = _child_text(p, "propertyStatusCode")

        val_orig = _parse_float(_child_text(p, "valuationSecuritizationAmount"))
        val_recent = _parse_float(_child_text(p, "mostRecentValuationAmount"))
        val_date = _parse_date_mmddyyyy(_child_text(p, "mostRecentValuationDate"))

        haircut_pct: float | None = None
        if val_orig and val_recent and val_orig > 0:
            haircut_pct = round((1.0 - (val_recent / val_orig)) * 100.0, 1)

        occ_raw = _parse_float(_child_text(p, "mostRecentPhysicalOccupancyPercentage"))
        if occ_raw is None:
            occ_raw = _parse_float(_child_text(p, "physicalOccupancySecuritizationPercentage"))
        occ_pct = round(occ_raw * 100.0, 1) if (occ_raw is not None and occ_raw <= 1.5) else occ_raw

        dscr = _parse_float(
            _child_text(p, "mostRecentDebtServiceCoverageNetOperatingIncomePercentage")
        )
        if dscr is None:
            dscr = _parse_float(
                _child_text(p, "mostRecentDebtServiceCoverageNetCashFlowpercentage")
            )
        if dscr is not None:
            dscr = round(dscr, 2)

        sqft = _parse_float(_child_text(p, "netRentableSquareFeetNumber")) or _parse_float(
            _child_text(p, "netRentableSquareFeetSecuritizationNumber")
        )
        year_built = _child_text(p, "yearBuiltNumber")
        largest_tenant = _child_text(p, "largestTenant")

        stage, severity = _classify_distress(
            pay_code=pay_code,
            prop_status_code=prop_status_code,
            workout_code=workout_code,
            ss_date=ss_date,
            ara=ara,
            haircut_pct=haircut_pct,
            dscr=dscr,
        )
        if severity == 0:
            continue

        # Stable deterministic ID based on normalized property name + city + state
        norm_key = re.sub(r"[^a-z0-9]+", "", f"{prop_name}{city}{state}".lower())
        prop_id = "cmbs_" + hashlib.sha1(norm_key.encode()).hexdigest()[:12]

        pay_label = PAYMENT_STATUS_MAP.get(pay_code, (pay_code or "Unknown", 0))[0]
        workout_label = WORKOUT_STRATEGY_MAP.get(workout_code, "")

        results.append(
            {
                "id": prop_id,
                "source": "SEC EDGAR CMBS",
                "name": prop_name,
                "address": address,
                "city": city,
                "state": state,
                "zip": zip_code,
                "property_type": prop_type,
                "distress_stage": stage,
                "severity": severity,
                "loan_balance": round(end_bal, 2),
                "original_balance": round(orig_bal, 2),
                "valuation_orig": round(val_orig, 2) if val_orig else None,
                "valuation_recent": round(val_recent, 2) if val_recent else None,
                "valuation_date": val_date,
                "haircut_pct": haircut_pct,
                "ara": round(ara, 2) if ara else None,
                "occupancy_pct": occ_pct,
                "dscr": dscr,
                "sqft": int(sqft) if sqft else None,
                "year_built": year_built,
                "largest_tenant": largest_tenant,
                "payment_status": pay_label,
                "property_status": PROPERTY_STATUS_MAP.get(prop_status_code, ""),
                "workout_strategy": workout_label,
                "special_servicer_date": ss_date,
                "maturity_date": maturity_date,
                "paid_through_date": paid_through,
                "servicer": servicer,
                "trust_name": filing["trust_name"],
                "asset_number": asset_num,
                "report_date": report_end or filing["filing_date"],
                "filing_date": filing["filing_date"],
                "source_url": filing["index_url"],
                "last_seen": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            }
        )

    return results


def fetch_cmbs_distressed_properties(
    max_trusts: int = 200,
    min_balance: float = 10_000_000.0,
    cache_path: Path | None = None,
    lookback_days: int = 25,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Discover and parse recent CMBS filings, skipping already-parsed accessions."""
    filings = discover_recent_cmbs_filings(
        max_filings=max_trusts, pages=3, lookback_days=lookback_days
    )

    parsed_cache: dict[str, str] = {}
    if cache_path and cache_path.exists():
        try:
            parsed_cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            parsed_cache = {}

    to_fetch = [
        f for f in filings if f"{f['cik']}:{f['accession']}" not in parsed_cache
    ]

    by_id: dict[str, dict[str, Any]] = {}
    trusts_parsed = 0
    cmbs_xml_count = 0

    def _worker(filing: dict[str, str]) -> tuple[dict[str, str], list[dict[str, Any]]]:
        time.sleep(0.12)
        return filing, parse_cmbs_filing(filing, min_balance=min_balance)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_worker, f) for f in to_fetch]
        for fut in as_completed(futures):
            try:
                filing, props = fut.result()
            except Exception:
                continue
            trusts_parsed += 1
            parsed_cache[f"{filing['cik']}:{filing['accession']}"] = filing["filing_date"]
            if props:
                cmbs_xml_count += 1
            for p in props:
                pid = p["id"]
                if pid not in by_id:
                    p["trusts"] = [p["trust_name"]]
                    by_id[pid] = p
                else:
                    existing = by_id[pid]
                    if p["trust_name"] not in existing["trusts"]:
                        existing["trusts"].append(p["trust_name"])
                        existing["loan_balance"] = round(
                            existing["loan_balance"] + p["loan_balance"], 2
                        )
                        existing["original_balance"] = round(
                            existing["original_balance"] + p["original_balance"], 2
                        )
                    if p["severity"] > existing["severity"]:
                        existing["severity"] = p["severity"]
                        existing["distress_stage"] = p["distress_stage"]
                    if p["report_date"] > existing["report_date"]:
                        existing["report_date"] = p["report_date"]
                        if p["valuation_recent"]:
                            existing["valuation_recent"] = p["valuation_recent"]
                            existing["haircut_pct"] = p["haircut_pct"]

    if cache_path:
        # Keep only the most recent 1500 accession keys
        if len(parsed_cache) > 1500:
            items = sorted(parsed_cache.items(), key=lambda kv: kv[1], reverse=True)[:1500]
            parsed_cache = dict(items)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(parsed_cache, indent=2), encoding="utf-8")

    properties = sorted(
        by_id.values(),
        key=lambda x: (-x["severity"], -x["loan_balance"]),
    )
    meta = {
        "filings_discovered": len(filings),
        "filings_cached_skipped": len(filings) - len(to_fetch),
        "trusts_scanned": trusts_parsed,
        "cmbs_trusts_with_distress": cmbs_xml_count,
        "properties_extracted": len(properties),
    }
    return properties, meta
