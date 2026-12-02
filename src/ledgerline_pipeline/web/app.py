"""FastAPI app: webhook receivers for HubSpot (new leads), the website form and Stripe."""

from __future__ import annotations

import csv
import io
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel

from ..config import Settings, get_settings
from ..integrations import Integrations
from ..integrations import hubspot_props as P
from ..logging_setup import configure_logging
from ..models import Lead, LeadOutcome
from ..pipeline import LeadPipeline, load_lead
from ..pipeline.ingest import outcomes_csv_text, read_leads_text
from ..team import Team
from .signatures import verify_hubspot_v3, verify_stripe

log = logging.getLogger(__name__)

HUBSPOT_LEAD_OBJECT_TYPE = "0-136"


class FormSubmission(BaseModel):
    """Payload posted by the website's contact-sales / demo-request forms."""

    email: str
    first_name: str = ""
    last_name: str = ""
    company: str = ""
    job_title: str = ""
    country: str = ""
    company_size_reported: str = ""
    message: str = ""
    source_form: str = "contact_sales"
    channel: str = ""


def _pipeline(request: Request) -> LeadPipeline:
    return request.app.state.pipeline


def _integrations(request: Request) -> Integrations:
    return request.app.state.integrations


Pipeline = Annotated[LeadPipeline, Depends(_pipeline)]
Integ = Annotated[Integrations, Depends(_integrations)]


def _lead_events(events: list[dict[str, Any]], watched_properties: set[str]) -> tuple[list[str], list[str]]:
    """(created, updated) lead IDs from a HubSpot webhook batch.

    Created: `object.creation` on the lead object (or a `lead.creation` alias).
    Updated: `object.propertyChange` (or `lead.propertyChange`) on one of `watched_properties`.
    A lead created in the same batch is only processed as created.
    """
    created: set[str] = set()
    updated: set[str] = set()
    for e in events:
        kind = e.get("subscriptionType", "")
        is_lead = str(e.get("objectTypeId")) == HUBSPOT_LEAD_OBJECT_TYPE or kind.startswith("lead.")
        if not is_lead or "objectId" not in e:
            continue
        if kind in ("object.creation", "lead.creation"):
            created.add(str(e["objectId"]))
        elif kind in ("object.propertyChange", "lead.propertyChange") and e.get("propertyName") in watched_properties:
            updated.add(str(e["objectId"]))
    return sorted(created), sorted(updated - created)


