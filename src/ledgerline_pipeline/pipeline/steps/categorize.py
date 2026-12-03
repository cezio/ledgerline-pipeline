"""Step 2 - categorize: deterministic rules over the described lead. No I/O, easy to test and to tune."""

from __future__ import annotations

from collections.abc import Iterable

from ...models import Categorization, Category, IcpTier, Lead, LeadProfile, MessageIntent, StatusChange

MIN_CERTAINTY = 0.6
"""Below this the message counts as vague."""
NO_GO_CERTAINTY = 0.7
"""Spam / vendor / student / competitor messages are disqualified at or above this certainty."""

DUPLICATE_ROUTE_CERTAINTY = 0.7
"""A duplicate whose message is clearly (above this) a purchase or support enquiry is routed, not disqualified."""

_NO_GO_INTENTS = {
    MessageIntent.SPAM: "spam",
    MessageIntent.VENDOR_PITCH: "vendor pitch",
    MessageIntent.STUDENT_RESEARCH: "student",
    MessageIntent.COMPETITOR: "competition",
}


# A lead the team already marked with one of these reasons is NO-GO, whatever its status and whatever the message
# check says (reps sometimes leave such leads Working).
KEEP_NO_GO_REASONS = {
    "vendor pitch": "vendor pitch",
    "suspected competitor": "competition",
    "suspected competition": "competition",
}


# Initial statuses that make a lead NO-GO (the lead was already worked and went nowhere).
NO_GO_STATUSES = {"unresponsive": "unresponsive"}


def _no_go(reason: str, why: str) -> Categorization:
    return Categorization(category=Category.NO_GO, reasons=[why], disqualified_reason=reason)


