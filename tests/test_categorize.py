import pytest

from ledgerline_pipeline.models import (
    Category,
    CustomerMatch,
    IcpResult,
    IcpTier,
    Lead,
    LeadProfile,
    MessageCheck,
    MessageIntent,
)
from ledgerline_pipeline.pipeline import categorize

MATCH = IcpResult(tier=IcpTier.MATCH, industry="law_firm")
NO_MATCH = IcpResult(tier=IcpTier.NO_MATCH, industry="other", failed=["size"])
CUSTOMER = [CustomerMatch(backend="csv", customer_id="C1", matched_on="domain")]


def profile(intent=None, certainty=0.9, *, icp=MATCH, customer=False, plan_change=False, **kw) -> LeadProfile:
    check = None if intent is None else MessageCheck(
        intent=intent, certainty=certainty, is_upgrade_or_plan_change=plan_change, summary="s")
    return LeadProfile(lead=Lead(lead_id="x", email="a@b.example"), icp=icp, message_check=check,
                       customer_matches=CUSTOMER if customer else [], **kw)


@pytest.mark.parametrize("kw,reason", [
    (dict(is_junk=True), "spam"),
    (dict(previous_leads_same_email_recent=1), "duplicate"),
    (dict(is_competition=True), "competition"),
    (dict(intent=MessageIntent.VENDOR_PITCH), "vendor pitch"),
    (dict(intent=MessageIntent.STUDENT_RESEARCH), "student"),
    (dict(intent=MessageIntent.SPAM), "spam"),
])
def test_no_go(kw, reason):
    c = categorize(profile(**kw))
    assert c.category is Category.NO_GO and c.disqualified_reason == reason


def test_low_certainty_vendor_is_not_disqualified():
    assert categorize(profile(MessageIntent.VENDOR_PITCH, 0.5)).category is Category.REVIEW


@pytest.mark.parametrize("intent,certainty,expected", [
    (MessageIntent.SUPPORT, 0.8, Category.EX_SUPPORT),
    (MessageIntent.SUPPORT, 0.5, Category.REVIEW),
    (MessageIntent.PURCHASE, 0.9, Category.EX_SALES),
    (None, 0, Category.EX_SALES),
])
def test_existing_customers(intent, certainty, expected):
    assert categorize(profile(intent, certainty, customer=True, plan_change=True)).category is expected


@pytest.mark.parametrize("kw,expected", [
    (dict(intent=MessageIntent.PURCHASE), Category.ICP_LEAD),
    (dict(), Category.ICP_LEAD),  # no message, ICP match, business contact
    (dict(intent=MessageIntent.PURCHASE, icp=NO_MATCH), Category.NON_ICP_LEAD),
    (dict(intent=MessageIntent.PURCHASE, is_personal_email=True), Category.NO_GO),  # personal email alone is enough
    (dict(intent=MessageIntent.PURCHASE, icp=NO_MATCH, is_no_company=True), Category.NO_GO),  # so is no company
    (dict(intent=MessageIntent.SUPPORT), Category.REVIEW),  # support, but not a customer
    (dict(intent=MessageIntent.UNCLEAR, certainty=0.5), Category.REVIEW),
    (dict(icp=NO_MATCH), Category.REVIEW),  # no message, outside ICP
])
def test_prospects(kw, expected):
    assert categorize(profile(**kw)).category is expected


def test_student_flag_is_no_go_even_with_a_buying_message():
    c = categorize(profile(MessageIntent.PURCHASE, is_student=True))
    assert c.category is Category.NO_GO and c.disqualified_reason == "student"
    assert c.status == "Disqualified" and c.status_reason == "Student or researcher"



@pytest.mark.parametrize("intent,certainty,extra,expected", [
    (MessageIntent.PURCHASE, 0.9, {"customer": True}, Category.EX_SALES),
    (MessageIntent.PURCHASE, 0.9, {}, Category.NO_GO),            # wants to buy, but not a customer
    (MessageIntent.SUPPORT, 0.9, {"customer": True}, Category.EX_SUPPORT),
    (MessageIntent.SUPPORT, 0.9, {}, Category.NO_GO),             # support, but not a customer
    (MessageIntent.PURCHASE, 0.7, {"customer": True}, Category.NO_GO),  # not *over* 0.7
    (MessageIntent.SUPPORT, 0.5, {}, Category.NO_GO),
    (MessageIntent.UNCLEAR, 0.9, {}, Category.NO_GO),
    (None, 0, {}, Category.NO_GO),                                # no message
    # Student and competitor checks run before the duplicate rule, so they give the reason.
    (MessageIntent.PURCHASE, 0.9, {"customer": True, "is_student": True}, Category.NO_GO),
    (MessageIntent.PURCHASE, 0.9, {"customer": True, "is_competition": True}, Category.NO_GO),
])
def test_duplicate_with_clear_purchase_or_support_message_is_routed(intent, certainty, extra, expected):
    c = categorize(profile(intent, certainty, previous_leads_same_email_recent=1, **extra))
    assert c.category is expected
    if expected is Category.NO_GO:
        reason = "student" if extra.get("is_student") else "competition" if extra.get("is_competition") else "duplicate"
        assert c.disqualified_reason == reason
    else:
        assert "repeat submission" in c.reasons[0] and c.disqualified_reason is None



