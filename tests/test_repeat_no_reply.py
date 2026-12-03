"""Duplicate leads that are really a prospect chasing a reply: REVIEW, status Nurture."""

import pytest

from ledgerline_pipeline.models import Category, IcpResult, IcpTier, Lead, LeadProfile, MessageCheck, MessageIntent
from ledgerline_pipeline.pipeline import categorize, read_leads_csv
from ledgerline_pipeline.pipeline.heuristics import heuristic_check


def profile(status="Duplicate", previous="ICP-LEAD", repeat=True, message=True) -> LeadProfile:
    # Unclear intent, so the "duplicate that wants to buy" rule stays out of these tests.
    check = MessageCheck(intent=MessageIntent.UNCLEAR, certainty=0.5, is_repeat_no_reply=repeat, summary="s") \
        if message else None
    return LeadProfile(lead=Lead(lead_id="L2", email="a@b.example", status=status, disqualified_reason="Repeat submission"),
                       icp=IcpResult(tier=IcpTier.MATCH, industry="law_firm"), message_check=check,
                       previous_lead_id="L1", previous_lead_category=previous, previous_leads_same_email_recent=1)


@pytest.mark.parametrize("previous", ["ICP-LEAD", "NON-ICP LEAD"])
def test_repeat_after_no_reply_is_review_with_nurture(previous):
    c = categorize(profile(previous=previous))
    assert c.category is Category.REVIEW
    assert (c.status, c.status_reason) == ("Nurture", "")
    assert "earlier lead L1" in c.reasons[0]


@pytest.mark.parametrize("kw", [
    dict(status="Working"),            # only leads marked Duplicate
    dict(previous="NO-GO LEAD"),       # earlier lead wasn't a buyer
    dict(previous="REVIEW"),
    dict(previous=None),               # earlier lead not categorized in this run
    dict(repeat=False),                # message doesn't say "trying again, nobody replied"
    dict(message=False),
])
def test_rule_does_not_fire(kw):
    c = categorize(profile(**kw))
    assert not (c.category is Category.REVIEW and c.status == "Nurture")


@pytest.mark.parametrize("message,expected", [
    ("Second time filling this out. Still need a demo for our 12-person practice.", True),
    ("2nd attempt. Agency, 8 people.", True),
    ("Resubmitting. We're evaluating three billing tools this month.", True),
    ("Sending this again bc no one followed up. Happy with a short call", True),
    ("Not sure if my earlier request landed in a spam folder on your end.", True),
    ("Tried this already on Monday. Is anyone actually reading these?", True),
    ("We bill by retainer and want a demo.", False),
    ("Following the merger we have two billing processes.", False),
])
def test_repeat_no_reply_heuristic(message, expected):
    assert heuristic_check(message).is_repeat_no_reply is expected


async def test_last_same_email_lead_is_found(pipeline, make_lead):
    p = await pipeline.describer.describe(make_lead(email="repeat@somefirm.example", company="Some Firm"))
    assert p.previous_lead_id == "L3"  # from the miniature leads.csv in conftest


async def test_batch_categorizes_oldest_first_so_repeats_see_their_earlier_lead(pipeline, tmp_path):
    src = tmp_path / "leads.csv"
    # The duplicate comes first in the file, but is newer: ordering is by created_at, not file order.
    src.write_text(
        "lead_id,created_at,email,company,job_title,country,company_size_reported,message,status,disqualified_reason\n"
        "N2,2026-11-05 09:00,jo@acmelegal.example,Acme Legal,Finance Director,United Kingdom,50-199,"
        "\"Second time filling this out, nobody got back to me. Still want a demo.\",Duplicate,Repeat submission\n"
        "N1,2026-11-03 09:00,jo@acmelegal.example,Acme Legal,Finance Director,United Kingdom,50-199,"
        "\"We bill by retainer and want a demo.\",Working,\n"
    )
    out = await pipeline.run_many(list(read_leads_csv(src)))
    by_id = {o.profile.lead.lead_id: o for o in out}
    assert [o.profile.lead.lead_id for o in out] == ["N2", "N1"]  # input order kept
    assert by_id["N1"].categorization.category is Category.ICP_LEAD
    n2 = by_id["N2"]
    assert n2.profile.previous_lead_id == "N1" and n2.profile.previous_lead_category == "ICP-LEAD"
    assert n2.categorization.category is Category.REVIEW
    assert (n2.status_change.new_status, n2.status_change.status_changed) == ("Nurture", True)


async def test_third_attempt_is_treated_like_the_second(pipeline, tmp_path):
    src = tmp_path / "leads.csv"
    head = "lead_id,created_at,email,company,job_title,country,company_size_reported,message,status,disqualified_reason\n"
    row = "{id},2026-11-0{d} 09:00,sam@northgatearchitects.example,Northgate Architects,COO,Canada,200-499,\"{msg}\",{st},{r}\n"
    dup, rep = "Duplicate", "Repeat submission"
    src.write_text(head
        + row.format(id="A1", d=2, msg="We bill by milestone and want a demo.", st="Working", r="")
        + row.format(id="A2", d=4, msg="Second time filling this out, nobody got back to me.", st=dup, r=rep)
        + row.format(id="A3", d=6, msg="Third attempt. No one followed up.", st=dup, r=rep))
    out = {o.profile.lead.lead_id: o for o in await pipeline.run_many(list(read_leads_csv(src)))}
    for lid in ("A2", "A3"):
        assert out[lid].categorization.category is Category.REVIEW and out[lid].status_change.new_status == "Nurture", lid
    assert out["A3"].profile.previous_lead_id == "A2" and out["A3"].profile.previous_lead_category == "ICP-LEAD"


def buying_duplicate(certainty=0.9, intent=MessageIntent.PURCHASE, status="Duplicate", **kw) -> LeadProfile:
    check = MessageCheck(intent=intent, certainty=certainty, summary="s")
    return LeadProfile(lead=Lead(lead_id="L2", email="a@b.example", status=status, disqualified_reason="Repeat submission"),
                       icp=IcpResult(tier=IcpTier.MATCH, industry="law_firm"), message_check=check,
                       previous_leads_same_email_recent=1, **kw)


def test_duplicate_that_wants_to_buy_is_review_with_nurture():
    c = categorize(buying_duplicate())
    assert c.category is Category.REVIEW and (c.status, c.status_reason) == ("Nurture", "")
    assert "wants to buy" in c.reasons[0]


@pytest.mark.parametrize("kw", [
    dict(certainty=0.7),                       # must be above 0.7
    dict(intent=MessageIntent.SUPPORT),
    dict(intent=MessageIntent.UNCLEAR),
    dict(is_student=True),
    dict(is_competition=True),
])
def test_duplicate_buy_rule_does_not_fire(kw):
    c = categorize(buying_duplicate(**kw))
    assert not (c.category is Category.REVIEW and c.status == "Nurture")


def test_duplicate_buy_rule_not_for_working_leads():
    assert categorize(buying_duplicate(status="Working")).category is Category.NO_GO  # the usual duplicate rule
