"""Integration layer: builds every external client on the configured transport."""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Settings
from ..transport import HttpxTransport, Transport
from .fake_backend import FakeBackend
from .hubspot import HubSpotClient
from .quickbooks import QuickBooksClient
from .slack import SlackClient
from .stripe import StripeClient
from .zendesk import ZendeskClient


def _secret(s) -> str | None:
    return s.get_secret_value() if s is not None else None


@dataclass
class Integrations:
    hubspot: HubSpotClient
    stripe: StripeClient
    quickbooks: QuickBooksClient
    zendesk: ZendeskClient
    slack: SlackClient
    fake: FakeBackend | None = None
    """Set in mock mode so tests and the CLI can inspect what was written."""

    @classmethod
    def from_settings(
        cls, settings: Settings, fake: FakeBackend | None = None, owner_ids: dict[str, str] | None = None
    ) -> Integrations:
        if settings.transport_mode == "mock":
            if fake is None:
                fake = FakeBackend.from_data_dir(settings.data_dir, owner_ids) if settings.data_dir else FakeBackend()
            return cls.build(
                settings,
                hubspot=fake.hubspot_transport(),
                stripe=fake.stripe_transport(),
                quickbooks=fake.quickbooks_transport(),
                zendesk=fake.zendesk_transport(),
                slack=fake.slack_transport(),
                fake=fake,
            )
        return cls.build(settings)

    @classmethod
    def build(
        cls,
        settings: Settings,
        *,
        hubspot: Transport | None = None,
        stripe: Transport | None = None,
        quickbooks: Transport | None = None,
        zendesk: Transport | None = None,
        slack: Transport | None = None,
        fake: FakeBackend | None = None,
    ) -> Integrations:
        """Build clients with explicit transports; any left as None gets a real HTTP transport."""

        def http() -> Transport:
            return HttpxTransport(settings.http_timeout_s)

        s = settings
        return cls(
            hubspot=HubSpotClient(hubspot or http(), s.hubspot_base_url, _secret(s.hubspot_token)),
            stripe=StripeClient(stripe or http(), s.stripe_base_url, _secret(s.stripe_api_key)),
            quickbooks=QuickBooksClient(
                quickbooks or http(), s.quickbooks_base_url, _secret(s.quickbooks_access_token),
                s.quickbooks_realm_id, s.quickbooks_minor_version,
            ),
            zendesk=ZendeskClient(zendesk or http(), s.zendesk_base_url, s.zendesk_email, _secret(s.zendesk_api_token)),
            slack=SlackClient(slack or http(), s.slack_base_url, _secret(s.slack_bot_token)),
            fake=fake,
        )

    async def aclose(self) -> None:
        for c in (self.hubspot, self.stripe, self.quickbooks, self.zendesk, self.slack):
            await c.aclose()


__all__ = [
    "FakeBackend", "HubSpotClient", "Integrations", "QuickBooksClient", "SlackClient", "StripeClient", "ZendeskClient",
]
