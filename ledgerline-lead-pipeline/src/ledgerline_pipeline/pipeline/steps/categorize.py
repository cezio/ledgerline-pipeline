"""Step 2 - categorize: deterministic rules over the described lead. No I/O, easy to test and to tune."""

from __future__ import annotations

from ...models import Categorization, Category, IcpTier, LeadProfile, MessageIntent

MIN_CERTAINTY = 0.6
"""Below this the message counts as vague."""
NO_GO_CERTAINTY = 0.7
"""Spam / vendor / student / competitor messages are disqualified at or above this certainty."""

_NO_GO_INTENTS = {
    MessageIntent.SPAM: "spam",
    MessageIntent.VENDOR_PITCH: "vendor pitch",
    MessageIntent.STUDENT_RESEARCH: "student",
    MessageIntent.COMPETITOR: "competition",
}


def _no_go(reason: str, why: str) -> Categorization:
    return Categorization(category=Category.NO_GO, reasons=[why], disqualified_reason=reason)


def categorize(p: LeadProfile) -> Categorization:
    m = p.message_check
    intent = m.intent if m else None
    certainty = m.certainty if m else 0.0

    # ---- NO-GO: duplicate, competition, spam, vendor pitch, student -----------------------------
    if p.is_junk:
        return _no_go("spam", "test or junk submission")
    if p.is_duplicate:
        return _no_go("duplicate", f"{p.previous_leads_same_email_recent} earlier lead(s) from the same email recently")
    if p.is_competition:
        return _no_go("competition", "company or message matches a competitor")
    if intent in _NO_GO_INTENTS and certainty >= NO_GO_CERTAINTY:
        return _no_go(_NO_GO_INTENTS[intent], f"message reads as {intent.value} ({certainty:.2f})")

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
    if p.is_personal_email:
        why.append("personal email")
    if p.is_no_company:
        why.append("no company information")
    if m is None:
        why.append("no message")
    return Categorization(category=Category.REVIEW,
                          reasons=[f"not disqualified, but not clearly a buyer ({', '.join(why) or 'mixed signals'})"])
