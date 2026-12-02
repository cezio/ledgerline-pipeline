"""The core: describe -> categorize -> process."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from datetime import timedelta

from ..config import Settings
from ..integrations import Integrations
from ..logging_setup import log_event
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
from .steps import LeadDescriber, LeadProcessor, LeadUpdateOutcome, WorkingLeadInviter, categorize, status_change

log = logging.getLogger(__name__)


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
        started = time.perf_counter()
        profile = await self.describer.describe(lead)
        categorization = categorize(profile)
        s = self.describer.settings
        change = status_change(lead, categorization, s.sdr_owners, s.protected_statuses)
        log_event(log, "categorize.done", lead_id=lead.lead_id, category=categorization.category.value,
                  disqualified_reason=categorization.disqualified_reason, reasons="; ".join(categorization.reasons),
                  initial_status=change.initial_status or "-",
                  initial_disqualification_reason=change.initial_disqualification_reason or "-",
                  new_status=change.new_status or "-", new_disqualification_reason=change.new_disqualification_reason or "-",
                  status_changed=change.status_changed, reason_changed=change.reason_changed,
                  owner=lead.owner or "-", hubspot_owner_id=lead.hubspot_owner_id, status_locked=change.status_locked,
                  status_protected=change.status_protected,
                  matches_initial="n/a" if change.matches_initial is None else change.matches_initial)
        result = await self.processor.process(profile, categorization, change) if execute else None
        log_event(
            log, "lead.done", lead_id=lead.lead_id, hubspot_lead_id=lead.hubspot_lead_id,
            category=categorization.category.value, executed=execute,
            status_changed=change.status_changed, reason_changed=change.reason_changed,
            actions=len(result.actions) if result else None, errors=len(result.errors) if result else None,
            llm_tokens=profile.llm_usage.total_tokens if profile.llm_usage else 0,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return LeadOutcome(profile=profile, categorization=categorization, result=result, status_change=change)

    @property
    def llm_totals(self):
        """Token totals of every message check run by this pipeline so far."""
        return self.describer.classifier.totals

    async def on_lead_updated(self, hubspot_lead_id: str) -> LeadUpdateOutcome:
        """A HubSpot lead changed: invite it if an AE just started working it and nobody has invited it yet."""
        return await self.working_lead_inviter.handle(hubspot_lead_id)

    async def run_many(self, leads: Iterable[Lead], *, execute: bool = False) -> list[LeadOutcome]:
        return list(await asyncio.gather(*(self.run(lead, execute=execute) for lead in leads)))
