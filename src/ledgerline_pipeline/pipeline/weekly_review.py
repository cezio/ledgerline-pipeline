"""Weekly review sample of NO-GO leads: a person checks that the disqualifications were right.

`ledgerline weekly-review` picks at most `weekly_review_size` (15) leads that were created in the last
`weekly_review_days` (7) days, are NO-GO (categorized NO-GO by the pipeline, or disqualified in HubSpot), and
haven't been in a weekly sample yet (`ledgerline_weekly_review` is empty or false).

Leads most likely to be wrongly disqualified come first, in this order, at most `weekly_review_per_group` (3)
from each group; a lead counts in the first group it matches:

1. too_small        disqualified as "Too small"
2. billing_match    matched a Stripe or QuickBooks customer
3. buying_language  the message mentions seats, pricing, a quote, a new office, an upgrade ...
4. low_certainty    the message was read with low certainty (below `weekly_review_low_certainty`)
5. random           the remaining slots: a random sample of the other NO-GO leads

The random choices are seeded by the ISO week, so re-running in the same week gives the same sample.
With `execute=True`, every selected lead gets `ledgerline_weekly_review = true`, which also keeps it out of
next week's sample. The reviewer records the verdict in `ledgerline_reviewer_agreed`.
"""

from __future__ import annotations

import csv
import logging
import random
import re
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from pydantic import BaseModel

from ..config import Settings
from ..integrations import Integrations
from ..integrations import hubspot_props as P
from ..logging_setup import log_event
from .crm_status import DISQUALIFIED_STATUSES, StatusMap
from .hubspot_intake import load_lead

log = logging.getLogger(__name__)

GROUPS = ("too_small", "billing_match", "buying_language", "low_certainty")
RANDOM = "random"

BUYING_LANGUAGE = re.compile(
    r"\bseats?\b|\bpric(e|es|ing)\b|\bquote\b|\bnew office\b|\b(second|another|new) (office|location|entity)\b|"
    r"\bupgrade\b|\b(more|extra|additional) (users|licen[cs]es|people)\b|\bplan\b|\btier\b|\bbudget\b|\bdemo\b",
    re.I,
)


class ReviewItem(BaseModel):
    group: str = ""
    hubspot_lead_id: str
    created_at: str = ""
    email: str = ""
    first_name: str = ""
    last_name: str = ""
    company: str = ""
    status: str = ""
    disqualified_reason: str = ""
    category: str = ""
    category_reasons: str = ""
    message_intent: str = ""
    message_certainty: float | None = None
    existing_customer_id: str = ""
    stripe_customer_id: str = ""
    quickbooks_customer_id: str = ""
    message: str = ""
    marked: bool = False
    """True once `ledgerline_weekly_review` was set on the lead."""


def classify_group(item: ReviewItem, low_certainty: float) -> str:
    if item.disqualified_reason.strip().lower() == "too small":
        return "too_small"
    if item.stripe_customer_id or item.quickbooks_customer_id:
        return "billing_match"
    if item.message and BUYING_LANGUAGE.search(item.message):
        return "buying_language"
    if item.message_certainty is not None and item.message_certainty < low_certainty:
        return "low_certainty"
    return RANDOM


def select(items: list[ReviewItem], size: int, per_group: int, rng: random.Random) -> list[ReviewItem]:
    """Up to `per_group` from each priority group, in order, then a random fill from what's left."""
    pool = sorted(items, key=lambda i: i.hubspot_lead_id)  # stable input for the seeded RNG
    chosen: list[ReviewItem] = []
    for group in GROUPS:
        members = [i for i in pool if i.group == group]
        take = min(per_group, len(members), size - len(chosen))
        chosen += rng.sample(members, take) if take > 0 else []
    picked = {i.hubspot_lead_id for i in chosen}
    rest = [i for i in pool if i.hubspot_lead_id not in picked]
    take = min(size - len(chosen), len(rest))
    for i in rng.sample(rest, take) if take > 0 else []:
        chosen.append(i.model_copy(update={"group": RANDOM}))  # "random" here: the leftovers' own group is not why
    return chosen


