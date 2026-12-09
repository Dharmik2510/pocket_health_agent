"""The agent loop: model -> tool calls -> model -> ... -> submit_assessment.

It is written against two small "ports" (``llm`` and ``tool``) instead of Temporal APIs, so
the exact same loop runs:

* inside a Temporal workflow, where each port call is an activity, recorded in history.
  A worker crash mid-reasoning resumes at the next step without repeating model calls.
* in-process (tests, `prior-auth simulate`), where the ports call the services directly.

The loop is deterministic given the port results, which is what Temporal replay requires.
It enforces a step cap, so a confused model can't spin forever on the shared budget.
"""

import json
from typing import Awaitable, Callable

from prior_auth.agent.parsing import AssessmentError, as_text, parse_arguments, parse_assessment
from prior_auth.agent.prompts import SYSTEM_PROMPT, opening_message
from prior_auth.agent.tools import CONTROL, READ_ONLY, ROUTES_INITIAL, ROUTES_RESPONSE, tool_specs
from prior_auth.domain.models import (
    AgentMode,
    AgentResult,
    AgentStepRecord,
    AgentTask,
    LlmReply,
    LlmRequest,
    Route,
    ToolInvocation,
    ToolOutput,
)

LlmPort = Callable[[LlmRequest], Awaitable[LlmReply]]
ToolPort = Callable[[ToolInvocation], Awaitable[ToolOutput]]

MAX_TOOL_RESULT_CHARS = 12000


async def run_agent(task: AgentTask, llm: LlmPort, tool: ToolPort) -> AgentResult:
    routes = ROUTES_RESPONSE if task.mode is AgentMode.PAYER_RESPONSE else ROUTES_INITIAL
    tools = tool_specs(routes)
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": opening_message(task)},
    ]
    trace: list[AgentStepRecord] = []
    llm_calls = tool_calls = tokens = 0

    for step in range(1, task.max_steps + 1):
        reply = await llm(LlmRequest(case_id=task.case_id, step=step, messages=messages, tools=tools))
        text = as_text(reply.content)
        llm_calls += 1
        tokens += reply.tokens
        trace.append(AgentStepRecord(step, "llm", reply.model or "model",
                                     f"{len(reply.tool_calls)} tool call(s)" if reply.tool_calls else text[:160]))

        if not reply.tool_calls:
            # The model answered in prose. Nudge it back onto the protocol once per step.
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": "Use your tools, and finish by calling submit_assessment."})
            continue

        messages.append({
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in reply.tool_calls
            ],
        })

        for call in reply.tool_calls:
            if call.name == "submit_assessment":
                try:
                    assessment = parse_assessment(call.arguments, routes)
                except AssessmentError as e:
                    trace.append(AgentStepRecord(step, "error", call.name, str(e)))
                    messages.append(_tool_msg(call.id, {"error": str(e), "hint": "Fix it and call submit_assessment again."}))
                    continue
                trace.append(AgentStepRecord(step, "control", call.name, f"route={assessment.route.value}"))
                return AgentResult(route=assessment.route, reason=assessment.summary, assessment=assessment,
                                   steps=trace, llm_calls=llm_calls, tool_calls=tool_calls, tokens=tokens)

            if call.name == "ask_human":
                args = _safe_args(call.arguments)
                reason = str(args.get("reason") or "the agent asked for a person")
                trace.append(AgentStepRecord(step, "control", call.name, reason))
                return AgentResult(route=Route.NEEDS_HUMAN, reason=reason, steps=trace,
                                   llm_calls=llm_calls, tool_calls=tool_calls, tokens=tokens)

            if call.name not in READ_ONLY:
                # Anything with side effects is not the agent's to call.
                msg = f"tool {call.name!r} is not available to you"
                trace.append(AgentStepRecord(step, "error", call.name, msg))
                messages.append(_tool_msg(call.id, {"error": msg}))
                continue

            output = await tool(ToolInvocation(case_id=task.case_id, name=call.name, arguments=_safe_args(call.arguments),
                                               order=task.order, documents=task.documents,
                                               payer_response=task.payer_response))
            tool_calls += 1
            trace.append(AgentStepRecord(step, "tool", call.name, output.content[:160]))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": output.content[:MAX_TOOL_RESULT_CHARS]})

    return AgentResult(route=Route.NEEDS_HUMAN, reason=f"step budget of {task.max_steps} used up without an answer",
                       steps=trace, llm_calls=llm_calls, tool_calls=tool_calls, tokens=tokens)


def _tool_msg(call_id: str, payload: dict) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload)}


def _safe_args(raw: str) -> dict:
    try:
        return parse_arguments(raw)
    except AssessmentError:
        return {}


__all__ = ["run_agent", "CONTROL", "READ_ONLY"]
