import csv
import random
from datetime import UTC, date, datetime

import pytest

from ledgerline_pipeline.integrations import hubspot_props as P
from ledgerline_pipeline.pipeline.weekly_review import (
    ReviewItem,
    WeeklyReviewSampler,
    classify_group,
    select,
    write_weekly_review_csv,
)

NOW = date(2026, 11, 9)  # review the 7 days ending Monday 9 Nov: 3 Nov 00:00 to 10 Nov 00:00 UTC
RECENT, OLD = "2026-11-05T10:00:00.000Z", "2026-10-20T10:00:00.000Z"


@pytest.fixture
def add(fake):
    n = iter(range(1000))

    def _add(message="", created=RECENT, **props) -> str:
        i = next(n)
        lead = {"hs_createdate": created, P.CATEGORY: "NO-GO LEAD", P.DISQUALIFIED: "true",
                "hs_pipeline_stage": "Disqualified", **props}
        return fake.add_inbound_lead({"email": f"p{i}@firm{i}.example", "company": f"Firm {i}", "message": message},
                                     {k: v for k, v in lead.items() if v is not None})

    return _add


@pytest.fixture
def sampler(settings, integrations):
    return WeeklyReviewSampler(settings, integrations)


def item(i, **kw) -> ReviewItem:
    return ReviewItem(hubspot_lead_id=f"{i:03d}", **kw)


@pytest.mark.parametrize("kw,group", [
    (dict(disqualified_reason="Too small", stripe_customer_id="cus_1"), "too_small"),  # first match wins
    (dict(quickbooks_customer_id="12"), "billing_match"),
    (dict(message="We'd need 12 seats and a quote"), "buying_language"),
    (dict(message="Opening a new office in Leeds"), "buying_language"),
    (dict(message="asdf qwer", message_certainty=0.72), "low_certainty"),
    (dict(message="backlinks for sale", message_certainty=0.95), "random"),
])
def test_groups(kw, group):
    assert classify_group(item(1, **kw), low_certainty=0.8) == group


def test_select_caps_groups_and_fills_randomly():
    items = ([item(i, group="too_small") for i in range(10)] + [item(100 + i, group="billing_match") for i in range(2)]
             + [item(200 + i, group="random") for i in range(30)])
    chosen = select(items, size=15, per_group=3, rng=random.Random("2026-W46"))
    assert len(chosen) == 15
    groups = [c.group for c in chosen]
    assert groups[:3] == ["too_small"] * 3 and groups[3:5] == ["billing_match"] * 2
    assert groups.count("random") == 10
    assert len({c.hubspot_lead_id for c in chosen}) == 15
    # Same seed, same sample; different week, different random fill.
    assert select(items, 15, 3, random.Random("2026-W46")) == chosen
    assert select(items, 15, 3, random.Random("2026-W47")) != chosen


def test_select_never_exceeds_size():
    items = [item(i, group=g) for i, g in enumerate(["too_small"] * 9 + ["billing_match"] * 9)]
    assert len(select(items, size=4, per_group=3, rng=random.Random(1))) == 4


async def test_run_filters_marks_and_writes_csv(sampler, add, fake, tmp_path):
    small = add(**{"ledgerline_disqualified_reason": "Too small"})
    billing = add(**{P.STRIPE_CUSTOMER_ID: "cus_C1"})
    buying = add(message="How much for 20 seats?")
    low = add(message="hmm", **{P.MESSAGE_CERTAINTY: "0.71"})
    plain = add(message="backlinks", **{P.MESSAGE_CERTAINTY: "0.95"})
    add(created=OLD)                                                        # older than 7 days
    add(**{P.WEEKLY_REVIEW: "true"})                                        # already reviewed
    add(**{P.CATEGORY: "ICP-LEAD", P.DISQUALIFIED: "false", "hs_pipeline_stage": "Working"})  # not NO-GO
    explicit_false = add(**{P.WEEKLY_REVIEW: "false"})

    chosen = await sampler.run(NOW, execute=True)
    by_id = {c.hubspot_lead_id: c.group for c in chosen}
    assert by_id == {small: "too_small", billing: "billing_match", buying: "buying_language", low: "low_certainty",
                     plain: "random", explicit_false: "random"}
    assert all(fake.leads[i]["properties"][P.WEEKLY_REVIEW] == "true" for i in by_id)

    path = tmp_path / "weekly_review.csv"
    write_weekly_review_csv(path, chosen)
    rows = list(csv.DictReader(path.open()))
    assert {r["hubspot_lead_id"] for r in rows} == set(by_id)
    assert rows[0]["reviewer_agreed"] == "" and rows[0]["marked"] == "true"
    assert next(r for r in rows if r["hubspot_lead_id"] == buying)["message"] == "How much for 20 seats?"

    assert await sampler.run(NOW, execute=True) == []  # marked leads don't come back next run