class WeeklyReviewSampler:
    def __init__(self, settings: Settings, integrations: Integrations):
        self.settings = settings
        self.hubspot = integrations.hubspot
        self.status_map = StatusMap(settings)

    async def _candidates(self, since: datetime, until: datetime) -> list[dict]:
        """Leads created in [since, until) with weekly review empty or false (two searches: HubSpot ORs need groups)."""
        created_from = {"propertyName": "hs_createdate", "operator": "GTE", "value": str(int(since.timestamp() * 1000))}
        created_to = {"propertyName": "hs_createdate", "operator": "LT", "value": str(int(until.timestamp() * 1000))}
        props = [self.settings.hubspot_lead_status_property, self.settings.hubspot_lead_reason_property, "hs_createdate",
                 *P.ALL]
        found: dict[str, dict] = {}
        for review_filter in ({"propertyName": P.WEEKLY_REVIEW, "operator": "NOT_HAS_PROPERTY"},
                              {"propertyName": P.WEEKLY_REVIEW, "operator": "EQ", "value": "false"}):
            for lead in await self.hubspot.search_leads([created_from, created_to, review_filter], properties=props):
                found[str(lead["id"])] = lead
        return list(found.values())

    def _is_no_go(self, props: dict) -> bool:
        status = self.status_map.from_hubspot(props.get(self.settings.hubspot_lead_status_property))
        return (props.get(P.CATEGORY) == "NO-GO LEAD" or props.get(P.DISQUALIFIED) == "true"
                or status in DISQUALIFIED_STATUSES)

    async def _item(self, raw: dict) -> ReviewItem:
        props = {k: v for k, v in (raw.get("properties") or {}).items() if v is not None}
        lead = await load_lead(self.hubspot, str(raw["id"]), settings=self.settings)  # adds the contact's details
        certainty = props.get(P.MESSAGE_CERTAINTY)
        return ReviewItem(
            hubspot_lead_id=str(raw["id"]),
            created_at=str(props.get("hs_createdate") or ""),
            email=lead.email, first_name=lead.first_name, last_name=lead.last_name, company=lead.company,
            status=lead.status, disqualified_reason=lead.disqualified_reason,
            category=props.get(P.CATEGORY, ""), category_reasons=props.get(P.CATEGORY_REASONS, ""),
            message_intent=props.get(P.MESSAGE_INTENT, ""),
            message_certainty=float(certainty) if certainty not in (None, "") else None,
            existing_customer_id=props.get(P.EXISTING_CUSTOMER_ID, ""),
            stripe_customer_id=props.get(P.STRIPE_CUSTOMER_ID, ""),
            quickbooks_customer_id=props.get(P.QUICKBOOKS_CUSTOMER_ID, ""),
            message=lead.message,
        )

    def window(self, on: date | None = None, now: datetime | None = None) -> tuple[datetime, datetime]:
        """The creation-date window: the `weekly_review_days` days ending with `on` (the whole day, UTC), or the
        rolling window ending now when no date is given."""
        end_of_day = datetime.combine(on + timedelta(days=1), time(0), UTC) if on is not None else None
        until = end_of_day or now or datetime.now(UTC)
        return until - timedelta(days=self.settings.weekly_review_days), until

    async def run(self, on: date | None = None, *, execute: bool = False, seed: str | None = None,
                  now: datetime | None = None) -> list[ReviewItem]:
        """`on`: review the week ending with this date (e.g. last Sunday). Default: the last 7 days up to now."""
        s = self.settings
        since, until = self.window(on, now)
        raws = [r for r in await self._candidates(since, until)
                if self._is_no_go({k: v for k, v in (r.get("properties") or {}).items() if v is not None})]
        items = [await self._item(r) for r in raws]
        for i in items:
            i.group = classify_group(i, s.weekly_review_low_certainty)
        year, week, _ = (until - timedelta(microseconds=1)).isocalendar()
        seed = seed or f"{year}-W{week:02d}"
        chosen = select(items, s.weekly_review_size, s.weekly_review_per_group, random.Random(seed))

        for item in chosen:
            if execute:
                try:
                    await self.hubspot.update_lead(item.hubspot_lead_id, {P.WEEKLY_REVIEW: "true"})
                    item.marked = True
                except Exception as e:  # noqa: BLE001 - keep marking the others
                    log_event(log, "weekly_review.mark_failed", logging.WARNING,
                              hubspot_lead_id=item.hubspot_lead_id, error=str(e)[:200])
            log_event(log, "weekly_review.selected", hubspot_lead_id=item.hubspot_lead_id, group=item.group,
                      category=item.category or None, reason=item.disqualified_reason or None, marked=item.marked)
        groups = {g: sum(i.group == g for i in chosen) for g in (*GROUPS, RANDOM)}
        log_event(log, "weekly_review.done", window_from=since.isoformat(), window_to=until.isoformat(),
                  candidates=len(items), selected=len(chosen), execute=execute, seed=seed,
                  **{k: v for k, v in groups.items() if v})
        return chosen


CSV_COLUMNS = [
    "group", "hubspot_lead_id", "created_at", "first_name", "last_name", "email", "company", "status",
    "disqualified_reason", "category", "category_reasons", "message_intent", "message_certainty",
    "existing_customer_id", "stripe_customer_id", "quickbooks_customer_id", "message", "marked",
    "reviewer_agreed",
]


def write_weekly_review_csv(path: Path, items: list[ReviewItem]) -> int:
    """`reviewer_agreed` is left empty for the reviewer; the verdict goes into HubSpot's reviewer-agreed flag."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for i in items:
            row = i.model_dump()
            row["message_certainty"] = "" if i.message_certainty is None else f"{i.message_certainty:.2f}"
            row["marked"] = "true" if i.marked else "false"
            w.writerow({c: row.get(c, "") for c in CSV_COLUMNS})
    return len(items)
