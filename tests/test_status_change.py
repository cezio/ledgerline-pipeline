import csv
import logging

import pytest

from ledgerline_pipeline.models import Categorization, Category, Lead
from ledgerline_pipeline.pipeline import read_leads_csv, write_outcomes_csv
from ledgerline_pipeline.pipeline.steps import status_change
from ledgerline_pipeline.pipeline.steps.categorize import CATEGORY_STATUS, NO_GO_STATUS


def cat(category, dq=None) -> Categorization:
    c = Categorization(category=category, reasons=["r"], disqualified_reason=dq)
    implied = NO_GO_STATUS[dq] if category is Category.NO_GO else CATEGORY_STATUS[category]
    if implied:
        c.status, c.status_reason = implied
    return c


@pytest.mark.parametrize("initial,reason,c,changed,reason_changed,matches", [
    ("Working", "", cat(Category.ICP_LEAD), False, False, True),
    ("Converted to opportunity", "", cat(Category.ICP_LEAD), True, False, True),  # later stage of Working
    ("Nurture", "Too small", cat(Category.ICP_LEAD), True, True, False),
    ("Disqualified", "Spam or test", cat(Category.NO_GO, "spam"), False, False, True),
    ("Disqualified", "Too small", cat(Category.NO_GO, "spam"), False, True, False),
    ("Duplicate", "Repeat submission", cat(Category.NO_GO, "duplicate"), False, False, True),
    ("Routed to account manager", "Existing customer", cat(Category.EX_SALES), False, False, True),
    ("Routed to support", "Existing customer", cat(Category.EX_SUPPORT), False, False, True),
    ("Working", "Existing customer", cat(Category.EX_SALES), True, False, False),       # old way of routing
    ("Disqualified", "Existing customer", cat(Category.EX_SUPPORT), True, False, False),
    ("Nurture", "", cat(Category.REVIEW), True, False, False),          # REVIEW -> Working, no reason
    ("Working", "", cat(Category.REVIEW), False, False, True),
    ("Disqualified", "Too small", cat(Category.REVIEW), True, True, False),
    ("Unresponsive", "", cat(Category.REVIEW), True, False, True),     # a later stage of Working
])
def test_status_change(initial, reason, c, changed, reason_changed, matches):
    sc = status_change(Lead(lead_id="x", status=initial, disqualified_reason=reason), c)
    assert (sc.status_changed, sc.reason_changed, sc.matches_initial) == (changed, reason_changed, matches)
    assert sc.initial_status == initial and sc.initial_disqualification_reason == reason


async def test_csv_layout_source_then_separator_then_outcome(pipeline, tmp_path):
    src = tmp_path / "leads.csv"
    src.write_text(
        "lead_id,created_at,email,company,job_title,country,company_size_reported,message,status,"
        "disqualified_reason,opportunity_id\n"
        "L1,2026-11-02 09:00,jo@acmelegal.example,Acme Legal,Finance Director,United Kingdom,50-199,"
        "\"Need retainer billing, demo?\",Disqualified,Too small,OPP-1\n"
        "L2,2026-11-02 10:00,x@y.example,n/a,,,,test,Disqualified,Spam or test,\n"
    )
    leads = list(read_leads_csv(src))
    out = tmp_path / "out.csv"
    write_outcomes_csv(out, await pipeline.run_many(leads))
    rows = list(csv.reader(out.open()))
    header = rows[0]
    source_cols = src.read_text().splitlines()[0].split(",")
    assert header[:len(source_cols)] == source_cols          # source columns first, in input order
    assert header[len(source_cols)] == ""                     # empty separator column
    assert header[len(source_cols) + 1] == "category"
    assert header[-1] == "category_matches_initial"
    assert header.count("lead_id") == 1                       # identity columns not repeated
    l1 = dict(zip(header, rows[1], strict=True))
    assert rows[1][:len(source_cols)] == next(csv.reader([src.read_text().splitlines()[1]]))  # values untouched
    assert rows[1][len(source_cols)] == ""
    assert (l1["category"], l1["initial_status"], l1["new_status"]) == ("ICP-LEAD", "Disqualified", "Working")
    assert (l1["status_changed"], l1["reason_changed"], l1["category_matches_initial"]) == ("true", "true", "false")
    l2 = dict(zip(header, rows[2], strict=True))
    assert (l2["new_status"], l2["new_disqualification_reason"], l2["category_matches_initial"]) == (
        "Disqualified", "Spam or test", "true")


