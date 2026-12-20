"""FDIC Bank Call Reports API & FRED Live Macro Indicators.

Covers the ~50% US Bank CRE slice + live macro credit/rate benchmarks:
  - FDIC Call Reports (banks.data.fdic.gov/api/financials): top CRE-stressed US banks
    ranked by CRE-to-Equity concentration, Foreclosed Real Estate Owned (ORE), and Noncurrent Loans.
  - FRED CSV endpoints: 10-Year Treasury (DGS10), Fed Funds (DFF), High-Yield OAS (BAMLH0A0HYM2).
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = "CREDistressRadar/1.0"


def _fetch_fred_latest(series_id: str) -> dict[str, Any] | None:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as r:
            lines = [
                ln.strip()
                for ln in r.read().decode("utf-8", errors="replace").splitlines()
                if ln.strip() and not ln.strip().endswith(",.")
            ]
        if len(lines) < 3:
            return None
        d_curr, v_curr = lines[-1].split(",")[:2]
        d_prev, v_prev = lines[-2].split(",")[:2]
        curr_val = round(float(v_curr), 2)
        prev_val = round(float(v_prev), 2)
        return {
            "series_id": series_id,
            "date": d_curr,
            "value": curr_val,
            "prev_value": prev_val,
            "change": round(curr_val - prev_val, 2),
        }
    except Exception:
        return None


def fetch_macro_indicators() -> dict[str, Any]:
    """Fetch live 10Y Treasury, Fed Funds, and HY Credit Spreads from FRED."""
    dgs10 = _fetch_fred_latest("DGS10")
    dff = _fetch_fred_latest("DFF")
    hy_oas = _fetch_fred_latest("BAMLH0A0HYM2")

    ten_yr = dgs10["value"] if dgs10 else 4.50
    # Typical CMBS / commercial refi rate benchmark = 10Y Treasury + 225 bps
    implied_refi_rate = round(ten_yr + 2.25, 2)

    return {
        "ten_year_treasury": dgs10,
        "fed_funds": dff,
        "hy_credit_spread": hy_oas,
        "implied_cre_refi_rate": implied_refi_rate,
    }


def _discover_latest_fdic_repdte() -> str:
    url = (
        "https://banks.data.fdic.gov/api/financials"
        "?filters=ACTIVE:1&fields=REPDTE&sort_by=REPDTE&sort_order=DESC&limit=1"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        rows = data.get("data") or []
        if rows:
            return str(rows[0]["data"]["REPDTE"])
    except Exception:
        pass
    return "20260930"


def fetch_fdic_stressed_cre_banks(limit: int = 80) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch US banks (>= $1B assets) with highest CRE concentration, Foreclosed ORE, & noncurrent ratios."""
    repdte = _discover_latest_fdic_repdte()
    fields = "CERT,NAME,CITY,STALP,REPDTE,ASSET,EQ,LNRECONS,LNREMULT,LNRENRES,ORE,NCLNLS,NCLNLSR"

    # Pull top 150 by Foreclosed ORE and top 150 by Noncurrent Loans for banks >= $1B assets ($1,000,000 in $000s)
    combined: dict[str, dict[str, Any]] = {}
    for sort_field in ("ORE", "NCLNLSR"):
        filters = urllib.parse.quote(f"REPDTE:{repdte} AND ASSET:[1000000 TO *]")
        url = (
            f"https://banks.data.fdic.gov/api/financials"
            f"?filters={filters}&fields={fields}&sort_by={sort_field}&sort_order=DESC&limit=150"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as r:
                payload = json.loads(r.read().decode("utf-8"))
            for row in payload.get("data") or []:
                d = row.get("data") or {}
                cert = str(d.get("CERT") or "")
                if cert:
                    combined[cert] = d
        except Exception:
            continue

    banks: list[dict[str, Any]] = []
    for cert, d in combined.items():
        # FDIC reports dollar fields in thousands ($000)
        assets = float(d.get("ASSET") or 0) * 1000.0
        equity = float(d.get("EQ") or 0) * 1000.0
        const_loans = float(d.get("LNRECONS") or 0) * 1000.0
        multi_loans = float(d.get("LNREMULT") or 0) * 1000.0
        nonres_loans = float(d.get("LNRENRES") or 0) * 1000.0
        ore = float(d.get("ORE") or 0) * 1000.0
        noncurrent = float(d.get("NCLNLS") or 0) * 1000.0
        ncl_ratio = round(float(d.get("NCLNLSR") or 0), 2)

        total_cre = const_loans + multi_loans + nonres_loans
        if total_cre <= 0 or equity <= 0:
            continue

        cre_to_equity = round((total_cre / equity) * 100.0, 1)
        ore_to_equity = round((ore / equity) * 100.0, 2)

        # Compute 0-100 CRE Bank Stress Score
        score = 0
        if cre_to_equity >= 400:
            score += 38
        elif cre_to_equity >= 300:
            score += 28
        elif cre_to_equity >= 200:
            score += 15
        if ore_to_equity >= 5.0:
            score += 32
        elif ore_to_equity >= 2.0:
            score += 22
        elif ore_to_equity >= 0.5:
            score += 12
        if ncl_ratio >= 2.5:
            score += 30
        elif ncl_ratio >= 1.5:
            score += 20
        elif ncl_ratio >= 0.8:
            score += 10

        # Filter to meaningful CRE exposure or ORE stress
        if cre_to_equity < 150 and ore < 10_000_000 and ncl_ratio < 1.5:
            continue

        rep_fmt = f"{repdte[:4]}-{repdte[4:6]}-{repdte[6:8]}" if len(repdte) == 8 else repdte
        banks.append(
            {
                "cert": cert,
                "name": str(d.get("NAME") or "").title(),
                "city": str(d.get("CITY") or "").title(),
                "state": str(d.get("STALP") or "").upper(),
                "report_date": rep_fmt,
                "assets": round(assets, 2),
                "equity": round(equity, 2),
                "total_cre": round(total_cre, 2),
                "construction_loans": round(const_loans, 2),
                "multifamily_loans": round(multi_loans, 2),
                "nonres_cre_loans": round(nonres_loans, 2),
                "cre_to_equity_pct": cre_to_equity,
                "ore_amount": round(ore, 2),
                "ore_to_equity_pct": ore_to_equity,
                "noncurrent_loans": round(noncurrent, 2),
                "noncurrent_ratio_pct": ncl_ratio,
                "stress_score": min(100, score),
                "fdic_url": f"https://banks.data.fdic.gov/bankfind-suite/bankfind/details/{cert}",
            }
        )

    banks.sort(key=lambda x: (-x["stress_score"], -x["ore_amount"], -x["cre_to_equity_pct"]))
    top_banks = banks[:limit]

    meta = {
        "report_date": repdte,
        "banks_evaluated": len(combined),
        "stressed_banks_returned": len(top_banks),
        "over_300pct_cre_count": sum(1 for b in top_banks if b["cre_to_equity_pct"] >= 300.0),
        "total_ore_top_banks": round(sum(b["ore_amount"] for b in top_banks), 2),
    }
    return top_banks, meta
