"""The core: describe -> categorize -> process."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import timedelta

from ..config import Settings
from ..integrations import Integrations
from ..models import Lead, LeadOutcome
from ..team import Team
from .llm import MessageClassifier
from .sources import (
    CsvLeadHistory,
    CsvTicketHistory,
    HubSpotCompanyLookup,
    LeadHistory,
    NoLeadHistory,
    NoTicketHistory,
    TicketHistory,
    build_matchers,
)
from .steps import LeadDescriber, LeadProcessor, LeadUpdateOutcome, WorkingLeadInviter, categorize


class LeadPipeline:
    def __init__(self, describer: LeadDescriber, processor: LeadProcessor):
        self.describer = describer
        self.processor = processor
        self.working_lead_inviter = WorkingLeadInviter(processor)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        integrations: Integrations,
        team: Team | None = None,
        classifier: MessageClassifier | None = None,
    ) -> LeadPipeline:
        team = team or Team.load(settings.team_file)
        history: LeadHistory = NoLeadHistory()
        tickets: TicketHistory = NoTicketHistory()
        if settings.data_dir:
            leads_csv = settings.data_dir / "sales" / "leads.csv"
            tickets_csv = settings.data_dir / "support" / "tickets.csv"
            if leads_csv.exists():
                history = CsvLeadHistory(leads_csv, set(settings.personal_email_domains),
                                         timedelta(days=settings.duplicate_window_days))
            if tickets_csv.exists():
                tickets = CsvTicketHistory(tickets_csv)
        describer = LeadDescriber(
            settings,
            team,
            matchers=build_matchers(settings, integrations, team),
            history=history,
            tickets=tickets,
            company_lookup=HubSpotCompanyLookup(integrations.hubspot),
            classifier=classifier or MessageClassifier(settings),
        )
        return cls(describer, LeadProcessor(settings, integrations, team))

    async def run(self, lead: Lead, *, execute: bool = True) -> LeadOutcome:
        """`execute=False` describes and categorizes only: no emails, tickets, Slack posts or HubSpot writes."""
        profile = await self.describer.describe(lead)
        categorization = categorize(profile)
        result = await self.processor.process(profile, categorization) if execute else None
        return LeadOutcome(profile=profile, categorization=categorization, result=result)

    async def on_lead_updated(self, hubspot_lead_id: str) -> LeadUpdateOutcome:
        """A HubSpot lead changed: invite it if an AE just started working it and nobody has invited it yet."""
        return await self.working_lead_inviter.handle(hubspot_lead_id)

    async def run_many(self, leads: Iterable[Lead], *, execute: bool = False) -> list[LeadOutcome]:
        return list(await asyncio.gather(*(self.run(lead, execute=execute) for lead in leads)))
