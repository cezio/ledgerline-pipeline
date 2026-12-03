"""Read lead records from CSV and write outcomes back out."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path

from ..models import Lead, LeadOutcome


def read_leads_csv(
    path: Path, *, since: date | None = None, until: date | None = None, only_with_message: bool = False
) -> Iterator[Lead]:
    with open(path, newline="", encoding="utf-8") as f:
        yield from read_leads(f, since=since, until=until, only_with_message=only_with_message)


def read_leads_text(text: str, **filters) -> list[Lead]:
    """Leads from CSV text (e.g. an upload). A missing `lead_id` column is filled with row numbers."""
    return list(read_leads(io.StringIO(text.lstrip("\ufeff")), **filters))


def read_leads(
    f: Iterable[str], *, since: date | None = None, until: date | None = None, only_with_message: bool = False
) -> Iterator[Lead]:
    for n, row in enumerate(csv.DictReader(f), start=1):
        row = {k: v or "" for k, v in row.items() if k is not None}  # short rows give None; extra cells a None key
        if not any(v.strip() for v in row.values()):
            continue  # blank line
        lead = Lead.model_validate({**row, "lead_id": row.get("lead_id") or f"ROW{n}", "source_row": row})
        d = lead.created_at.date() if lead.created_at else None
        if since and (d is None or d < since):
            continue
        if until and (d is None or d > until):
            continue
        if only_with_message and not lead.message.strip():
            continue
        yield lead


OUTCOME_COLUMNS = [
    "category", "category_reasons", "disqualified_reason",
    "new_status", "new_disqualification_reason",
    "initial_status", "initial_disqualification_reason", "status_changed", "reason_changed", "status_locked", "status_protected",
    "call_invitation", "call_invitation_reason",
    "existing_customer_id", "previous_leads_count", "is_duplicate", "is_no_company", "is_personal_email",
    "is_competition", "is_student", "message_with_support", "message_intent", "message_certainty", "message_summary",
    "llm_model", "llm_input_tokens", "llm_output_tokens",
    "icp_tier", "icp_industry", "icp_failed", "icp_unknown",
    "company_name", "company_domain", "company_city", "company_country", "company_industry", "company_employees",
    "actions", "errors",
    "category_matches_initial",
]
SEPARATOR = ""
"""Header of the empty column between the source values and the outcome."""


def _source_columns(outcomes: list[LeadOutcome]) -> list[str]:
    """The input's own columns, in input order. Leads that didn't come from a CSV fall back to the Lead fields."""
    cols: dict[str, None] = {}
    for o in outcomes:
        row = o.profile.lead.source_row or _lead_as_row(o.profile.lead)
        cols.update(dict.fromkeys(row))
    return list(cols)


def _lead_as_row(lead: Lead) -> dict[str, str]:
    return {k: "" if v is None else (v.isoformat(sep=" ") if hasattr(v, "isoformat") else str(v))
            for k, v in lead.model_dump().items()}


def outcome_row(o: LeadOutcome) -> dict[str, str]:
    p, c, m, cd = o.profile, o.categorization, o.profile.message_check, o.profile.company_data
    errors = p.errors + (o.result.errors if o.result else [])

    def b(v: bool) -> str:
        return "true" if v else "false"

    sc = o.status_change
    return {
        "category": c.category.value,
        "category_reasons": "; ".join(c.reasons),
        "disqualified_reason": c.disqualified_reason or "",
        "new_status": sc.new_status if sc else "",
        "new_disqualification_reason": sc.new_disqualification_reason if sc else "",
        "initial_status": sc.initial_status if sc else "",
        "initial_disqualification_reason": sc.initial_disqualification_reason if sc else "",
        "status_changed": b(sc.status_changed) if sc else "",
        "reason_changed": b(sc.reason_changed) if sc else "",
        "status_locked": b(sc.status_locked) if sc else "",
        "status_protected": b(sc.status_protected) if sc else "",
        "call_invitation": b(o.call_invitation),
        "call_invitation_reason": o.call_invitation_reason,
        "existing_customer_id": p.existing_customer_id,
        "previous_leads_count": str(p.previous_leads_count),
        "is_duplicate": b(p.is_duplicate),
        "is_no_company": b(p.is_no_company),
        "is_personal_email": b(p.is_personal_email),
        "is_competition": b(p.is_competition),
        "is_student": b(p.is_student),
        "message_with_support": p.message_with_support,
        "message_intent": m.intent.value if m else "",
        "message_certainty": f"{m.certainty:.2f}" if m else "",
        "message_summary": m.summary if m else "",
        "llm_model": p.llm_usage.model if p.llm_usage else "",
        "llm_input_tokens": str(p.llm_usage.input_tokens) if p.llm_usage else "",
        "llm_output_tokens": str(p.llm_usage.output_tokens) if p.llm_usage else "",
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
        "category_matches_initial": ("n/a" if sc.matches_initial is None else b(sc.matches_initial)) if sc else "",
    }


def write_outcomes(f, outcomes: Iterable[LeadOutcome]) -> int:
    """One row per lead: every source column as read, an empty separator column, then the outcome columns."""
    outcomes = list(outcomes)
    source_cols = _source_columns(outcomes)
    w = csv.writer(f)
    w.writerow([*source_cols, SEPARATOR, *OUTCOME_COLUMNS])
    for o in outcomes:
        src = o.profile.lead.source_row or _lead_as_row(o.profile.lead)
        out = outcome_row(o)
        w.writerow([*(src.get(c, "") for c in source_cols), "", *(out[c] for c in OUTCOME_COLUMNS)])
    return len(outcomes)


def write_outcomes_csv(path: Path, outcomes: Iterable[LeadOutcome]) -> int:
    with open(path, "w", newline="", encoding="utf-8") as f:
        return write_outcomes(f, outcomes)


def outcomes_csv_text(outcomes: Iterable[LeadOutcome]) -> str:
    buf = io.StringIO()
    write_outcomes(buf, outcomes)
    return buf.getvalue()
