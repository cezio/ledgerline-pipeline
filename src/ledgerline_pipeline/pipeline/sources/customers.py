"""Pluggable existing-customer checks. Every enabled matcher runs in parallel; all hits are kept.

To add a backend, implement `CustomerMatcher` and register a factory with `@register_matcher("name")`,
then list the name in `LEDGERLINE_CUSTOMER_MATCHERS`.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ...config import Settings
from ...integrations import Integrations
from ...models import CustomerMatch, Lead
from ...team import Team


class CustomerMatcher(Protocol):
    name: str

    async def match(self, lead: Lead) -> list[CustomerMatch]: ...


MatcherFactory = Callable[[Settings, Integrations, Team], CustomerMatcher | None]
_FACTORIES: dict[str, MatcherFactory] = {}


def register_matcher(name: str) -> Callable[[MatcherFactory], MatcherFactory]:
    def deco(fn: MatcherFactory) -> MatcherFactory:
        _FACTORIES[name] = fn
        return fn

    return deco


def build_matchers(settings: Settings, integrations: Integrations, team: Team) -> list[CustomerMatcher]:
    matchers = []
    for name in settings.customer_matchers:
        if name not in _FACTORIES:
            raise ValueError(f"Unknown customer matcher {name!r}; available: {', '.join(sorted(_FACTORIES))}")
        if (m := _FACTORIES[name](settings, integrations, team)) is not None:
            matchers.append(m)
    return matchers


def _business_domain(lead: Lead, settings: Settings) -> str:
    d = lead.email_domain
    return "" if not d or d in settings.personal_email_domains else d


# ------------------------------------------------------------------------------------------ HubSpot
class HubSpotCustomerMatcher:
    """A HubSpot company on the lead's email domain with lifecycle stage `customer`."""

    name = "hubspot"

    def __init__(self, integrations: Integrations, team: Team, settings: Settings):
        self.hubspot, self.team, self.settings = integrations.hubspot, team, settings

    async def match(self, lead: Lead) -> list[CustomerMatch]:
        domain = _business_domain(lead, self.settings)
        if not domain:
            return []
        c = await self.hubspot.find_company_by_domain(domain)
        p = (c or {}).get("properties") or {}
        if p.get("lifecyclestage") != "customer":
            return []
        am = self.team.owner_name(p.get("hubspot_owner_id"))
        return [CustomerMatch(backend=self.name, customer_id=c["id"], name=p.get("name") or "", matched_on="domain",
                              account_manager=am)]


@register_matcher("hubspot")
def _hubspot(settings: Settings, integrations: Integrations, team: Team) -> CustomerMatcher:
    return HubSpotCustomerMatcher(integrations, team, settings)


# ------------------------------------------------------------------------------------------ Stripe
class StripeCustomerMatcher:
    """A Stripe customer with an active subscription, by exact email, then by email domain."""

    name = "stripe"

    def __init__(self, integrations: Integrations, settings: Settings):
        self.stripe, self.settings = integrations.stripe, settings

    async def match(self, lead: Lead) -> list[CustomerMatch]:
        if not lead.email:
            return []
        matched_on, customers = "email", await self.stripe.find_customers_by_email(lead.email)
        if not customers and (domain := _business_domain(lead, self.settings)):
            matched_on, customers = "domain", await self.stripe.find_customers_by_email_domain(domain)
        for c in customers:
            if await self.stripe.active_subscriptions(c["id"]):
                return [CustomerMatch(backend=self.name, customer_id=c["id"], name=c.get("name") or "",
                                      matched_on=matched_on)]
        return []


@register_matcher("stripe")
def _stripe(settings: Settings, integrations: Integrations, team: Team) -> CustomerMatcher:
    return StripeCustomerMatcher(integrations, settings)


# ------------------------------------------------------------------------------------------ QuickBooks
class QuickBooksCustomerMatcher:
    """An active QuickBooks customer whose display name equals the lead's company name."""

    name = "quickbooks"

    def __init__(self, integrations: Integrations):
        self.qb = integrations.quickbooks

    async def match(self, lead: Lead) -> list[CustomerMatch]:
        if not lead.company.strip():
            return []
        rows = await self.qb.find_customers_by_name(lead.company.strip())
        return [CustomerMatch(backend=self.name, customer_id=str(r["Id"]), name=r.get("DisplayName", ""),
                              matched_on="company_name") for r in rows if r.get("Active", True)]


@register_matcher("quickbooks")
def _quickbooks(settings: Settings, integrations: Integrations, team: Team) -> CustomerMatcher:
    return QuickBooksCustomerMatcher(integrations)


# ------------------------------------------------------------------------------------------ CSV
class CsvCustomerMatcher:
    """Active customers in the data room's customers.csv (+ contacts.csv): by email, domain or company name."""

    name = "csv"

    def __init__(self, customers_dir: Path, settings: Settings):
        self.settings = settings
        self.by_id: dict[str, dict] = {}
        self.by_domain: dict[str, str] = {}
        self.by_name: dict[str, str] = {}
        self.by_email: dict[str, str] = {}
        with open(customers_dir / "customers.csv", newline="") as f:
            for r in csv.DictReader(f):
                if r["status"] != "active":
                    continue
                self.by_id[r["customer_id"]] = r
                self.by_domain[r["website"].lower()] = r["customer_id"]
                self.by_name[r["name"].strip().lower()] = r["customer_id"]
        contacts = customers_dir / "contacts.csv"
        if contacts.exists():
            with open(contacts, newline="") as f:
                for r in csv.DictReader(f):
                    if r["customer_id"] in self.by_id:
                        self.by_email[r["email"].lower()] = r["customer_id"]

    async def match(self, lead: Lead) -> list[CustomerMatch]:
        for matched_on, cid in (
            ("email", self.by_email.get(lead.email.lower())),
            ("domain", self.by_domain.get(_business_domain(lead, self.settings))),
            ("company_name", self.by_name.get(lead.company.strip().lower())),
        ):
            if cid:
                r = self.by_id[cid]
                return [CustomerMatch(backend=self.name, customer_id=cid, name=r["name"], matched_on=matched_on,
                                      account_manager=r.get("account_manager") or None)]
        return []


@register_matcher("csv")
def _csv(settings: Settings, integrations: Integrations, team: Team) -> CustomerMatcher | None:
    return CsvCustomerMatcher(settings.data_dir / "customers", settings) if settings.data_dir else None
