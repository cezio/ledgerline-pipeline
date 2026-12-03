"""Step 3 - process: act on the category through the integrations.

| Category      | Action                                                                                 |
|---------------|----------------------------------------------------------------------------------------|
| ICP-LEAD      | AE chosen by company size sends the demo invitation (HubSpot transactional email)      |
| NON-ICP LEAD  | manual review, high priority                                                           |
| EX-SALES      | reassigned to the customer's account manager                                           |
| EX-SUPPORT    | Zendesk ticket created, ticket ID written to the lead, reassigned to a support agent   |
| REVIEW        | manual review, normal priority                                                         |
| NO-GO LEAD    | disqualified with a reason                                                             |

Every category also writes the describe/categorize results to the HubSpot lead. Each handler is
registered with `@handles(Category...)`, so a category's behaviour can be swapped in one place.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from ...config import Settings
from ...integrations import Integrations
from ...integrations import hubspot_props as P
from ...logging_setup import log_event
from ...models import ActionResult, Categorization, Category, IcpTier, Lead, LeadProfile, StatusChange
from ...team import AccountExecutive, Team
from ..crm_status import DISQUALIFIED_STATUSES, StatusMap
from .categorize import status_change

log = logging.getLogger(__name__)

Handler = Callable[["LeadProcessor", LeadProfile, Categorization, ActionResult], Awaitable[None]]
_HANDLERS: dict[Category, Handler] = {}


def handles(category: Category) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        _HANDLERS[category] = fn
        return fn

    return deco


def _bool(v: bool) -> str:
    return "true" if v else "false"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def base_properties(p: LeadProfile, c: Categorization) -> dict[str, str]:
    """Describe/categorize results, written for every category."""
    props = {
        P.CATEGORY: c.category.value,
        P.CATEGORY_REASONS: "; ".join(c.reasons),
        P.EXISTING_CUSTOMER_ID: p.existing_customer_id,
        P.STRIPE_CUSTOMER_ID: (m.customer_id if (m := p.match_for("stripe")) else ""),
        P.QUICKBOOKS_CUSTOMER_ID: (m.customer_id if (m := p.match_for("quickbooks")) else ""),
        P.ICP_MATCH: _bool(p.icp.tier is IcpTier.MATCH),
        P.PREVIOUS_LEADS_COUNT: str(p.previous_leads_count),
    }
    if p.message_check:
        props[P.MESSAGE_INTENT] = p.message_check.intent.value
        props[P.MESSAGE_CERTAINTY] = f"{p.message_check.certainty:.2f}"
    return props


class LeadProcessor:
    def __init__(self, settings: Settings, integrations: Integrations, team: Team):
        self.settings = settings
        self.integrations = integrations
        self.team = team
        self.status_map = StatusMap(settings)
        if settings.ex_sales_account_manager:
            am = team.find_account_manager(settings.ex_sales_account_manager)
            if am is None:
                names = ", ".join(p.name for p in [*team.account_managers, team.default_account_manager])
                raise ValueError(f"LEDGERLINE_EX_SALES_ACCOUNT_MANAGER={settings.ex_sales_account_manager!r} is not an "
                                 f"account manager in the team file ({names})")
            self.ex_sales_account_manager = am
        else:
            self.ex_sales_account_manager = team.default_account_manager

    async def process(self, p: LeadProfile, c: Categorization, change: StatusChange | None = None) -> ActionResult:
        change = change or status_change(p.lead, c, self.settings.sdr_owners, self.settings.protected_statuses)
        if change.status_locked:
            # Not the SDR's lead: its owner is working it. Nothing is sent, created, reassigned or written.
            owner = p.lead.owner or p.lead.hubspot_owner_id
            result = ActionResult(skipped=[f"owner {owner} is not an SDR: no actions, no HubSpot changes"])
            log_event(log, "process.skipped", lead_id=p.lead.lead_id, hubspot_lead_id=p.lead.hubspot_lead_id,
                      category=c.category.value, owner=p.lead.owner or None, hubspot_owner_id=p.lead.hubspot_owner_id,
                      reason="owner is not an SDR")
            return result
        result = ActionResult(hubspot_properties=base_properties(p, c), status_change=change)
        try:
            current = await self._current_lead_props(p)
        except Exception as e:  # noqa: BLE001 - only used for defaults and idempotency checks
            current = {}
            result.errors.append(f"hubspot read: {e}")
        result.current_properties = current
        for flag in (P.WEEKLY_REVIEW, P.REVIEWER_AGREED):  # default false, never overwrite a reviewer's answer
            if current.get(flag) in (None, ""):
                result.hubspot_properties[flag] = "false"
        try:
            await _HANDLERS[c.category](self, p, c, result)
        except Exception as e:  # noqa: BLE001 - record and still write what we know to HubSpot
            log.exception("handler for %s failed on %s", c.category, p.lead.lead_id)
            result.errors.append(f"{c.category.value} handler: {e}")
        self.apply_status(p, change, result)
        await self.write_lead(p.lead.hubspot_lead_id, result)
        log_event(
            log, "process.done", logging.WARNING if result.errors else logging.INFO,
            lead_id=p.lead.lead_id, hubspot_lead_id=p.lead.hubspot_lead_id, category=c.category.value,
            actions="; ".join(result.actions) or "-", skipped="; ".join(result.skipped) or None,
            errors="; ".join(result.errors) or None, invited_by=result.invited_by, status=result.status_written,
            zendesk_ticket_id=result.zendesk_ticket_id,
        )
        return result

    # ------------------------------------------------------------------ helpers
    def apply_status(self, p: LeadProfile, change: StatusChange, result: ActionResult) -> None:
        """Add the new lead status and reason to the HubSpot write, if they changed. (Non-SDR leads never get here.)"""
        if not (change.status_changed or change.reason_changed):
            return
        s = self.settings
        result.hubspot_properties.update({
            s.hubspot_lead_status_property: self.status_map.to_hubspot(change.new_status),
            s.hubspot_lead_reason_property: change.new_disqualification_reason,
            P.DISQUALIFIED: _bool(change.new_status in DISQUALIFIED_STATUSES),
        })
        reason = f" ({change.new_disqualification_reason})" if change.new_disqualification_reason else ""
        result.status_written = f"{change.initial_status or '(none)'} -> {change.new_status}{reason}"
        result.actions.append(f"status: {result.status_written}")

    async def write_lead(self, hubspot_lead_id: str | None, result: ActionResult) -> None:
        if not hubspot_lead_id:
            result.skipped.append("hubspot: lead has no HubSpot lead ID, properties not written")
            return
        try:
            await self.integrations.hubspot.update_lead(hubspot_lead_id, result.hubspot_properties)
            result.actions.append(f"hubspot: updated lead {hubspot_lead_id}")
        except Exception as e:  # noqa: BLE001
            result.errors.append(f"hubspot update: {e}")

    async def _current_lead_props(self, p: LeadProfile) -> dict[str, str]:
        if not p.lead.hubspot_lead_id:
            return {}
        lead = await self.integrations.hubspot.get_lead(p.lead.hubspot_lead_id)
        return {k: v for k, v in (lead.get("properties") or {}).items() if v is not None}

    async def notify(self, channel: str, text: str, result: ActionResult) -> None:
        try:
            await self.integrations.slack.post_message(channel, text)
            result.actions.append(f"slack: posted to {channel}")
        except Exception as e:  # noqa: BLE001 - a missed notification must not undo the routing
            result.errors.append(f"slack: {e}")

    @staticmethod
    def describe_lead(p: LeadProfile) -> str:
        lead = p.lead
        who = " ".join(x for x in (lead.first_name, lead.last_name) if x) or lead.email
        company = (p.company_data.name if p.company_data and p.company_data.name else lead.company) or "unknown company"
        return f"{who} <{lead.email}> at {company}"


# ====================================================================================== handlers
INVITATION_FIELDS = (P.CALL_INVITED, P.LAST_INVITATION_EMAIL_SENT_AT, P.INVITATION_EMAILS_SENT)
"""If any of these is set on the lead, an invitation already went out."""


def already_invited(current: dict[str, str]) -> bool:
    return any(current.get(f) not in (None, "", "false", "0") for f in INVITATION_FIELDS)


async def send_invitation(
    self: LeadProcessor, lead: Lead, ae: AccountExecutive, company: str, current: dict[str, str], r: ActionResult
) -> bool:
    """The demo invitation email from `ae` ("Reply to demo request", source-data/docs/templates/sdr.md). False if not sent."""
    if already_invited(current):
        r.skipped.append("invitation already sent earlier, not sending again")
        return False
    if not self.settings.hubspot_invite_email_id and self.settings.transport_mode == "http":
        r.skipped.append("LEDGERLINE_HUBSPOT_INVITE_EMAIL_ID not set, invitation not sent")
        return False
    await self.integrations.hubspot.send_transactional_email(
        self.settings.hubspot_invite_email_id,
        to=lead.email,
        from_email=ae.email,
        reply_to=[ae.email],
        send_id=f"invite-{lead.hubspot_lead_id or lead.lead_id}",  # HubSpot rejects a repeated sendId
        custom_properties={
            "first_name": lead.first_name or "there",
            "company": company,
            "sender_name": ae.name,
            "calendar_link": ae.booking_url,
        },
    )
    sent = int(current.get(P.INVITATION_EMAILS_SENT) or 0) + 1
    r.hubspot_properties.update({
        P.OWNER: ae.hubspot_owner_id,
        P.BOOKING_URL: ae.booking_url,
        P.CALL_INVITED: "true",
        P.INVITATION_EMAILS_SENT: str(sent),
        P.LAST_INVITATION_EMAIL_SENT_AT: _now(),
    })
    r.invited_by = ae.name
    r.actions.append(f"email: demo invitation sent from {ae.name}")
    return True


def invitation_check(
    team: Team, p: LeadProfile, c: Categorization, change: StatusChange | None, current: dict[str, str] | None = None,
    *, require_hubspot_lead: bool = True,
) -> tuple[AccountExecutive | None, str]:
    """Whether processing this lead sends the call invitation: (the AE who sends it, "") or (None, why not).

    The one rule for the ICP handler and for the dry-run outcome column. `require_hubspot_lead=False` for leads that
    were not read from HubSpot (a CSV): it answers "would it be invited once it's a HubSpot lead".
    """
    if c.category is not Category.ICP_LEAD:
        return None, f"{c.category.value}, not ICP-LEAD"
    if change is not None and change.status_locked:
        return None, "owner is not an SDR"
    lead = p.lead
    ae = team.account_executive_for(p.employees, key=lead.email or lead.company)
    if require_hubspot_lead and not lead.hubspot_lead_id:
        return None, f"no HubSpot lead to transfer to {ae.name}"
    if team.account_executive_by_owner(ae.hubspot_owner_id) is None:
        return None, f"{ae.name} is not an account executive in the team file"
    final_status = change.new_status if change else ""
    if final_status != "Working":
        why = " (protected status)" if change and change.status_protected else ""
        return None, f"status stays {final_status or '(none)'}{why}, not Working"
    if already_invited(current or {}):
        return None, "invitation already sent earlier"
    return ae, ""


@handles(Category.ICP_LEAD)
async def _icp_lead(self: LeadProcessor, p: LeadProfile, c: Categorization, r: ActionResult) -> None:
    lead = p.lead
    ae = self.team.account_executive_for(p.employees, key=lead.email or lead.company)
    current = r.current_properties
    r.hubspot_properties[P.OWNER] = ae.hubspot_owner_id
    r.hubspot_properties[P.BOOKING_URL] = ae.booking_url

    # Invite only when the lead really ends up with this AE, as a Working lead. (Already invited: send_invitation.)
    inviter, why_not = invitation_check(self.team, p, c, r.status_change)
    if inviter is None:
        r.skipped.append(f"invitation not sent: {why_not}")
        return

    company = (p.company_data.name if p.company_data and p.company_data.name else lead.company)
    if await send_invitation(self, lead, ae, company, current, r):
        await self.notify(self.settings.slack_channel_leads,
                          f":calendar: ICP lead {self.describe_lead(p)} invited to a call by {ae.name}.", r)


@handles(Category.NON_ICP_LEAD)
async def _non_icp_lead(self: LeadProcessor, p: LeadProfile, c: Categorization, r: ActionResult) -> None:
    r.hubspot_properties.update({P.MANUAL_REVIEW: "true", P.HIGH_PRIORITY: "true"})
    r.actions.append("marked for manual review (high priority)")
    await self.notify(self.settings.slack_channel_leads,
                      f":eyes: High-priority review: {self.describe_lead(p)}. {'; '.join(c.reasons)}", r)


@handles(Category.EX_SALES)
async def _ex_sales(self: LeadProcessor, p: LeadProfile, c: Categorization, r: ActionResult) -> None:
    # Status "Routed to account manager" is written by `apply_status`.
    am = self.ex_sales_account_manager
    r.hubspot_properties[P.OWNER] = am.hubspot_owner_id
    r.actions.append(f"hubspot: reassigned to account manager {am.name}")
    summary = p.message_check.summary if p.message_check else "(no message)"
    customer_am = p.account_manager
    also = f" (their account manager is {customer_am})" if customer_am and customer_am != am.name else ""
    await self.notify(self.settings.slack_channel_account_management,
                      f":handshake: {am.name}: existing customer {self.describe_lead(p)}{also} used the sales form. "
                      f"{summary}", r)


@handles(Category.EX_SUPPORT)
async def _ex_support(self: LeadProcessor, p: LeadProfile, c: Categorization, r: ActionResult) -> None:
    # Status "Routed to support" is written by `apply_status`. The ticket goes to Support in Zendesk; the lead
    # itself goes to the customer's own account manager.
    lead = p.lead
    am = self.team.account_manager(p.account_manager)
    ticket = await self.integrations.zendesk.create_ticket(
        subject=f"Support request via sales form: {lead.company or lead.email}",
        body=(f"{lead.message.strip()}\n\n---\nReceived through the website sales form and routed to support "
              f"automatically.\nCustomer match: {p.existing_customer_id}"),
        requester_name=" ".join(x for x in (lead.first_name, lead.last_name) if x),
        requester_email=lead.email,
        priority="normal",
        tags=["sales_form", "ledgerline_pipeline"],
        external_id=lead.hubspot_lead_id or lead.lead_id,
    )
    r.zendesk_ticket_id = str(ticket["id"])
    r.hubspot_properties.update({P.ZENDESK_TICKET_ID: r.zendesk_ticket_id, P.OWNER: am.hubspot_owner_id})
    r.actions += [f"zendesk: ticket {r.zendesk_ticket_id} created",
                  f"hubspot: reassigned to account manager {am.name}"]
    await self.notify(self.settings.slack_channel_support,
                      f":ticket: Zendesk #{r.zendesk_ticket_id} from {self.describe_lead(p)}. "
                      f"Lead routed to support; account manager {am.name}.", r)


@handles(Category.REVIEW)
async def _review(self: LeadProcessor, p: LeadProfile, c: Categorization, r: ActionResult) -> None:
    r.hubspot_properties.update({P.MANUAL_REVIEW: "true", P.HIGH_PRIORITY: "false"})
    r.actions.append("marked for manual review")
    await self.notify(self.settings.slack_channel_leads,
                      f":mag: Review: {self.describe_lead(p)}. {'; '.join(c.reasons)}", r)


@handles(Category.NO_GO)
async def _no_go(self: LeadProcessor, p: LeadProfile, c: Categorization, r: ActionResult) -> None:
    # The Disqualified / Duplicate status, its reason and the disqualified flag are written by `apply_status`
    # (unless the lead's owner is not an SDR).
    r.actions.append(f"no-go: {c.disqualified_reason}")