def _categorize(p: LeadProfile, sdr_owners: Iterable[str] = ()) -> Categorization:
    m = p.message_check
    intent = m.intent if m else None
    certainty = m.certainty if m else 0.0

    # The team's own earlier decision comes first: it is more reliable than any rule below.
    initial_reason = p.lead.disqualified_reason.strip().lower()
    if initial_reason in KEEP_NO_GO_REASONS:
        return _no_go(KEEP_NO_GO_REASONS[initial_reason], f"marked as {p.lead.disqualified_reason.strip()}")
    if p.lead.status.strip().lower() in NO_GO_STATUSES:
        return _no_go(NO_GO_STATUSES[p.lead.status.strip().lower()], f"initially {p.lead.status.strip()}")

    # ---- NO-GO: duplicate, competition, spam, vendor pitch, student -----------------------------
    if p.is_junk:
        return _no_go("spam", "test or junk submission")
    if p.is_competition:
        return _no_go("competition", "company or message matches a competitor")
    if p.is_student:
        return _no_go("student", "email, company or job title says student, school or university")
    if intent in _NO_GO_INTENTS and certainty >= NO_GO_CERTAINTY:
        return _no_go(_NO_GO_INTENTS[intent], f"message reads as {intent.value} ({certainty:.2f})")
    # Nothing to qualify: a personal mailbox or no company we can identify. Runs before the existing-customer rules, so
    # it applies to customers too (describe never flags an address with support tickets as personal).
    if p.is_personal_email or p.is_no_company:
        return _no_go("no company", "personal email or no company information")
    # Disqualified by someone other than an SDR (an AE or AM who looked at it): their call stands, status and reason
    # are kept as they are.
    sdr_owners = list(sdr_owners)
    if p.lead.status.strip().lower() == "disqualified" and sdr_owners and not owned_by_sdr(p.lead, sdr_owners):
        initial = p.lead.disqualified_reason.strip()
        owner = p.lead.owner.strip() or p.lead.hubspot_owner_id or "a non-SDR owner"
        return Categorization(
            category=Category.NO_GO, status=p.lead.status.strip(), status_reason=initial,
            disqualified_reason=_REASON_KEY.get(initial.lower(), initial.lower() or "disqualified"),
            reasons=[f"disqualified by {owner}, who is not an SDR"],
        )
    # A duplicate that's really a prospect chasing us: their earlier lead looked like a buyer, and they say they're
    # writing again because nobody replied. A person should look at it; meanwhile it goes to Nurture.
    if (p.lead.status.strip().lower() == "duplicate"
            and p.previous_lead_category in (Category.ICP_LEAD.value, Category.NON_ICP_LEAD.value)
            and m is not None and m.is_repeat_no_reply):
        return Categorization(
            category=Category.REVIEW, status="Nurture", status_reason="", carries_category=p.previous_lead_category,
            reasons=[f"repeat submission after no reply; earlier lead {p.previous_lead_id} was {p.previous_lead_category}"],
        )
    # Marked Duplicate, but the message clearly wants to buy: a person should look at it; meanwhile it goes to Nurture.
    # Existing customers are left to the duplicate rule below (EX-SALES). Students and competitors were NO-GO above.
    if (p.lead.status.strip().lower() == "duplicate" and m is not None and intent is MessageIntent.PURCHASE
            and certainty > DUPLICATE_ROUTE_CERTAINTY
            and not (p.is_existing_customer or p.is_competition or p.is_student)):
        return Categorization(category=Category.REVIEW, status="Nurture", status_reason="",
                              reasons=[f"marked Duplicate, but the message wants to buy ({certainty:.2f})"])
    if p.is_duplicate:
        repeat = f"{p.previous_leads_same_email_recent} earlier lead(s) from the same email recently"
        # An existing customer writing again with a clear purchase or support question is chasing an answer: route
        # it. Everyone else's repeat submission stays NO-GO, and so do students and competitors.
        if certainty > DUPLICATE_ROUTE_CERTAINTY and not (p.is_competition or p.is_student):
            if intent is MessageIntent.SUPPORT and p.is_existing_customer:
                return Categorization(category=Category.EX_SUPPORT,
                                      reasons=[f"repeat submission ({repeat}) with a support request ({certainty:.2f})"])
            if intent is MessageIntent.PURCHASE and p.is_existing_customer:
                return Categorization(category=Category.EX_SALES,
                                      reasons=[f"repeat submission ({repeat}) that wants to buy ({certainty:.2f})"])
        return _no_go("duplicate", repeat)


    # ---- existing customers ---------------------------------------------------------------------
    if p.is_existing_customer:
        where = p.existing_customer_id
        if intent is MessageIntent.SUPPORT:
            if certainty >= MIN_CERTAINTY:
                return Categorization(category=Category.EX_SUPPORT,
                                      reasons=[f"existing customer ({where}) with a support request"])
            return Categorization(category=Category.REVIEW,
                                  reasons=[f"existing customer ({where}); may be a support request ({certainty:.2f})"])
        reason = "asks about plan, seats or features" if m and m.is_upgrade_or_plan_change else "sales enquiry"
        return Categorization(category=Category.EX_SALES, reasons=[f"existing customer ({where}), {reason}"])

    # ---- prospects ------------------------------------------------------------------------------

    if intent is MessageIntent.SUPPORT:
        return Categorization(category=Category.REVIEW,
                              reasons=["reads like a support request but no existing customer was found"])
    if m is not None and (intent is MessageIntent.UNCLEAR or certainty < MIN_CERTAINTY):
        return Categorization(category=Category.REVIEW, reasons=[f"message is vague ({intent.value}, {certainty:.2f})"])

    wants_to_buy = intent is MessageIntent.PURCHASE
    business_contact = not p.is_personal_email and not p.is_no_company

    if p.icp.tier is IcpTier.MATCH and business_contact and (wants_to_buy or m is None):
        return Categorization(category=Category.ICP_LEAD, reasons=["matches the ideal customer profile"])
    if business_contact and wants_to_buy:
        gaps = ", ".join(p.icp.failed + [f"{u} unknown" for u in p.icp.unknown]) or "n/a"
        return Categorization(category=Category.NON_ICP_LEAD,
                              reasons=[f"valid company that wants to buy, outside the ICP ({gaps})"])

    why = []
    if m is None:
        why.append("no message")
    return Categorization(category=Category.REVIEW,
                          reasons=[f"not disqualified, but not clearly a buyer ({', '.join(why) or 'mixed signals'})"])


# ------------------------------------------------------------------------------------------ CRM status
# Statuses added for existing customers who used the sales form (they don't exist in the historical data).
ROUTED_TO_ACCOUNT_MANAGER = "Routed to account manager"
ROUTED_TO_SUPPORT = "Routed to support"

