import pytest

from ledgerline_pipeline.integrations import hubspot_props as P
from ledgerline_pipeline.models import Category


def hubspot_lead(fake, **contact) -> str:
    base = {"email": "jo@acmelegal.example", "firstname": "Jo", "company": "Acme Legal", "jobtitle": "Finance Director",
            "country": "United Kingdom", "numemployees": "50-199"}
    return fake.add_inbound_lead({**base, **contact})


async def run(pipeline, integrations, lead_id):
    from ledgerline_pipeline.pipeline import load_lead

    return await pipeline.run(await load_lead(integrations.hubspot, lead_id))


async def test_icp_lead_gets_invitation_from_smb_ae_once(pipeline, integrations, fake):
    lid = hubspot_lead(fake, message="Our retainer invoices go out late. Can we book a demo?")
    out = await run(pipeline, integrations, lid)
    assert out.categorization.category is Category.ICP_LEAD
    (email,) = fake.emails_sent
    assert email["message"]["to"] == "jo@acmelegal.example"
    ae = email["customProperties"]["sender_name"]
    assert ae in {"Nick Ferraro", "Leila Haddad"}  # 60 staff -> under 200
    assert email["customProperties"]["calendar_link"].startswith("https://meetings.hubspot.com/")
    props = fake.leads[lid]["properties"]
    assert props[P.CALL_INVITED] == "true" and props[P.INVITATION_EMAILS_SENT] == "1"
    assert props[P.ICP_MATCH] == "true" and props[P.CATEGORY] == "ICP-LEAD" and props[P.BOOKING_URL]
    assert fake.slack_messages[0]["channel"] == "#inbound-leads"

    again = await run(pipeline, integrations, lid)
    assert len(fake.emails_sent) == 1  # not sent twice
    assert "already sent" in again.result.skipped[0]


async def test_large_company_goes_to_mid_market_ae(pipeline, integrations, fake):
    lid = hubspot_lead(fake, email="cfo@northgatearchitects.example", company="Northgate Architects",
                       country="Canada", message="We bill by milestone and need a better tool. Demo?")
    await run(pipeline, integrations, lid)
    assert fake.emails_sent[0]["customProperties"]["sender_name"] in {"Owen Castellano", "Grace Mbeki"}


async def test_existing_customer_support_creates_zendesk_ticket(pipeline, integrations, fake, team):
    lid = hubspot_lead(fake, email="anika.moreau@stanhopelegal.example", company="Stanhope Legal",
                       message="Locked out, the reset link never arrives")
    out = await run(pipeline, integrations, lid)
    assert out.categorization.category is Category.EX_SUPPORT
    (ticket,) = fake.tickets
    assert ticket["requester"]["email"] == "anika.moreau@stanhopelegal.example"
    props = fake.leads[lid]["properties"]
    assert props[P.ZENDESK_TICKET_ID] == str(ticket["id"])
    assert props[P.STRIPE_CUSTOMER_ID] == "cus_C1051" and props[P.QUICKBOOKS_CUSTOMER_ID] == "1051"
    assert props[P.OWNER] == "2003"  # the customer's own account manager, Maria Yardley
    assert props["hs_pipeline_stage"] == "Routed to support" and props[P.DISQUALIFIED] == "false"
    assert not fake.emails_sent


async def test_existing_customer_sales_goes_to_account_manager(pipeline, integrations, fake):
    lid = hubspot_lead(fake, email="anika.moreau@stanhopelegal.example", company="Stanhope Legal",
                       message="We want to add 5 more seats and the reporting add-on")
    out = await run(pipeline, integrations, lid)
    assert out.categorization.category is Category.EX_SALES
    props = fake.leads[lid]["properties"]
    assert props[P.OWNER] == "2000"  # the configured EX-SALES account manager (default: Daniel Banerjee)
    assert props["hs_pipeline_stage"] == "Routed to account manager"
    assert "Daniel Banerjee" in fake.slack_messages[0]["text"]
    assert "Maria Yardley" in fake.slack_messages[0]["text"]  # the customer's own AM is mentioned


async def test_non_icp_and_review_flags(pipeline, integrations, fake):
    non_icp = hubspot_lead(fake, email="ops@tinyfirm.example", company="Tiny Firm Ltd", numemployees="1-9",
                           jobtitle="Founder", message="We are outgrowing spreadsheets and want to see Ledgerline")
    # Business email and a company (a personal email or no company would be NO-GO), support-like but not a customer.
    review = hubspot_lead(fake, email="who@tinyfirm.example", company="Tiny Firm Ltd", numemployees="1-9",
                          message="Locked out, reset link never arrives")
    assert (await run(pipeline, integrations, non_icp)).categorization.category is Category.NON_ICP_LEAD
    assert (await run(pipeline, integrations, review)).categorization.category is Category.REVIEW
    assert fake.leads[non_icp]["properties"][P.HIGH_PRIORITY] == "true"
    assert fake.leads[review]["properties"][P.HIGH_PRIORITY] == "false"
    assert fake.leads[review]["properties"][P.MANUAL_REVIEW] == "true"


async def test_no_go_is_disqualified_with_reason(pipeline, integrations, fake):
    lid = hubspot_lead(fake, email="sales@seo.example", company="Rank Co", message="backlinks for your site, 50 links")
    await run(pipeline, integrations, lid)
    props = fake.leads[lid]["properties"]
    assert props[P.DISQUALIFIED] == "true" and props[P.DISQUALIFIED_REASON] == "Vendor pitch"
    assert props["hs_pipeline_stage"] == "Disqualified"
    assert not fake.slack_messages and not fake.emails_sent


async def test_dry_run_has_no_side_effects(pipeline, fake, make_lead):
    out = await pipeline.run(make_lead(message="Demo please"), execute=False)
    assert out.result is None and not fake.emails_sent and not fake.slack_messages


async def test_slack_failure_does_not_stop_processing(pipeline, integrations, fake):
    async def boom(*a, **k):
        raise RuntimeError("slack down")

    integrations.slack.post_message = boom
    lid = hubspot_lead(fake, message="Demo please, we bill by retainer")
    out = await run(pipeline, integrations, lid)
    assert fake.emails_sent and fake.leads[lid]["properties"][P.CALL_INVITED] == "true"
    assert any("slack" in e for e in out.result.errors)


@pytest.mark.parametrize("configured,owner_id", [("Nadia Sinclair", "2001"), ("2004", "2004"), ("", "2000")])
async def test_ex_sales_account_manager_is_configurable(settings, integrations, fake, team, configured, owner_id):
    from ledgerline_pipeline.pipeline import LeadPipeline

    pipe = LeadPipeline.from_settings(settings.model_copy(update={"ex_sales_account_manager": configured}),
                                      integrations, team)
    lid = hubspot_lead(fake, email="anika.moreau@stanhopelegal.example", company="Stanhope Legal",
                       message="We want to add 5 more seats")
    await run(pipe, integrations, lid)
    assert fake.leads[lid]["properties"][P.OWNER] == owner_id


def test_unknown_ex_sales_account_manager_fails_at_start(settings, integrations, team):
    from ledgerline_pipeline.pipeline import LeadPipeline

    with pytest.raises(ValueError, match="not an account manager"):
        LeadPipeline.from_settings(settings.model_copy(update={"ex_sales_account_manager": "Nobody"}),
                                   integrations, team)
