import base64
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from ledgerline_pipeline.web import create_app
from ledgerline_pipeline.web.signatures import verify_hubspot_v3, verify_stripe


@pytest.fixture
def client(settings, integrations):
    settings = settings.model_copy(update={"hubspot_client_secret": None, "stripe_webhook_secret": None})
    with TestClient(create_app(settings, integrations)) as c:
        yield c


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_form_webhook_returns_outcome(client, fake):
    r = client.post("/webhooks/leads", params={"execute": "false"}, json={
        "email": "jo@acmelegal.example", "company": "Acme Legal", "job_title": "Managing Partner",
        "country": "United Kingdom", "company_size_reported": "50-199",
        "message": "Our milestone invoices go out weeks late. Can we see a demo?",
    })
    assert r.status_code == 200
    assert r.json()["categorization"]["category"] == "ICP-LEAD"
    assert r.json()["profile"]["company_data"]["city"] == "London"
    assert not fake.emails_sent  # execute=false


def test_hubspot_lead_creation_webhook_runs_the_pipeline(client, fake):
    lid = fake.add_inbound_lead({"email": "anika.moreau@stanhopelegal.example", "company": "Stanhope Legal",
                                 "message": "Recurring invoices didn't generate on the 1st."})
    events = [
        {"subscriptionType": "object.creation", "objectTypeId": "0-136", "objectId": int(lid)},
        {"subscriptionType": "object.creation", "objectTypeId": "0-1", "objectId": 1},  # a contact: ignored
    ]
    r = client.post("/webhooks/hubspot", json=events)
    assert r.json() == {"accepted": 1, "created": 1, "updated": 0}
    # TestClient runs background tasks before returning.
    props = fake.leads[lid]["properties"]
    assert props["ledgerline_category"] == "EX-SUPPORT"
    assert props["ledgerline_zendesk_ticket_id"] == str(fake.tickets[0]["id"])


def test_hubspot_lead_update_webhook_invites_once(client, fake):
    lid = fake.add_inbound_lead({"email": "jo@acmelegal.example", "firstname": "Jo", "company": "Acme Legal"})
    fake.leads[lid]["properties"].update({"hs_pipeline_stage": "Working", "hubspot_owner_id": "1002"})
    change = lambda prop: {"subscriptionType": "object.propertyChange", "objectTypeId": "0-136",  # noqa: E731
                           "objectId": int(lid), "propertyName": prop}
    # HubSpot sends one event per property; both arrive in one batch. Unrelated properties are ignored.
    r = client.post("/webhooks/hubspot", json=[change("hs_pipeline_stage"), change("hubspot_owner_id"),
                                               change("ledgerline_category")])
    assert r.json() == {"accepted": 1, "created": 0, "updated": 1}
    assert len(fake.emails_sent) == 1 and len(fake.meetings) == 1
    # The pipeline's own write triggers another update event: nothing happens the second time.
    client.post("/webhooks/hubspot", json=[change("hubspot_owner_id")])
    assert len(fake.emails_sent) == 1 and len(fake.meetings) == 1


def test_hubspot_signature_v3():
    secret, ts = "s3cret", str(int(time.time() * 1000))
    body = b'[{"objectId":1}]'
    sig = base64.b64encode(
        hmac.new(secret.encode(), b"POST" + b"https://x.example/webhooks/hubspot" + body + ts.encode(), hashlib.sha256).digest()
    ).decode()
    kw = dict(client_secret=secret, method="POST", uri="https://x.example/webhooks/hubspot", body=body, timestamp=ts)
    assert verify_hubspot_v3(**kw, signature=sig)
    assert not verify_hubspot_v3(**kw, signature="nope")
    assert not verify_hubspot_v3(**{**kw, "timestamp": "1000"}, signature=sig)


def test_stripe_signature_and_webhook(settings, integrations):
    secret = "whsec_test"
    body = json.dumps({"id": "evt_1", "type": "customer.subscription.deleted"}).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert verify_stripe(secret=secret, body=body, header=f"t={ts},v1={sig}")

    from pydantic import SecretStr

    s = settings.model_copy(update={"stripe_webhook_secret": SecretStr(secret)})
    with TestClient(create_app(s, integrations)) as c:
        ok = c.post("/webhooks/stripe", content=body, headers={"Stripe-Signature": f"t={ts},v1={sig}"})
        bad = c.post("/webhooks/stripe", content=body, headers={"Stripe-Signature": f"t={ts},v1=deadbeef"})
    assert ok.json()["type"] == "customer.subscription.deleted"
    assert bad.status_code == 400


def test_classify_csv_endpoint_returns_outcomes(client, fake):
    body = ("lead_id,created_at,email,company,job_title,country,company_size_reported,message,status,disqualified_reason\n"
            "L1,2026-11-02 09:00,jo@acmelegal.example,Acme Legal,Finance Director,United Kingdom,50-199,"
            "\"Retainer billing, demo please\",Nurture,\n"
            "L2,2026-11-02 10:00,x@seo.example,Rank Co,,,,backlinks for sale,,\n")
    r = client.post("/classify", content=body, headers={"Content-Type": "text/csv"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["x-ledgerline-rows"] == "2"
    import csv as _csv
    import io as _io

    rows = list(_csv.reader(_io.StringIO(r.text)))
    header = rows[0]
    assert header[0] == "lead_id" and "" in header and header[-1] == "category_matches_initial"
    cats = {row[0]: dict(zip(header, row, strict=True))["category"] for row in rows[1:]}
    assert cats == {"L1": "ICP-LEAD", "L2": "NO-GO LEAD"}
    assert not fake.emails_sent and not fake.tickets and not fake.slack_messages  # dry run


@pytest.mark.parametrize("body,status", [
    ("hello,world\n1,2\n", 400),          # not leads.csv
    ("lead_id,email,message\n", 400),     # header only
])
def test_classify_csv_rejects_bad_input(client, body, status):
    assert client.post("/classify", content=body, headers={"Content-Type": "text/csv"}).status_code == status


def test_classify_csv_row_limit(settings, integrations):
    s = settings.model_copy(update={"web_classify_max_rows": 1})
    with TestClient(create_app(s, integrations)) as c:
        r = c.post("/classify", content="email,message\na@b.example,hi\nc@d.example,yo\n")
    assert r.status_code == 413
