"""Keyword heuristics used by the `mock` LLM backend so the pipeline runs offline."""

from __future__ import annotations

import json
import re

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo

from ..models import MessageCheck, MessageIntent
from .rules import JUNK_MESSAGE

_SUPPORT = re.compile(
    r"locked out|log ?in|password|two-factor|\bsso\b|reset link|reactivate|suspended|our account\b|"
    r"after the last update|stopped (pushing|working)|didn't generate|went out twice|404|"
    r"remove a user|what we paid|card on file|still shows|how do (i|we)\b",
    re.I,
)
_PLAN_CHANGE = re.compile(r"\bseats?\b|upgrade|downgrade|\bplan\b|\btier\b|renewal|add-on|prorat", re.I)
_VENDOR = re.compile(
    r"backlinks|guest post|\bseo\b|sponsor|exhibitor|booth|coffee|roast|candidates|recruit|developers|"
    r"outbound team|qualified demos|lead gen|newsletter read by|contact data|ghostwrit",
    re.I,
)
_STUDENT = re.compile(r"student|thesis|dissertation|phd|postdoc|professor|university|coursework|assignment", re.I)
_COMPETITOR = re.compile(
    r"(don'?t|rather not|no) (need a |get on a )?(call|demo|sales call)|send everything|feature comparison", re.I
)


_REPEAT_NO_REPLY = re.compile(
    r"\b(2nd|second|third) (attempt|time|go)\b|\bresubmit|\bre-?sending\b|\btrying again\b|\brepeat request\b|"
    r"\bfollowing up\b|\b(didn'?t|did not|haven'?t|have not) (hear|heard)\b|\bno one (followed up|got back)\b|"
    r"\bnobody (followed up|got back|replied)\b|\bnothing came back\b|\bno response\b|\btried this already\b|"
    r"\bfilling this (in|out) again\b|\bsubmit(ted|ting)? (it |this )?again\b|\bspam folder\b",
    re.I,
)


def heuristic_check(message: str) -> MessageCheck:
    m = message.strip()
    plan_change = bool(_PLAN_CHANGE.search(m))
    if not m or JUNK_MESSAGE.match(m):
        intent, certainty = MessageIntent.SPAM, 0.95
    elif _VENDOR.search(m):
        intent, certainty = MessageIntent.VENDOR_PITCH, 0.8
    elif _STUDENT.search(m):
        intent, certainty = MessageIntent.STUDENT_RESEARCH, 0.75
    elif _SUPPORT.search(m):
        intent, certainty = MessageIntent.SUPPORT, 0.75
    elif _COMPETITOR.search(m):
        intent, certainty = MessageIntent.COMPETITOR, 0.6
    elif len(m) < 15:
        intent, certainty = MessageIntent.UNCLEAR, 0.5
    else:
        intent, certainty = MessageIntent.PURCHASE, 0.7
    return MessageCheck(
        intent=intent, certainty=certainty, is_upgrade_or_plan_change=plan_change,
        is_repeat_no_reply=bool(_REPEAT_NO_REPLY.search(m)),
        summary=(m[:117] + "...") if len(m) > 120 else m,
    )


def mock_model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """`FunctionModel` callback: pull the message out of the prompt and answer with the heuristics."""
    text = ""
    for msg in messages:
        for part in getattr(msg, "parts", []):
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                text = part.content
    found = re.search(r"<message>\n(.*)\n</message>", text, re.S)
    out = heuristic_check(found[1] if found else "").model_dump(mode="json")
    if info.output_tools:
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, out)])
    return ModelResponse(parts=[TextPart(json.dumps(out))])
