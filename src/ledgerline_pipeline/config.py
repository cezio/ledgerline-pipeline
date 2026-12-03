"""Runtime configuration, read from environment variables (prefix ``LEDGERLINE_``) or a ``.env`` file."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

TransportMode = Literal["mock", "http"]
Effort = Literal["low", "medium", "high", "xhigh", "max", "default"]
"""`default` sends no effort and leaves it to the model's own default."""

DEFAULT_TEAM_FILE = Path(__file__).resolve().parent / "data" / "team.toml"
DEFAULT_FOLLOWUPS_FILE = Path(__file__).resolve().parent / "data" / "followups.toml"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LEDGERLINE_", env_file=".env", extra="ignore")

    # --- data & routing ------------------------------------------------------------------------
    data_dir: Path | None = None
    """Data room root. Enables the CSV sources (customers, contacts, lead history, tickets) and seeds the mocks."""
    team_file: Path = DEFAULT_TEAM_FILE
    """Routing directory (AEs, AMs, support agents, competitors). Override with your own copy."""

    sdr_owners: list[str] = []
    """Lead owners whose leads the pipeline may re-status: names (as in the `owner` column) and/or HubSpot owner IDs.
    A lead owned by anyone else keeps its status and reason; one with no owner yet counts as the SDR queue.
    Empty list = no restriction."""
    protected_statuses: list[str] = ["Nurture", "Unresponsive", "Converted to opportunity"]
    """Initial lead statuses the pipeline never changes (status and reason are kept), even on SDR-owned leads.
    Names as in the leads' status column; case-insensitive."""
    ex_sales_account_manager: str = ""
    """Who EX-SALES leads (existing customers asking about plans, seats, features) are assigned to: an account
    manager's name or HubSpot owner ID from the team file. Empty = the team file's default account manager."""
    customer_matchers: list[str] = ["hubspot", "stripe", "quickbooks", "csv"]
    """Existing-customer checks to run, all in parallel. `csv` needs `data_dir`."""
    duplicate_window_days: int = 30
    """A lead from the same email within this many days is a duplicate."""
    personal_email_domains: list[str] = [
        "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
        "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "mailinator.com", "tempmail.com",
        # data room equivalents
        "gmail.example", "outlook.example", "yahoo.example", "hotmail.example", "mailinator.example",
        "tempmail.example",
    ]

    # --- transport -----------------------------------------------------------------------------
    transport_mode: TransportMode = "mock"
    """`mock` serves every integration from an in-memory fake; `http` calls the real APIs."""
    http_timeout_s: float = 20.0

    # --- LLM -----------------------------------------------------------------------------------
    llm_mode: str = "mock"
    """LLM backend type, a name registered in `pipeline.llm_backends`: `mock` (local heuristics) or `anthropic`."""
    llm_api_key: SecretStr | None = None
    """API key for the selected LLM provider. Unset = the provider's own default (e.g. ANTHROPIC_API_KEY)."""
    llm_model: str | None = None
    """Model ID for the selected backend. Unset = the backend's default (Anthropic: `claude-haiku-5-5`)."""
    llm_effort: Effort = "low"
    """How much the model reasons before answering. `low` suits short classification; `default` = model default."""
    llm_server_fallback: bool = False
    """Retry on a fallback model when a safety classifier declines. Supported on Opus/Sonnet/Fable, not Haiku."""
    llm_concurrency: int = 4
    llm_prompt_cache: Literal["off", "5m", "1h"] = "5m"
    """Prompt caching of the classifier's system prompt (Anthropic): cache lifetime, or `off`."""

    # --- HubSpot -------------------------------------------------------------------------------
    hubspot_base_url: str = "https://api.hubapi.com"
    hubspot_token: SecretStr | None = None
    hubspot_client_secret: SecretStr | None = None
    """App client secret, used to verify `X-HubSpot-Signature-v3` on webhooks."""
    hubspot_lead_status_property: str = "hs_pipeline_stage"
    """Lead property holding the lead's status/stage. Check the internal name in your portal."""
    hubspot_lead_working_status: str = "Working"
    """Value of that property meaning an AE is working the lead. For a pipeline stage this is the stage ID."""
    hubspot_lead_reason_property: str = "ledgerline_disqualified_reason"
    """Lead property the disqualification reason is written to (e.g. "Spam or test")."""
    hubspot_status_map: dict[str, str] = {}
    """Status name (Working, Disqualified, Duplicate, ...) -> the value HubSpot stores, e.g. a pipeline stage ID.
    Unmapped statuses are written as-is."""
    hubspot_lead_message_property: str = ""
    """Optional lead property holding that lead's own form message. HubSpot keeps the message on the contact and
    overwrites it with each form fill, so without this, earlier leads of the same person have no message of their
    own. Empty = read the contact's message."""
    previous_leads_lookup: int = 3
    """For the repeat-submission rule on a single HubSpot lead: how many earlier leads of the contact to fetch and
    categorize (dry run). 0 = off."""
    hubspot_lead_nurture_status: str = "Nurture"
    """Value of the status property for leads moved to nurture after an unanswered follow-up sequence."""
    hubspot_invite_email_id: int = 0
    """ID of the transactional email built from the 'Reply to demo request' template in source-data/docs/templates/sdr.md."""

    # --- follow-up sequence ---------------------------------------------------------------------
    hubspot_followup_email_ids: list[int] = [0, 0, 0]
    """Transactional email IDs for follow-up 1 (customer story), 2 (another time) and 3 (short final note)."""
    followups_file: Path = DEFAULT_FOLLOWUPS_FILE
    """Customer stories by firm type, used in follow-up 1."""
    followup_1_after_business_days: int = 2
    """Follow-up 1: this many working days after the invitation."""
    followup_2_after_business_days: int = 3
    """Follow-up 2: this many working days after follow-up 1 (3-4 calendar days, 5 across a weekend)."""
    followup_3_after_days: int = 10
    """Final note: on or after this calendar day from the invitation (and at least 2 working days after #2)."""
    followup_nurture_after_business_days: int = 3
    """Move to nurture ("no response") this many working days after the final note."""
    holidays: list[date] = []
    """Days that don't count as working days and on which nothing is sent."""
    hubspot_reply_properties: list[str] = ["hs_sales_email_last_replied"]
    """Contact date properties that mean the person replied."""
    hubspot_booking_properties: list[str] = ["engagements_last_meeting_booked"]
    """Contact date properties that mean the person booked a meeting."""

    # --- Stripe --------------------------------------------------------------------------------
    stripe_base_url: str = "https://api.stripe.com"
    stripe_api_key: SecretStr | None = None
    stripe_webhook_secret: SecretStr | None = None

    # --- QuickBooks Online ---------------------------------------------------------------------
    quickbooks_base_url: str = "https://sandbox-quickbooks.api.intuit.com"
    quickbooks_access_token: SecretStr | None = None
    quickbooks_realm_id: str | None = None
    quickbooks_minor_version: int = 75

    # --- Zendesk -------------------------------------------------------------------------------
    zendesk_base_url: str = "https://ledgerline.zendesk.com"
    zendesk_email: str | None = None
    zendesk_api_token: SecretStr | None = None

    # --- Slack ---------------------------------------------------------------------------------
    slack_base_url: str = "https://slack.com/api"
    slack_bot_token: SecretStr | None = None
    slack_channel_leads: str = "#inbound-leads"
    slack_channel_account_management: str = "#account-management"
    slack_channel_support: str = "#support-escalations"

    # --- weekly review of NO-GO leads ------------------------------------------------------------
    weekly_review_size: int = 15
    """At most this many leads in the weekly sample."""
    weekly_review_per_group: int = 3
    """At most this many from each priority group (too small, Stripe/QuickBooks, buying language, low certainty)."""
    weekly_review_days: int = 7
    weekly_review_low_certainty: float = 0.8
    """A message read below this certainty counts as "low certainty"."""

    # --- logging ------------------------------------------------------------------------------
    log_level: str = "INFO"
    """DEBUG adds one line per source in the describe step."""
    log_format: Literal["text", "json"] = "text"

    # --- web -----------------------------------------------------------------------------------
    web_classify_max_rows: int = 5000
    """Largest CSV (in rows) `POST /classify` accepts. Each row with a message is one LLM call."""
    form_webhook_token: SecretStr | None = None
    """Shared secret expected in `X-Ledgerline-Token` on the website form webhook. Unset = not checked."""


@lru_cache
def get_settings() -> Settings:
    return Settings()
