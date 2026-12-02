from datetime import UTC, date, datetime

import pytest

from ledgerline_pipeline.integrations import hubspot_props as P
from ledgerline_pipeline.pipeline.followups import (
    Action,
    FollowUpRunner,
    next_step,
    parse_hubspot_datetime,
)

MON = date(2026, 11, 2)  # invitation day
INVITED_AT = "2026-11-02T10:00:00Z"


def d(day: int) -> date:
    return date(2026, 11, day)


# ------------------------------------------------------------------------------------------ schedule
def test_schedule(settings):
    assert next_step(MON, 0, None, settings) == (Action.SEND, 1, d(4))        # Wed: 2 working days
    assert next_step(MON, 1, d(4), settings) == (Action.SEND, 2, d(9))        # Thu, Fri, Mon: 3 working days
    assert next_step(MON, 2, d(9), settings) == (Action.SEND, 3, d(12))       # day 10 (Thu 12th)
    assert next_step(MON, 3, d(12), settings) == (Action.NURTURE, None, d(17))  # 3 working days after


def test_final_note_waits_two_working_days_after_second(settings):
    # Follow-up 2 went out late (Wed 11th), so day 10 is too soon after it.
    assert next_step(MON, 2, d(11), settings)[2] == d(13)


def test_holidays_are_skipped(settings):
    s = settings.model_copy(update={"holidays": [d(3)]})
    assert next_step(MON, 0, None, s)[2] == d(5)


@pytest.mark.parametrize("value,expected", [
    ("2026-11-02T10:00:00Z", datetime(2026, 11, 2, 10, tzinfo=UTC)),
    ("2026-11-02T10:00:00.000Z", datetime(2026, 11, 2, 10, tzinfo=UTC)),
    ("1793613600000", datetime(2026, 11, 2, 10, tzinfo=UTC)),
    ("", None),
    ("not a date", None),
])
def test_parse_hubspot_datetime(value, expected):
    assert parse_hubspot_datetime(value) == expected


# ------------------------------------------------------------------------------------------ runner
@pytest.fixture
def runner(settings, integrations, team):
    return FollowUpRunner.from_settings(settings, integrations, team)


@pytest.fixture
def invited(fake):
    def make(contact: dict | None = None, **lead_props) -> str:
        c = {"email": "jo@acmelegal.example", "firstname": "Jo", "company": "Acme Legal", **(contact or {})}
        props = {"hs_pipeline_stage": "Working", P.OWNER: "1002", P.CALL_INVITED: "true",
                 P.LAST_INVITATION_EMAIL_SENT_AT: INVITED_AT, P.INVITATION_EMAILS_SENT: "1",
                 P.BOOKING_URL: "https://meetings.hubspot.com/leila-haddad", **lead_props}
        return fake.add_inbound_lead(c, props)

    return make


async def run(runner, day: int, execute=True):
    (out,) = await runner.run(d(day), execute=execute)
    return out


async def test_full_sequence_then_nurture(runner, fake, invited):
    lid = invited()
    expected = {3: Action.WAIT, 4: Action.SEND, 5: Action.WAIT, 7: Action.WAIT,  # 7th is a Saturday
                9: Action.SEND, 11: Action.WAIT, 12: Action.SEND, 16: Action.WAIT, 17: Action.NURTURE}
    for day, action in expected.items():
        assert (await run(runner, day)).action is action, f"Nov {day}"

    assert [e["message"]["sendId"] for e in fake.emails_sent] == [f"followup{n}-{lid}" for n in (1, 2, 3)]
    first = fake.emails_sent[0]
    assert first["message"]["from"] == "leila.haddad@ledgerline.com"
    assert first["customProperties"]["firm_type"] == "law firm"  # Acme Legal: HubSpot industry "Law firm"
    assert "billing day went from two days to half a day" in first["customProperties"]["customer_story_summary"]
    assert first["customProperties"]["calendar_link"] == "https://meetings.hubspot.com/leila-haddad"

    props = fake.leads[lid]["properties"]
    assert props["hs_pipeline_stage"] == "Nurture" and props[P.NURTURE_REASON] == "no response"
    assert props.get(P.DISQUALIFIED) is None  # nurtured, not disqualified
    assert await runner.run(d(20), execute=True) == []  # no longer Working: out of the sequence


async def test_one_step_per_run_even_when_behind(runner, fake, invited):
    invited()
    await run(runner, 20)  # the job didn't run for weeks
    assert len(fake.emails_sent) == 1  # only follow-up 1, not a burst of three


@pytest.mark.parametrize("setup,reason", [
    (dict(contact={"hs_sales_email_last_replied": "2026-11-03T15:00:00Z"}), "replied"),
    (dict(contact={"engagements_last_meeting_booked": "2026-11-03T15:00:00Z"}), "booked"),
    ({P.CALL_SCHEDULED_AT: "2026-11-10T15:00:00Z"}, "booked"),
])
async def test_stops_on_reply_or_booking(runner, fake, invited, setup, reason):
    lid = invited(**setup)
    out = await run(runner, 4)
    assert out.action is Action.STOP and out.reason == reason
    assert not fake.emails_sent
    assert fake.leads[lid]["properties"][P.FOLLOWUP_STOPPED_REASON] == reason
    assert await runner.run(d(9), execute=True) == []  # stopped for good


async def test_reply_from_before_the_invitation_does_not_stop(runner, fake, invited):
    invited(contact={"hs_sales_email_last_replied": "2026-10-01T10:00:00Z"})
    assert (await run(runner, 4)).action is Action.SEND


async def test_stops_on_new_support_ticket(runner, fake, invited):
    invited()
    fake.tickets.append({"id": 1, "requester": {"email": "jo@acmelegal.example"}, "created_at": "2026-11-03T08:00:00Z"})
    out = await run(runner, 4)
    assert out.action is Action.STOP and out.reason == "support ticket"
    assert "Leila Haddad" in fake.slack_messages[0]["text"]


async def test_stops_mid_sequence(runner, fake, invited):
    invited()
    await run(runner, 4)
    fake.contacts[next(iter(fake.contacts))]["properties"]["hs_sales_email_last_replied"] = "2026-11-05T12:00:00Z"
    assert (await run(runner, 9)).action is Action.STOP
    assert len(fake.emails_sent) == 1


async def test_dry_run_changes_nothing(runner, fake, invited):
    lid = invited()
    out = await run(runner, 4, execute=False)
    assert out.action is Action.SEND and out.step == 1 and not out.executed
    assert not fake.emails_sent and P.FOLLOWUPS_SENT not in fake.leads[lid]["properties"]


async def test_only_working_invited_leads_owned_by_an_ae(runner, fake, invited):
    invited(hs_pipeline_stage="Nurture")
    invited(**{P.LAST_INVITATION_EMAIL_SENT_AT: ""})
    not_ae = invited(**{P.OWNER: "2001"})
    (out,) = await runner.run(d(4), execute=True)
    assert out.hubspot_lead_id == not_ae and out.action is Action.SKIP
    assert not fake.emails_sent
