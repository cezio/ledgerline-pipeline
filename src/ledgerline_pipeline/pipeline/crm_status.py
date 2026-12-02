"""Translate between the pipeline's lead statuses (the vocabulary of sales/leads.csv) and HubSpot's values.

HubSpot may store the status as a pipeline stage, whose value is an internal stage ID rather than a label.
`LEDGERLINE_HUBSPOT_STATUS_MAP` maps each status name to the value HubSpot stores; anything not mapped is
written as-is. Working and Nurture default to `LEDGERLINE_HUBSPOT_LEAD_WORKING_STATUS` /
`..._NURTURE_STATUS`, so the lead-update rule and the follow-up job keep seeing the same values.
"""

from __future__ import annotations

from ..config import Settings

DISQUALIFIED_STATUSES = {"Disqualified", "Duplicate"}


class StatusMap:
    def __init__(self, settings: Settings):
        self.to_hs: dict[str, str] = {
            "Working": settings.hubspot_lead_working_status,
            "Nurture": settings.hubspot_lead_nurture_status,
            **settings.hubspot_status_map,
        }
        self.from_hs: dict[str, str] = {v: k for k, v in self.to_hs.items()}

    def to_hubspot(self, status: str) -> str:
        return self.to_hs.get(status, status)

    def from_hubspot(self, value: str | None) -> str:
        return self.from_hs.get(value or "", value or "")
