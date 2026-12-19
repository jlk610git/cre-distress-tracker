"""Daily diff engine — tracks new distressed properties, escalations, valuation cuts, and headlines."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def compute_daily_changes(
    prev_snapshot: dict[str, Any] | None,
    curr_properties: list[dict[str, Any]],
    curr_news: list[dict[str, Any]],
    run_date: str | None = None,
) -> list[dict[str, Any]]:
    """Compute structured changes between previous snapshot and current data."""
    today = run_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    changes: list[dict[str, Any]] = []

    prev_props = {
        p["id"]: p for p in (prev_snapshot.get("properties", []) if prev_snapshot else [])
    }
    prev_news_ids = {
        n["id"] for n in (prev_snapshot.get("news", []) if prev_snapshot else [])
    }
    is_initial_run = prev_snapshot is None

    for p in curr_properties:
        pid = p["id"]
        if pid not in prev_props:
            # On initial run, highlight highest-severity properties so the New Changes tab is populated
            if is_initial_run and p.get("severity", 0) < 4:
                continue
            changes.append(
                {
                    "date": today,
                    "type": "new_property",
                    "property_id": pid,
                    "title": p["name"],
                    "location": f"{p.get('city', '')}, {p.get('state', '')}".strip(", "),
                    "property_type": p.get("property_type", ""),
                    "loan_balance": p.get("loan_balance"),
                    "summary": (
                        f"Added to tracker: {p['distress_stage']} "
                        f"(${p['loan_balance'] / 1e6:,.1f}M loan)"
                    ),
                    "old_value": "Not Tracked" if not is_initial_run else "Initial Scan",
                    "new_value": p["distress_stage"],
                    "severity": p.get("severity", 3),
                    "source_url": p.get("source_url", ""),
                }
            )
            continue

        old = prev_props[pid]

        # 1. Distress stage escalation
        if p.get("severity", 0) > old.get("severity", 0) or (
            p.get("distress_stage") != old.get("distress_stage")
            and p.get("severity", 0) >= 3
        ):
            changes.append(
                {
                    "date": today,
                    "type": "status_escalation",
                    "property_id": pid,
                    "title": p["name"],
                    "location": f"{p.get('city', '')}, {p.get('state', '')}".strip(", "),
                    "property_type": p.get("property_type", ""),
                    "loan_balance": p.get("loan_balance"),
                    "summary": f"Status changed from {old['distress_stage']} to {p['distress_stage']}",
                    "old_value": old["distress_stage"],
                    "new_value": p["distress_stage"],
                    "severity": max(p.get("severity", 3), 4),
                    "source_url": p.get("source_url", ""),
                }
            )

        # 2. Valuation / appraisal cut
        old_val = old.get("valuation_recent")
        new_val = p.get("valuation_recent")
        if old_val and new_val and new_val < old_val * 0.97:
            drop_pct = round((1.0 - new_val / old_val) * 100.0, 1)
            changes.append(
                {
                    "date": today,
                    "type": "valuation_cut",
                    "property_id": pid,
                    "title": p["name"],
                    "location": f"{p.get('city', '')}, {p.get('state', '')}".strip(", "),
                    "property_type": p.get("property_type", ""),
                    "loan_balance": p.get("loan_balance"),
                    "summary": f"Appraisal cut -{drop_pct}% (${old_val / 1e6:,.1f}M -> ${new_val / 1e6:,.1f}M)",
                    "old_value": f"${old_val / 1e6:,.1f}M",
                    "new_value": f"${new_val / 1e6:,.1f}M (-{drop_pct}%)",
                    "severity": 4,
                    "source_url": p.get("source_url", ""),
                }
            )

        # 3. Special servicer transfer newly populated
        if p.get("special_servicer_date") and not old.get("special_servicer_date"):
            changes.append(
                {
                    "date": today,
                    "type": "special_servicing",
                    "property_id": pid,
                    "title": p["name"],
                    "location": f"{p.get('city', '')}, {p.get('state', '')}".strip(", "),
                    "property_type": p.get("property_type", ""),
                    "loan_balance": p.get("loan_balance"),
                    "summary": f"Transferred to Special Servicer on {p['special_servicer_date']}",
                    "old_value": "Master Servicer",
                    "new_value": f"Special Servicer ({p['special_servicer_date']})",
                    "severity": 4,
                    "source_url": p.get("source_url", ""),
                }
            )

    # 4. New distress headlines
    for n in curr_news:
        if n["id"] not in prev_news_ids:
            if is_initial_run and len([c for c in changes if c["type"] == "new_headline"]) >= 12:
                continue
            changes.append(
                {
                    "date": today,
                    "type": "new_headline",
                    "property_id": n["id"],
                    "title": n["title"],
                    "location": f"{n.get('city', '')}, {n.get('state', '')}".strip(", ") or "Nationwide",
                    "property_type": n.get("stage", "CRE Distress"),
                    "loan_balance": n.get("amount"),
                    "summary": f"[{n.get('publisher', 'News')}] {n.get('summary', '')[:160]}",
                    "old_value": "News Wire",
                    "new_value": n.get("stage", "CRE Distress"),
                    "severity": 3,
                    "source_url": n.get("url", ""),
                }
            )

    # Sort newest/highest-severity/largest first
    changes.sort(
        key=lambda x: (
            x["date"],
            x.get("severity", 0),
            x.get("loan_balance") or 0,
        ),
        reverse=True,
    )
    return changes


def merge_changelog(
    existing_changes: list[dict[str, Any]],
    new_changes: list[dict[str, Any]],
    max_entries: int = 300,
) -> list[dict[str, Any]]:
    """Prepend today's changes, deduplicating by (date, type, property_id)."""
    seen: set[tuple[str, str, str]] = set()
    merged: list[dict[str, Any]] = []
    for item in new_changes + existing_changes:
        key = (item.get("date", ""), item.get("type", ""), item.get("property_id", ""))
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    merged.sort(key=lambda x: (x.get("date", ""), x.get("severity", 0)), reverse=True)
    return merged[:max_entries]
