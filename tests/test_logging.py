import json
import logging

from ledgerline_pipeline.logging_setup import JsonFormatter, log_event

EVENTS = ("describe.done", "llm.classify", "categorize.done", "process.done", "lead.done")


def events(caplog) -> dict[str, logging.LogRecord]:
    return {r.event: r for r in caplog.records if getattr(r, "event", None)}


async def test_each_step_logs_one_event_with_lead_id(pipeline, make_lead, caplog):
    caplog.set_level(logging.INFO)
    await pipeline.run(make_lead(lead_id="L-LOG", message="We need retainer billing, demo please"))
    got = events(caplog)
    assert set(EVENTS) <= set(got)
    assert all(got[e].fields["lead_id"] == "L-LOG" for e in EVENTS)
    assert got["categorize.done"].fields["category"] == "ICP-LEAD"


async def test_classification_logs_model_intent_and_tokens(pipeline, make_lead, caplog):
    caplog.set_level(logging.INFO)
    out = await pipeline.run(make_lead(message="We need retainer billing, demo please"), execute=False)
    f = events(caplog)["llm.classify"].fields
    assert f["model"] == "mock-heuristics" and f["intent"] == "purchase"
    assert f["input_tokens"] > 0 and f["output_tokens"] > 0
    assert f["total_tokens"] == f["input_tokens"] + f["output_tokens"]
    # The same numbers are kept on the profile and in the running totals.
    assert out.profile.llm_usage.input_tokens == f["input_tokens"]
    assert pipeline.llm_totals.calls == 1 and pipeline.llm_totals.total_tokens == f["total_tokens"]


async def test_no_llm_call_no_tokens(pipeline, make_lead, caplog):
    caplog.set_level(logging.INFO)
    out = await pipeline.run(make_lead(message=""), execute=False)
    assert "llm.classify" not in events(caplog)
    assert out.profile.llm_usage is None and events(caplog)["lead.done"].fields["llm_tokens"] == 0


async def test_logs_contain_no_email_or_message(pipeline, make_lead, caplog):
    caplog.set_level(logging.DEBUG)
    await pipeline.run(make_lead(email="secret.person@acmelegal.example", message="Our confidential retainer mess"))
    text = caplog.text
    assert "secret.person" not in text and "confidential" not in text


def test_text_and_json_format():
    logger = logging.getLogger("t")
    records = []
    h = logging.Handler()
    h.emit = records.append
    logger.addHandler(h)
    logger.setLevel(logging.INFO)
    log_event(logger, "llm.classify", lead_id="L1", input_tokens=120, reasons="two words", skipped=None)
    (r,) = records
    assert r.getMessage() == 'llm.classify lead_id=L1 input_tokens=120 reasons="two words"'
    data = json.loads(JsonFormatter().format(r))
    assert {"event": "llm.classify", "lead_id": "L1", "input_tokens": 120}.items() <= data.items()
    assert "skipped" not in data  # None fields are dropped


def test_csv_has_token_columns(pipeline, make_lead, tmp_path):
    import asyncio

    from ledgerline_pipeline.pipeline import write_outcomes_csv

    out = asyncio.run(pipeline.run(make_lead(message="Demo please for our firm"), execute=False))
    path = tmp_path / "o.csv"
    write_outcomes_csv(path, [out])
    header, row = path.read_text().splitlines()
    cols = dict(zip(header.split(","), row.split(","), strict=False))
    assert cols["llm_model"] == "mock-heuristics" and int(cols["llm_input_tokens"]) > 0
