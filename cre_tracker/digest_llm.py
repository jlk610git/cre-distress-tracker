"""Daily LLM Executive Summary Digest for CRE Distress Radar.

Uses Gemini (GEMINI_API_KEY) or OpenAI (OPENAI_API_KEY) if configured in environment
(e.g. GitHub Actions Secrets). Automatically falls back to a crisp deterministic
institutional digest when no API key is configured, so the top digest banner is
always populated and accurate.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any


def _fmt_m(val: float | None) -> str:
    if not val:
        return "$0"
    if val >= 1e9:
        return f"${val / 1e9:.2f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    return f"${val:,.0f}"


def _build_prompt_context(
    run_date: str,
    kpis: dict[str, Any],
    today_changes: list[dict[str, Any]],
    properties: list[dict[str, Any]],
    maturity_wall: list[dict[str, Any]],
    fdic_banks: list[dict[str, Any]],
    macro: dict[str, Any],
) -> str:
    new_props = [c for c in today_changes if c.get("type") == "new_property"][:8]
    escalations = [c for c in today_changes if c.get("type") in ("status_escalation", "valuation_cut", "special_servicing")][:6]
    top_props = properties[:6]
    top_mat = maturity_wall[:4]
    top_banks = fdic_banks[:4]

    summary_data = {
        "run_date": run_date,
        "kpis": {
            "total_distressed_properties": kpis.get("total_properties"),
            "total_distressed_debt": _fmt_m(kpis.get("total_distressed_debt")),
            "direct_deals_2m_10m": kpis.get("direct_deals_count"),
            "foreclosure_reo_count": kpis.get("foreclosure_reo_count"),
            "avg_appraisal_haircut_pct": kpis.get("avg_valuation_haircut_pct"),
            "avg_realized_recovery_cents": kpis.get("avg_recovery_cents"),
            "maturity_wall_debt_18mo": _fmt_m(kpis.get("maturity_wall_debt")),
            "maturity_wall_count": kpis.get("maturity_wall_count"),
            "tenant_cliffs_count": kpis.get("tenant_cliffs_count"),
            "new_changes_today": len(today_changes),
        },
        "macro": {
            "10y_treasury": (macro.get("ten_year_treasury") or {}).get("value"),
            "implied_cre_refi_rate": macro.get("implied_cre_refi_rate"),
        },
        "new_properties_today": [
            {
                "name": c.get("title"),
                "location": c.get("location"),
                "type": c.get("property_type"),
                "loan": _fmt_m(c.get("loan_balance")),
                "stage": c.get("new_value"),
            }
            for c in new_props
        ],
        "escalations_and_cuts": [
            {"name": c.get("title"), "summary": c.get("summary")} for c in escalations
        ],
        "largest_distressed": [
            {
                "name": p.get("name"),
                "loc": f"{p.get('city')}, {p.get('state')}",
                "type": p.get("property_type"),
                "stage": p.get("distress_stage"),
                "loan": _fmt_m(p.get("loan_balance")),
                "haircut_pct": p.get("haircut_pct"),
            }
            for p in top_props
        ],
        "top_maturity_wall": [
            {
                "name": m.get("name"),
                "loc": f"{m.get('city')}, {m.get('state')}",
                "loan": _fmt_m(m.get("loan_balance")),
                "matures": m.get("maturity_date"),
                "coupon": m.get("coupon_pct"),
                "implied_dscr": m.get("implied_refi_dscr"),
            }
            for m in top_mat
        ],
        "most_stressed_fdic_banks": [
            {
                "name": b.get("name"),
                "state": b.get("state"),
                "cre_to_equity_pct": b.get("cre_to_equity_pct"),
                "foreclosed_ore": _fmt_m(b.get("ore_amount")),
            }
            for b in top_banks
        ],
    }
    return json.dumps(summary_data, indent=2)


def _call_gemini(api_key: str, context_json: str) -> dict[str, Any] | None:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={api_key}"
    )
    prompt = (
        "You are a senior distressed commercial real estate (CRE) & special-situations analyst. "
        "Given today's live CMBS, Maturity Wall, FDIC Bank, and Macro data below, write a razor-sharp "
        "daily executive digest for an investor.\n"
        "Return ONLY valid JSON with this exact schema:\n"
        '{"headline": "one punchy 12-18 word headline summarizing today\'s biggest signal", '
        '"bullets": ["3 to 4 concise, data-packed bullets covering new properties/escalations, clearing prices/haircuts, maturity wall/refi pressure, and FDIC bank stress"], '
        '"actionable_watch": "one concrete 1-sentence takeaway on what to watch or trade next"}\n\n'
        f"DATA:\n{context_json}"
    )
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
        }
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            res = json.loads(r.read().decode("utf-8"))
        text = res["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        if parsed.get("headline") and isinstance(parsed.get("bullets"), list):
            parsed["engine"] = "Gemini 2.5 Flash LLM"
            return parsed
    except Exception:
        return None
    return None


def _call_openai(api_key: str, context_json: str) -> dict[str, Any] | None:
    url = "https://api.openai.com/v1/chat/completions"
    prompt = (
        "You are a senior distressed CRE & special-situations analyst. "
        "Return ONLY valid JSON with schema: "
        '{"headline": "...", "bullets": ["...", "...", "...", "..."], "actionable_watch": "..."} '
        f"summarizing today's live CRE distress data:\n{context_json}"
    )
    body = json.dumps(
        {
            "model": "gpt-4o-mini",
            "response_format": {"type": "json_object"},
            "temperature": 0.3,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            res = json.loads(r.read().decode("utf-8"))
        parsed = json.loads(res["choices"][0]["message"]["content"])
        if parsed.get("headline") and isinstance(parsed.get("bullets"), list):
            parsed["engine"] = "OpenAI GPT-4o-mini LLM"
            return parsed
    except Exception:
        return None
    return None


def _deterministic_digest(
    run_date: str,
    kpis: dict[str, Any],
    today_changes: list[dict[str, Any]],
    properties: list[dict[str, Any]],
    maturity_wall: list[dict[str, Any]],
    fdic_banks: list[dict[str, Any]],
    macro: dict[str, Any],
) -> dict[str, Any]:
    new_props = [c for c in today_changes if c.get("type") == "new_property"]
    escalations = [
        c for c in today_changes if c.get("type") in ("status_escalation", "valuation_cut", "special_servicing")
    ]
    refi_rate = macro.get("implied_cre_refi_rate", 6.75)
    ten_yr = (macro.get("ten_year_treasury") or {}).get("value")

    top_new = new_props[:3]
    if top_new:
        new_str = ", ".join(
            f"{c['title']} ({c.get('location') or 'US'}, {_fmt_m(c.get('loan_balance'))} — {c.get('new_value')})"
            for c in top_new
        )
        b1 = f"New Distress Additions ({len(new_props)} logged today): Led by {new_str}."
    else:
        top3 = properties[:3]
        top_str = ", ".join(
            f"{p['name']} ({p['city']}, {p['state']} — {_fmt_m(p['loan_balance'])})" for p in top3
        )
        b1 = f"Active Distress Footprint: {kpis.get('total_properties', 0)} CMBS properties ({_fmt_m(kpis.get('total_distressed_debt'))}), led by {top_str}."

    if escalations:
        esc_str = "; ".join(f"{c['title']}: {c['summary']}" for c in escalations[:2])
        b2 = f"Escalations & Appraisal Cuts ({len(escalations)}): {esc_str}."
    else:
        b2 = (
            f"Valuation & Clearing Reality: Active distressed loans average a -{kpis.get('avg_valuation_haircut_pct', 0)}% "
            f"appraisal haircut, while actual liquidated CMBS trusts are clearing at {kpis.get('avg_recovery_cents', 0)}¢ on the dollar."
        )

    rate_txt = f"10Y Treasury at {ten_yr}% (implied CRE refi rate ~{refi_rate}%)" if ten_yr else f"implied CRE refi rate ~{refi_rate}%"
    b3 = (
        f"Forward Maturity Wall & Cliffs: {_fmt_m(kpis.get('maturity_wall_debt'))} across "
        f"{kpis.get('maturity_wall_count', 0)} performing loans face refi stress over the next 18 months with {rate_txt}, "
        f"alongside {kpis.get('tenant_cliffs_count', 0)} anchor tenant lease cliffs (≥25% NRA)."
    )

    if fdic_banks:
        b0 = fdic_banks[0]
        over300 = sum(1 for b in fdic_banks if b.get("cre_to_equity_pct", 0) >= 300)
        b4 = (
            f"FDIC Bank CRE Stress: {over300} tracked US banks exceed the 300% CRE-to-Equity regulatory threshold; "
            f"top stress signal is {b0['name']} ({b0['state']}) at {b0['cre_to_equity_pct']}% CRE/Equity with {_fmt_m(b0['ore_amount'])} in foreclosed ORE."
        )
    else:
        b4 = f"Direct Deal Pipeline: {kpis.get('direct_deals_count', 0)} distressed properties sit in the lower-competition $2M–$10M direct acquisition sweet spot."

    headline = (
        f"{run_date} Brief: {_fmt_m(kpis.get('total_distressed_debt'))} Distressed CMBS Across "
        f"{kpis.get('total_properties', 0)} Properties · {len(today_changes)} New Signals Today"
    )
    action = (
        f"Watch the {kpis.get('direct_deals_count', 0)} properties in the $2M–$10M direct band and "
        f"{kpis.get('foreclosure_reo_count', 0)} active Foreclosure/REO assets clearing near "
        f"{kpis.get('avg_recovery_cents', 0)}¢ on the dollar."
    )
    return {
        "run_date": run_date,
        "headline": headline,
        "bullets": [b1, b2, b3, b4],
        "actionable_watch": action,
        "engine": "Automated Analyst Digest (add GEMINI_API_KEY or OPENAI_API_KEY secret for live LLM prose)",
    }


def generate_daily_digest(
    run_date: str,
    kpis: dict[str, Any],
    today_changes: list[dict[str, Any]],
    properties: list[dict[str, Any]],
    maturity_wall: list[dict[str, Any]],
    fdic_banks: list[dict[str, Any]],
    macro: dict[str, Any],
) -> dict[str, Any]:
    """Generate executive daily digest via Gemini/OpenAI if key is set, else deterministic summary."""
    ctx = _build_prompt_context(
        run_date, kpis, today_changes, properties, maturity_wall, fdic_banks, macro
    )

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        res = _call_gemini(gemini_key, ctx)
        if res:
            res["run_date"] = run_date
            return res

    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if openai_key:
        res = _call_openai(openai_key, ctx)
        if res:
            res["run_date"] = run_date
            return res

    return _deterministic_digest(
        run_date, kpis, today_changes, properties, maturity_wall, fdic_banks, macro
    )