# What each category means for the lead's CRM status, in the vocabulary of sales/leads.csv.
CATEGORY_STATUS: dict[Category, tuple[str, str] | None] = {  # None would mean "leave the status as it is"
    Category.ICP_LEAD: ("Working", ""),
    Category.NON_ICP_LEAD: ("Working", ""),
    Category.REVIEW: ("Working", ""),  # a person reviews it: open, not disqualified
    Category.EX_SALES: (ROUTED_TO_ACCOUNT_MANAGER, "Existing customer"),
    Category.EX_SUPPORT: (ROUTED_TO_SUPPORT, "Existing customer"),
}
NO_GO_STATUS: dict[str, tuple[str, str]] = {
    "duplicate": ("Duplicate", "Repeat submission"),
    "spam": ("Disqualified", "Spam or test"),
    "vendor pitch": ("Disqualified", "Vendor pitch"),
    "student": ("Disqualified", "Student or researcher"),
    "competition": ("Disqualified", "Suspected competitor"),
    "no company": ("Disqualified", "No company information"),
    # Not a disqualification: the lead keeps its Unresponsive status (which is also a protected status).
    "unresponsive": ("Unresponsive", ""),
}


# HubSpot reason -> the pipeline's own reason key, e.g. "Vendor pitch" -> "vendor pitch".
_REASON_KEY = {reason.lower(): key for key, (_, reason) in NO_GO_STATUS.items() if reason}


def categorize(p: LeadProfile, sdr_owners: Iterable[str] = ()) -> Categorization:
    """Categorize a described lead. `sdr_owners` enables the rule for leads disqualified by a non-SDR owner."""
    c = _categorize(p, sdr_owners)
    if c.status is not None:  # a rule chose the status itself
        return c
    implied = NO_GO_STATUS[c.disqualified_reason or "spam"] if c.category is Category.NO_GO else CATEGORY_STATUS[c.category]
    if implied:
        c.status, c.status_reason = implied
    return c


# Statuses a lead set to Working can later move to on its own; the category still agrees with them.
LATER_WORKING_STATUSES = {"Working", "Unresponsive", "Converted to opportunity"}


def owned_by_sdr(lead: Lead, sdr_owners: Iterable[str]) -> bool:
    """True if the pipeline may re-status this lead: owner is an SDR, there is no owner yet, or no SDR list is set.

    `sdr_owners` may mix owner names (the `owner` column) and HubSpot owner IDs; the lead matches on either.
    """
    sdrs = {str(s).strip().lower() for s in sdr_owners if str(s).strip()}
    owners = {o.strip().lower() for o in (lead.owner, lead.hubspot_owner_id or "") if o and o.strip()}
    return not sdrs or not owners or bool(owners & sdrs)


def status_change(
    lead: Lead, c: Categorization, sdr_owners: Iterable[str] = (), protected_statuses: Iterable[str] = ()
) -> StatusChange:
    """Compare the lead's status before the pipeline with the one its category implies.

    A category mapped to None in CATEGORY_STATUS implies no status and never counts as a change. The status and
    reason are kept when the lead's owner is not an SDR (`status_locked`) or the initial status is protected, e.g.
    Nurture (`status_protected`); `matches_initial` still says whether the category agrees with them.
    """
    initial_status, initial_reason = lead.status.strip(), lead.disqualified_reason.strip()
    implied_status = c.status if c.status is not None else initial_status
    implied_reason = c.status_reason if c.status_reason is not None else initial_reason
    if c.status is None:
        matches = None
    else:
        same_status = implied_status == initial_status or (
            implied_status == "Working" and initial_status in LATER_WORKING_STATUSES)
        matches = same_status and implied_reason == initial_reason
    locked = not owned_by_sdr(lead, sdr_owners)
    protected = not locked and initial_status.lower() in {s.strip().lower() for s in protected_statuses}
    keep = locked or protected
    new_status, new_reason = (initial_status, initial_reason) if keep else (implied_status, implied_reason)
    return StatusChange(
        status_locked=locked,
        status_protected=protected,
        matches_initial=matches,
        initial_status=initial_status,
        initial_disqualification_reason=initial_reason,
        new_status=new_status,
        new_disqualification_reason=new_reason,
        status_changed=new_status != initial_status,
        reason_changed=new_reason != initial_reason,
    )
