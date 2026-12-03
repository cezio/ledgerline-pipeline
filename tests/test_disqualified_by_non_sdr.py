"""Leads disqualified by someone other than an SDR: NO-GO, status and reason kept."""

import pytest

from ledgerline_pipeline.models import Category, IcpResult, IcpTier, Lead, LeadProfile, MessageCheck, MessageIntent
from ledgerline_pipeline.pipeline import categorize
from ledgerline_pipeline.pipeline.steps.categorize import status_change

SDRS = ["Jules Tan", "1005"]


def profile(status="Disqualified", reason="Too small", owner="Priya Shah", owner_id=None) -> LeadProfile:
    # A message that would otherwise make it an ICP-LEAD.
    check = MessageCheck(intent=MessageIntent.PURCHASE, certainty=0.95, summary="wants a demo")
    lead = Lead(lead_id="L1", email="a@firm.example", company="Firm LLP", status=status, disqualified_reason=reason,
                owner=owner, hubspot_owner_id=owner_id)
    return LeadProfile(lead=lead, icp=IcpResult(tier=IcpTier.MATCH, industry="law_firm"), message_check=check)


def test_disqualified_by_non_sdr_is_no_go_and_keeps_status():
    p = profile()
    c = categorize(p, SDRS)
    assert c.category is Category.NO_GO
    assert (c.status, c.status_reason) == ("Disqualified", "Too small")
    assert c.disqualified_reason == "too small"
    assert "Priya Shah" in c.reasons[0]
    change = status_change(p.lead, c, SDRS)
    assert change.matches_initial is True and not change.status_changed and not change.reason_changed


def test_known_reason_maps_to_pipeline_key():
    assert categorize(profile(reason="Vendor pitch"), SDRS).disqualified_reason == "vendor pitch"
    assert categorize(profile(reason="Spam or test"), SDRS).disqualified_reason == "spam"
    assert categorize(profile(reason=""), SDRS).disqualified_reason == "disqualified"


def test_non_sdr_hubspot_owner_id():
    assert categorize(profile(owner="", owner_id="2001"), SDRS).category is Category.NO_GO


@pytest.mark.parametrize("kw,sdrs", [
    (dict(owner="Jules Tan"), SDRS),          # an SDR disqualified it: the usual rules decide
    (dict(owner="", owner_id="1005"), SDRS),  # SDR by HubSpot owner ID
    (dict(owner=""), SDRS),                   # no owner
    (dict(status="Working"), SDRS),           # not disqualified
    (dict(status="Nurture"), SDRS),
    (dict(), []),                             # no SDR list configured
])
def test_rule_does_not_fire(kw, sdrs):
    assert categorize(profile(**kw), sdrs).category is Category.ICP_LEAD
