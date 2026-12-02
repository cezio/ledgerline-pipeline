"""Step 1 - describe: add everything we can learn about a lead before deciding what it is."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Sequence
from typing import TypeVar

from ...config import Settings
from ...models import CompanyData, CustomerMatch, Lead, LeadProfile, MessageCheck, MessageIntent
from ...team import Team
from ..llm import MessageClassifier
from ..rules import evaluate_icp, is_junk, is_placeholder_company
from ..sources import CompanyLookup, CustomerMatcher, LeadHistory, PreviousLeads, TicketHistory

log = logging.getLogger(__name__)
T = TypeVar("T")

COMPETITOR_MESSAGE_CERTAINTY = 0.8
"""A message the LLM reads as competitor research counts as competition at or above this certainty."""


class LeadDescriber:
    def __init__(
        self,
        settings: Settings,
        team: Team,
        matchers: Sequence[CustomerMatcher],
        history: LeadHistory,
        tickets: TicketHistory,
        company_lookup: CompanyLookup,
        classifier: MessageClassifier,
    ):
        self.settings = settings
        self.team = team
        self.matchers = list(matchers)
        self.history = history
        self.tickets = tickets
        self.company_lookup = company_lookup
        self.classifier = classifier
        self.personal_domains = set(settings.personal_email_domains)
        self._llm_slots = asyncio.Semaphore(settings.llm_concurrency)

    async def _safe(self, label: str, coro: Awaitable[T], default: T, errors: list[str]) -> T:
        """Run one source; a failure is recorded on the profile instead of failing the lead."""
        try:
            return await coro
        except Exception as e:  # noqa: BLE001 - any source may fail; the lead is still described
            log.warning("%s failed: %s", label, e)
            errors.append(f"{label}: {e}")
            return default

    async def _check_message(self, lead: Lead) -> MessageCheck | None:
        if not lead.message.strip() or is_junk(lead):
            return None
        async with self._llm_slots:
            return await self.classifier.check(lead)

    async def describe(self, lead: Lead) -> LeadProfile:
        errors: list[str] = []
        domain = lead.email_domain
        business_domain = "" if domain in self.personal_domains else domain

        match_lists, previous, has_tickets, message_check = await asyncio.gather(
            asyncio.gather(*(self._safe(f"customer matcher {m.name}", m.match(lead), [], errors)
                             for m in self.matchers)),
            self._safe("lead history", self.history.previous(lead), PreviousLeads(0, 0), errors),
            self._safe("ticket history", self.tickets.has_tickets(lead.email), False, errors),
            self._safe("message check", self._check_message(lead), None, errors),
        )
        matches: list[CustomerMatch] = [m for ms in match_lists for m in ms]

        company_data: CompanyData | None = None
        if not matches:
            company_data = await self._safe(
                "company lookup", self.company_lookup.lookup(lead, business_domain), None, errors
            )

        competitor = self.team.competitor_for(company_data.name if company_data else lead.company, domain)
        is_competition = competitor is not None or (
            message_check is not None
            and message_check.intent is MessageIntent.COMPETITOR
            and message_check.certainty >= COMPETITOR_MESSAGE_CERTAINTY
        )

        return LeadProfile(
            lead=lead,
            customer_matches=matches,
            previous_leads_count=previous.total,
            previous_leads_same_email_recent=previous.same_email_recent,
            company_data=company_data,
            is_no_company=company_data is None and not matches and is_placeholder_company(lead.company),
            is_personal_email=bool(domain) and domain in self.personal_domains and not has_tickets,
            is_competition=is_competition,
            is_junk=is_junk(lead),
            message_check=message_check,
            icp=evaluate_icp(lead, company_data),
            errors=errors,
        )
