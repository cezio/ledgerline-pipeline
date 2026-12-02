"""Follow-up sequence for leads that were invited to a demo and haven't responded.

Runs as a batch (`ledgerline follow-ups`, e.g. daily from cron). For every lead that is Working, has an
invitation date and hasn't had its sequence stopped:

1. Stop check, every run, before anything is sent: replied, booked, or opened a support ticket since the
   invitation -> the sequence stops for good (`ledgerline_followup_stopped_reason`).
2. Otherwise, at most one step per lead per run, and only on working days:
   - follow-up 1 (customer story for their firm type), 2 working days after the invitation
   - follow-up 2 (another time or another format), 3 working days after follow-up 1
   - follow-up 3 (short open-door note), on or after day 10, and at least 2 working days after follow-up 2
   - nurture with reason "no response", 3 working days after follow-up 3 (not disqualified)

The copy lives in docs/followup_emails.md; the emails themselves are HubSpot transactional emails.
"""

from __future__ import annotations

import asyncio
import logging
import tomllib
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

from ..config import Settings
from ..integrations import Integrations
from ..integrations import hubspot_props as P
from ..logging_setup import log_event
from ..models import Lead
from ..team import Team
from .rules import infer_industry
from .sources import HubSpotCompanyLookup

log = logging.getLogger(__name__)

NO_RESPONSE = "no response"


# ======================================================================================= dates
def is_working_day(d: date, holidays: set[date]) -> bool:
    return d.weekday() < 5 and d not in holidays


def add_working_days(d: date, n: int, holidays: set[date]) -> date:
    while n > 0:
        d += timedelta(days=1)
        if is_working_day(d, holidays):
            n -= 1
    return d


def next_working_day(d: date, holidays: set[date]) -> date:
    while not is_working_day(d, holidays):
        d += timedelta(days=1)
    return d


def parse_hubspot_datetime(value: object) -> datetime | None:
    """HubSpot returns datetimes as ISO strings (with `Z`, sometimes milliseconds) or as epoch milliseconds."""
    if value in (None, ""):
        return None
    s = str(value).strip()
    if s.isdigit():
        return datetime.fromtimestamp(int(s) / 1000, tz=UTC)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# ======================================================================================= model
class Action(StrEnum):
    SEND = "send"
    NURTURE = "nurture"
    STOP = "stop"
    WAIT = "wait"
    SKIP = "skip"


class FollowUpOutcome(BaseModel):
    hubspot_lead_id: str
    email: str = ""
    action: Action
    step: int | None = None
    """Follow-up number for SEND (1-3)."""
    reason: str = ""
    due_on: date | None = None
    executed: bool = False
    errors: list[str] = Field(default_factory=list)


class Story(BaseModel):
    firm_type: str
    title: str
    summary: str
    url: str


class StoryBook(BaseModel):
    stories: dict[str, Story]

    @classmethod
    def load(cls, path: Path) -> StoryBook:
        with open(path, "rb") as f:
            return cls.model_validate(tomllib.load(f))

    def for_industry(self, industry: str) -> Story:
        return self.stories.get(industry) or self.stories["default"]


def next_step(invited_on: date, sent: int, last_on: date | None, s: Settings) -> tuple[Action, int | None, date]:
    """What is due next for a lead, and from which day."""
    hol = set(s.holidays)
    if sent <= 0:
        return Action.SEND, 1, add_working_days(invited_on, s.followup_1_after_business_days, hol)
    last = last_on or invited_on
    if sent == 1:
        return Action.SEND, 2, add_working_days(last, s.followup_2_after_business_days, hol)
    if sent == 2:
        due = max(invited_on + timedelta(days=s.followup_3_after_days), add_working_days(last, 2, hol))
        return Action.SEND, 3, next_working_day(due, hol)
    return Action.NURTURE, None, add_working_days(last, s.followup_nurture_after_business_days, hol)


