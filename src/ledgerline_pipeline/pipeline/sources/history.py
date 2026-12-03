"""Lead history (previous leads from the same person or company) and support ticket history."""

from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple, Protocol

from ...models import Lead
from ..rules import is_placeholder_company


class PreviousLeads(NamedTuple):
    total: int
    """Earlier leads with the same email, business email domain, or company name."""
    same_email_recent: int
    """Earlier leads with the same email inside the duplicate window."""
    last_same_email_id: str | None = None
    """The most recent earlier lead from the same email (any age), if any."""


class LeadHistory(Protocol):
    async def previous(self, lead: Lead) -> PreviousLeads: ...


class TicketHistory(Protocol):
    async def has_tickets(self, email: str) -> bool: ...


class NoLeadHistory:
    async def previous(self, lead: Lead) -> PreviousLeads:
        return PreviousLeads(0, 0)


class NoTicketHistory:
    async def has_tickets(self, email: str) -> bool:
        return False


class CsvLeadHistory:
    """Indexes sales/leads.csv. Only leads created before the one being checked count."""

    def __init__(self, path: Path, personal_domains: set[str], duplicate_window: timedelta):
        self.personal_domains = personal_domains
        self.window = duplicate_window
        self._by: dict[str, dict[str, list[tuple[datetime, str]]]] = {
            "email": defaultdict(list), "domain": defaultdict(list), "company": defaultdict(list),
        }
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if not r["created_at"]:
                    continue
                ts = datetime.fromisoformat(r["created_at"])
                for kind, key in self._keys(r["email"], r["company"]).items():
                    self._by[kind][key].append((ts, r["lead_id"]))

    def _keys(self, email: str, company: str) -> dict[str, str]:
        email = email.strip().lower()
        domain = email.rsplit("@", 1)[-1] if "@" in email else ""
        keys = {"email": email}
        if domain and domain not in self.personal_domains:
            keys["domain"] = domain
        if not is_placeholder_company(company):
            keys["company"] = company.strip().lower()
        return {k: v for k, v in keys.items() if v}

    async def previous(self, lead: Lead) -> PreviousLeads:
        now = lead.created_at.replace(tzinfo=None) if lead.created_at else datetime.max
        earlier: set[str] = set()
        recent_same_email = 0
        last: tuple[datetime, str] | None = None
        for kind, key in self._keys(lead.email, lead.company).items():
            for ts, lead_id in self._by[kind].get(key, []):
                if ts < now and lead_id != lead.lead_id:
                    earlier.add(lead_id)
                    if kind == "email":
                        if now - ts <= self.window:
                            recent_same_email += 1
                        if last is None or ts > last[0]:
                            last = (ts, lead_id)
        return PreviousLeads(len(earlier), recent_same_email, last[1] if last else None)


class CsvTicketHistory:
    """Requester emails in support/tickets.csv."""

    def __init__(self, path: Path):
        with open(path, newline="", encoding="utf-8") as f:
            self.emails = {r["requester_email"].strip().lower() for r in csv.DictReader(f)}

    async def has_tickets(self, email: str) -> bool:
        return email.strip().lower() in self.emails
