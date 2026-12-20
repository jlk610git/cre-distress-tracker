#!/usr/bin/env python3
"""Daily updater for the Nationwide CRE Distress & Alpha Terminal.

Fetches:
  1. SEC EDGAR Form ABS-EE (CMBS XML):
       - Distressed properties (>= $2M, covering both $2M-$10M direct deals & $10M+ trophies)
       - Maturity Wall Predictor (performing loans >= $5M maturing in <= 18 months with refi stress)
       - Realized Losses & Clearing Prices (actual trust loss severity & cents/$1 recovery)
       - Anchor Tenant Cliff Alerts (largest tenant >= 25% of NRA expiring in <= 18 months)
  2. Public CRE Tickers (24 Office REITs, Mortgage REITs, Hotel/Retail REITs & CRE Regional Banks)
  3. CRE Distress, Auctions & Chapter 11 News Wire (RSS)

Writes static JSON files into docs/data/ for GitHub Pages and maintains rolling history.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cre_tracker.diff_engine import compute_daily_changes, merge_changelog
from cre_tracker.digest_llm import generate_daily_digest
from cre_tracker.edgar_cmbs import fetch_cmbs_bundle
from cre_tracker.fdic_macro import fetch_fdic_stressed_cre_banks, fetch_macro_indicators
from cre_tracker.geocoder import Geocoder
from cre_tracker.news_wire import fetch_cre_news_wire
from cre_tracker.public_tickers import fetch_public_cre_tickers


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _find_previous_snapshot(history_dir: Path, today: str) -> dict[str, Any] | None:
    if not history_dir.exists():
        return None
    snaps = sorted(history_dir.glob("snapshot_*.json"), reverse=True)
    for s in snaps:
        if today not in s.name:
            return _load_json(s, None)
    if snaps:
        return _load_json(snaps[0], None)
    return None


def _merge_rolling(
    prev_items: list[dict[str, Any]],
    fresh_items: list[dict[str, Any]],
    today: str,
    retention_days: int = 45,
    date_field: str = "last_seen",
) -> list[dict[str, Any]]:
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=retention_days)).strftime(
        "%Y-%m-%d"
    )
    merged: dict[str, dict[str, Any]] = {}
    for item in prev_items:
        if (item.get(date_field) or today) >= cutoff:
            merged[item["id"]] = item

    for item in fresh_items:
        pid = item["id"]
        if pid in merged:
            item["first_seen"] = merged[pid].get("first_seen") or merged[pid].get(date_field) or today
            if "trusts" in item or "trusts" in merged[pid]:
                item["trusts"] = list(
                    dict.fromkeys(item.get("trusts", []) + merged[pid].get("trusts", []))
                )
        else:
            item["first_seen"] = today
        merged[pid] = item

    return list(merged.values())


def _build_clearing_benchmarks(losses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate realized CMBS clearing prices (cents on the dollar) by property type."""
    buckets: dict[str, dict[str, Any]] = {}
    for row in losses:
        pt = row.get("property_type") or "Other"
        b = buckets.setdefault(
            pt,
            {"property_type": pt, "count": 0, "orig_debt": 0.0, "total_loss": 0.0, "recoveries": []},
        )
        b["count"] += 1
        b["orig_debt"] += row.get("original_balance") or 0.0
        b["total_loss"] += row.get("realized_loss") or 0.0
        b["recoveries"].append(row.get("recovery_cents") or 0.0)

    out: list[dict[str, Any]] = []
    for b in buckets.values():
        w_loss_pct = round(min(100.0, (b["total_loss"] / b["orig_debt"]) * 100.0), 1) if b["orig_debt"] > 0 else 0.0
        w_rec = round(max(0.0, 100.0 - w_loss_pct), 1)
        avg_rec = round(sum(b["recoveries"]) / len(b["recoveries"]), 1) if b["recoveries"] else 0.0
        out.append(
            {
                "property_type": b["property_type"],
                "count": b["count"],
                "orig_debt": round(b["orig_debt"], 2),
                "total_loss": round(b["total_loss"], 2),
                "weighted_loss_severity_pct": w_loss_pct,
                "weighted_recovery_cents": w_rec,
                "avg_recovery_cents": avg_rec,
            }
        )
    out.sort(key=lambda x: -x["total_loss"])
    return out