async def test_status_fields_are_logged(pipeline, make_lead, caplog):
    caplog.set_level(logging.INFO)
    await pipeline.run(make_lead(message="Demo please, retainer billing", status="Disqualified",
                                 disqualified_reason="Too small"), execute=False)
    f = next(r for r in caplog.records if getattr(r, "event", None) == "categorize.done").fields
    assert (f["initial_status"], f["initial_disqualification_reason"], f["new_status"]) == (
        "Disqualified", "Too small", "Working")
    assert f["status_changed"] is True and f["reason_changed"] is True and f["matches_initial"] is False


from ledgerline_pipeline.config import Settings  # noqa: E402
from ledgerline_pipeline.pipeline.steps.categorize import owned_by_sdr  # noqa: E402


@pytest.mark.parametrize("owner,sdrs,expected", [
    ("Jules Tan", ["Jules Tan"], True),
    ("jules tan ", ["Jules Tan"], True),          # trimmed, case-insensitive
    ("Nick Ferraro", ["Jules Tan"], False),
    ("Nick Ferraro", ["Jules Tan", "Nick Ferraro"], True),  # several SDRs
    ("", ["Jules Tan"], True),                    # unowned = still in the SDR queue
    ("Nick Ferraro", [], True),                   # no list = no restriction
])
def test_owned_by_sdr(owner, sdrs, expected):
    assert owned_by_sdr(Lead(lead_id="x", owner=owner), sdrs) is expected


def test_non_sdr_owner_keeps_status_but_match_is_still_reported():
    lead = Lead(lead_id="x", owner="Nick Ferraro", status="Nurture", disqualified_reason="Too small")
    sc = status_change(lead, cat(Category.ICP_LEAD), ["Jules Tan"])
    assert sc.status_locked
    assert (sc.new_status, sc.new_disqualification_reason) == ("Nurture", "Too small")
    assert not sc.status_changed and not sc.reason_changed
    assert sc.matches_initial is False  # the category still disagrees with what the AE did


def test_sdr_owner_status_changes():
    lead = Lead(lead_id="x", owner="Jules Tan", status="Nurture")
    sc = status_change(lead, cat(Category.ICP_LEAD), ["Jules Tan"])
    assert not sc.status_locked and sc.new_status == "Working" and sc.status_changed


def test_sdr_owners_from_env(monkeypatch):
    monkeypatch.setenv("LEDGERLINE_SDR_OWNERS", '["Jules Tan", "New Person"]')
    assert Settings(_env_file=None).sdr_owners == ["Jules Tan", "New Person"]
    monkeypatch.delenv("LEDGERLINE_SDR_OWNERS")
    assert Settings(_env_file=None).sdr_owners == []


async def test_pipeline_uses_sdr_owners(settings, integrations, team, make_lead, caplog):
    from ledgerline_pipeline.pipeline import LeadPipeline

    pipe = LeadPipeline.from_settings(settings.model_copy(update={"sdr_owners": ["Jules Tan"]}), integrations, team)
    caplog.set_level(logging.INFO)
    out = await pipe.run(make_lead(owner="Leila Haddad", status="Nurture", message="Demo please"), execute=False)
    assert out.status_change.status_locked and out.status_change.new_status == "Nurture"
    f = next(r for r in caplog.records if getattr(r, "event", None) == "categorize.done").fields
    assert f["owner"] == "Leila Haddad" and f["status_locked"] is True


@pytest.mark.parametrize("owner,owner_id,sdrs,expected", [
    ("", "1005", ["1005"], True),                        # HubSpot lead, SDR by ID
    ("", "1005", ["Jules Tan", "1005"], True),           # names and IDs mixed
    ("", "1001", ["Jules Tan", "1005"], False),          # an AE's ID
    ("", "1001", ["Jules Tan"], False),                  # owned in HubSpot, but no ID listed: locked
    ("", None, ["1005"], True),                          # no owner at all: SDR queue
    ("Jules Tan", "1001", ["Jules Tan"], True),          # either one matching is enough
])
def test_owned_by_sdr_with_hubspot_ids(owner, owner_id, sdrs, expected):
    assert owned_by_sdr(Lead(lead_id="x", owner=owner, hubspot_owner_id=owner_id), sdrs) is expected


