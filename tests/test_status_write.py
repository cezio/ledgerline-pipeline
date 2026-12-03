"""The lead status the category implies is written to HubSpot, for SDR-owned leads, when it changes."""

import pytest

from ledgerline_pipeline.integrations import hubspot_props as P
from ledgerline_pipeline.pipeline import LeadPipeline, load_lead

STATUS = "hs_pipeline_stage"
CONTACT = {"email": "jo@acmelegal.example", "firstname": "Jo", "company": "Acme Legal", "jobtitle": "Finance Director",
           "country": "United Kingdom", "numemployees": "50-199"}


@pytest.fixture
def make_pipe(settings, integrations, team):
    def make(**overrides) -> LeadPipeline:
        return LeadPipeline.from_settings(settings.model_copy(update=overrides), integrations, team)

    return make


async def run(pipe, integrations, lead_id):
    lead = await load_lead(integrations.hubspot, lead_id, settings=pipe.processor.settings)
    return await pipe.run(lead)


@pytest.mark.parametrize("contact,status,reason", [
    ({"message": "Our retainer invoices go out late. Demo?"}, "Working", ""),                       # ICP-LEAD
    ({"email": "who@tinyfirm.example", "company": "Tiny Firm Ltd", "numemployees": "1-9",
      "message": "Locked out, reset link never arrives"}, "Working", ""),                              # REVIEW
    ({"email": "who@gmail.example", "company": "Tiny Firm Ltd", "message": "send info please"},
     "Disqualified", "No company information"),                                     # NO-GO: personal email
    ({"email": "who@gmail.example", "company": "", "message": "send info please"},
     "Disqualified", "No company information"),                                     # NO-GO: and no company
    ({"company": "Rank Co", "email": "s@seo.example", "message": "backlinks, 50 links"}, "Disqualified", "Vendor pitch"),
    ({"jobtitle": "MBA candidate", "message": "Demo please"}, "Disqualified", "Student or researcher"),
    ({"email": "anika.moreau@stanhopelegal.example", "company": "Stanhope Legal",
      "message": "Locked out, reset link never arrives"}, "Routed to support", "Existing customer"),   # EX-SUPPORT
    ({"email": "anika.moreau@stanhopelegal.example", "company": "Stanhope Legal",
      "message": "We want to add 5 more seats"}, "Routed to account manager", "Existing customer"),   # EX-SALES
])
async def test_status_written_for_each_category(make_pipe, integrations, fake, contact, status, reason):
    lid = fake.add_inbound_lead({**CONTACT, **contact})
    out = await run(make_pipe(), integrations, lid)
    props = fake.leads[lid]["properties"]
    assert (props[STATUS], props[P.DISQUALIFIED_REASON]) == (status, reason)
    assert props[P.DISQUALIFIED] == ("true" if status == "Disqualified" else "false")
    assert out.result.status_written.startswith("(none) -> " + status)


async def test_status_map_translates_to_hubspot_values(make_pipe, integrations, fake):
    pipe = make_pipe(hubspot_lead_working_status="stage-working-id",
                     hubspot_status_map={"Disqualified": "stage-dq-id"})
    icp = fake.add_inbound_lead({**CONTACT, "message": "Retainer billing demo please"})
    spam = fake.add_inbound_lead({**CONTACT, "message": "backlinks for sale"})
    await run(pipe, integrations, icp)
    await run(pipe, integrations, spam)
    assert fake.leads[icp]["properties"][STATUS] == "stage-working-id"
    assert fake.leads[spam]["properties"][STATUS] == "stage-dq-id"


async def test_current_hubspot_status_is_read_back_and_unchanged_status_not_rewritten(make_pipe, integrations, fake):
    pipe = make_pipe(hubspot_lead_working_status="stage-working-id")
    lid = fake.add_inbound_lead({**CONTACT, "message": "Retainer billing demo please"},
                                {STATUS: "stage-working-id"})
    lead = await load_lead(integrations.hubspot, lid, settings=pipe.processor.settings)
    assert lead.status == "Working"  # translated back from the stage ID
    out = await pipe.run(lead)
    assert out.result.status_written is None and not out.status_change.status_changed


@pytest.mark.parametrize("message", [
    "backlinks for sale",                                   # NO-GO
    "Our retainer invoices go out late. Demo?",             # ICP-LEAD: would reassign + email
])
async def test_non_sdr_lead_is_left_completely_alone(make_pipe, integrations, fake, message):
    pipe = make_pipe(sdr_owners=["Jules Tan", "1005"])
    initial = {P.OWNER: "1001", STATUS: "Nurture"}
    lid = fake.add_inbound_lead({**CONTACT, "message": message}, initial)
    before = dict(fake.leads[lid]["properties"])
    out = await run(pipe, integrations, lid)
    assert fake.leads[lid]["properties"] == before        # no property written at all
    assert not fake.emails_sent and not fake.tickets and not fake.slack_messages and not fake.meetings
    assert out.result.hubspot_properties == {} and out.result.actions == []
    assert any("not an SDR" in s for s in out.result.skipped)
    assert out.categorization.category is not None       # still categorized (CSV / logs)


async def test_sdr_owned_lead_is_written(make_pipe, integrations, fake):
    pipe = make_pipe(sdr_owners=["Jules Tan", "1005"])
    lid = fake.add_inbound_lead({**CONTACT, "message": "backlinks for sale"}, {P.OWNER: "1005", STATUS: "Working"})
    await run(pipe, integrations, lid)
    assert fake.leads[lid]["properties"][STATUS] == "Disqualified"


async def test_nurture_status_is_kept_and_no_invitation_is_sent(make_pipe, integrations, fake):
    pipe = make_pipe(sdr_owners=["Jules Tan", "1005"])
    lid = fake.add_inbound_lead({**CONTACT, "message": "Retainer billing demo please"},
                                {P.OWNER: "1005", STATUS: "Nurture", P.DISQUALIFIED_REASON: "Too small"})
    out = await run(pipe, integrations, lid)
    props = fake.leads[lid]["properties"]
    assert (props[STATUS], props[P.DISQUALIFIED_REASON]) == ("Nurture", "Too small")  # kept
    assert out.status_change.status_protected and out.result.status_written is None
    assert props[P.CATEGORY] == "ICP-LEAD"
    assert not fake.emails_sent  # status isn't Working, so no invitation
    assert any("status stays Nurture (protected status)" in s for s in out.result.skipped)
    assert P.CALL_INVITED not in props


@pytest.mark.parametrize("initial", [None, "Working", "Disqualified"])
async def test_invitation_sent_when_lead_ends_up_working_with_an_ae(make_pipe, integrations, fake, team, initial):
    pipe = make_pipe(sdr_owners=["Jules Tan", "1005"])
    lid = fake.add_inbound_lead({**CONTACT, "message": "Retainer billing demo please"},
                                {P.OWNER: "1005", **({STATUS: initial} if initial else {})})
    await run(pipe, integrations, lid)
    props = fake.leads[lid]["properties"]
    assert props[STATUS] == "Working" and len(fake.emails_sent) == 1
    assert team.account_executive_by_owner(props[P.OWNER]) is not None  # transferred to an AE


async def test_no_invitation_without_a_hubspot_lead_to_transfer(make_pipe, fake, make_lead):
    out = await make_pipe().run(make_lead(message="Retainer billing demo please"))  # e.g. a CSV row
    assert out.categorization.category.value == "ICP-LEAD"
    assert not fake.emails_sent
    assert any("no HubSpot lead to transfer" in s for s in out.result.skipped)
