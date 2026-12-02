"""Read lead records from CSV and write outcomes back out."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path

from ..models import Lead, LeadOutcome


def read_leads_csv(
    path: Path, *, since: date | None = None, until: date | None = None, only_with_message: bool = False
) -> Iterator[Lead]:
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            lead = Lead.model_validate(row)
            d = lead.created_at.date() if lead.created_at else None
            if since and (d is None or d < since):
                continue
            if until and (d is None or d > until):
                continue
            if only_with_message and not lead.message.strip():
                continue
            yield lead


OUTCOME_COLUMNS = [
    "lead_id", "created_at", "email", "company", "category", "category_reasons", "disqualified_reason",
    "existing_customer_id", "previous_leads_count", "is_duplicate", "is_no_company", "is_personal_email",
    "is_competition", "message_with_support", "message_intent", "message_certainty", "message_summary",
    "icp_tier", "icp_industry", "icp_failed", "icp_unknown",
    "company_name", "company_domain", "company_city", "company_country", "company_industry", "company_employees",
    "actions", "errors",
]


def outcome_row(o: LeadOutcome) -> dict[str, str]:
    p, c, m, cd = o.profile, o.categorization, o.profile.message_check, o.profile.company_data
    errors = p.errors + (o.result.errors if o.result else [])

    def b(v: bool) -> str:
        return "true" if v else "false"

    return {
        "lead_id": p.lead.lead_id,
        "created_at": p.lead.created_at.isoformat(sep=" ") if p.lead.created_at else "",
        "email": p.lead.email,
        "company": p.lead.company,
        "category": c.category.value,
        "category_reasons": "; ".join(c.reasons),
        "disqualified_reason": c.disqualified_reason or "",
        "existing_customer_id": p.existing_customer_id,
        "previous_leads_count": str(p.previous_leads_count),
        "is_duplicate": b(p.is_duplicate),
        "is_no_company": b(p.is_no_company),
        "is_personal_email": b(p.is_personal_email),
        "is_competition": b(p.is_competition),
        "message_with_support": p.message_with_support,
        "message_intent": m.intent.value if m else "",
        "message_certainty": f"{m.certainty:.2f}" if m else "",
        "message_summary": m.summary if m else "",
        "icp_tier": p.icp.tier.value,
        "icp_industry": p.icp.industry,
        "icp_failed": ";".join(p.icp.failed),
        "icp_unknown": ";".join(p.icp.unknown),
        "company_name": cd.name if cd else "",
        "company_domain": cd.domain if cd else "",
        "company_city": cd.city if cd else "",
        "company_country": cd.country if cd else "",
        "company_industry": cd.industry if cd else "",
        "company_employees": str(cd.employees) if cd and cd.employees is not None else "",
        "actions": "; ".join(o.result.actions) if o.result else "",
        "errors": "; ".join(errors),
    }


def write_outcomes_csv(path: Path, outcomes: Iterable[LeadOutcome]) -> int:
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=OUTCOME_COLUMNS)
        w.writeheader()
        for o in outcomes:
            w.writerow(outcome_row(o))
            n += 1
    return n
