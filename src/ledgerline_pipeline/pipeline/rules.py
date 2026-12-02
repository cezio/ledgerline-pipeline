"""Deterministic rules: junk detection and the ideal customer profile (source-data/docs/icp.md, April 2025)."""

from __future__ import annotations

import re

from ..models import CompanyData, IcpResult, IcpTier, Lead

PLACEHOLDER_COMPANIES = {"", "n/a", "na", "none", "test", "asdf", "-", "stealth", "independent consultant", "self"}
JUNK_MESSAGE = re.compile(r"^\s*([.\-_?!]+|test|asdf\w*|qwer\w*|hi|hello|x+|a+)\s*$", re.I)

ICP_INDUSTRIES: list[tuple[str, re.Pattern[str]]] = [
    ("law_firm", re.compile(r"\b(Law|Legal|LLP|Solicitors)\b", re.I)),
    ("accounting_firm", re.compile(r"\b(CPAs?|Accountants|Accounting)\b", re.I)),
    ("architecture_practice", re.compile(r"\b(Architects|Architecture|Design Partnership)\b", re.I)),
    ("engineering_consultancy", re.compile(r"\b(Engineers|Engineering)\b", re.I)),
    ("consultancy", re.compile(r"\b(Consulting|Consultancy|Advisory|Strategy)\b", re.I)),
    ("agency", re.compile(r"\b(Agency|Creative|Media|Digital|Studio|Marketing)\b", re.I)),
]
NOT_ICP_INDUSTRY = re.compile(
    r"\b(Technology|IT|University|School|College|Devworks|Labs|Data|Leads|Search|Recruit|Hire|Talent|Expo|"
    r"Sponsorships|Gatherings|Coffee|Supply|Writers|Outreach|Growth|Signal|Developers|Solutions|Retail|Software)\b"
)
ICP_COUNTRIES = {"United States", "United Kingdom", "Canada", "US", "USA", "UK", "CA", "GB"}
ICP_BUYERS = {
    "Finance Director", "Head of Finance", "Controller", "Finance Manager", "Practice Manager",
    "COO", "Director of Operations", "Operations Manager", "Managing Partner",
}
ICP_MIN_EMPLOYEES, ICP_MAX_EMPLOYEES = 10, 1000
ICP_SIZE_BANDS = {"10-19", "20-49", "50-199", "200-499", "500+"}


STUDENT_ORG = re.compile(r"school|university", re.I)
"""In the email address (e.g. `students.redfern-university.example`) or the company name."""
STUDENT_TITLE = re.compile(r"research assistant|mba candidate|student", re.I)


def is_student(lead: Lead) -> bool:
    """Students, academics and researchers: by email or company (school, university) or job title."""
    return bool(
        STUDENT_ORG.search(lead.email) or STUDENT_ORG.search(lead.company) or STUDENT_TITLE.search(lead.job_title)
    )


def is_placeholder_company(company: str) -> bool:
    return company.strip().lower() in PLACEHOLDER_COMPANIES


def is_junk(lead: Lead) -> bool:
    """Obvious test submissions that don't need an LLM call."""
    msg = lead.message.strip()
    if msg and JUNK_MESSAGE.match(msg):
        return True
    return not msg and is_placeholder_company(lead.company)


def infer_industry(text: str) -> tuple[str, bool | None]:
    """Best guess from a company name or an industry label. Returns (industry, in_icp); None = unknown."""
    t = text.strip()
    if not t or is_placeholder_company(t):
        return "unknown", None
    if NOT_ICP_INDUSTRY.search(t):
        return "other", False
    for name, pattern in ICP_INDUSTRIES:
        if pattern.search(t):
            return name, True
    return "unknown", None


def evaluate_icp(lead: Lead, company: CompanyData | None = None) -> IcpResult:
    """Firmographics from the company lookup win over what the person typed into the form."""
    industry, industry_ok = infer_industry(company.industry) if company and company.industry else ("unknown", None)
    if industry_ok is None:
        industry, industry_ok = infer_industry(company.name if company and company.name else lead.company)

    if company and company.employees is not None:
        size_ok: bool | None = ICP_MIN_EMPLOYEES <= company.employees <= ICP_MAX_EMPLOYEES
    else:
        size_ok = None if not lead.company_size_reported else lead.company_size_reported in ICP_SIZE_BANDS

    country = (company.country if company and company.country else "") or lead.country
    checks: dict[str, bool | None] = {
        "industry": industry_ok,
        "size": size_ok,
        "country": None if not country else country in ICP_COUNTRIES,
        "buyer": None if not lead.job_title else lead.job_title in ICP_BUYERS,
    }
    failed = [k for k, v in checks.items() if v is False]
    unknown = [k for k, v in checks.items() if v is None]
    tier = IcpTier.NO_MATCH if failed else IcpTier.POSSIBLE if unknown else IcpTier.MATCH
    return IcpResult(tier=tier, industry=industry, failed=failed, unknown=unknown)