# ======================================================================================= runner
class FollowUpRunner:
    def __init__(self, settings: Settings, integrations: Integrations, team: Team, stories: StoryBook):
        self.settings = settings
        self.hubspot = integrations.hubspot
        self.zendesk = integrations.zendesk
        self.slack = integrations.slack
        self.team = team
        self.stories = stories
        self.company_lookup = HubSpotCompanyLookup(integrations.hubspot)
        self.holidays = set(settings.holidays)

    @classmethod
    def from_settings(cls, settings: Settings, integrations: Integrations, team: Team | None = None) -> FollowUpRunner:
        return cls(settings, integrations, team or Team.load(settings.team_file), StoryBook.load(settings.followups_file))

    async def candidates(self) -> list[dict]:
        s = self.settings
        return await self.hubspot.search_leads(
            [
                {"propertyName": s.hubspot_lead_status_property, "operator": "EQ", "value": s.hubspot_lead_working_status},
                {"propertyName": P.LAST_INVITATION_EMAIL_SENT_AT, "operator": "HAS_PROPERTY"},
                {"propertyName": P.FOLLOWUP_STOPPED_REASON, "operator": "NOT_HAS_PROPERTY"},
            ],
            properties=[s.hubspot_lead_status_property, *P.ALL],
        )

    async def run(self, today: date | None = None, *, execute: bool = False) -> list[FollowUpOutcome]:
        """`today` overrides the clock (testing): timestamps written to HubSpot then use that day, 09:00 UTC."""
        now = datetime.combine(today, time(9), UTC) if today else datetime.now(UTC)
        leads = await self.candidates()
        slots = asyncio.Semaphore(4)

        async def one(raw: dict) -> FollowUpOutcome:
            async with slots:
                try:
                    return await self.process(str(raw["id"]), now, execute=execute)
                except Exception as e:  # noqa: BLE001 - one bad lead must not stop the batch
                    log.exception("follow-up for lead %s failed", raw.get("id"))
                    return FollowUpOutcome(hubspot_lead_id=str(raw.get("id")), action=Action.SKIP,
                                           reason="error", errors=[str(e)])

        outcomes = list(await asyncio.gather(*(one(raw) for raw in leads)))
        for o in outcomes:
            log_event(log, "followup.lead", logging.WARNING if o.errors else logging.INFO,
                      hubspot_lead_id=o.hubspot_lead_id, action=o.action.value, step=o.step, reason=o.reason or None,
                      due_on=o.due_on, executed=o.executed, errors="; ".join(o.errors) or None)
        counts = {a.value: sum(o.action is a for o in outcomes) for a in Action}
        log_event(log, "followup.done", today=now.date(), execute=execute, leads=len(outcomes),
                  **{k: v for k, v in counts.items() if v})
        return outcomes

    # ------------------------------------------------------------------------------ one lead
    async def process(self, lead_id: str, now: datetime, *, execute: bool) -> FollowUpOutcome:
        s = self.settings
        today = now.date()
        raw = await self.hubspot.get_lead(lead_id, extra_properties=[s.hubspot_lead_status_property])
        props = {k: v for k, v in (raw.get("properties") or {}).items() if v not in (None, "")}

        def outcome(action: Action, **kw) -> FollowUpOutcome:
            return FollowUpOutcome(hubspot_lead_id=lead_id, email=contact.get("email", ""), action=action, **kw)

        contact_ids = [str(a["id"]) for a in raw.get("associations", {}).get("contacts", {}).get("results", [])]
        contact: dict[str, str] = {}
        if contact_ids:
            c = await self.hubspot.get_contact(
                contact_ids[0], extra_properties=[*s.hubspot_reply_properties, *s.hubspot_booking_properties])
            contact = {k: v for k, v in (c.get("properties") or {}).items() if v not in (None, "")}

        # Re-check what the search matched: the lead may have changed since.
        if props.get(s.hubspot_lead_status_property) != s.hubspot_lead_working_status or props.get(
                P.FOLLOWUP_STOPPED_REASON):
            return outcome(Action.SKIP, reason="no longer Working, or sequence already stopped")
        invited_at = parse_hubspot_datetime(props.get(P.LAST_INVITATION_EMAIL_SENT_AT))
        if invited_at is None:
            return outcome(Action.SKIP, reason="no invitation date")
        ae = self.team.account_executive_by_owner(props.get(P.OWNER))
        if ae is None:
            return outcome(Action.SKIP, reason=f"owner {props.get(P.OWNER)!r} is not an account executive")
        if not contact.get("email"):
            return outcome(Action.SKIP, reason="contact has no email address")

        # 1. Stop the moment they reply, book or open a support ticket.
        if stop := await self.stop_reason(props, contact, invited_at):
            if execute:
                await self.hubspot.update_lead(lead_id, {
                    P.FOLLOWUP_STOPPED_REASON: stop, P.FOLLOWUP_STOPPED_AT: _iso(now)})
                await self._notify(f":raised_hand: Follow-ups stopped for {contact['email']} ({stop}). Over to {ae.name}.")
            return outcome(Action.STOP, reason=stop, executed=execute)

        # 2. What's next, and is it due?
        sent = int(props.get(P.FOLLOWUPS_SENT) or 0)
        last = parse_hubspot_datetime(props.get(P.LAST_FOLLOWUP_SENT_AT))
        action, step, due = next_step(invited_at.date(), sent, last.date() if last else None, s)
        if today < due or not is_working_day(today, self.holidays):
            return outcome(Action.WAIT, step=step, due_on=due,
                           reason="not a working day" if today >= due else f"{action.value} due {due}")

        if action is Action.NURTURE:
            if execute:
                await self.hubspot.update_lead(lead_id, {
                    s.hubspot_lead_status_property: s.hubspot_lead_nurture_status,
                    P.NURTURE_REASON: NO_RESPONSE,
                    P.FOLLOWUP_STOPPED_REASON: NO_RESPONSE,
                    P.FOLLOWUP_STOPPED_AT: _iso(now),
                })
                await self._notify(f":seedling: {contact['email']} moved to nurture (no response after 3 follow-ups).")
            return outcome(Action.NURTURE, due_on=due, reason=NO_RESPONSE, executed=execute)

        email_id = s.hubspot_followup_email_ids[step - 1] if step <= len(s.hubspot_followup_email_ids) else 0
        if not email_id and s.transport_mode == "http":
            return outcome(Action.SKIP, step=step, due_on=due,
                           reason=f"no email ID configured for follow-up {step} (LEDGERLINE_HUBSPOT_FOLLOWUP_EMAIL_IDS)")
        if execute:
            lead = Lead(lead_id=lead_id, email=contact["email"], first_name=contact.get("firstname", ""),
                        company=contact.get("company", ""))
            story = await self._story_for(lead)
            await self.hubspot.send_transactional_email(
                email_id,
                to=lead.email,
                from_email=ae.email,
                reply_to=[ae.email],
                send_id=f"followup{step}-{lead_id}",  # HubSpot rejects a repeated sendId
                custom_properties={
                    "first_name": lead.first_name or "there",
                    "company": lead.company or "your firm",
                    "sender_name": ae.name,
                    "calendar_link": props.get(P.BOOKING_URL) or ae.booking_url,
                    "firm_type": story.firm_type,
                    "customer_story_title": story.title,
                    "customer_story_summary": story.summary,
                    "customer_story_url": story.url,
                },
            )
            await self.hubspot.update_lead(lead_id, {P.FOLLOWUPS_SENT: str(step), P.LAST_FOLLOWUP_SENT_AT: _iso(now)})
        return outcome(Action.SEND, step=step, due_on=due, executed=execute)

    async def stop_reason(self, props: dict[str, str], contact: dict[str, str], invited_at: datetime) -> str | None:
        def since_invite(value: object) -> bool:
            dt = parse_hubspot_datetime(value)
            return dt is not None and dt >= invited_at

        if props.get(P.CALL_SCHEDULED_AT) or props.get(P.CALL_HAPPENED_AT):
            return "booked"
        if any(since_invite(contact.get(p)) for p in self.settings.hubspot_booking_properties):
            return "booked"
        if any(since_invite(contact.get(p)) for p in self.settings.hubspot_reply_properties):
            return "replied"
        tickets = await self.zendesk.search_tickets(
            f"type:ticket requester:{contact['email']} created>={invited_at.date().isoformat()}")
        if tickets:
            return "support ticket"
        return None

    async def _story_for(self, lead: Lead) -> Story:
        domain = lead.email_domain if lead.email_domain not in self.settings.personal_email_domains else ""
        industry = "unknown"
        try:
            company = await self.company_lookup.lookup(lead, domain)
        except Exception:  # noqa: BLE001 - fall back to the company name
            company = None
        if company and company.industry:
            industry, _ = infer_industry(company.industry)
        if industry in ("unknown", "other"):
            industry, _ = infer_industry(company.name if company and company.name else lead.company)
        return self.stories.for_industry(industry)

    async def _notify(self, text: str) -> None:
        try:
            await self.slack.post_message(self.settings.slack_channel_leads, text)
        except Exception as e:  # noqa: BLE001
            log.warning("slack: %s", e)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