def test_sdr_owner_ids_from_env_stay_strings(monkeypatch):
    monkeypatch.setenv("LEDGERLINE_SDR_OWNERS", '["Jules Tan", "1005"]')
    assert Settings(_env_file=None).sdr_owners == ["Jules Tan", "1005"]


async def test_hubspot_lead_owner_id_is_read_and_checked(settings, integrations, team, fake):
    from ledgerline_pipeline.pipeline import LeadPipeline, load_lead

    contact = {"email": "jo@acmelegal.example", "company": "Acme Legal", "message": "Demo please"}
    sdr_lead = fake.add_inbound_lead(contact, {"hubspot_owner_id": "1005"})
    ae_lead = fake.add_inbound_lead(contact, {"hubspot_owner_id": "1001"})
    unowned = fake.add_inbound_lead(contact)

    pipe = LeadPipeline.from_settings(settings.model_copy(update={"sdr_owners": ["Jules Tan", "1005"]}),
                                      integrations, team)
    loaded = {lid: await load_lead(integrations.hubspot, lid) for lid in (sdr_lead, ae_lead, unowned)}
    assert loaded[sdr_lead].hubspot_owner_id == "1005" and loaded[unowned].hubspot_owner_id is None

    locked = {lid: (await pipe.run(lead, execute=False)).status_change.status_locked for lid, lead in loaded.items()}
    assert locked == {sdr_lead: False, ae_lead: True, unowned: False}


@pytest.mark.parametrize("initial,protected", [("Nurture", True), ("nurture", True), ("Working", False), ("", False)])
def test_protected_initial_status_is_kept(initial, protected):
    lead = Lead(lead_id="x", owner="Jules Tan", status=initial, disqualified_reason="Too small" if initial else "")
    sc = status_change(lead, cat(Category.NO_GO, "spam"), ["Jules Tan"], ["Nurture"])
    assert sc.status_protected is protected and not sc.status_locked
    if protected:
        assert (sc.new_status, sc.new_disqualification_reason) == (initial, "Too small")
        assert not sc.status_changed and not sc.reason_changed
        assert sc.matches_initial is False  # the category still disagrees with Nurture
    else:
        assert sc.new_status == "Disqualified"


def test_protection_is_configurable():
    lead = Lead(lead_id="x", status="Unresponsive")
    assert not status_change(lead, cat(Category.ICP_LEAD), [], ["Nurture"]).status_protected
    assert status_change(lead, cat(Category.ICP_LEAD), [], ["Nurture", "Unresponsive"]).status_protected
    assert not status_change(Lead(lead_id="x", status="Nurture"), cat(Category.ICP_LEAD), [], []).status_protected


def test_non_sdr_lead_is_locked_not_protected():
    lead = Lead(lead_id="x", owner="Nick Ferraro", status="Nurture")
    sc = status_change(lead, cat(Category.ICP_LEAD), ["Jules Tan"], ["Nurture"])
    assert sc.status_locked and not sc.status_protected


def test_default_protected_statuses():
    s = Settings(_env_file=None)
    assert s.protected_statuses == ["Nurture", "Unresponsive", "Converted to opportunity"]
    sc = status_change(Lead(lead_id="x", status="Unresponsive"), cat(Category.NO_GO, "spam"), [], s.protected_statuses)
    assert sc.status_protected and sc.new_status == "Unresponsive"


@pytest.mark.parametrize("category,dq", [(Category.ICP_LEAD, None), (Category.NO_GO, "spam"), (Category.REVIEW, None)])
def test_converted_to_opportunity_keeps_status_and_reason(category, dq):
    s = Settings(_env_file=None)
    lead = Lead(lead_id="x", owner="Jules Tan", status="Converted to opportunity", disqualified_reason="")
    sc = status_change(lead, cat(category, dq), ["Jules Tan"], s.protected_statuses)
    assert sc.status_protected and not sc.status_changed and not sc.reason_changed
    assert (sc.new_status, sc.new_disqualification_reason) == ("Converted to opportunity", "")



def test_unresponsive_no_go_matches_initial_and_is_not_disqualified():
    from ledgerline_pipeline.pipeline import categorize as _categorize  # noqa: F401

    c = cat(Category.NO_GO, "unresponsive")
    sc = status_change(Lead(lead_id="x", status="Unresponsive"), c, [], [])  # even unprotected
    assert (sc.new_status, sc.new_disqualification_reason) == ("Unresponsive", "")
    assert not sc.status_changed and sc.matches_initial is True
