import base64

import pytest

from ledgerline_pipeline.integrations import HubSpotClient, SlackClient, ZendeskClient
from ledgerline_pipeline.transport import MockTransport, TransportError, TransportResponse


async def test_mock_transport_records_calls_and_404s_unknown_routes():
    t = MockTransport()
    t.add("GET", r"/ping", lambda req, m: TransportResponse.from_json(200, {"pong": True}))
    client = HubSpotClient(t, "https://api.hubapi.com", token="tok")
    assert await client.request("GET", "/ping") == {"pong": True}
    assert t.calls[0].headers["Authorization"] == "Bearer tok"
    with pytest.raises(TransportError):
        await client.request("GET", "/nope")


async def test_hubspot_companies_and_leads(integrations, fake):
    company = await integrations.hubspot.find_company_by_domain("stanhopelegal.example")
    assert company["properties"]["lifecyclestage"] == "customer"
    assert await integrations.hubspot.find_company_by_domain("unknown.example") is None
    assert (await integrations.hubspot.find_company_by_name("Acme Legal"))["properties"]["city"] == "London"

    lid = fake.add_inbound_lead({"email": "a@b.example"})
    lead = await integrations.hubspot.get_lead(lid)
    assert lead["associations"]["contacts"]["results"][0]["id"]
    await integrations.hubspot.update_lead(lid, {"ledgerline_category": "REVIEW"})
    assert fake.leads[lid]["properties"]["ledgerline_category"] == "REVIEW"


async def test_hubspot_transactional_email_body(integrations, fake):
    await integrations.hubspot.send_transactional_email(
        42, "jo@x.example", from_email="ae@ledgerline.com", send_id="invite-1", custom_properties={"first_name": "Jo"})
    assert fake.emails_sent == [{
        "emailId": 42,
        "message": {"to": "jo@x.example", "from": "ae@ledgerline.com", "sendId": "invite-1"},
        "customProperties": {"first_name": "Jo"},
    }]


async def test_stripe_and_quickbooks_lookups(integrations):
    by_email = await integrations.stripe.find_customers_by_email("omar.duarte@corbinmalhotraengineer.example")
    assert by_email and await integrations.stripe.active_subscriptions(by_email[0]["id"])
    churned = await integrations.stripe.find_customers_by_email_domain("lowellconsulting.example")
    assert churned and not await integrations.stripe.active_subscriptions(churned[0]["id"])
    assert await integrations.quickbooks.find_customers_by_name("Ingram Media")
    assert not await integrations.quickbooks.find_customers_by_name("Acme Legal")  # a prospect, not in QuickBooks


async def test_zendesk_ticket_and_auth_header():
    t = MockTransport()
    t.add("POST", r"/api/v2/tickets\.json", lambda req, m: TransportResponse.from_json(201, {"ticket": {"id": 7}}))
    z = ZendeskClient(t, "https://x.zendesk.com", "bot@ledgerline.com", "tok")
    assert (await z.create_ticket(subject="s", body="b", requester_name="", requester_email="a@b.example"))["id"] == 7
    assert t.calls[0].headers["Authorization"] == "Basic " + base64.b64encode(b"bot@ledgerline.com/token:tok").decode()
    assert t.calls[0].json["ticket"]["requester"]["name"] == "a@b.example"


async def test_slack_ok_false_raises():
    t = MockTransport()
    t.add("POST", r"/api/chat\.postMessage",
          lambda req, m: TransportResponse.from_json(200, {"ok": False, "error": "channel_not_found"}))
    with pytest.raises(TransportError, match="channel_not_found"):
        await SlackClient(t, "https://slack.com/api", "xoxb").post_message("#nope", "hi")
