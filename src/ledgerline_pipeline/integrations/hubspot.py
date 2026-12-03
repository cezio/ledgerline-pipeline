"""HubSpot client: CRM v3 leads, contacts and companies, and the single-send transactional email API."""

from __future__ import annotations

from typing import Any

from ..transport import Transport
from . import hubspot_props
from .base import ApiClient

CONTACT_PROPS = ["email", "firstname", "lastname", "company", "jobtitle", "country", "message", "numemployees"]
COMPANY_PROPS = ["name", "domain", "city", "country", "industry", "numberofemployees", "lifecyclestage",
                 "hubspot_owner_id"]
LEAD_PROPS = ["hs_lead_name", *hubspot_props.ALL]


def _eq(prop: str, value: str) -> dict[str, Any]:
    return {"filterGroups": [{"filters": [{"propertyName": prop, "operator": "EQ", "value": value}]}]}


class HubSpotClient(ApiClient):
    def __init__(self, transport: Transport, base_url: str, token: str | None):
        super().__init__(transport, base_url, {"Authorization": f"Bearer {token}"} if token else {})

    # ------------------------------------------------------------------ leads
    async def get_lead(self, lead_id: str, extra_properties: list[str] | None = None) -> dict[str, Any]:
        """The lead with its associated contact/company IDs under `associations`."""
        props = list(dict.fromkeys([*LEAD_PROPS, *(extra_properties or [])]))
        return await self.request(
            "GET",
            f"/crm/v3/objects/leads/{lead_id}",
            params={"properties": ",".join(props), "associations": "contacts,companies"},
        )

    async def search_leads(
        self, filters: list[dict[str, Any]], properties: list[str], *, limit: int = 100
    ) -> list[dict[str, Any]]:
        """All leads matching every filter (one AND group), following `paging.next.after`."""
        results: list[dict[str, Any]] = []
        after: str | None = None
        while True:
            body: dict[str, Any] = {"filterGroups": [{"filters": filters}], "properties": properties, "limit": limit}
            if after:
                body["after"] = after
            res = await self.request("POST", "/crm/v3/objects/leads/search", json=body)
            results.extend(res.get("results") or [])
            after = ((res.get("paging") or {}).get("next") or {}).get("after")
            if not after:
                return results

    async def update_lead(self, lead_id: str, properties: dict[str, str]) -> dict[str, Any]:
        return await self.request("PATCH", f"/crm/v3/objects/leads/{lead_id}", json={"properties": properties})

    # ------------------------------------------------------------------ contacts
    async def get_contact(self, contact_id: str, extra_properties: list[str] | None = None) -> dict[str, Any]:
        props = list(dict.fromkeys([*CONTACT_PROPS, *(extra_properties or [])]))
        return await self.request(
            "GET", f"/crm/v3/objects/contacts/{contact_id}", params={"properties": ",".join(props)}
        )

    async def find_contact_by_email(self, email: str) -> dict[str, Any] | None:
        body = {**_eq("email", email), "properties": CONTACT_PROPS, "limit": 1}
        res = await self.request("POST", "/crm/v3/objects/contacts/search", json=body)
        return (res.get("results") or [None])[0]

    # ------------------------------------------------------------------ companies
    async def find_company_by_domain(self, domain: str) -> dict[str, Any] | None:
        body = {**_eq("domain", domain), "properties": COMPANY_PROPS, "limit": 1}
        res = await self.request("POST", "/crm/v3/objects/companies/search", json=body)
        return (res.get("results") or [None])[0]

    async def find_company_by_name(self, name: str) -> dict[str, Any] | None:
        body = {**_eq("name", name), "properties": COMPANY_PROPS, "limit": 1}
        res = await self.request("POST", "/crm/v3/objects/companies/search", json=body)
        return (res.get("results") or [None])[0]

    # ------------------------------------------------------------------ meetings & associations
    async def create_meeting(self, properties: dict[str, str]) -> dict[str, Any]:
        return await self.request("POST", "/crm/v3/objects/meetings", json={"properties": properties})

    async def associated_ids(self, from_type: str, from_id: str, to_type: str) -> list[str]:
        """IDs of `to_type` records associated with one record (v4 API), following paging."""
        ids: list[str] = []
        after: str | None = None
        while True:
            res = await self.request("GET", f"/crm/v4/objects/{from_type}/{from_id}/associations/{to_type}",
                                     params={"limit": 500, **({"after": after} if after else {})})
            ids += [str(r["toObjectId"]) for r in res.get("results") or []]
            after = ((res.get("paging") or {}).get("next") or {}).get("after")
            if not after:
                return ids

    async def associate_default(self, from_type: str, from_id: str, to_type: str, to_id: str) -> Any:
        """Default (unlabelled) association via the v4 API, so no association type IDs are needed."""
        return await self.request(
            "PUT", f"/crm/v4/objects/{from_type}/{from_id}/associations/default/{to_type}/{to_id}"
        )

    # ------------------------------------------------------------------ transactional email
    async def send_transactional_email(
        self,
        email_id: int,
        to: str,
        *,
        from_email: str | None = None,
        reply_to: list[str] | None = None,
        send_id: str | None = None,
        contact_properties: dict[str, str] | None = None,
        custom_properties: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """POST /marketing/v3/transactional/single-email/send. `send_id` makes the send idempotent."""
        message: dict[str, Any] = {"to": to}
        if from_email:
            message["from"] = from_email
        if reply_to:
            message["replyTo"] = reply_to
        if send_id:
            message["sendId"] = send_id
        body: dict[str, Any] = {"emailId": email_id, "message": message}
        if contact_properties:
            body["contactProperties"] = contact_properties
        if custom_properties:
            body["customProperties"] = custom_properties
        return await self.request("POST", "/marketing/v3/transactional/single-email/send", json=body)
