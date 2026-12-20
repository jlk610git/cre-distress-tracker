"""SEC EDGAR Form ABS-EE (CMBS Loan-Level XML) discovery and multi-signal parser.

Extracts four institutional CRE datasets in a single pass:
  1. Distressed CMBS properties (>= $2M, capturing both $2M-$10M direct deals & $10M+ trophies)
  2. Maturity Wall Predictor (performing loans >= $5M maturing in <= 18 months with refi stress)
  3. Realized Losses & Clearing Prices (liquidated loans with trust loss severity & cents/$1 recovery)
  4. Anchor Tenant Cliff Alerts (largest tenant >= 25% of NRA expiring within 18 months)
"""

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

LIQUIDATION_CODE_MAP = {
    "1": "Partial Liquidation / Curtailment",
    "2": "Payoff Prior to Maturity",
    "3": "Disposition / Liquidation",
    "4": "Repurchase / Substitution",
    "5": "Full Payoff at Maturity",
    "6": "DPO / Discounted Payoff",
    "7": "Liquidation / REO Sale",
    "8": "Payoff with Penalty",
    "9": "Payoff with Yield Maintenance",
    "10": "Curtailment with Penalty",
    "11": "Curtailment with Yield Maintenance",
}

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
    max_filings: int = 250,
    pages: int = 3,
    sleep_sec: float = 0.12,
    lookback_days: int = 25,
) -> list[dict[str, str]]:
    """Discover recent CMBS Form ABS-EE filings via SEC EDGAR daily-index + Atom feed."""
    filings: list[dict[str, str]] = []
    seen_ciks: set[str] = set()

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
            cik, company, _, date_filed, filename = (
                parts[0].strip(),
                parts[1].strip(),
                parts[2].strip(),
                parts[3].strip(),
                parts[4].strip(),
            )
            if not _is_likely_cmbs(company) or cik in seen_ciks:
                continue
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


def _months_until(date_str: str, ref_dt: datetime) -> float | None:
    if not date_str or len(date_str) < 10:
        return None
    try:
        target = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return round((target - ref_dt).days / 30.44, 1)
    except ValueError:
        return None


def _classify_distress(
    pay_code: str,
    prop_status_code: str,
    workout_code: str,
    ss_date: str,
    ara: float | None,
    haircut_pct: float | None,
    dscr: float | None,
) -> tuple[str, int]:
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


def _compute_refi_stress(
    coupon_pct: float | None,
    dscr: float | None,
    occ_pct: float | None,
    months_to_mat: float,
    prop_type: str,
    tenant_cliff: bool,
    refi_rate: float = 6.75,
) -> tuple[int, float | None]:
    """Compute a 0-100 refinancing stress score and implied DSCR at current market rates (~6.75%)."""
    implied_dscr: float | None = None
    if dscr is not None and dscr > 0 and coupon_pct and coupon_pct > 0:
        # Rough I/O debt service shock ratio
        implied_dscr = round(dscr * (coupon_pct / refi_rate), 2)

    score = 0
    if coupon_pct is not None and coupon_pct < refi_rate:
        score += min(30, int((refi_rate - coupon_pct) * 10))
    if implied_dscr is not None:
        if implied_dscr < 0.85:
            score += 35
        elif implied_dscr < 1.0:
            score += 26
        elif implied_dscr < 1.15:
            score += 16
    elif dscr is not None and dscr < 1.25:
        score += 20

    if occ_pct is not None:
        if occ_pct < 70:
            score += 20
        elif occ_pct < 82:
            score += 12
    if months_to_mat <= 6:
        score += 12
    elif months_to_mat <= 12:
        score += 6
    if prop_type in ("Office", "Retail", "Hotel / Lodging"):
        score += 8
    if tenant_cliff:
        score += 12

    return min(100, score), implied_dscr


