"""Reacting to HubSpot lead updates.

When an AE takes a lead (status becomes Working and the owner is one of the account executives) and
no invitation has gone out yet, run the ICP invitation workflow for them: the demo invitation email
from that AE, plus a meeting record in HubSpot linked to the lead and its contact.

The pipeline's own writes also produce update events. Those are no-ops here, because by then the
invitation fields are set.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import UTC, datetime

from pydantic import BaseModel

from ...integrations import hubspot_props as P
from ...logging_setup import log_event
from ...models import ActionResult
from ..hubspot_intake import load_lead
from .process import LeadProcessor, already_invited, send_invitation

log = logging.getLogger(__name__)


class LeadUpdateOutcome(BaseModel):
    hubspot_lead_id: str
    acted: bool
    reason: str
    result: ActionResult | None = None


class WorkingLeadInviter:
    def __init__(self, processor: LeadProcessor):
        self.processor = processor
        self.settings = processor.settings
        self.hubspot = processor.integrations.hubspot
        self.team = processor.team
        # HubSpot sends one event per changed property, so status and owner changes on the same lead can arrive
        # together. The lock keeps them from both inviting. (Across several app instances, HubSpot's sendId
        # still stops a second email.)
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def handle(self, hubspot_lead_id: str) -> LeadUpdateOutcome:
        async with self._locks[hubspot_lead_id]:
            out = await self._handle(hubspot_lead_id)
        r = out.result
        log_event(
            log, "lead_update.done", logging.WARNING if r and r.errors else logging.INFO,
            hubspot_lead_id=hubspot_lead_id, acted=out.acted, reason=out.reason,
            invited_by=r.invited_by if r else None, meeting_id=(r.hubspot_properties.get(P.MEETING_ID) if r else None),
            errors="; ".join(r.errors) if r and r.errors else None,
        )
        return out

    def _skip(self, lead_id: str, reason: str) -> LeadUpdateOutcome:
        return LeadUpdateOutcome(hubspot_lead_id=lead_id, acted=False, reason=reason)

    async def _handle(self, lead_id: str) -> LeadUpdateOutcome:
        status_prop = self.settings.hubspot_lead_status_property
        raw = await self.hubspot.get_lead(lead_id, extra_properties=[status_prop])
        props = {k: v for k, v in (raw.get("properties") or {}).items() if v is not None}

        if props.get(status_prop) != self.settings.hubspot_lead_working_status:
            return self._skip(lead_id, f"status is {props.get(status_prop)!r}, not Working")
        ae = self.team.account_executive_by_owner(props.get(P.OWNER))
        if ae is None:
            return self._skip(lead_id, f"owner {props.get(P.OWNER)!r} is not an account executive")
        if already_invited(props):
            return self._skip(lead_id, "invitation already sent")

        lead = await load_lead(self.hubspot, lead_id, raw_lead=raw)
        if not lead.email:
            return self._skip(lead_id, "the lead's contact has no email address")

        r = ActionResult()
        company = lead.company or lead.email_domain
        if not await send_invitation(self.processor, lead, ae, company, props, r):
            return LeadUpdateOutcome(hubspot_lead_id=lead_id, acted=False, reason="; ".join(r.skipped), result=r)

        # The meeting comes after the email: if the email fails, no orphan meeting is left behind.
        try:
            meeting = await self.hubspot.create_meeting({
                "hs_timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "hs_meeting_title": f"Ledgerline demo: {company}",
                "hs_meeting_body": (f"Demo invitation sent to {lead.email} by {ae.name}. "
                                    f"The time is set when the prospect books through {ae.booking_url}"),
                "hs_meeting_outcome": "SCHEDULED",
                "hs_meeting_external_url": ae.booking_url,
                "hubspot_owner_id": ae.hubspot_owner_id,
            })
            meeting_id = str(meeting["id"])
            r.hubspot_properties[P.MEETING_ID] = meeting_id
            r.actions.append(f"hubspot: meeting {meeting_id} created")
            await self.hubspot.associate_default("meetings", meeting_id, "leads", lead_id)
            if lead.hubspot_contact_id:
                await self.hubspot.associate_default("meetings", meeting_id, "contacts", lead.hubspot_contact_id)
        except Exception as e:  # noqa: BLE001 - the email went out; still record it on the lead
            r.errors.append(f"hubspot meeting: {e}")

        await self.processor.write_lead(lead_id, r)
        await self.processor.notify(
            self.settings.slack_channel_leads,
            f":calendar: {ae.name} took {lead.email} ({company}); demo invitation sent.", r,
        )
        return LeadUpdateOutcome(hubspot_lead_id=lead_id, acted=True, reason="invited", result=r)
