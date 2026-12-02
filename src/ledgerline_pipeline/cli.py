"""Command line: `ledgerline classify | classify-message | process-hubspot-lead | serve`."""

from __future__ import annotations

import asyncio
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from .config import Settings, get_settings
from .integrations import Integrations
from .logging_setup import configure_logging
from .models import Lead
from .pipeline import LeadPipeline, load_lead, read_leads_csv, write_outcomes_csv
from .team import Team
from .transport import TransportError

app = typer.Typer(no_args_is_help=True, help="Ledgerline lead pipeline.")


@app.callback()
def _global_options(
    log_level: Annotated[str | None, typer.Option(help="DEBUG | INFO | WARNING (default from LEDGERLINE_LOG_LEVEL)")] = None,
    log_format: Annotated[str | None, typer.Option(help="text | json (default from LEDGERLINE_LOG_FORMAT)")] = None,
) -> None:
    s = get_settings()
    configure_logging(log_level or s.log_level, log_format or s.log_format)


def _settings(
    transport: str | None,
    llm: str | None,
    data_dir: Path | None,
    model: str | None = None,
    effort: str | None = None,
) -> Settings:
    s = get_settings()
    overrides = {k: v for k, v in {
        "transport_mode": transport, "llm_mode": llm, "data_dir": data_dir, "llm_model": model, "llm_effort": effort,
    }.items() if v}
    if not overrides:
        return s
    # Validate the overrides the same way the environment is validated (model_copy would skip it).
    try:
        return Settings.model_validate({**s.model_dump(), **overrides})
    except ValidationError as e:
        bad = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())
        raise typer.BadParameter(bad) from None


def _date(s: str | None) -> date | None:
    return datetime.strptime(s, "%Y-%m-%d").date() if s else None


def _run[T](settings: Settings, fn: Callable[[LeadPipeline, Integrations], Awaitable[T]]) -> T:
    async def go() -> T:
        team = Team.load(settings.team_file)
        integ = Integrations.from_settings(settings, owner_ids=team.owner_ids_by_name())
        try:
            return await fn(LeadPipeline.from_settings(settings, integ, team), integ)
        finally:
            await integ.aclose()

    try:
        return asyncio.run(go())
    except TransportError as e:
        typer.echo(f"API error: {e.request.method} {e.request.url} -> {e.response.status}", err=True)
        raise typer.Exit(1) from None


TransportOpt = Annotated[str | None, typer.Option(help="mock | http (default from LEDGERLINE_TRANSPORT_MODE)")]
LlmOpt = Annotated[str | None, typer.Option(help="LLM backend: mock | anthropic (default from LEDGERLINE_LLM_MODE)")]
ModelOpt = Annotated[str | None, typer.Option("--model", help="LLM model ID (default from LEDGERLINE_LLM_MODEL, "
                                                               "else the backend's default)")]
EffortOpt = Annotated[str | None, typer.Option("--effort", help="low | medium | high | xhigh | max | default "
                                                                 "(default from LEDGERLINE_LLM_EFFORT)")]
DataDirOpt = Annotated[Path | None, typer.Option(help="Data room root (default from LEDGERLINE_DATA_DIR)")]