def parse_cmbs_filing(
    filing: dict[str, str],
    min_balance: float = 2_000_000.0,
    min_maturity_balance: float = 5_000_000.0,
    refi_rate: float = 6.75,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch a filing's EX-102 XML and extract distressed, maturity wall, realized loss, and tenant cliff records."""
    empty = {"distressed": [], "maturity_wall": [], "realized_losses": [], "tenant_cliffs": []}
    base_url = filing["base_url"]
    try:
        idx_raw = _fetch_bytes(f"{base_url}/index.json", timeout=20)
        idx = json.loads(idx_raw.decode("utf-8", errors="replace"))
    except Exception:
        return empty

    items = [
        it
        for it in idx.get("directory", {}).get("item", [])
        if it.get("name", "").lower().endswith(".xml")
        and "primary" not in it.get("name", "").lower()
    ]
    if not items:
        return empty

    items.sort(key=lambda x: int(x.get("size") or 0), reverse=True)
    xml_name = items[0]["name"]
    xml_size = int(items[0].get("size") or 0)
    if xml_size > 35_000_000:
        return empty

    try:
        xml_bytes = _fetch_bytes(f"{base_url}/{xml_name}", timeout=30)
        root = ET.fromstring(xml_bytes)
    except Exception:
        return empty

    if "cmbs" not in root.tag.lower():
        return empty

    now_utc = datetime.now(timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")

    distressed: list[dict[str, Any]] = []
    maturity_wall: list[dict[str, Any]] = []
    realized_losses: list[dict[str, Any]] = []
    tenant_cliffs: list[dict[str, Any]] = []

    for asset in root:
        if asset.tag.split("}")[-1] != "assets":
            continue

        end_bal = _parse_float(_child_text(asset, "reportPeriodEndScheduledLoanBalanceAmount")) or 0.0
        orig_bal = _parse_float(_child_text(asset, "originalLoanAmount")) or 0.0
        realized_loss = _parse_float(_child_text(asset, "realizedLossToTrustAmount")) or 0.0
        liq_date = _parse_date_mmddyyyy(_child_text(asset, "liquidationPrepaymentDate"))
        liq_code = _child_text(asset, "liquidationPrepaymentCode")

        props = [c for c in asset if c.tag.split("}")[-1] == "property"]
        if not props:
            continue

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

        norm_key = re.sub(r"[^a-z0-9]+", "", f"{prop_name}{city}{state}".lower())
        prop_id = "cmbs_" + hashlib.sha1(norm_key.encode()).hexdigest()[:12]

        # ---- 1. REALIZED LOSSES & CLEARING PRICES (liquidated loans) ----
        if realized_loss >= 250_000 and orig_bal >= 1_000_000:
            loss_sev = round(min(100.0, (realized_loss / orig_bal) * 100.0), 1)
            recovery_cents = round(max(0.0, 100.0 - loss_sev), 1)
            loss_id = "loss_" + hashlib.sha1(f"{norm_key}{liq_date}{orig_bal}".encode()).hexdigest()[:12]
            realized_losses.append(
                {
                    "id": loss_id,
                    "name": prop_name,
                    "city": city,
                    "state": state,
                    "property_type": prop_type,
                    "original_balance": round(orig_bal, 2),
                    "realized_loss": round(realized_loss, 2),
                    "loss_severity_pct": loss_sev,
                    "recovery_cents": recovery_cents,
                    "liquidation_date": liq_date or filing["filing_date"],
                    "liquidation_type": LIQUIDATION_CODE_MAP.get(liq_code, f"Code {liq_code}" if liq_code else "Liquidation"),
                    "trust_name": filing["trust_name"],
                    "source_url": filing["index_url"],
                }
            )

        # Skip paid-off / liquidated loans for active distress & maturity wall
        if end_bal < min_balance:
            continue

        # Skip defeased loans (backed by US Treasuries, zero CRE risk)
        if prop_status_code == "3":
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

        rate_raw = _parse_float(_child_text(asset, "reportPeriodInterestRatePercentage")) or _parse_float(
            _child_text(asset, "originalInterestRatePercentage")
        )
        coupon_pct = round(rate_raw * 100.0, 2) if (rate_raw is not None and rate_raw < 0.5) else (round(rate_raw, 2) if rate_raw else None)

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

        dscr = _parse_float(_child_text(p, "mostRecentDebtServiceCoverageNetOperatingIncomePercentage"))
        if dscr is None:
            dscr = _parse_float(_child_text(p, "mostRecentDebtServiceCoverageNetCashFlowpercentage"))
        if dscr is not None:
            dscr = round(dscr, 2)

        sqft = _parse_float(_child_text(p, "netRentableSquareFeetNumber")) or _parse_float(
            _child_text(p, "netRentableSquareFeetSecuritizationNumber")
        )
        year_built = _child_text(p, "yearBuiltNumber")
        largest_tenant = _child_text(p, "largestTenant")
        lt_sqft = _parse_float(_child_text(p, "squareFeetLargestTenantNumber"))
        lt_exp = _parse_date_mmddyyyy(_child_text(p, "leaseExpirationLargestTenantDate"))
        lt_pct = round((lt_sqft / sqft) * 100.0, 1) if (lt_sqft and sqft and sqft > 0) else None
        lt_months = _months_until(lt_exp, now_utc)
        tenant_cliff_flag = bool(
            largest_tenant
            and lt_pct is not None
            and lt_pct >= 25.0
            and lt_months is not None
            and -6.0 <= lt_months <= 18.0
        )

        # ---- 2. ANCHOR TENANT CLIFFS ----
        if tenant_cliff_flag and end_bal >= min_maturity_balance:
            tenant_cliffs.append(
                {
                    "id": "cliff_" + prop_id,
                    "property_id": prop_id,
                    "name": prop_name,
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "property_type": prop_type,
                    "loan_balance": round(end_bal, 2),
                    "largest_tenant": largest_tenant,
                    "tenant_pct": lt_pct,
                    "tenant_sqft": int(lt_sqft) if lt_sqft else None,
                    "lease_exp_date": lt_exp,
                    "months_to_exp": lt_months,
                    "occupancy_pct": occ_pct,
                    "dscr": dscr,
                    "maturity_date": maturity_date,
                    "trust_name": filing["trust_name"],
                    "source_url": filing["index_url"],
                }
            )

        stage, severity = _classify_distress(
            pay_code=pay_code,
            prop_status_code=prop_status_code,
            workout_code=workout_code,
            ss_date=ss_date,
            ara=ara,
            haircut_pct=haircut_pct,
            dscr=dscr,
        )

        # ---- 3. DISTRESSED PROPERTIES (>= $2M) ----
        if severity > 0:
            pay_label = PAYMENT_STATUS_MAP.get(pay_code, (pay_code or "Unknown", 0))[0]
            workout_label = WORKOUT_STRATEGY_MAP.get(workout_code, "")
            distressed.append(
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
                    "coupon_pct": coupon_pct,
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
                    "largest_tenant_pct": lt_pct,
                    "largest_tenant_exp": lt_exp,
                    "tenant_cliff_flag": tenant_cliff_flag,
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
                    "last_seen": today_str,
                }
            )

        # ---- 4. MATURITY WALL PREDICTOR (performing loans >= $5M maturing in <= 18 months) ----
        months_to_mat = _months_until(maturity_date, now_utc)
        if (
            severity == 0
            and end_bal >= min_maturity_balance
            and months_to_mat is not None
            and 0.0 <= months_to_mat <= 18.0
        ):
            stress_score, implied_dscr = _compute_refi_stress(
                coupon_pct=coupon_pct,
                dscr=dscr,
                occ_pct=occ_pct,
                months_to_mat=months_to_mat,
                prop_type=prop_type,
                tenant_cliff=tenant_cliff_flag,
                refi_rate=refi_rate,
            )
            # Only surface loans with meaningful refi stress (>= 30)
            if stress_score >= 30:
                maturity_wall.append(
                    {
                        "id": "mat_" + prop_id,
                        "property_id": prop_id,
                        "name": prop_name,
                        "address": address,
                        "city": city,
                        "state": state,
                        "zip": zip_code,
                        "property_type": prop_type,
                        "loan_balance": round(end_bal, 2),
                        "coupon_pct": coupon_pct,
                        "dscr": dscr,
                        "implied_refi_dscr": implied_dscr,
                        "occupancy_pct": occ_pct,
                        "maturity_date": maturity_date,
                        "months_to_maturity": months_to_mat,
                        "refi_stress_score": stress_score,
                        "largest_tenant": largest_tenant,
                        "largest_tenant_pct": lt_pct,
                        "largest_tenant_exp": lt_exp,
                        "tenant_cliff_flag": tenant_cliff_flag,
                        "servicer": servicer,
                        "trust_name": filing["trust_name"],
                        "source_url": filing["index_url"],
                        "last_seen": today_str,
                    }
                )

    return {
        "distressed": distressed,
        "maturity_wall": maturity_wall,
        "realized_losses": realized_losses,
        "tenant_cliffs": tenant_cliffs,
    }


def _dedupe_by_id(items: list[dict[str, Any]], sum_balance: bool = True) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        pid = item["id"]
        if pid not in by_id:
            if "trust_name" in item:
                item["trusts"] = [item["trust_name"]]
            by_id[pid] = item
        else:
            existing = by_id[pid]
            if "trust_name" in item and item["trust_name"] not in existing.get("trusts", []):
                existing.setdefault("trusts", []).append(item["trust_name"])
                if sum_balance and "loan_balance" in item and "loan_balance" in existing:
                    existing["loan_balance"] = round(existing["loan_balance"] + item["loan_balance"], 2)
                if sum_balance and "original_balance" in item and "original_balance" in existing:
                    existing["original_balance"] = round(existing["original_balance"] + item["original_balance"], 2)
            if item.get("severity", 0) > existing.get("severity", 0):
                existing["severity"] = item["severity"]
                existing["distress_stage"] = item["distress_stage"]
            if item.get("refi_stress_score", 0) > existing.get("refi_stress_score", 0):
                existing["refi_stress_score"] = item["refi_stress_score"]
    return list(by_id.values())


def fetch_cmbs_bundle(
    max_trusts: int = 800,
    min_balance: float = 2_000_000.0,
    cache_path: Path | None = None,
    lookback_days: int = 30,
    ignore_cache: bool = False,
    refi_rate: float = 6.75,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Discover and parse CMBS filings into all 4 datasets."""
    filings = discover_recent_cmbs_filings(
        max_filings=max_trusts, pages=3, lookback_days=lookback_days
    )

    parsed_cache: dict[str, str] = {}
    if not ignore_cache and cache_path and cache_path.exists():
        try:
            parsed_cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            parsed_cache = {}

    to_fetch = [f for f in filings if f"{f['cik']}:{f['accession']}" not in parsed_cache]

    raw_distressed: list[dict[str, Any]] = []
    raw_maturity: list[dict[str, Any]] = []
    raw_losses: list[dict[str, Any]] = []
    raw_cliffs: list[dict[str, Any]] = []

    trusts_parsed = 0
    cmbs_xml_count = 0

    def _worker(filing: dict[str, str]) -> tuple[dict[str, str], dict[str, list[dict[str, Any]]]]:
        time.sleep(0.12)
        return filing, parse_cmbs_filing(filing, min_balance=min_balance, refi_rate=refi_rate)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_worker, f) for f in to_fetch]
        for fut in as_completed(futures):
            try:
                filing, bundle = fut.result()
            except Exception:
                continue
            trusts_parsed += 1
            parsed_cache[f"{filing['cik']}:{filing['accession']}"] = filing["filing_date"]
            if any(bundle.values()):
                cmbs_xml_count += 1
            raw_distressed.extend(bundle["distressed"])
            raw_maturity.extend(bundle["maturity_wall"])
            raw_losses.extend(bundle["realized_losses"])
            raw_cliffs.extend(bundle["tenant_cliffs"])

    if cache_path:
        if len(parsed_cache) > 1500:
            items = sorted(parsed_cache.items(), key=lambda kv: kv[1], reverse=True)[:1500]
            parsed_cache = dict(items)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(parsed_cache, indent=2), encoding="utf-8")

    distressed = sorted(
        _dedupe_by_id(raw_distressed, sum_balance=True),
        key=lambda x: (-x["severity"], -x["loan_balance"]),
    )
    maturity_wall = sorted(
        _dedupe_by_id(raw_maturity, sum_balance=True),
        key=lambda x: (-x["refi_stress_score"], x["months_to_maturity"], -x["loan_balance"]),
    )
    realized_losses = sorted(
        _dedupe_by_id(raw_losses, sum_balance=False),
        key=lambda x: (x["liquidation_date"], x["realized_loss"]),
        reverse=True,
    )
    tenant_cliffs = sorted(
        _dedupe_by_id(raw_cliffs, sum_balance=True),
        key=lambda x: (x["months_to_exp"], -x["loan_balance"]),
    )

    meta = {
        "filings_discovered": len(filings),
        "filings_cached_skipped": len(filings) - len(to_fetch),
        "trusts_scanned": trusts_parsed,
        "cmbs_trusts_with_data": cmbs_xml_count,
        "distressed_count": len(distressed),
        "maturity_wall_count": len(maturity_wall),
        "realized_losses_count": len(realized_losses),
        "tenant_cliffs_count": len(tenant_cliffs),
    }
    return {
        "distressed": distressed,
        "maturity_wall": maturity_wall,
        "realized_losses": realized_losses,
        "tenant_cliffs": tenant_cliffs,
    }, meta
