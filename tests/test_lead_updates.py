import pytest

from ledgerline_pipeline.integrations import hubspot_props as P


@pytest.fixture
def working_lead(fake):
    def make(stage="Working", owner="1003", **lead_props) -> str:
        lid = fake.add_inbound_lead(
            {"email": "cfo@northgatearchitects.example", "firstname": "Sam", "company": "Northgate Architects"},
            {"hs_pipeline_stage": stage, "hubspot_owner_id": owner, **lead_props},
        )
        return lid

    return make


async def test_working_lead_owned_by_ae_gets_meeting_and_invitation(pipeline, fake, working_lead):
    lid = working_lead()
    out = await pipeline.on_lead_updated(lid)
    assert out.acted, out.reason

    (email,) = fake.emails_sent
    assert email["message"]["to"] == "cfo@northgatearchitects.example"
    assert email["customProperties"]["sender_name"] == "Owen Castellano"  # the owner, not re-picked by size
    assert email["message"]["sendId"] == f"invite-{lid}"

    (meeting_id, meeting), = fake.meetings.items()
    assert meeting["properties"]["hubspot_owner_id"] == "1003"
    assert meeting["properties"]["hs_meeting_external_url"] == "https://meetings.hubspot.com/owen-castellano"
    contact_id = fake.leads[lid]["associations"]["contacts"]["results"][0]["id"]
    assert set(fake.associations) == {("meetings", meeting_id, "leads", lid),
                                      ("meetings", meeting_id, "contacts", contact_id)}

    props = fake.leads[lid]["properties"]
    assert props[P.CALL_INVITED] == "true" and props[P.INVITATION_EMAILS_SENT] == "1"
    assert props[P.LAST_INVITATION_EMAIL_SENT_AT] and props[P.MEETING_ID] == meeting_id
    assert "Owen Castellano" in fake.slack_messages[0]["text"]


@pytest.mark.parametrize("kw,reason", [
    (dict(stage="New"), "not Working"),
    (dict(owner="2001"), "not an account executive"),  # an account manager
    (dict(owner=None), "not an account executive"),
    ({P.LAST_INVITATION_EMAIL_SENT_AT: "2026-11-01T10:00:00Z"}, "already sent"),
    ({P.CALL_INVITED: "true"}, "already sent"),
])
async def test_conditions_not_met(pipeline, fake, working_lead, kw, reason):
    out = await pipeline.on_lead_updated(working_lead(**kw))
    assert not out.acted and reason in out.reason
    assert not fake.emails_sent and not fake.meetings


async def test_concurrent_events_invite_once(pipeline, fake, working_lead):
    import asyncio

    lid = working_lead()
    results = await asyncio.gather(pipeline.on_lead_updated(lid), pipeline.on_lead_updated(lid))
    assert sorted(r.acted for r in results) == [False, True]
    assert len(fake.emails_sent) == 1 and len(fake.meetings) == 1


async def test_meeting_failure_still_records_the_invitation(pipeline, fake, working_lead, integrations):
    async def boom(*a, **k):
        raise RuntimeError("meetings API down")

    integrations.hubspot.create_meeting = boom
    lid = working_lead()
    out = await pipeline.on_lead_updated(lid)
    assert out.acted and any("meeting" in e for e in out.result.errors)
    assert fake.leads[lid]["properties"][P.CALL_INVITED] == "true"  # so the next event won't email again
