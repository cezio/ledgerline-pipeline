"""The call_invitation outcome column: does processing the lead send (or would it send) the call invitation email."""

import io

import pytest

from ledgerline_pipeline.integrations import hubspot_props as P
from ledgerline_pipeline.pipeline import LeadPipeline, load_lead
from ledgerline_pipeline.pipeline.ingest import outcome_row, write_outcomes

STATUS = "hs_pipeline_stage"
CONTACT = {"email": "jo@acmelegal.example", "firstname": "Jo", "company": "Acme Legal", "jobtitle": "Finance Director",
           "country": "United Kingdom", "numemployees": "50-199"}
ICP_MESSAGE = "Our retainer invoices go out late. Demo?"


@pytest.fixture
def make_pipe(settings, integrations, team):
    def make(**overrides) -> LeadPipeline:
        return LeadPipeline.from_settings(settings.model_copy(update=overrides), integrations, team)

    return make


async def run_hubspot(pipe, integrations, lead_id, execute=True):
    lead = await load_lead(integrations.hubspot, lead_id, settings=pipe.processor.settings)
    return await pipe.run(lead, execute=execute)


async def test_dry_run_csv_icp_lead_would_be_invited(make_pipe, make_lead, fake):
    out = await make_pipe().run(make_lead(message=ICP_MESSAGE), execute=False)
    assert out.categorization.category.value == "ICP-LEAD"
    assert out.call_invitation is True and out.call_invitation_reason.startswith("from ")
    row = outcome_row(out)
    assert row["call_invitation"] == "true" and row["call_invitation_reason"] == out.call_invitation_reason
    assert not fake.emails_sent


@pytest.mark.parametrize("kw,why", [
    (dict(message="backlinks for your site, 50 links", company="Rank Co", email="s@seo.example"), "not ICP-LEAD"),
    (dict(message=ICP_MESSAGE, status="Nurture"), "status stays Nurture (protected status), not Working"),
    (dict(message=ICP_MESSAGE, owner="Priya Shah"), "owner is not an SDR"),
])
async def test_dry_run_not_invited(make_pipe, make_lead, kw, why):
    out = await make_pipe(sdr_owners=["Jules Tan"]).run(make_lead(**kw), execute=False)
    assert out.call_invitation is False and why in out.call_invitation_reason


async def test_executed_hubspot_lead_reports_the_sent_invitation(make_pipe, integrations, fake):
    lid = fake.add_inbound_lead({**CONTACT, "message": ICP_MESSAGE})
    out = await run_hubspot(make_pipe(), integrations, lid)
    assert len(fake.emails_sent) == 1
    assert out.call_invitation is True and out.call_invitation_reason.startswith("sent from ")


async def test_executed_already_invited_is_false(make_pipe, integrations, fake):
    lid = fake.add_inbound_lead({**CONTACT, "message": ICP_MESSAGE}, {P.CALL_INVITED: "true"})
    out = await run_hubspot(make_pipe(), integrations, lid)
    assert not fake.emails_sent
    assert out.call_invitation is False and out.call_invitation_reason == "invitation already sent earlier"


async def test_executed_csv_lead_without_hubspot_id_is_false(make_pipe, make_lead, fake):
    out = await make_pipe().run(make_lead(message=ICP_MESSAGE))
    assert not fake.emails_sent
    assert out.call_invitation is False and "no HubSpot lead" in out.call_invitation_reason


async def test_outcomes_csv_has_the_columns(make_pipe, make_lead):
    out = await make_pipe().run(make_lead(message=ICP_MESSAGE), execute=False)
    f = io.StringIO()
    write_outcomes(f, [out])
    header = f.getvalue().splitlines()[0].split(",")
    assert "call_invitation" in header and "call_invitation_reason" in header
