"""Turn a HubSpot lead (and its primary contact) into a pipeline `Lead`."""

from __future__ import annotations

from datetime import datetime

from ..integrations import HubSpotClient
from ..models import Lead


def _associated_ids(obj: dict, kind: str) -> list[str]:
    return [str(a["id"]) for a in (obj.get("associations", {}).get(kind, {}).get("results") or [])]


async def load_lead(hubspot: HubSpotClient, lead_id: str, raw_lead: dict | None = None) -> Lead:
    """`raw_lead`: a lead already fetched with `get_lead`, to save a request."""
    lead = raw_lead if raw_lead is not None else await hubspot.get_lead(lead_id)
    contact_ids = _associated_ids(lead, "contacts")
    contact = await hubspot.get_contact(contact_ids[0]) if contact_ids else {"properties": {}}
    c = contact.get("properties") or {}
    created = lead.get("createdAt")
    size = c.get("numemployees") or ""
    return Lead(
        lead_id=f"HS-{lead_id}",
        hubspot_lead_id=str(lead_id),
        hubspot_contact_id=contact_ids[0] if contact_ids else None,
        created_at=datetime.fromisoformat(created.replace("Z", "+00:00")) if created else None,
        source_form="hubspot",
        email=c.get("email") or "",
        first_name=c.get("firstname") or "",
        last_name=c.get("lastname") or "",
        company=c.get("company") or "",
        job_title=c.get("jobtitle") or "",
        country=c.get("country") or "",
        company_size_reported=size,
        message=c.get("message") or "",
    )
