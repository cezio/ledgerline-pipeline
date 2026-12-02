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
    ("Working", "Existing customer", cat(Category.EX_SALES), False, False, True),
    ("Disqualified", "Existing customer", cat(Category.EX_SUPPORT), False, False, True),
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
        "\"Need retainer billing, demo?\",Nurture,Too small,OPP-1\n"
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
    assert (l1["category"], l1["initial_status"], l1["new_status"]) == ("ICP-LEAD", "Nurture", "Working")
    assert (l1["status_changed"], l1["reason_changed"], l1["category_matches_initial"]) == ("true", "true", "false")
    l2 = dict(zip(header, rows[2], strict=True))
    assert (l2["new_status"], l2["new_disqualification_reason"], l2["category_matches_initial"]) == (
        "Disqualified", "Spam or test", "true")


async def test_status_fields_are_logged(pipeline, make_lead, caplog):
    caplog.set_level(logging.INFO)
    await pipeline.run(make_lead(message="Demo please, retainer billing", status="Nurture",
                                 disqualified_reason="Too small"), execute=False)
    f = next(r for r in caplog.records if getattr(r, "event", None) == "categorize.done").fields
    assert (f["initial_status"], f["initial_disqualification_reason"], f["new_status"]) == ("Nurture", "Too small", "Working")
    assert f["status_changed"] is True and f["reason_changed"] is True and f["matches_initial"] is False
