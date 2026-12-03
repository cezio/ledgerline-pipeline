"""The core: describe -> categorize -> process."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from datetime import datetime, timedelta

from ..config import Settings
from ..integrations import Integrations
from ..logging_setup import log_event
from ..models import ActionResult, Categorization, Lead, LeadOutcome, LeadProfile, StatusChange
from ..team import Team
from .hubspot_intake import load_lead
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
from .steps.process import invitation_check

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

    async def run(self, lead: Lead, *, execute: bool = True, previous_categories: dict[str, str] | None = None,
                  lookup_previous: bool = True) -> LeadOutcome:
        """Describe, categorize and (with `execute`) process one lead.

        `execute=False` describes and categorizes only: no emails, tickets, Slack posts or HubSpot writes.
        `previous_categories` maps lead IDs to categories already decided (used for the repeat-submission rule).
        `lookup_previous`: may fetch and categorize the contact's earlier HubSpot leads for that rule. Those earlier
        leads are always categorized with it switched off, so the lookup never recurses.
        """
        started = time.perf_counter()
        profile = await self.describer.describe(lead)
        categories = dict(previous_categories or {})
        if lookup_previous and self._needs_previous_lookup(profile, categories):
            await self._lookup_previous_leads(profile, categories)
        categorization, change = self._decide(profile, categories)
        return await self._act(profile, categorization, change, execute, started)

    def _needs_previous_lookup(self, p: LeadProfile, categories: dict[str, str]) -> bool:
        """Only when the repeat-submission rule could apply and the earlier lead's category is not known yet."""
        m = p.message_check
        return bool(
            self.describer.settings.previous_leads_lookup > 0
            and p.lead.hubspot_lead_id
            and p.lead.status.strip().lower() == "duplicate"
            and m is not None and m.is_repeat_no_reply
            and not (p.previous_lead_id and p.previous_lead_id in categories)
        )

    async def _lookup_previous_leads(self, p: LeadProfile, categories: dict[str, str]) -> None:
        """Fetch the contact's earlier HubSpot leads (at most `previous_leads_lookup`), categorize them oldest first
        as a dry run, record their categories, and point the profile at the newest one.

        Earlier leads are categorized without a lookup of their own (no recursion) and without the contact's message,
        which HubSpot overwrites with each form fill (unless the portal stores a message on each lead)."""
        s, hs, lead = self.describer.settings, self.processor.integrations.hubspot, p.lead
        try:
            contact_id = lead.hubspot_contact_id
            if not contact_id and lead.email:
                contact = await hs.find_contact_by_email(lead.email)
                contact_id = contact["id"] if contact else None
            if not contact_id:
                return
            others = [i for i in await hs.associated_ids("contacts", str(contact_id), "leads")
                      if i != lead.hubspot_lead_id]
            earlier = [await load_lead(hs, i, settings=s, use_contact_message=False) for i in others]

            def ts(x: Lead) -> datetime:
                return x.created_at.replace(tzinfo=None) if x.created_at else datetime.min

            if lead.created_at:
                earlier = [x for x in earlier if x.created_at and ts(x) < ts(lead)]
            earlier = sorted(earlier, key=ts)[-s.previous_leads_lookup:]
            for prev in earlier:
                out = await self.run(prev, execute=False, previous_categories=categories, lookup_previous=False)
                categories[prev.lead_id] = out.categorization.carries_category or out.categorization.category.value
            if earlier:
                p.previous_lead_id = earlier[-1].lead_id
            log_event(log, "previous_leads.lookup", lead_id=lead.lead_id, hubspot_lead_id=lead.hubspot_lead_id,
                      found=len(others), categorized=len(earlier),
                      previous=[f"{x.lead_id}:{categories[x.lead_id]}" for x in earlier] or None)
        except Exception as e:  # noqa: BLE001 - the lead is still categorized, just without its history
            log_event(log, "previous_leads.lookup_failed", logging.WARNING, lead_id=lead.lead_id,
                      error=f"{type(e).__name__}: {e}"[:300])

    def _decide(self, profile: LeadProfile, previous_categories: dict[str, str]) -> tuple[Categorization, StatusChange]:
        lead = profile.lead
        if profile.previous_lead_id:
            profile.previous_lead_category = previous_categories.get(profile.previous_lead_id)
        s = self.describer.settings
        categorization = categorize(profile, s.sdr_owners)
        change = status_change(lead, categorization, s.sdr_owners, s.protected_statuses)
        log_event(log, "categorize.done", lead_id=lead.lead_id, category=categorization.category.value,
                  disqualified_reason=categorization.disqualified_reason, reasons="; ".join(categorization.reasons),
                  previous_lead_id=profile.previous_lead_id, previous_lead_category=profile.previous_lead_category,
                  initial_status=change.initial_status or "-",
                  initial_disqualification_reason=change.initial_disqualification_reason or "-",
                  new_status=change.new_status or "-", new_disqualification_reason=change.new_disqualification_reason or "-",
                  status_changed=change.status_changed, reason_changed=change.reason_changed,
                  owner=lead.owner or "-", hubspot_owner_id=lead.hubspot_owner_id, status_locked=change.status_locked,
                  status_protected=change.status_protected,
                  matches_initial="n/a" if change.matches_initial is None else change.matches_initial)
        return categorization, change

    async def _act(self, profile: LeadProfile, categorization: Categorization, change: StatusChange, execute: bool,
                   started: float) -> LeadOutcome:
        lead = profile.lead
        result = await self.processor.process(profile, categorization, change) if execute else None
        invited, why = self._call_invitation(profile, categorization, change, result)
        log_event(
            log, "lead.done", lead_id=lead.lead_id, hubspot_lead_id=lead.hubspot_lead_id,
            category=categorization.category.value, executed=execute, call_invitation=invited,
            status_changed=change.status_changed, reason_changed=change.reason_changed,
            actions=len(result.actions) if result else None, errors=len(result.errors) if result else None,
            llm_tokens=profile.llm_usage.total_tokens if profile.llm_usage else 0,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return LeadOutcome(profile=profile, categorization=categorization, result=result, status_change=change,
                           call_invitation=invited, call_invitation_reason=why)

    def _call_invitation(self, profile: LeadProfile, c: Categorization, change: StatusChange,
                         result: ActionResult | None) -> tuple[bool, str]:
        """Executed: whether the invitation went out. Dry run: whether processing would send it (a CSV lead is
        judged as if it were a HubSpot lead; a HubSpot lead's earlier invitations are not read)."""
        if result is not None:
            if result.invited_by:
                return True, f"sent from {result.invited_by}"
            ae, why = invitation_check(self.processor.team, profile, c, change, result.current_properties)
            if ae is None:
                return False, why
            return False, next((x for x in [*result.skipped, *result.errors] if "invit" in x.lower()), "not sent")
        ae, why = invitation_check(self.processor.team, profile, c, change,
                                   require_hubspot_lead=bool(profile.lead.hubspot_lead_id))
        return (True, f"from {ae.name}") if ae else (False, why)

    @property
    def llm_totals(self):
        """Token totals of every message check run by this pipeline so far."""
        return self.describer.classifier.totals

    async def on_lead_updated(self, hubspot_lead_id: str) -> LeadUpdateOutcome:
        """A HubSpot lead changed: invite it if an AE just started working it and nobody has invited it yet."""
        return await self.working_lead_inviter.handle(hubspot_lead_id)

    async def run_many(self, leads: Iterable[Lead], *, execute: bool = False) -> list[LeadOutcome]:
        """A batch: describe all leads concurrently, categorize them oldest first (so a lead can see what its earlier
        submission was categorized as), then process them concurrently. Outcomes come back in input order."""
        started = time.perf_counter()
        leads = list(leads)
        profiles = list(await asyncio.gather(*(self.describer.describe(lead) for lead in leads)))

        def age(i: int) -> tuple[datetime, str]:
            created = leads[i].created_at
            return (created.replace(tzinfo=None) if created else datetime.min, leads[i].lead_id)

        # The previous lead must be one categorized in this batch for its category to be known. Prefer the lead
        # history's choice when it is in the batch; otherwise the latest earlier row from the same email.
        order = sorted(range(len(leads)), key=age)
        in_batch = {lead.lead_id for lead in leads}
        last_by_email: dict[str, str] = {}
        for i in order:
            p, email = profiles[i], leads[i].email.strip().lower()
            if email and (p.previous_lead_id not in in_batch) and email in last_by_email:
                p.previous_lead_id = last_by_email[email]
            if email:
                last_by_email[email] = leads[i].lead_id

        decided: list[tuple[Categorization, StatusChange] | None] = [None] * len(leads)
        categories: dict[str, str] = {}
        for i in order:
            decided[i] = self._decide(profiles[i], categories)
            c = decided[i][0]
            # A 2nd attempt routed to REVIEW passes on the original buyer category, so a 3rd attempt is treated alike.
            categories[leads[i].lead_id] = c.carries_category or c.category.value
        return list(await asyncio.gather(*(
            self._act(profiles[i], *decided[i], execute, started) for i in range(len(leads))
        )))