async def test_dry_run_marks_nothing(sampler, add, fake):
    lid = add()
    (chosen,) = await sampler.run(NOW, execute=False)
    assert not chosen.marked and P.WEEKLY_REVIEW not in fake.leads[lid]["properties"]


async def test_at_most_15(sampler, add):
    for _ in range(40):
        add(**{"ledgerline_disqualified_reason": "Too small"})
    assert len(await sampler.run(NOW)) == 15


async def test_processing_defaults_flags_to_false_without_overwriting(pipeline, integrations, fake):
    from ledgerline_pipeline.pipeline import load_lead

    contact = {"email": "x@seo.example", "company": "Rank Co", "message": "backlinks for sale"}
    new = fake.add_inbound_lead(contact)
    reviewed = fake.add_inbound_lead(contact, {P.WEEKLY_REVIEW: "true", P.REVIEWER_AGREED: "true"})
    for lid in (new, reviewed):
        await pipeline.run(await load_lead(integrations.hubspot, lid))
    assert (fake.leads[new]["properties"][P.WEEKLY_REVIEW], fake.leads[new]["properties"][P.REVIEWER_AGREED]) == (
        "false", "false")
    assert fake.leads[reviewed]["properties"][P.REVIEWER_AGREED] == "true"  # a reviewer's answer is kept



@pytest.mark.parametrize("created,included", [
    ("2026-11-02T23:59:59.000Z", False),  # before the window
    ("2026-11-03T00:00:00.000Z", True),   # first moment
    ("2026-11-09T23:59:59.000Z", True),   # the chosen date is included in full
    ("2026-11-10T00:00:00.000Z", False),  # after the chosen date: excluded
    ("2026-11-20T10:00:00.000Z", False),
])
async def test_window_ends_with_the_chosen_date(sampler, add, created, included):
    lid = add(created=created)
    chosen = await sampler.run(date(2026, 11, 9))
    assert (lid in {c.hubspot_lead_id for c in chosen}) is included


def test_window_bounds(sampler):
    since, until = sampler.window(date(2026, 11, 9))
    assert (since, until) == (datetime(2026, 11, 3, tzinfo=UTC), datetime(2026, 11, 10, tzinfo=UTC))
    now = datetime(2026, 12, 2, 15, 30, tzinfo=UTC)
    assert sampler.window(now=now) == (datetime(2026, 11, 25, 15, 30, tzinfo=UTC), now)  # rolling default


def test_seed_is_the_week_of_the_chosen_date(sampler, monkeypatch):
    seen = {}
    import ledgerline_pipeline.pipeline.weekly_review as wr

    real = wr.random.Random
    monkeypatch.setattr(wr.random, "Random", lambda seed: seen.setdefault("seed", seed) and real(seed))
    import asyncio

    asyncio.run(sampler.run(date(2026, 11, 8)))  # Sunday of ISO week 45
    assert seen["seed"] == "2026-W45"


def test_cli_date_option(tmp_path):
    from typer.testing import CliRunner

    from ledgerline_pipeline.cli import app

    for flag in ("--date", "--today"):
        res = CliRunner().invoke(app, ["weekly-review", flag, "2026-11-09", "-o", str(tmp_path / "w.csv")])
        assert res.exit_code == 0, res.output
        assert "2026-11-03 00:00 to 2026-11-10 00:00 UTC" in res.output
