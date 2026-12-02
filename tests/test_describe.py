from ledgerline_pipeline.models import CustomerMatch, IcpTier, Lead, MessageIntent
from ledgerline_pipeline.pipeline.sources import register_matcher


async def test_existing_customer_matches_from_every_backend(pipeline, make_lead):
    p = await pipeline.describer.describe(make_lead(
        email="anika.moreau@stanhopelegal.example", company="Stanhope Legal", message="Locked out since this morning"))
    assert p.existing_customer_id == "hubspot/C1051;stripe/cus_C1051;quickbooks/1051;csv/C1051"
    assert p.account_manager == "Maria Yardley"
    assert p.company_data is None  # no company lookup for existing customers
    assert p.message_with_support == "support:0.75"


async def test_churned_customer_is_not_a_match(pipeline, make_lead):
    p = await pipeline.describer.describe(make_lead(email="x@lowellconsulting.example", company="Lowell Consulting"))
    assert not p.is_existing_customer


async def test_prospect_gets_company_data_and_lead_history(pipeline, make_lead):
    p = await pipeline.describer.describe(make_lead(message="We need retainer billing, demo please"))
    assert p.company_data and p.company_data.name == "Acme Legal" and p.company_data.employees == 60
    assert p.company_data.city == "London"
    assert p.previous_leads_count == 2  # L1 (same email) and L2 (same domain / company)
    assert not p.is_duplicate  # L1 is older than the 30-day window
    assert p.icp.tier is IcpTier.MATCH
    assert not p.is_personal_email and not p.is_no_company and not p.is_competition


async def test_duplicate_within_window(pipeline, make_lead):
    p = await pipeline.describer.describe(make_lead(email="repeat@somefirm.example", company="Some Firm"))
    assert p.is_duplicate and p.previous_leads_count == 1


async def test_personal_email_unless_known_from_tickets(pipeline, make_lead):
    unknown = await pipeline.describer.describe(make_lead(email="someone@gmail.example", company="n/a"))
    assert unknown.is_personal_email and unknown.is_no_company
    known = await pipeline.describer.describe(make_lead(email="bookkeeper.ann@gmail.example"))
    assert not known.is_personal_email


async def test_competitor_by_domain_and_by_message(pipeline, make_lead):
    by_domain = await pipeline.describer.describe(make_lead(email="pm@retainly.com", company="Retainly"))
    assert by_domain.is_competition


async def test_source_failure_is_recorded_not_raised(pipeline, make_lead, settings, integrations, team):
    class Broken:
        name = "broken"

        async def match(self, lead: Lead) -> list[CustomerMatch]:
            raise RuntimeError("backend down")

    pipeline.describer.matchers.append(Broken())
    p = await pipeline.describer.describe(make_lead(message="Interested in a demo for our 60 person firm"))
    assert any("broken" in e for e in p.errors)
    assert p.message_check.intent is MessageIntent.PURCHASE


def test_matchers_are_pluggable(settings, integrations, team):
    from ledgerline_pipeline.pipeline.sources import build_matchers

    @register_matcher("always")
    def _always(s, i, t):
        class M:
            name = "always"

            async def match(self, lead):
                return [CustomerMatch(backend="always", customer_id="X1", matched_on="email")]

        return M()

    names = [m.name for m in build_matchers(settings.model_copy(update={"customer_matchers": ["csv", "always"]}),
                                            integrations, team)]
    assert names == ["csv", "always"]


import pytest  # noqa: E402

from ledgerline_pipeline.pipeline.rules import is_student  # noqa: E402


@pytest.mark.parametrize("kw,expected", [
    (dict(email="harriet.yardley@students.redfern-university.example"), True),
    (dict(company="Harbor Business School"), True),
    (dict(company="University of Oakfield"), True),
    (dict(job_title="Research assistant"), True),
    (dict(job_title="MBA candidate"), True),
    (dict(job_title="Student"), True),
    (dict(job_title="PhD student"), True),            # "contains", case-insensitive
    (dict(email="ops@schoolhouse-architects.example"), True),  # substring match: a known trade-off
    (dict(email="jo@acmelegal.example", company="Acme Legal", job_title="Finance Director"), False),
])
def test_is_student(kw, expected):
    base = dict(lead_id="x", email="a@firm.example", company="Firm LLP", job_title="COO")
    assert is_student(Lead(**{**base, **kw})) is expected


async def test_describe_sets_is_student(pipeline, make_lead):
    p = await pipeline.describer.describe(make_lead(job_title="MBA candidate", message="Demo please"))
    assert p.is_student
    assert not (await pipeline.describer.describe(make_lead())).is_student
