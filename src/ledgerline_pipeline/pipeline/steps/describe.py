"""Step 1 - describe: add everything we can learn about a lead before deciding what it is."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Sequence
from typing import TypeVar

from ...config import Settings
from ...logging_setup import log_event
from ...models import CompanyData, CustomerMatch, Lead, LeadProfile, LLMUsage, MessageCheck, MessageIntent
from ...team import Team
from ..llm import MessageClassifier
from ..rules import evaluate_icp, is_junk, is_placeholder_company, is_student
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

    async def _safe(self, label: str, coro: Awaitable[T], default: T, errors: list[str], lead_id: str = "") -> T:
        """Run one source; a failure is recorded on the profile instead of failing the lead."""
        started = time.perf_counter()
        try:
            result = await coro
        except Exception as e:  # noqa: BLE001 - any source may fail; the lead is still described
            log_event(log, "describe.source.failed", logging.WARNING, lead_id=lead_id, source=label,
                      error=f"{type(e).__name__}: {e}"[:300])
            errors.append(f"{label}: {e}")
            return default
        log_event(log, "describe.source", logging.DEBUG, lead_id=lead_id, source=label,
                  duration_ms=int((time.perf_counter() - started) * 1000), result=_summary(result))
        return result

    async def _check_message(self, lead: Lead) -> tuple[MessageCheck, LLMUsage] | None:
        if not lead.message.strip() or is_junk(lead):
            return None
        async with self._llm_slots:
            return await self.classifier.classify(lead)

    async def describe(self, lead: Lead) -> LeadProfile:
        started = time.perf_counter()
        errors: list[str] = []
        lid = lead.lead_id
        domain = lead.email_domain
        business_domain = "" if domain in self.personal_domains else domain

        match_lists, previous, has_tickets, checked = await asyncio.gather(
            asyncio.gather(*(self._safe(f"customer matcher {m.name}", m.match(lead), [], errors, lid)
                             for m in self.matchers)),
            self._safe("lead history", self.history.previous(lead), PreviousLeads(0, 0), errors, lid),
            self._safe("ticket history", self.tickets.has_tickets(lead.email), False, errors, lid),
            self._safe("message check", self._check_message(lead), None, errors, lid),
        )
        message_check, llm_usage = checked if checked else (None, None)
        matches: list[CustomerMatch] = [m for ms in match_lists for m in ms]

        company_data: CompanyData | None = None
        if not matches:
            company_data = await self._safe(
                "company lookup", self.company_lookup.lookup(lead, business_domain), None, errors, lid
            )

        competitor = self.team.competitor_for(company_data.name if company_data else lead.company, domain)
        is_competition = competitor is not None or (
            message_check is not None
            and message_check.intent is MessageIntent.COMPETITOR
            and message_check.certainty >= COMPETITOR_MESSAGE_CERTAINTY
        )

        profile = LeadProfile(
            lead=lead,
            customer_matches=matches,
            previous_leads_count=previous.total,
            previous_leads_same_email_recent=previous.same_email_recent,
            previous_lead_id=previous.last_same_email_id,
            company_data=company_data,
            is_no_company=company_data is None and not matches and is_placeholder_company(lead.company),
            is_personal_email=bool(domain) and domain in self.personal_domains and not has_tickets,
            is_competition=is_competition,
            is_student=is_student(lead),
            is_junk=is_junk(lead),
            message_check=message_check,
            llm_usage=llm_usage,
            icp=evaluate_icp(lead, company_data),
            errors=errors,
        )
        log_event(
            log, "describe.done", lead_id=lid,
            existing_customer=profile.existing_customer_id or "-",
            previous_leads=profile.previous_leads_count, duplicate=profile.is_duplicate,
            company_data=bool(company_data), personal_email=profile.is_personal_email,
            no_company=profile.is_no_company, competition=profile.is_competition, student=profile.is_student,
            junk=profile.is_junk,
            message=profile.message_with_support or (message_check.intent.value if message_check else "-"),
            icp=profile.icp.tier.value, llm_tokens=llm_usage.total_tokens if llm_usage else None,
            source_errors=len(errors) or None, duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return profile


def _summary(result: object) -> str:
    """Short, non-personal description of a source result for DEBUG logs."""
    if isinstance(result, list):
        return ",".join(getattr(m, "ref", "?") for m in result) or "none"
    if isinstance(result, PreviousLeads):
        return f"total={result.total},recent_same_email={result.same_email_recent}"
    if isinstance(result, CompanyData):
        return f"{result.source}:{result.industry or '?'}:{result.employees or '?'}"
    if isinstance(result, tuple):  # (MessageCheck, LLMUsage)
        return f"{result[0].intent.value}:{result[0].certainty:.2f}"
    return str(result)
