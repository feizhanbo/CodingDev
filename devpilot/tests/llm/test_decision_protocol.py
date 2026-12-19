import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from devpilot.llm.base import LLMMessage
from devpilot.llm.config import LLMConfig
from devpilot.llm.openai import DecisionError, OpenAIClient

ACTION = '{"action":{"tool":"repo.read_file","arguments":{"path":"a}b.py"}}}'


@pytest.mark.parametrize("text", [ACTION, "\ufeff" + ACTION, "```json\n" + ACTION + "\n```"])
def test_complete_decision(text):
    assert OpenAIClient._parse_decision(text).action.arguments == {"path": "a}b.py"}


@pytest.mark.parametrize(
    "text,issue",
    [
        ("  ", "empty_content"),
        ("{}", "invalid_decision"),
        (ACTION + ACTION, "invalid_json"),
        ("invalid " + ACTION, "invalid_json"),
        (ACTION[:-1] + ',"action":null}', "duplicate_key"),
        ('{"action":{},"thought":"private"}', "invalid_envelope"),
        ('{"action":{"tool":"a","arguments":{"n":NaN}}}', "invalid_json"),
    ],
)
def test_bad_decisions_never_dispatch(text, issue):
    with pytest.raises(DecisionError, match=issue):
        OpenAIClient._parse_decision(text)


@pytest.mark.parametrize("host", ["api.deepseek.com", "other.example"])
async def test_truncation_metadata_and_endpoint_scope(monkeypatch, host):
    config = LLMConfig(
        _env_file=None, api_key="synthetic", model="deepseek-v4-flash", base_url=f"https://{host}"
    )
    client = OpenAIClient(config)
    choice = SimpleNamespace(finish_reason="length", message=SimpleNamespace(content=ACTION))
    create = AsyncMock(return_value=SimpleNamespace(model="flash", usage=None, choices=[choice]))
    monkeypatch.setattr(client._client.chat.completions, "create", create)
    with pytest.raises(DecisionError, match="truncated"):
        await client.chat([LLMMessage(role="system", content="go")])
    assert ("extra_body" in create.call_args.kwargs) == (host == "api.deepseek.com")
    record = client.last_request
    assert record.parse_issue == "truncated" and record.content_chars == len(ACTION)
    assert record.status == "parse_error" and "a}b.py" not in json.dumps(record.model_dump())
    await client._client.close()


def test_line_array_becomes_tool_text_only_for_edit_tools():
    def parse(tool, lines):
        raw = json.dumps({"action": {"tool": tool, "arguments": {"content": lines}}})
        return OpenAIClient._parse_decision(raw).action.arguments["content"]

    assert parse("code_create_file", ["first", "", "last"]) == "first\n\nlast\n"
    assert parse("other", ["keep"]) == ["keep"]
    with pytest.raises(DecisionError, match="invalid_lines"):
        parse("code.create_file", ["valid", 10])


def test_only_outer_action_brace_can_be_recovered():
    from devpilot.llm.base import LLMRequestRecord

    record = LLMRequestRecord(request_id="one")
    assert OpenAIClient._parse_decision(ACTION[:-1], record).action.tool == "repo.read_file"
    assert record.parse_recovery == "closed_action_envelope"
    for broken in (
        ACTION[:-2],
        ACTION[:-4],
        ACTION + "}",
        ACTION[:-1] + ",",
        '{"finish":{"summary":"complete","risk":"low"}',
    ):
        with pytest.raises(DecisionError):
            OpenAIClient._parse_decision(broken)
