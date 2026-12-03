"""Repeat-submission rule for a single HubSpot lead: earlier leads are fetched and categorized (no recursion)."""

import logging

import pytest

from ledgerline_pipeline.models import Category
from ledgerline_pipeline.pipeline import LeadPipeline, load_lead

STATUS, MSG = "hs_pipeline_stage", "ledgerline_form_message"
CONTACT = {"email": "jo@acmelegal.example", "firstname": "Jo", "company": "Acme Legal", "jobtitle": "Finance Director",
           "country": "United Kingdom", "numemployees": "50-199"}
REPEAT = "Second time filling this out, nobody got back to me."


@pytest.fixture
def pipe(settings, integrations, team):
    return LeadPipeline.from_settings(settings.model_copy(update={"hubspot_lead_message_property": MSG}),
                                      integrations, team)


@pytest.fixture
def history(fake):
    """Leads of one contact, oldest first: (day, status, own message) -> lead IDs."""
    def make(*leads):
        ids, cid = [], None
        for day, status, message in leads:
            props = {"hs_createdate": f"2026-11-{day:02d}T09:00:00.000Z", STATUS: status, MSG: message}
            lid = fake.add_inbound_lead({**CONTACT, "message": message}, {k: v for k, v in props.items() if v},
                                        contact_id=cid)
            cid = cid or fake.leads[lid]["associations"]["contacts"]["results"][0]["id"]
            ids.append(lid)
        return ids
    return make


async def run(pipe, integrations, lid):
    lead = await load_lead(integrations.hubspot, lid, settings=pipe.describer.settings)
    return await pipe.run(lead, execute=False)


def spy_lookups(monkeypatch, pipe):
    calls = []
    real = pipe._lookup_previous_leads

    async def wrapper(p, cats):
        calls.append(p.lead.lead_id)
        return await real(p, cats)

    monkeypatch.setattr(pipe, "_lookup_previous_leads", wrapper)
    return calls


async def test_single_hubspot_lead_looks_up_earlier_leads(pipe, integrations, history):
    a1, a2, a3 = history((2, "Working", "We bill by retainer and want a demo."),
                         (4, "Duplicate", REPEAT), (6, "Duplicate", "Third attempt, no one followed up."))
    out = await run(pipe, integrations, a3)
    assert out.categorization.category is Category.REVIEW and out.status_change.new_status == "Nurture"
    assert out.profile.previous_lead_id == f"HS-{a2}"
    assert out.profile.previous_lead_category == "ICP-LEAD"  # A2 was REVIEW, carrying A1's ICP-LEAD


async def test_earlier_leads_are_categorized_without_their_own_lookup(pipe, integrations, history, monkeypatch):
    ids = history((2, "Working", "Retainer billing demo please"), (4, "Duplicate", REPEAT),
                  (5, "Duplicate", REPEAT), (6, "Duplicate", REPEAT))
    calls = spy_lookups(monkeypatch, pipe)
    out = await run(pipe, integrations, ids[-1])
    assert calls == [f"HS-{ids[-1]}"]  # one lookup, for the lead itself only: no recursion
    assert out.categorization.category is Category.REVIEW


async def test_at_most_three_earlier_leads(pipe, integrations, history, caplog):
    ids = history(*[(d, "Working", "Retainer billing demo please") for d in range(1, 6)], (9, "Duplicate", REPEAT))
    caplog.set_level(logging.INFO)
    await run(pipe, integrations, ids[-1])
    (e,) = [r for r in caplog.records if getattr(r, "event", None) == "previous_leads.lookup"]
    assert (e.fields["found"], e.fields["categorized"]) == (5, 3)
    assert [x.split(":")[0] for x in e.fields["previous"]] == [f"HS-{i}" for i in ids[2:5]]  # the 3 most recent


async def test_later_leads_are_ignored(pipe, integrations, history):
    a1, a2, a3 = history((2, "Working", "Retainer billing demo please"), (4, "Duplicate", REPEAT),
                         (8, "Working", "backlinks for sale"))
    out = await run(pipe, integrations, a2)
    assert out.profile.previous_lead_id == f"HS-{a1}"  # not A3, which came later


@pytest.mark.parametrize("status,message", [("Working", REPEAT), ("Duplicate", "Retainer billing demo please")])
async def test_no_lookup_when_the_rule_cannot_apply(pipe, integrations, history, monkeypatch, status, message):
    ids = history((2, "Working", "Retainer billing demo please"), (4, status, message))
    calls = spy_lookups(monkeypatch, pipe)
    await run(pipe, integrations, ids[-1])
    assert calls == []


async def test_lookup_off_when_set_to_zero(settings, integrations, team, history, monkeypatch):
    pipe = LeadPipeline.from_settings(
        settings.model_copy(update={"hubspot_lead_message_property": MSG, "previous_leads_lookup": 0}), integrations, team)
    ids = history((2, "Working", "Retainer billing demo please"), (4, "Duplicate", REPEAT))
    calls = spy_lookups(monkeypatch, pipe)
    out = await run(pipe, integrations, ids[-1])
    assert calls == [] and out.categorization.category is not Category.REVIEW  # rule can't fire: category unknown


async def test_lookup_failure_still_categorizes(pipe, integrations, history, caplog):
    ids = history((2, "Working", "Retainer billing demo please"), (4, "Duplicate", REPEAT))

    async def boom(*a, **k):
        raise RuntimeError("associations API down")

    integrations.hubspot.associated_ids = boom
    caplog.set_level(logging.INFO)
    out = await run(pipe, integrations, ids[-1])
    assert out.categorization.category is not Category.REVIEW  # earlier category unknown: rule doesn't fire
    assert any(getattr(r, "event", None) == "previous_leads.lookup_failed" for r in caplog.records)


async def test_without_per_lead_messages_earlier_leads_have_no_message(settings, integrations, team, history):
    pipe = LeadPipeline.from_settings(settings, integrations, team)  # no hubspot_lead_message_property
    ids = history((2, "Working", "Retainer billing demo please"), (4, "Duplicate", REPEAT))
    prev = await load_lead(integrations.hubspot, ids[0], settings=settings, use_contact_message=False)
    assert prev.message == ""  # the contact's message now belongs to the newest form fill
    out = await run(pipe, integrations, ids[-1])
    assert out.profile.previous_lead_category == "ICP-LEAD"  # still categorized from status, company and ICP
    assert out.categorization.category is Category.REVIEW
