"""LLM access: schema-enforced answers and tool calls, with token accounting.

The endpoint must support model lookup, structured outputs and tool calls.
Tests substitute a fake that implements the same two methods.
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ToolStep:
    message: dict  # the assistant message, to append to the conversation
    calls: list[ToolCall]


class LLM(Protocol):
    def structured(self, *, model: str, system: str, user: str, name: str, schema: dict) -> dict: ...

    def tool_step(self, *, model: str, messages: list[dict], tools: list[dict]) -> ToolStep: ...


def strict_schema(properties: dict[str, Any]) -> dict:
    """An object schema where every property is required, as strict mode needs."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def tool(name: str, description: str, properties: dict[str, Any]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": strict_schema(properties),
        },
    }


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class UsageTracker:
    by_model: dict[str, Usage] = field(default_factory=lambda: defaultdict(Usage))
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, model: str, response: Any) -> None:
        usage = getattr(response, "usage", None)
        self.record(model, getattr(usage, "prompt_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0)

    def record(self, model: str, input_tokens: int, output_tokens: int) -> None:
        with self._lock:
            entry = self.by_model[model]
            entry.calls += 1
            entry.input_tokens += input_tokens
            entry.output_tokens += output_tokens

    def to_dict(self) -> dict:
        return {m: vars(u) for m, u in self.by_model.items()}


class LLMError(RuntimeError):
    pass


class OpenAILLM:
    def __init__(self, timeout: float = 180, max_retries: int = 3):
        try:
            from openai import OpenAI
        except ImportError as e:  # pragma: no cover
            raise SystemExit("Install mutation-agent with the openai extra to use --provider openai.") from e
        # Reads OPENAI_API_KEY and OPENAI_BASE_URL from the environment. The SDK
        # retries rate limits and server errors with backoff.
        self.client = OpenAI(timeout=timeout, max_retries=max_retries)
        self.usage = UsageTracker()

    def check_models(self, *models: str) -> None:
        """Fail at startup, not on every call, when a model name is wrong or retired."""
        from openai import NotFoundError

        for model in dict.fromkeys(models):
            try:
                self.client.models.retrieve(model)
            except NotFoundError:
                family = model.split("-")[0]
                names = sorted(m.id for m in self.client.models.list() if m.id.startswith(family))
                raise SystemExit(
                    f"Model {model!r} is not available to this API key. Set AGENTIC_TRIAGE_MODEL / "
                    f"AGENTIC_GENERATE_MODEL or the models in pyproject.toml. Available: {', '.join(names[-15:])}"
                ) from None

    def structured(self, *, model: str, system: str, user: str, name: str, schema: dict) -> dict:
        response = self.client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
        )
        self.usage.add(model, response)
        message = response.choices[0].message
        if getattr(message, "refusal", None):
            raise LLMError(f"The model refused: {message.refusal}")
        return json.loads(message.content)

    def tool_step(self, *, model: str, messages: list[dict], tools: list[dict]) -> ToolStep:
        response = self.client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools,
            tool_choice="required",
            parallel_tool_calls=False,
        )
        self.usage.add(model, response)
        message = response.choices[0].message
        calls = []
        for call in message.tool_calls or []:
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_invalid_json": call.function.arguments}
            calls.append(ToolCall(call.id, call.function.name, args))
        assistant = {"role": "assistant", "content": message.content}
        if message.tool_calls:  # the API rejects an empty tool_calls list
            assistant["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in message.tool_calls
            ]
        return ToolStep(assistant, calls)
