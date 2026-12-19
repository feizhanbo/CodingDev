"""OpenAI-compatible LLM client."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

import openai
from pydantic import ValidationError

from devpilot.domain.decision import AgentDecision
from devpilot.llm.base import (
    ContextBudgetExceeded,
    LLMClient,
    LLMMessage,
    LLMRequestRecord,
    LLMResponse,
)
from devpilot.llm.config import LLMConfig


class DecisionError(ValueError):
    """A safe diagnostic code, never the model payload."""


def _unique_object(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise DecisionError("duplicate_key")
        obj[key] = value
    return obj


def _invalid_constant(value):
    raise DecisionError("invalid_json")


class OpenAIClient(LLMClient):
    """LLM client backed by the OpenAI-compatible API.

    Uses ``json_object`` response format for maximum compatibility
    (OpenAI, DeepSeek, Azure, local LLMs).  The AgentDecision schema
    is injected into the system prompt so the model knows the expected
    JSON structure.
    """

    # Schema description appended to the first system message
    _SCHEMA_HINT = """
Return ONE JSON object only. No prose, reasoning, markdown or XML.
Choose exactly one format, for example:
{"action":{"tool":"repo.read_file","arguments":{"path":"app/main.py"}}}
{"finish":{"summary":"What changed and tests passed","risk":"low"}}
{"plan_update":{"goal":"Short goal","steps":[{"id":1,"description":"Edit","status":"pending"}]}}
Use only available tools. Use action directly once the task is clear. Plan at most once.
Edit one file at a time. Use unified diffs with --- a/path, +++ b/path and @@ ranges.
For multiline patch or content you may send an array of individual line strings instead of
one escaped string. Use single quotes inside Python where possible. Never include line numbers.
Inspect the relevant lines before editing. Preserve logic already implemented.
Create new tests via code.create_file. Existing baseline tests are protected.
After edits call test.run with {}. If all requirements and tests pass, return finish immediately.
"""

    def __init__(self, config: LLMConfig) -> None:
        self._config = config
        kwargs: dict[str, Any] = {"api_key": config.api_key, "max_retries": 0}
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self._client = openai.AsyncOpenAI(**kwargs)

    async def chat(
        self, messages: list[LLMMessage], tools: list[dict] | None = None
    ) -> LLMResponse:
        """Send a chat request and return a parsed AgentDecision."""
        # Inject schema hint into the first system message
        openai_messages: list[dict[str, Any]] = []
        for i, msg in enumerate(messages):
            content = msg.content
            if i == 0 and msg.role == "system":
                content = content + self._SCHEMA_HINT
            openai_messages.append({"role": msg.role, "content": content})

        response_format: dict[str, Any] = {"type": "json_object"}

        kwargs: dict[str, Any] = {
            "model": self._config.model,
            "messages": openai_messages,
            "response_format": response_format,
            "max_tokens": self._config.max_tokens,
            "temperature": self._config.temperature,
        }
        # Request ordinary JSON responses only on DeepSeek's native V4 endpoint.
        if urlsplit(
            self._config.base_url or ""
        ).hostname == "api.deepseek.com" and self._config.model.startswith(
            ("deepseek-v4-", "deepseek-flash")
        ):
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        # Include tool descriptions in the prompt instead of as function
        # calling parameters for maximum provider compatibility.
        if tools and not any(m.content.startswith("Available tools:") for m in messages):
            tools_desc = json.dumps(tools, indent=2, ensure_ascii=False)
            kwargs["messages"].append(
                {
                    "role": "system",
                    "content": f"Available tools:\n{tools_desc}",
                }
            )

        if sum(len(m["content"]) for m in kwargs["messages"]) > self._config.max_context_chars:
            raise ContextBudgetExceeded("context_budget_exceeded")

        start = time.monotonic()
        record = LLMRequestRecord(request_id=uuid.uuid4().hex, model=self._config.model)
        self.last_request = record
        try:
            # Runtime owns retries so every transport attempt is observable.
            completion = await self._client.chat.completions.create(**kwargs)
            record.model = completion.model
            if completion.usage is not None:
                record.input_tokens = completion.usage.prompt_tokens
                record.output_tokens = completion.usage.completion_tokens
                record.total_tokens = completion.usage.total_tokens
            record.status = "parse_error"
            try:
                if not completion.choices:
                    raise DecisionError("missing_choice")
                choice = completion.choices[0]
                reason = choice.finish_reason
                record.finish_reason = (
                    reason
                    if reason in {"stop", "length", "content_filter", "tool_calls", "function_call"}
                    else "unknown"
                )
                raw_content = choice.message.content or ""
                record.content_chars = len(raw_content)
                if reason == "length":
                    raise DecisionError("truncated")
                if reason != "stop" or choice.message.refusal:
                    raise DecisionError("unsupported_finish")
                decision = self._parse_decision(raw_content, record)
            except DecisionError as exc:
                record.parse_issue = str(exc)
                raise
            record.status = "success"
            return LLMResponse(
                decision=decision,
                model=completion.model,
                tokens_used=record.total_tokens,
                latency_ms=int((time.monotonic() - start) * 1000),
                raw_response=raw_content,
            )
        except Exception as exc:
            record.error_type = type(exc).__name__
            raise
        finally:
            record.latency_ms = int((time.monotonic() - start) * 1000)

    @staticmethod
    def _parse_decision(raw: str, record: LLMRequestRecord | None = None) -> AgentDecision:
        """Accept a single complete JSON decision, optionally in one code fence."""
        text = raw.strip().removeprefix("\ufeff").strip()
        if text.startswith("```") and text.endswith("```"):
            header, _, body = text.partition("\n")
            if header.strip().lower() in {"```", "```json"}:
                text = body.removesuffix("```").strip()
        if not text:
            raise DecisionError("empty_content")

        def decode(payload):
            return json.loads(
                payload, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
            )

        recovered = False
        try:
            try:
                obj = decode(text)
            except json.JSONDecodeError as exc:
                # Some providers stop after the complete nested action object.
                # Only close its outer envelope at EOF, never invent arguments.
                if exc.pos != len(text) or not text.endswith("}"):
                    raise
                obj = decode(text + "}")
                if not isinstance(obj, dict) or set(obj) != {"action"}:
                    raise DecisionError("invalid_json") from None
                recovered = True
        except DecisionError:
            raise
        except (ValueError, RecursionError):
            raise DecisionError("invalid_json") from None
        if not isinstance(obj, dict) or obj.keys() - AgentDecision.model_fields.keys():
            raise DecisionError("invalid_envelope")
        try:
            decision = AgentDecision.model_validate(obj)
        except ValidationError:
            raise DecisionError("invalid_decision") from None
        action = decision.action
        if action:
            field = {
                "code.apply_patch": "patch",
                "code_apply_patch": "patch",
                "code.create_file": "content",
                "code_create_file": "content",
            }.get(action.tool)
            if field and isinstance(lines := action.arguments.get(field), list):
                if not lines or not all(isinstance(line, str) for line in lines):
                    raise DecisionError("invalid_lines")
                action.arguments[field] = "\n".join(lines) + "\n"
        if record is not None and recovered:
            record.parse_recovery = "closed_action_envelope"
        return decision
