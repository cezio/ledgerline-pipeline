"""Turn a HubSpot lead (and its primary contact) into a pipeline `Lead`."""

from __future__ import annotations

from datetime import datetime

from ..config import Settings
from ..integrations import HubSpotClient
from ..models import Lead
from .crm_status import StatusMap


def _associated_ids(obj: dict, kind: str) -> list[str]:
    return [str(a["id"]) for a in (obj.get("associations", {}).get(kind, {}).get("results") or [])]


async def load_lead(
    hubspot: HubSpotClient, lead_id: str, raw_lead: dict | None = None, settings: Settings | None = None,
    use_contact_message: bool = True,
) -> Lead:
    """Load a lead and its primary contact. `raw_lead`: a lead already fetched with `get_lead`, to save a request.

    With `settings`, the lead's current status and disqualification reason are read too (status translated back
    from HubSpot's value), so the pipeline can tell whether its category changes them.
    """
    extra = [settings.hubspot_lead_status_property, settings.hubspot_lead_reason_property] if settings else []
    if settings and settings.hubspot_lead_message_property:
        extra.append(settings.hubspot_lead_message_property)
    lead = raw_lead if raw_lead is not None else await hubspot.get_lead(lead_id, extra_properties=extra)
    props = lead.get("properties") or {}
    contact_ids = _associated_ids(lead, "contacts")
    contact = await hubspot.get_contact(contact_ids[0]) if contact_ids else {"properties": {}}
    c = contact.get("properties") or {}
    created = lead.get("createdAt")
    size = c.get("numemployees") or ""
    return Lead(
        lead_id=f"HS-{lead_id}",
        hubspot_lead_id=str(lead_id),
        hubspot_contact_id=contact_ids[0] if contact_ids else None,
        hubspot_owner_id=str(owner_id) if (owner_id := (lead.get("properties") or {}).get("hubspot_owner_id")) else None,
        created_at=datetime.fromisoformat(created.replace("Z", "+00:00")) if created else None,
        source_form="hubspot",
        email=c.get("email") or "",
        first_name=c.get("firstname") or "",
        last_name=c.get("lastname") or "",
        company=c.get("company") or "",
        job_title=c.get("jobtitle") or "",
        country=c.get("country") or "",
        company_size_reported=size,
        message=_message(props, c, settings, use_contact_message),
        status=StatusMap(settings).from_hubspot(props.get(settings.hubspot_lead_status_property)) if settings else "",
        disqualified_reason=(props.get(settings.hubspot_lead_reason_property) or "") if settings else "",
    )


def _message(lead_props: dict, contact_props: dict, settings: Settings | None, use_contact_message: bool) -> str:
    """The lead's own message if the portal stores one on the lead; else the contact's (the latest form fill)."""
    if settings and settings.hubspot_lead_message_property:
        own = lead_props.get(settings.hubspot_lead_message_property)
        if own:
            return own
    return (contact_props.get("message") or "") if use_contact_message else ""