@app.command()
def classify(
    leads_csv: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="CSV with the leads.csv columns")],
    out: Annotated[Path, typer.Option("--out", "-o")] = Path("outcomes.csv"),
    since: Annotated[str | None, typer.Option(help="YYYY-MM-DD, inclusive")] = None,
    until: Annotated[str | None, typer.Option(help="YYYY-MM-DD, inclusive")] = None,
    with_message: Annotated[bool, typer.Option("--with-message", help="Only leads with a message")] = False,
    limit: Annotated[int | None, typer.Option(help="Process at most N leads")] = None,
    execute: Annotated[bool, typer.Option(help="Also run step 3: send emails, create tickets, post to Slack, "
                                                 "update HubSpot. Off by default.")] = False,
    transport: TransportOpt = None,
    llm: LlmOpt = None,
    model: ModelOpt = None,
    effort: EffortOpt = None,
    data_dir: DataDirOpt = None,
) -> None:
    """Describe and categorize a batch of leads from CSV; write one row per lead."""
    settings = _settings(transport, llm, data_dir, model, effort)
    leads = list(read_leads_csv(leads_csv, since=_date(since), until=_date(until), only_with_message=with_message))
    if limit:
        leads = leads[:limit]
    if settings.llm_mode != "mock":
        n_llm = sum(bool(lead.message.strip()) for lead in leads)
        from .pipeline.llm_backends import get_backend

        typer.echo(f"{n_llm} of {len(leads)} leads have a message and will be sent to {get_backend(settings).describe()}.")
    if execute and settings.transport_mode == "http":
        typer.confirm(f"Run real actions (emails, tickets, Slack, HubSpot) for {len(leads)} leads?", abort=True)

    totals = {}

    async def go(pipe: LeadPipeline, _i: Integrations):
        result = await pipe.run_many(leads, execute=execute)
        totals["llm"] = pipe.llm_totals
        return result

    outcomes = _run(settings, go)
    write_outcomes_csv(out, outcomes)
    typer.echo(f"Wrote {len(outcomes)} outcomes to {out}")
    for category, n in Counter(o.categorization.category.value for o in outcomes).most_common():
        typer.echo(f"  {category:<13} {n}")
    if failed := sum(bool(o.profile.errors) for o in outcomes):
        typer.echo(f"  ({failed} leads had a source error; see the errors column)")
    t = totals["llm"]
    typer.echo(f"LLM: {t.calls} message checks, {t.input_tokens:,} input + {t.output_tokens:,} output tokens "
               f"= {t.total_tokens:,} total" + (f", {t.failures} failed" if t.failures else ""))


@app.command("classify-message")
def classify_message(
    message: Annotated[str, typer.Argument()],
    email: Annotated[str, typer.Option()] = "someone@example.com",
    company: Annotated[str, typer.Option()] = "",
    job_title: Annotated[str, typer.Option()] = "",
    transport: TransportOpt = None,
    llm: LlmOpt = None,
    model: ModelOpt = None,
    effort: EffortOpt = None,
    data_dir: DataDirOpt = None,
) -> None:
    """Describe and categorize one ad-hoc message (no actions) and print the outcome as JSON."""
    settings = _settings(transport, llm, data_dir, model, effort)
    lead = Lead(lead_id="CLI", email=email, company=company, job_title=job_title, message=message)
    outcome = _run(settings, lambda pipe, _i: pipe.run(lead, execute=False))
    typer.echo(outcome.model_dump_json(indent=2))


@app.command("process-hubspot-lead")
def process_hubspot_lead(
    lead_id: Annotated[str, typer.Argument(help="HubSpot lead object ID")],
    execute: Annotated[bool, typer.Option(help="Run step 3 actions")] = True,
    transport: TransportOpt = None,
    llm: LlmOpt = None,
    model: ModelOpt = None,
    effort: EffortOpt = None,
    data_dir: DataDirOpt = None,
) -> None:
    """Load a lead from HubSpot and run it through the pipeline, as the webhook would."""
    settings = _settings(transport, llm, data_dir, model, effort)

    async def go(pipe: LeadPipeline, integ: Integrations):
        return await pipe.run(await load_lead(integ.hubspot, lead_id, settings=settings), execute=execute)

    typer.echo(_run(settings, go).model_dump_json(indent=2))


@app.command("handle-lead-update")
def handle_lead_update(
    lead_id: Annotated[str, typer.Argument(help="HubSpot lead object ID")],
    transport: TransportOpt = None,
    data_dir: DataDirOpt = None,
) -> None:
    """Run the lead-update rule (Working + AE owner + not yet invited -> meeting + invitation) for one lead."""
    settings = _settings(transport, None, data_dir)
    typer.echo(_run(settings, lambda pipe, _i: pipe.on_lead_updated(lead_id)).model_dump_json(indent=2))


