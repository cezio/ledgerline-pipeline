"""Domain models shared by the pipeline steps, CLI and web app."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ------------------------------------------------------------------------------------------ input
class Lead(BaseModel):
    """One lead record. Field names mirror `sales/leads.csv`, plus the HubSpot IDs when it came from HubSpot."""

    model_config = ConfigDict(extra="ignore")

    lead_id: str
    created_at: datetime | None = None
    source_form: str = ""
    channel: str = ""
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    company: str = ""
    job_title: str = ""
    country: str = ""
    company_size_reported: str = ""
    message: str = ""
    status: str = ""
    owner: str = ""
    disqualified_reason: str = ""
    hubspot_lead_id: str | None = None
    hubspot_contact_id: str | None = None
    hubspot_owner_id: str | None = None
    """The lead's owner in HubSpot (set when the lead was loaded from HubSpot)."""
    source_row: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    """The record exactly as read (all CSV columns), for writing it back out next to the outcome."""

    @field_validator("created_at", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        return None if v in ("", None) else v

    @property
    def email_domain(self) -> str:
        return self.email.rsplit("@", 1)[-1].lower() if "@" in self.email else ""


# ------------------------------------------------------------------------------------------ step 1: describe
class CustomerMatch(BaseModel):
    """One existing-customer hit from one matcher backend."""

    backend: str  # hubspot | stripe | quickbooks | csv | ...
    customer_id: str
    name: str = ""
    matched_on: str  # email | domain | company_name
    account_manager: str | None = None

    @property
    def ref(self) -> str:
        return f"{self.backend}/{self.customer_id}"


class CompanyData(BaseModel):
    """Firmographics from a company lookup (HubSpot company API)."""

    source: str
    name: str = ""
    domain: str = ""
    city: str = ""
    country: str = ""
    industry: str = ""
    employees: int | None = None


class MessageIntent(StrEnum):
    SUPPORT = "support"
    VENDOR_PITCH = "vendor_pitch"
    PURCHASE = "purchase"
    SPAM = "spam"
    STUDENT_RESEARCH = "student_research"
    COMPETITOR = "competitor"
    UNCLEAR = "unclear"


class MessageCheck(BaseModel):
    """What the LLM reads from the free-text message."""

    intent: MessageIntent
    certainty: float = Field(ge=0, le=1, description="0-1 certainty in `intent`.")
    is_upgrade_or_plan_change: bool = Field(
        default=False, description="Asks about seats, upgrade, downgrade, plan or contract changes, or more features."
    )
    is_repeat_no_reply: bool = Field(
        default=False,
        description="The sender says this is another attempt or a resubmission because nobody got back to them.",
    )
    summary: str = Field(description="One short sentence describing what the sender wants.")


class LLMUsage(BaseModel):
    """Token usage of the message check (summed over the requests of one agent run)."""

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    requests: int = 0
    duration_ms: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class IcpTier(StrEnum):
    MATCH = "match"
    POSSIBLE = "possible"
    """No criterion failed, but at least one could not be checked (missing data)."""
    NO_MATCH = "no_match"


class IcpResult(BaseModel):
    tier: IcpTier
    industry: str
    failed: list[str] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)