@pytest.mark.parametrize("status,reason,expected_reason", [
    ("Disqualified", "Vendor pitch", "vendor pitch"),
    ("Disqualified", "Suspected competitor", "competition"),
    ("disqualified", "suspected competition", "competition"),     # case and wording variants
])
def test_kept_disqualification_beats_everything(status, reason, expected_reason):
    from ledgerline_pipeline.models import Lead

    # A buying message from an existing customer would otherwise be EX-SALES.
    p = profile(MessageIntent.PURCHASE, 0.95, customer=True)
    p.lead = Lead(lead_id="x", email="a@b.example", status=status, disqualified_reason=reason)
    c = categorize(p)
    assert c.category is Category.NO_GO and c.disqualified_reason == expected_reason
    assert c.reasons[0].endswith(reason)


@pytest.mark.parametrize("status,reason", [
    ("Disqualified", "Too small"),         # other reasons: the pipeline decides as usual
    ("Disqualified", "Student or researcher"),
])
def test_other_initial_values_are_not_kept(status, reason):
    from ledgerline_pipeline.models import Lead

    p = profile(MessageIntent.PURCHASE, 0.95)
    p.lead = Lead(lead_id="x", email="a@b.example", status=status, disqualified_reason=reason)
    assert categorize(p).category is Category.ICP_LEAD



@pytest.mark.parametrize("status", ["Working", "Nurture", "", "Disqualified", "Converted to opportunity"])
@pytest.mark.parametrize("reason", ["Suspected competitor", "suspected competition", " Suspected Competition "])
def test_suspected_competitor_is_no_go_whatever_the_status(status, reason):
    from ledgerline_pipeline.models import Lead

    p = profile(MessageIntent.PURCHASE, 0.95, customer=True)
    p.lead = Lead(lead_id="x", email="a@b.example", status=status, disqualified_reason=reason)
    c = categorize(p)
    assert c.category is Category.NO_GO and c.disqualified_reason == "competition"
    assert c.status == "Disqualified" and c.status_reason == "Suspected competitor"


def test_initial_competitor_reason_wins_over_junk():
    from ledgerline_pipeline.models import Lead

    p = profile(None, is_junk=True)
    p.lead = Lead(lead_id="x", company="Stealth", status="Working", disqualified_reason="Suspected competitor")
    c = categorize(p)
    assert c.category is Category.NO_GO and c.disqualified_reason == "competition"



@pytest.mark.parametrize("status", ["Working", "Nurture", "", "Disqualified", "Unresponsive"])
@pytest.mark.parametrize("reason", ["Vendor pitch", "vendor pitch", " VENDOR PITCH "])
def test_vendor_pitch_is_no_go_whatever_the_status(status, reason):
    from ledgerline_pipeline.models import Lead

    p = profile(MessageIntent.PURCHASE, 0.95, customer=True)
    p.lead = Lead(lead_id="x", email="a@b.example", status=status, disqualified_reason=reason)
    c = categorize(p)
    assert c.category is Category.NO_GO and c.disqualified_reason == "vendor pitch"
    assert c.status == "Disqualified" and c.status_reason == "Vendor pitch"



@pytest.mark.parametrize("status", ["Unresponsive", "unresponsive", " UNRESPONSIVE "])
def test_unresponsive_lead_is_no_go(status):
    from ledgerline_pipeline.models import Lead

    p = profile(MessageIntent.PURCHASE, 0.95, customer=True)  # would otherwise be EX-SALES
    p.lead = Lead(lead_id="x", email="a@b.example", status=status)
    c = categorize(p)
    assert c.category is Category.NO_GO and c.disqualified_reason == "unresponsive"
    assert (c.status, c.status_reason) == ("Unresponsive", "")  # not disqualified


def test_initial_reason_wins_over_unresponsive_status():
    from ledgerline_pipeline.models import Lead

    p = profile(None)
    p.lead = Lead(lead_id="x", status="Unresponsive", disqualified_reason="Vendor pitch")
    assert categorize(p).disqualified_reason == "vendor pitch"


def test_other_statuses_are_not_no_go_by_themselves():
    from ledgerline_pipeline.models import Lead

    for status in ("Working", "Nurture", "Converted to opportunity", ""):
        p = profile(MessageIntent.PURCHASE, 0.95)
        p.lead = Lead(lead_id="x", email="a@b.example", status=status)
        assert categorize(p).category is Category.ICP_LEAD, status


@pytest.mark.parametrize("flags", [
    dict(is_personal_email=True, is_no_company=True),
    dict(is_personal_email=True),
    dict(is_no_company=True),
])
@pytest.mark.parametrize("intent", [None, MessageIntent.PURCHASE, MessageIntent.SUPPORT, MessageIntent.UNCLEAR])
def test_personal_email_or_no_company_is_no_go(intent, flags):
    c = categorize(profile(intent, **flags))
    assert c.category is Category.NO_GO and c.disqualified_reason == "no company"
    assert (c.status, c.status_reason) == ("Disqualified", "No company information")


def test_personal_email_rule_runs_before_existing_customers():
    # Current order: an existing customer flagged with a personal email is NO-GO, not routed. (In practice describe
    # clears is_personal_email when the email has support tickets, and a matched customer is never is_no_company.)
    c = categorize(profile(MessageIntent.SUPPORT, 0.8, customer=True, is_personal_email=True))
    assert c.category is Category.NO_GO and c.disqualified_reason == "no company"


def test_initial_reason_rules_run_before_personal_email_rule():
    from ledgerline_pipeline.models import Lead

    p = profile(MessageIntent.PURCHASE, is_personal_email=True)
    p.lead = Lead(lead_id="x", email="a@b.example", status="Disqualified", disqualified_reason="Vendor pitch")
    assert categorize(p).disqualified_reason == "vendor pitch"
    p.lead = Lead(lead_id="x", email="a@b.example", status="Unresponsive")
    assert categorize(p).disqualified_reason == "unresponsive"
