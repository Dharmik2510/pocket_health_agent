"""The Databricks client degrades through request profiles on HTTP 400 instead of failing the case."""

import httpx2 as httpx
import openai
import pytest

from prior_auth.agent.llm import DatabricksChatModel
from prior_auth.domain.models import LlmRequest
from prior_auth.errors import NonRetryableError


def _bad(msg: str) -> openai.BadRequestError:
    resp = httpx.Response(400, request=httpx.Request("POST", "http://x"))
    return openai.BadRequestError(msg, response=resp, body={"external_model_message": msg})


class _Msg:
    content = '{"tool_calls": [{"name": "get_order", "arguments": {}}]}'
    tool_calls = None


class _Resp:
    choices = [type("C", (), {"message": _Msg()})()]
    usage = None


def _model(reject):
    m = DatabricksChatModel("http://x", "k", "m")

    async def create(**kw):
        reason = reject(kw)
        if reason:
            raise _bad(reason)
        return _Resp()

    m._client.chat.completions.create = create  # type: ignore[method-assign]
    return m


REQ = LlmRequest(case_id="c", step=1, messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                 tools=[{"type": "function", "function": {"name": "get_order", "parameters": {"type": "object"}}}])


async def test_never_sends_temperature_by_default():
    # The build-night endpoint: "Model ... does not support the temperature parameter."
    m = _model(lambda kw: "does not support the temperature parameter" if "temperature" in kw else "")
    reply = await m.complete(REQ)
    assert reply.model == "m"


async def test_optional_temperature_degrades_when_rejected(monkeypatch):
    monkeypatch.setenv("MODEL_TEMPERATURE", "0")
    m = _model(lambda kw: "does not support the temperature parameter" if "temperature" in kw else "")
    reply = await m.complete(REQ)
    assert reply.model == "m" and m._profile == 1


async def test_falls_back_to_json_protocol_when_tools_rejected():
    m = _model(lambda kw: "tools are not supported" if "tools" in kw else "")
    reply = await m.complete(REQ)
    assert "json mode" in reply.model and reply.tool_calls[0].name == "get_order"


async def test_reports_every_error_when_nothing_works():
    m = _model(lambda kw: "nope")
    with pytest.raises(NonRetryableError) as e:
        await m.complete(REQ)
    assert "native" in str(e.value) and "json-protocol" in str(e.value)