def create_app(settings: Settings | None = None, integrations: Integrations | None = None,
               team: Team | None = None) -> FastAPI:
    settings = settings or get_settings()
    if not logging.getLogger().handlers:  # tests and embedding apps keep their own logging
        configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        t = team or Team.load(settings.team_file)
        integ = integrations or Integrations.from_settings(settings, owner_ids=t.owner_ids_by_name())
        app.state.settings = settings
        app.state.integrations = integ
        app.state.pipeline = LeadPipeline.from_settings(settings, integ, t)
        yield
        await integ.aclose()

    app = FastAPI(title="Ledgerline lead pipeline", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        backend = app.state.pipeline.describer.classifier.backend
        t = app.state.pipeline.llm_totals
        return {"status": "ok", "transport": settings.transport_mode, "llm": settings.llm_mode,
                "llm_model": backend.model_name, "llm_effort": settings.llm_effort,
                "llm_calls": t.calls, "llm_tokens": t.total_tokens}

    # -------------------------------------------------------------------- HubSpot: new leads
    @app.post("/webhooks/hubspot")
    async def hubspot_webhook(
        request: Request,
        background: BackgroundTasks,
        pipe: Pipeline,
        integ: Integ,
        x_hubspot_signature_v3: Annotated[str | None, Header()] = None,
        x_hubspot_request_timestamp: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        raw = await request.body()
        if settings.hubspot_client_secret:
            ok = verify_hubspot_v3(
                client_secret=settings.hubspot_client_secret.get_secret_value(),
                method=request.method,
                uri=str(request.url),  # behind a proxy, make sure this is the public URL HubSpot called
                body=raw,
                timestamp=x_hubspot_request_timestamp or "",
                signature=x_hubspot_signature_v3 or "",
            )
            if not ok:
                raise HTTPException(401, "invalid HubSpot signature")
        watched = {settings.hubspot_lead_status_property, P.OWNER}
        created, updated = _lead_events(json.loads(raw or b"[]"), watched)
        for lead_id in created:
            background.add_task(_process_hubspot_lead, pipe, integ, lead_id)
        for lead_id in updated:
            background.add_task(_process_hubspot_lead_update, pipe, lead_id)
        # HubSpot expects a fast 2xx; the work happens after the response is sent.
        return {"accepted": len(created) + len(updated), "created": len(created), "updated": len(updated)}

    # -------------------------------------------------------------------- website form (direct)
    @app.post("/webhooks/leads")
    async def form_lead(
        body: FormSubmission,
        pipe: Pipeline,
        execute: bool = True,
        x_ledgerline_token: Annotated[str | None, Header()] = None,
    ) -> LeadOutcome:
        """Run a form submission straight through the pipeline. With no HubSpot lead ID, HubSpot writes are skipped."""
        if settings.form_webhook_token and x_ledgerline_token != settings.form_webhook_token.get_secret_value():
            raise HTTPException(401, "bad token")
        lead = Lead(lead_id=f"W{uuid.uuid4().hex[:10]}", created_at=datetime.now(UTC), **body.model_dump())
        return await pipe.run(lead, execute=execute)

    # -------------------------------------------------------------------- CSV classification (frontend)
    @app.post(
        "/classify",
        response_class=Response,
        responses={200: {"content": {"text/csv": {}}, "description": "outcomes.csv"}},
    )
    async def classify_csv(request: Request, pipe: Pipeline) -> Response:
        """Describe and categorize every row of a CSV in the leads.csv format; return outcomes.csv.

        Send the CSV as the request body (`Content-Type: text/csv`). This is a dry run: no emails, tickets,
        Slack posts or HubSpot writes, whatever the categories.
        """
        try:
            text = (await request.body()).decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, "the file is not UTF-8 text") from None
        header = next(csv.reader(io.StringIO(text.lstrip("\ufeff"))), [])
        if not set(header) & {"email", "company", "message", "lead_id"}:
            raise HTTPException(400, "this doesn't look like leads.csv: expected columns such as email, company, message")
        leads = read_leads_text(text)
        if not leads:
            raise HTTPException(400, "the CSV has a header but no rows")
        if len(leads) > settings.web_classify_max_rows:
            raise HTTPException(413, f"{len(leads)} rows; the limit is {settings.web_classify_max_rows}")
        outcomes = await pipe.run_many(leads, execute=False)
        tokens = sum(o.profile.llm_usage.total_tokens for o in outcomes if o.profile.llm_usage)
        log.info("classify: %d rows, %d LLM tokens", len(outcomes), tokens)
        return Response(
            outcomes_csv_text(outcomes),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="outcomes.csv"',
                "X-Ledgerline-Rows": str(len(outcomes)),
                "X-Ledgerline-LLM-Tokens": str(tokens),
            },
        )

    # -------------------------------------------------------------------- Stripe
    @app.post("/webhooks/stripe")
    async def stripe_webhook(
        request: Request, stripe_signature: Annotated[str | None, Header()] = None
    ) -> dict[str, Any]:
        raw = await request.body()
        if settings.stripe_webhook_secret and not verify_stripe(
            secret=settings.stripe_webhook_secret.get_secret_value(), body=raw, header=stripe_signature or ""
        ):
            raise HTTPException(400, "invalid Stripe signature")
        event = json.loads(raw)
        # Hook point: subscription changes tell the pipeline who is (no longer) a customer.
        log.info("stripe event %s %s", event.get("type"), event.get("id"))
        return {"received": True, "type": event.get("type")}

    return app


async def _process_hubspot_lead(pipe: LeadPipeline, integ: Integrations, lead_id: str) -> None:
    try:
        lead = await load_lead(integ.hubspot, lead_id, settings=pipe.processor.settings)
        outcome = await pipe.run(lead, execute=True)
    except Exception:
        log.exception("processing HubSpot lead %s failed", lead_id)
        return
    log.info("hubspot lead %s -> %s (%s)", lead_id, outcome.categorization.category.value,
             "; ".join(outcome.result.actions if outcome.result else []))


async def _process_hubspot_lead_update(pipe: LeadPipeline, lead_id: str) -> None:
    try:
        outcome = await pipe.on_lead_updated(lead_id)
    except Exception:
        log.exception("handling update of HubSpot lead %s failed", lead_id)
        return
    log.info("hubspot lead %s updated -> %s", lead_id, outcome.reason)