def _build_kpis(
    properties: list[dict[str, Any]],
    maturity_wall: list[dict[str, Any]],
    realized_losses: list[dict[str, Any]],
    tenant_cliffs: list[dict[str, Any]],
    tickers: list[dict[str, Any]],
    news: list[dict[str, Any]],
    today_changes: list[dict[str, Any]],
) -> dict[str, Any]:
    total_debt = sum(p.get("loan_balance") or 0 for p in properties)
    foreclosure_reo = sum(1 for p in properties if p.get("severity", 0) >= 5)
    special_servicing = sum(
        1 for p in properties if p.get("special_servicer_date") or p.get("severity", 0) >= 3
    )
    direct_deals = sum(1 for p in properties if 2_000_000 <= (p.get("loan_balance") or 0) < 10_000_000)

    haircuts = [
        p["haircut_pct"]
        for p in properties
        if p.get("haircut_pct") is not None and p["haircut_pct"] > 0
    ]
    avg_haircut = round(sum(haircuts) / len(haircuts), 1) if haircuts else 0.0

    mat_debt = sum(m.get("loan_balance") or 0 for m in maturity_wall)
    total_loss_orig = sum(l.get("original_balance") or 0 for l in realized_losses)
    total_loss_amt = sum(l.get("realized_loss") or 0 for l in realized_losses)
    avg_recovery_cents = (
        round(max(0.0, 100.0 - (total_loss_amt / total_loss_orig) * 100.0), 1)
        if total_loss_orig > 0
        else 0.0
    )

    by_type: dict[str, int] = {}
    by_state: dict[str, float] = {}
    for p in properties:
        pt = p.get("property_type") or "Other"
        by_type[pt] = by_type.get(pt, 0) + 1
        st = p.get("state") or "US"
        by_state[st] = round(by_state.get(st, 0.0) + (p.get("loan_balance") or 0.0), 2)

    return {
        "total_properties": len(properties),
        "direct_deals_count": direct_deals,
        "total_distressed_debt": round(total_debt, 2),
        "foreclosure_reo_count": foreclosure_reo,
        "special_servicing_count": special_servicing,
        "avg_valuation_haircut_pct": avg_haircut,
        "maturity_wall_count": len(maturity_wall),
        "maturity_wall_debt": round(mat_debt, 2),
        "realized_losses_count": len(realized_losses),
        "realized_losses_total": round(total_loss_amt, 2),
        "avg_recovery_cents": avg_recovery_cents,
        "tenant_cliffs_count": len(tenant_cliffs),
        "ticker_alerts_count": sum(1 for t in tickers if t.get("has_distress_item")),
        "news_count": len(news),
        "new_changes_today": len(today_changes),
        "by_property_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
        "top_states_by_debt": dict(sorted(by_state.items(), key=lambda kv: -kv[1])[:12]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Update Nationwide CRE Distress & Alpha Terminal data.")
    parser.add_argument("--max-trusts", type=int, default=800, help="Max CMBS trusts to scan per run")
    parser.add_argument("--lookback-days", type=int, default=30, help="SEC daily-index trading days to scan")
    parser.add_argument(
        "--min-balance",
        type=float,
        default=2_000_000.0,
        help="Minimum current loan balance in USD (default: $2M)",
    )
    parser.add_argument("--ignore-cache", action="store_true", help="Re-parse cached CMBS filings")
    parser.add_argument("--regeocode", action="store_true", help="Force re-geocoding all properties")
    parser.add_argument("--no-nominatim", action="store_true", help="Skip live Nominatim lookups")
    args = parser.parse_args()

    now_utc = datetime.now(timezone.utc)
    today = now_utc.strftime("%Y-%m-%d")
    updated_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    data_dir = ROOT / "data"
    history_dir = data_dir / "history"
    docs_data_dir = ROOT / "docs" / "data"
    history_dir.mkdir(parents=True, exist_ok=True)
    docs_data_dir.mkdir(parents=True, exist_ok=True)

    print("Fetching live FRED Macro rates (10Y Treasury, Fed Funds, HY Spread)...")
    macro = fetch_macro_indicators()
    live_refi_rate = macro.get("implied_cre_refi_rate", 6.75)
    print(f"  Macro: 10Y={(macro.get('ten_year_treasury') or {}).get('value')}% | Implied CRE Refi Rate={live_refi_rate}%")

    print(
        f"[{updated_iso}] Scanning SEC EDGAR Form ABS-EE "
        f"(max {args.max_trusts} trusts, {args.lookback_days} trading days, min ${args.min_balance/1e6:.0f}M)..."
    )
    cmbs_bundle, cmbs_meta = fetch_cmbs_bundle(
        max_trusts=args.max_trusts,
        min_balance=args.min_balance,
        cache_path=data_dir / "parsed_filings.json",
        lookback_days=args.lookback_days,
        ignore_cache=args.ignore_cache,
        refi_rate=live_refi_rate,
    )
    print(f"  CMBS meta: {cmbs_meta}")

    print("Fetching FDIC Troubled CRE Banks (Call Reports API)...")
    fdic_banks, fdic_meta = fetch_fdic_stressed_cre_banks(limit=80)
    print(f"  FDIC meta: {fdic_meta}")

    print("Fetching Public CRE Tickers (24 REITs / mREITs / CRE Banks + 8-K Snippets)...")
    public_tickers, ticker_meta = fetch_public_cre_tickers(lookback_days=90)
    print(f"  Tickers meta: {ticker_meta}")

    print("Fetching CRE Distress, Auctions & Chapter 11 Wire...")
    news_items, news_meta = fetch_cre_news_wire(max_items=75)
    print(f"  News meta: {news_meta}")

    prev_snapshot = _find_previous_snapshot(history_dir, today)
    prev_props = prev_snapshot.get("properties", []) if prev_snapshot else []
    prev_mat = prev_snapshot.get("maturity_wall", []) if prev_snapshot else []
    prev_losses = prev_snapshot.get("realized_losses", []) if prev_snapshot else []
    prev_cliffs = prev_snapshot.get("tenant_cliffs", []) if prev_snapshot else []

    merged_props = sorted(
        _merge_rolling(prev_props, cmbs_bundle["distressed"], today, retention_days=45),
        key=lambda x: (-x.get("severity", 0), -(x.get("loan_balance") or 0)),
    )
    merged_mat = sorted(
        _merge_rolling(prev_mat, cmbs_bundle["maturity_wall"], today, retention_days=45),
        key=lambda x: (-x.get("refi_stress_score", 0), x.get("months_to_maturity", 99), -(x.get("loan_balance") or 0)),
    )
    merged_losses = sorted(
        _merge_rolling(prev_losses, cmbs_bundle["realized_losses"], today, retention_days=3650, date_field="liquidation_date"),
        key=lambda x: (x.get("liquidation_date", ""), x.get("realized_loss", 0)),
        reverse=True,
    )[:300]
    merged_cliffs = sorted(
        _merge_rolling(prev_cliffs, cmbs_bundle["tenant_cliffs"], today, retention_days=45, date_field="first_seen"),
        key=lambda x: (x.get("months_to_exp", 99), -(x.get("loan_balance") or 0)),
    )

    print(f"Geocoding {len(merged_props)} distressed + {len(merged_mat)} maturity-wall + {len(news_items)} news...")
    geocoder = Geocoder(
        cache_path=data_dir / "geocode_cache.json",
        use_nominatim=not args.no_nominatim,
        max_new_lookups=15,
    )
    for row in merged_props + merged_mat:
        if args.regeocode or row.get("lat") is None or row.get("lon") is None:
            lat, lon = geocoder.geocode(
                name=row.get("name", ""),
                address=row.get("address", ""),
                city=row.get("city", ""),
                state=row.get("state", ""),
                zip_code=row.get("zip", ""),
            )
            row["lat"] = lat
            row["lon"] = lon

    for n in news_items:
        lat, lon = geocoder.geocode(
            name=n.get("title", ""),
            address="",
            city=n.get("city", ""),
            state=n.get("state", ""),
        )
        n["lat"] = lat
        n["lon"] = lon
    geocoder.save()

    today_changes = compute_daily_changes(
        prev_snapshot=prev_snapshot,
        curr_properties=merged_props,
        curr_news=news_items,
        run_date=today,
    )
    existing_changes_doc = _load_json(docs_data_dir / "changes.json", {"changes": []})
    all_changes = merge_changelog(
        existing_changes=existing_changes_doc.get("changes", []),
        new_changes=today_changes,
        max_entries=350,
    )

    clearing_benchmarks = _build_clearing_benchmarks(merged_losses)
    kpis = _build_kpis(
        properties=merged_props,
        maturity_wall=merged_mat,
        realized_losses=merged_losses,
        tenant_cliffs=merged_cliffs,
        tickers=public_tickers,
        news=news_items,
        today_changes=today_changes,
    )

    print("Generating Daily Executive Summary Digest...")
    daily_digest = generate_daily_digest(
        run_date=today,
        kpis=kpis,
        today_changes=today_changes,
        properties=merged_props,
        maturity_wall=merged_mat,
        fdic_banks=fdic_banks,
        macro=macro,
    )

    latest_payload = {
        "updated_at": updated_iso,
        "run_date": today,
        "daily_digest": daily_digest,
        "macro": macro,
        "kpis": kpis,
        "meta": {
            "cmbs": cmbs_meta,
            "fdic": fdic_meta,
            "tickers": ticker_meta,
            "news": news_meta,
            "min_balance": args.min_balance,
        },
        "properties": merged_props,
        "maturity_wall": merged_mat,
        "realized_losses": merged_losses,
        "clearing_benchmarks": clearing_benchmarks,
        "tenant_cliffs": merged_cliffs,
        "fdic_banks": fdic_banks,
        "public_tickers": public_tickers,
        "news": news_items,
    }
    changes_payload = {
        "updated_at": updated_iso,
        "run_date": today,
        "today_count": len([c for c in all_changes if c.get("date") == today]),
        "total_count": len(all_changes),
        "changes": all_changes,
    }

    (docs_data_dir / "latest.json").write_text(json.dumps(latest_payload, indent=2), encoding="utf-8")
    (docs_data_dir / "changes.json").write_text(json.dumps(changes_payload, indent=2), encoding="utf-8")
    (history_dir / f"snapshot_{today}.json").write_text(
        json.dumps(
            {
                "run_date": today,
                "updated_at": updated_iso,
                "properties": merged_props,
                "maturity_wall": merged_mat,
                "realized_losses": merged_losses,
                "tenant_cliffs": merged_cliffs,
                "news": news_items,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    snaps = sorted(history_dir.glob("snapshot_*.json"), reverse=True)
    for old_snap in snaps[60:]:
        old_snap.unlink(missing_ok=True)

    print(
        f"Done! {kpis['total_properties']} distressed (${kpis['total_distressed_debt']/1e9:.2f}B, "
        f"{kpis['direct_deals_count']} $2M-$10M deals), "
        f"{kpis['maturity_wall_count']} maturity wall (${kpis['maturity_wall_debt']/1e9:.2f}B), "
        f"{kpis['realized_losses_count']} realized losses ({kpis['avg_recovery_cents']}c avg recovery), "
        f"{kpis['tenant_cliffs_count']} tenant cliffs, {len(public_tickers)} tickers, {len(news_items)} news."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
