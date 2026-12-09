"""The agent loop's safety properties, with a scripted fake model."""

import json

from prior_auth.agent.loop import run_agent
from prior_auth.domain.models import AgentMode, AgentTask, LlmReply, Route, ToolCallSpec, ToolOutput


def _task(feed, steps=5):
    return AgentTask(case_id="c", mode=AgentMode.INITIAL_REVIEW, order=feed[0].order, documents=[], max_steps=steps)


def _script(*replies):
    queue = list(replies)

    async def llm(_req):
        return queue.pop(0)

    return llm


async def _tool(inv):
    return ToolOutput(ok=True, content=json.dumps({"tool": inv.name}))


def _call(name, args):
    return LlmReply(tool_calls=[ToolCallSpec(id=f"id-{name}", name=name, arguments=json.dumps(args))])


async def test_agent_cannot_call_side_effect_tools(feed):
    result = await run_agent(_task(feed), _script(
        _call("submit_to_payer", {}),
        _call("ask_human", {"reason": "done"}),
    ), _tool)
    assert any(s.kind == "error" and "not available" in s.detail for s in result.steps)
    assert result.route is Route.NEEDS_HUMAN


async def test_invalid_assessment_is_sent_back_for_a_fix(feed):
    good = {"route": "ready_to_submit", "summary": "ok", "criteria": [], "justification": [], "confidence": 0.9}
    result = await run_agent(_task(feed), _script(
        _call("submit_assessment", {"route": "approve_it"}),
        _call("submit_assessment", good),
    ), _tool)
    assert result.route is Route.READY_TO_SUBMIT and result.llm_calls == 2


async def test_step_budget_ends_in_needs_human(feed):
    result = await run_agent(_task(feed, steps=3), _script(*[_call("get_order", {})] * 3), _tool)
    assert result.route is Route.NEEDS_HUMAN and "budget" in result.reason
    assert result.tool_calls == 3


async def test_prose_reply_gets_a_nudge(feed):
    result = await run_agent(_task(feed), _script(
        LlmReply(content="I think it's fine."),
        _call("ask_human", {"reason": "unsure"}),
    ), _tool)
    assert result.route is Route.NEEDS_HUMAN and result.llm_calls == 2


async def test_list_content_from_the_endpoint_is_handled(feed):
    """claude-sonnet-5-5 on Databricks can return content as a list of blocks."""
    blocks = [{"type": "reasoning", "summary": []}, {"type": "text", "text": "Checking coverage."}]
    reply = LlmReply(content=blocks, tool_calls=[ToolCallSpec(id="a", name="ask_human", arguments='{"reason": "x"}')])
    result = await run_agent(_task(feed), _script(reply), _tool)
    assert result.route is Route.NEEDS_HUMAN


async def test_list_content_round_trips_through_temporal():
    from temporalio.converter import default

    reply = LlmReply(content=[{"type": "text", "text": "hi"}])
    conv = default()
    assert (await conv.decode(await conv.encode([reply]), [LlmReply]))[0] == reply
