from datetime import datetime
from pathlib import Path

import pytest

from ledgerline_pipeline.config import Settings
from ledgerline_pipeline.integrations import FakeBackend, Integrations
from ledgerline_pipeline.models import Lead
from ledgerline_pipeline.pipeline import LeadPipeline
from ledgerline_pipeline.team import Team


@pytest.fixture(autouse=True)
def _isolated_from_local_env(tmp_path_factory, monkeypatch):
    """Never read a developer's .env or LEDGERLINE_* variables: no test may reach a real API."""
    import os

    from ledgerline_pipeline.config import get_settings

    for k in list(os.environ):
        if k.startswith("LEDGERLINE_") or k == "ANTHROPIC_API_KEY":
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))  # .env is read from the working directory
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """A miniature data room with the files the CSV sources read."""
    (tmp_path / "customers").mkdir()
    (tmp_path / "sales").mkdir()
    (tmp_path / "support").mkdir()
    (tmp_path / "customers" / "customers.csv").write_text(
        "customer_id,name,website,industry,country,employees,status,account_manager\n"
        "C1051,Stanhope Legal,stanhopelegal.example,Law firm,United States,45,active,Maria Yardley\n"
        "C2000,Quill Media,quillmedia.example,Marketing or creative agency,Canada,25,active,Nadia Sinclair\n"
        "C1001,Lowell Consulting,lowellconsulting.example,Management consultancy,United States,28,churned,Nadia Upton\n"
    )
    (tmp_path / "customers" / "contacts.csv").write_text(
        "contact_id,customer_id,first_name,last_name,email,role,status\n"
        "P1,C1051,Anika,Moreau,anika.moreau@stanhopelegal.example,Admin,active\n"
    )
    (tmp_path / "sales" / "leads.csv").write_text(
        "lead_id,created_at,email,company\n"
        "L1,2026-06-01 10:00,jo@acmelegal.example,Acme Legal\n"
        "L2,2026-10-20 10:00,sam@acmelegal.example,Acme Legal\n"
        "L3,2026-10-25 09:00,repeat@somefirm.example,Some Firm\n"
    )
    (tmp_path / "support" / "tickets.csv").write_text(
        "ticket_id,requester_email\nT1,bookkeeper.ann@gmail.example\n"
    )
    return tmp_path


@pytest.fixture
def settings(data_dir) -> Settings:
    # _env_file=None: tests never read a developer's .env
    return Settings(_env_file=None, transport_mode="mock", llm_mode="mock", data_dir=data_dir)


@pytest.fixture
def team(settings) -> Team:
    return Team.load(settings.team_file)


@pytest.fixture
def fake() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def integrations(settings, fake) -> Integrations:
    return Integrations.from_settings(settings, fake=fake)


@pytest.fixture
def pipeline(settings, integrations, team) -> LeadPipeline:
    return LeadPipeline.from_settings(settings, integrations, team)


@pytest.fixture
def make_lead():
    def _make(**kw) -> Lead:
        base = dict(lead_id="NEW1", created_at=datetime(2026, 11, 2, 9, 0), first_name="Jo", email="jo@acmelegal.example",
                    company="Acme Legal", job_title="Finance Director", country="United Kingdom",
                    company_size_reported="50-199")
        return Lead(**{**base, **kw})

    return _make