class LeadProfile(BaseModel):
    """The lead plus everything the describe step learned about it."""

    lead: Lead
    customer_matches: list[CustomerMatch] = Field(default_factory=list)
    previous_leads_count: int = 0
    previous_leads_same_email_recent: int = 0
    previous_lead_id: str | None = None
    """The most recent earlier lead from the same email, if any."""
    previous_lead_category: str | None = None
    """That lead's category, when it was categorized in the same run (batch). Set by the pipeline."""
    company_data: CompanyData | None = None
    is_no_company: bool = False
    is_personal_email: bool = False
    is_competition: bool = False
    is_student: bool = False
    is_junk: bool = False
    message_check: MessageCheck | None = None
    llm_usage: LLMUsage | None = None
    icp: IcpResult
    errors: list[str] = Field(default_factory=list)
    """Sources that failed. The lead is still described from the ones that worked."""

    @property
    def existing_customer_id(self) -> str:
        """All matches as `backend/customer_id`, `;`-separated."""
        return ";".join(dict.fromkeys(m.ref for m in self.customer_matches))

    @property
    def is_existing_customer(self) -> bool:
        return bool(self.customer_matches)

    @property
    def is_duplicate(self) -> bool:
        return self.previous_leads_same_email_recent > 0

    @property
    def message_with_support(self) -> str:
        """`support:0.85` / `vendor_pitch:0.90` when the message reads that way, else empty."""
        m = self.message_check
        if m and m.intent in (MessageIntent.SUPPORT, MessageIntent.VENDOR_PITCH):
            return f"{m.intent.value}:{m.certainty:.2f}"
        return ""

    def match_for(self, backend: str) -> CustomerMatch | None:
        return next((m for m in self.customer_matches if m.backend == backend), None)

    @property
    def account_manager(self) -> str | None:
        return next((m.account_manager for m in self.customer_matches if m.account_manager), None)

    @property
    def employees(self) -> int | None:
        if self.company_data and self.company_data.employees is not None:
            return self.company_data.employees
        low = self.lead.company_size_reported.split("-")[0].rstrip("+")
        return int(low) if low.isdigit() else None


# ------------------------------------------------------------------------------------------ step 2: categorize
class Category(StrEnum):
    ICP_LEAD = "ICP-LEAD"
    NON_ICP_LEAD = "NON-ICP LEAD"
    EX_SALES = "EX-SALES"
    EX_SUPPORT = "EX-SUPPORT"
    REVIEW = "REVIEW"
    NO_GO = "NO-GO LEAD"


class Categorization(BaseModel):
    category: Category
    reasons: list[str]
    disqualified_reason: str | None = None
    """Set for NO-GO leads: duplicate, student, competition, spam, vendor pitch."""
    status: str | None = None
    """The CRM lead status this category implies (leads.csv vocabulary). None = leave unchanged."""
    status_reason: str | None = None
    """The CRM disqualified_reason that goes with `status` ("" = none). None = leave unchanged."""
    carries_category: str | None = None
    """For a repeat submission routed to REVIEW: the earlier lead's buyer category (ICP-LEAD / NON-ICP LEAD), which a
    later attempt from the same person should see instead of REVIEW."""


class StatusChange(BaseModel):
    """The lead's status before the pipeline, and whether the pipeline's category changes it."""

    initial_status: str
    initial_disqualification_reason: str
    new_status: str
    new_disqualification_reason: str
    status_changed: bool
    reason_changed: bool
    status_locked: bool = False
    """True if the status was kept because the lead's owner is not an SDR."""
    status_protected: bool = False
    """True if the status was kept because the initial status is protected (e.g. Nurture)."""
    matches_initial: bool | None
    """True if the category agrees with the lead's earlier status and reason. None if the category implies no status."""


# ------------------------------------------------------------------------------------------ step 3: process
class ActionResult(BaseModel):
    status_change: StatusChange | None = Field(default=None, exclude=True)
    current_properties: dict[str, str] = Field(default_factory=dict, exclude=True)
    """The HubSpot lead's properties before this run (empty if the lead isn't in HubSpot)."""
    """The status decision for this lead, so handlers can see the status it will end up with."""
    actions: list[str] = Field(default_factory=list)
    """Human-readable log of what was done, e.g. `hubspot: owner -> Nick Ferraro`."""
    hubspot_properties: dict[str, str] = Field(default_factory=dict)
    """What was (or, in a dry run, would be) written to the HubSpot lead."""
    zendesk_ticket_id: str | None = None
    invited_by: str | None = None
    status_written: str | None = None
    """`old -> new (reason)` when the lead status was written to HubSpot."""
    skipped: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class LeadOutcome(BaseModel):
    profile: LeadProfile
    categorization: Categorization
    result: ActionResult | None = None
    """None when the pipeline ran with `execute=False`."""
    status_change: StatusChange | None = None
    call_invitation: bool = False
    """The lead triggers (or, in a dry run, would trigger) the call invitation email."""
    call_invitation_reason: str = ""
    """Who sends it, or why it isn't sent."""
