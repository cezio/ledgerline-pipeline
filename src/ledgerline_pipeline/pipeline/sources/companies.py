"""Company lookup (firmographics) for leads that are not existing customers."""

from __future__ import annotations

from typing import Protocol

from ...integrations import HubSpotClient
from ...models import CompanyData, Lead
from ..rules import is_placeholder_company


class CompanyLookup(Protocol):
    async def lookup(self, lead: Lead, business_domain: str) -> CompanyData | None: ...


class HubSpotCompanyLookup:
    """HubSpot company record, by email domain first, then by company name."""

    def __init__(self, hubspot: HubSpotClient):
        self.hubspot = hubspot

    async def lookup(self, lead: Lead, business_domain: str) -> CompanyData | None:
        company = None
        if business_domain:
            company = await self.hubspot.find_company_by_domain(business_domain)
        if company is None and not is_placeholder_company(lead.company):
            company = await self.hubspot.find_company_by_name(lead.company.strip())
        if company is None:
            return None
        p = company.get("properties") or {}
        employees = p.get("numberofemployees")
        return CompanyData(
            source="hubspot",
            name=p.get("name") or "",
            domain=p.get("domain") or "",
            city=p.get("city") or "",
            country=p.get("country") or "",
            industry=p.get("industry") or "",
            employees=int(employees) if employees and str(employees).isdigit() else None,
        )
