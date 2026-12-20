#!/usr/bin/env python3
"""Daily updater for the Nationwide CRE Distress Tracker.

Fetches:
  1. SEC EDGAR Form ABS-EE (CMBS loan-level XML for $10M+ distressed commercial properties)
  2. CRE Distress News Wire (Bing News RSS + Commercial Observer + TreppTalk + ConnectCRE)

Merges into a rolling 45-day active registry, computes daily diffs for the
'New Changes' tab, geocodes properties for the interactive map, and writes
static JSON files into docs/data/ for GitHub Pages.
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
from cre_tracker.edgar_cmbs import fetch_cmbs_distressed_properties
from cre_tracker.geocoder import Geocoder
from cre_tracker.news_wire import fetch_cre_news_wire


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
    # If only today's snapshot exists, return it so repeated runs on the same day stay idempotent
    if snaps:
        return _load_json(snaps[0], None)
    return None


def _merge_rolling_properties(
    prev_props: list[dict[str, Any]],
    fresh_props: list[dict[str, Any]],
    today: str,
    retention_days: int = 45,
) -> list[dict[str, Any]]:
    """Keep active properties seen within retention_days; overwrite with fresher filings."""
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=retention_days)).strftime(
        "%Y-%m-%d"
    )
    merged: dict[str, dict[str, Any]] = {}
    for p in prev_props:
        if (p.get("last_seen") or "1970-01-01") >= cutoff:
            merged[p["id"]] = p

    for p in fresh_props:
        pid = p["id"]
        if pid in merged:
            # Preserve first_seen date
            p["first_seen"] = merged[pid].get("first_seen") or merged[pid].get("last_seen") or today
            # Preserve existing trusts if we didn't re-scan one of them today
            old_trusts = merged[pid].get("trusts", [])
            new_trusts = p.get("trusts", [])
            combined_trusts = list(dict.fromkeys(new_trusts + old_trusts))
            p["trusts"] = combined_trusts
        else:
            p["first_seen"] = today
        merged[pid] = p

    return sorted(
        merged.values(),
        key=lambda x: (-x.get("severity", 0), -(x.get("loan_balance") or 0)),
    )


def _build_kpis(
    properties: list[dict[str, Any]],
    news: list[dict[str, Any]],
    today_changes: list[dict[str, Any]],
) -> dict[str, Any]:
    total_debt = sum(p.get("loan_balance") or 0 for p in properties)
    foreclosure_reo = sum(1 for p in properties if p.get("severity", 0) >= 5)
    special_servicing = sum(
        1 for p in properties if p.get("special_servicer_date") or p.get("severity", 0) >= 3
    )
    haircuts = [
        p["haircut_pct"]
        for p in properties
        if p.get("haircut_pct") is not None and p["haircut_pct"] > 0
    ]
    avg_haircut = round(sum(haircuts) / len(haircuts), 1) if haircuts else 0.0

    by_type: dict[str, int] = {}
    by_state: dict[str, float] = {}
    for p in properties:
        pt = p.get("property_type") or "Other"
        by_type[pt] = by_type.get(pt, 0) + 1
        st = p.get("state") or "US"
        by_state[st] = round(by_state.get(st, 0.0) + (p.get("loan_balance") or 0.0), 2)

    return {
        "total_properties": len(properties),
        "total_distressed_debt": round(total_debt, 2),
        "foreclosure_reo_count": foreclosure_reo,
        "special_servicing_count": special_servicing,
        "avg_valuation_haircut_pct": avg_haircut,
        "news_count": len(news),
        "new_changes_today": len(today_changes),
        "by_property_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
        "top_states_by_debt": dict(
            sorted(by_state.items(), key=lambda kv: -kv[1])[:12]
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Update Nationwide CRE Distress Tracker data.")
    parser.add_argument("--max-trusts", type=int, default=200, help="Max CMBS trusts to scan per run")
    parser.add_argument(
        "--lookback-days",
        type=int,
        default=25,
        help="Trading days to scan in SEC EDGAR daily-index (default: 25 = full monthly cycle)",
    )
    parser.add_argument(
        "--min-balance",
        type=float,
        default=10_000_000.0,
        help="Minimum current loan balance in USD (default: $10M)",
    )
    parser.add_argument(
        "--regeocode",
        action="store_true",
        help="Force re-geocoding all properties (e.g. after upgrading geocoder)",
    )
    parser.add_argument(
        "--no-nominatim",
        action="store_true",
        help="Skip live OpenStreetMap Nominatim lookups (use built-in city/state centroids only)",
    )
    args = parser.parse_args()

    now_utc = datetime.now(timezone.utc)
    today = now_utc.strftime("%Y-%m-%d")
    updated_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    data_dir = ROOT / "data"
    history_dir = data_dir / "history"
    docs_data_dir = ROOT / "docs" / "data"
    history_dir.mkdir(parents=True, exist_ok=True)
    docs_data_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{updated_iso}] Fetching SEC EDGAR Form ABS-EE CMBS filings (max {args.max_trusts} trusts, {args.lookback_days} trading days)...")
    fresh_props, cmbs_meta = fetch_cmbs_distressed_properties(
        max_trusts=args.max_trusts,
        min_balance=args.min_balance,
        cache_path=data_dir / "parsed_filings.json",
        lookback_days=args.lookback_days,
    )
    print(f"  CMBS meta: {cmbs_meta}")

    print("Fetching CRE Distress News Wire...")
    news_items, news_meta = fetch_cre_news_wire(max_items=60)
    print(f"  News meta: {news_meta}")

    prev_snapshot = _find_previous_snapshot(history_dir, today)
    prev_props = prev_snapshot.get("properties", []) if prev_snapshot else []
    merged_props = _merge_rolling_properties(prev_props, fresh_props, today)

    print(f"Geocoding {len(merged_props)} properties + {len(news_items)} news items...")
    geocoder = Geocoder(
        cache_path=data_dir / "geocode_cache.json",
        use_nominatim=not args.no_nominatim,
        max_new_lookups=15,
    )
    for p in merged_props:
        if args.regeocode or p.get("lat") is None or p.get("lon") is None:
            lat, lon = geocoder.geocode(
                name=p.get("name", ""),
                address=p.get("address", ""),
                city=p.get("city", ""),
                state=p.get("state", ""),
                zip_code=p.get("zip", ""),
            )
            p["lat"] = lat
            p["lon"] = lon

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

    # Compute daily changes & update rolling changelog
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
        max_entries=300,
    )

    kpis = _build_kpis(merged_props, news_items, today_changes)

    latest_payload = {
        "updated_at": updated_iso,
        "run_date": today,
        "kpis": kpis,
        "meta": {
            "cmbs": cmbs_meta,
            "news": news_meta,
            "min_balance": args.min_balance,
        },
        "properties": merged_props,
        "news": news_items,
    }
    changes_payload = {
        "updated_at": updated_iso,
        "run_date": today,
        "today_count": len([c for c in all_changes if c.get("date") == today]),
        "total_count": len(all_changes),
        "changes": all_changes,
    }

    # Write outputs
    (docs_data_dir / "latest.json").write_text(
        json.dumps(latest_payload, indent=2), encoding="utf-8"
    )
    (docs_data_dir / "changes.json").write_text(
        json.dumps(changes_payload, indent=2), encoding="utf-8"
    )
    (history_dir / f"snapshot_{today}.json").write_text(
        json.dumps(
            {
                "run_date": today,
                "updated_at": updated_iso,
                "properties": merged_props,
                "news": news_items,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Prune snapshots older than 60 days to keep git repo lean
    snaps = sorted(history_dir.glob("snapshot_*.json"), reverse=True)
    for old_snap in snaps[60:]:
        old_snap.unlink(missing_ok=True)

    print(
        f"Done! {kpis['total_properties']} properties (${kpis['total_distressed_debt']/1e9:.2f}B), "
        f"{kpis['news_count']} news items, {len(today_changes)} changes today."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