@app.command("follow-ups")
def follow_ups(
    execute: Annotated[bool, typer.Option(help="Send the emails and update HubSpot. Off by default (dry run).")] = False,
    today: Annotated[str | None, typer.Option(help="Pretend today is YYYY-MM-DD (for testing schedules)")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation (for cron)")] = False,
    transport: TransportOpt = None,
    data_dir: DataDirOpt = None,
) -> None:
    """Follow up on invited leads that are still Working: up to 3 emails, then nurture as "no response".

    Stops for good as soon as a lead replies, books or opens a support ticket. Run it once a day.
    """
    from .pipeline.followups import Action, FollowUpRunner

    settings = _settings(transport, None, data_dir)
    if execute and settings.transport_mode == "http" and not yes:
        typer.confirm("Send follow-up emails and update HubSpot leads?", abort=True)

    async def go(_pipe: LeadPipeline, integ: Integrations):
        return await FollowUpRunner.from_settings(settings, integ).run(_date(today), execute=execute)

    outcomes = _run(settings, go)
    verb = "done" if execute else "would do (dry run)"
    typer.echo(f"{len(outcomes)} invited leads checked; {verb}:")
    for action in Action:
        group = [o for o in outcomes if o.action is action]
        if not group:
            continue
        typer.echo(f"  {action.value:<8} {len(group)}")
        for o in group:
            what = f"follow-up {o.step}" if o.step and action is Action.SEND else o.reason
            typer.echo(f"      {o.hubspot_lead_id:<10} {o.email:<40} {what}")


@app.command("weekly-review")
def weekly_review(
    out: Annotated[Path, typer.Option("--out", "-o")] = Path("weekly_review.csv"),
    execute: Annotated[bool, typer.Option(help="Mark the selected leads in HubSpot (weekly review = true).")] = False,
    on: Annotated[str | None, typer.Option(
        "--date", "--today",
        help="Review the 7 days ending with this date, YYYY-MM-DD, whole day included (default: the last 7 days "
             "up to now)")] = None,
    seed: Annotated[str | None, typer.Option(help="Random seed (default: the ISO week, e.g. 2026-W49)")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation (for cron)")] = False,
    transport: TransportOpt = None,
    data_dir: DataDirOpt = None,
) -> None:
    """Pick up to 15 of last week's NO-GO leads for a person to check, and write them to a CSV."""
    from .pipeline.weekly_review import WeeklyReviewSampler, write_weekly_review_csv

    settings = _settings(transport, None, data_dir)
    if execute and settings.transport_mode == "http" and not yes:
        typer.confirm("Mark the selected leads as in this week's review in HubSpot?", abort=True)
    on_date = _date(on)
    sampler_window = {}

    async def go(_pipe: LeadPipeline, integ: Integrations):
        sampler = WeeklyReviewSampler(settings, integ)
        sampler_window["w"] = sampler.window(on_date)
        return await sampler.run(on_date, execute=execute, seed=seed)

    items = _run(settings, go)
    since, until = sampler_window["w"]
    typer.echo(f"Window: leads created {since:%Y-%m-%d %H:%M} to {until:%Y-%m-%d %H:%M} UTC")
    write_weekly_review_csv(out, items)
    typer.echo(f"{len(items)} NO-GO leads selected for review -> {out}" + ("" if execute else " (dry run: not marked)"))
    for group in ("too_small", "billing_match", "buying_language", "low_certainty", "random"):
        if n := sum(i.group == group for i in items):
            typer.echo(f"  {group:<16} {n}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Run the webhook server."""
    import uvicorn

    uvicorn.run("ledgerline_pipeline.web.app:create_app", factory=True, host=host, port=port, reload=reload)


def main() -> None:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    app()


if __name__ == "__main__":
    main()
