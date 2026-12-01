"""One small interface for every text-generation model the app uses.

Code that needs an LLM depends on `LLM`, not on a vendor. That gives three setups:
  - BedrockClaudeLLM: Claude on AWS Bedrock, for production and the demo (step 5)
  - OllamaLLM:        a free local model, for development (and pass 2 of the seed data)
  - FakeLLM:          deterministic canned replies, for tests and CI (no network, no cost)
Switching is one setting (LLM_PROVIDER).

Three methods:
  - complete():      plain text in, plain text out (the seed paraphraser uses it)
  - complete_json(): text in, JSON that follows a JSON schema out, plus token counts.
                     The Ask AI pipeline uses it, so the answer can be checked field by field.
  - tool_turn():     one turn of a tool-using conversation (the Ask AI agent, step 5b). The
                     model either asks for tools to be run, or gives its final JSON answer.

The conversation for tool_turn() is kept in our own small types (UserMessage, AgentTurn,
ToolResults) and each provider translates it into its own wire format. That's what lets the
same agent loop run on Claude, on a local Ollama model and on FakeLLM.
"""

import contextlib
import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.config import Settings


@dataclass
class LLMReply:
    text: str  # the model's answer (JSON text for complete_json)
    model: str  # which model actually answered (it can differ after a refusal fallback)
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class ToolSpec:
    """A tool the model may call: a name, what it's for, and a JSON schema for its arguments."""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolCall:
    id: str  # links the result back to the call
    name: str
    arguments: dict[str, Any]


@dataclass
class UserMessage:
    text: str


@dataclass
class AgentTurn(LLMReply):
    """One model reply in a tool loop: tool calls to run, or (with none) the final answer."""

    tool_calls: list[ToolCall] = field(default_factory=list)
    # The provider's own form of this reply, sent back unchanged on the next turn. For Claude
    # it holds thinking blocks, which must be passed back exactly as they came.
    raw: Any = None


@dataclass
class ToolResult:
    call: ToolCall
    content: str  # what the model reads (JSON text)
    is_error: bool = False


@dataclass
class ToolResults:
    results: list[ToolResult]


Conversation = list[UserMessage | AgentTurn | ToolResults]


class LLMError(Exception):
    """The model couldn't give a usable answer (network error, cut off, wrong format)."""


class LLMRefusal(LLMError):
    """The model declined to answer (Claude's safety classifiers can do this)."""


class LLM(Protocol):
    model_id: str

    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        """Return the model's reply to `prompt`. json_output asks the model for JSON only."""
        ...

    async def complete_json(
        self, prompt: str, *, system: str, schema: Mapping[str, Any]
    ) -> LLMReply:
        """Return a reply that is JSON matching `schema`."""
        ...

    async def tool_turn(
        self,
        conversation: Conversation,
        *,
        system: str,
        tools: Sequence[ToolSpec],
        schema: Mapping[str, Any],
        allow_tools: bool = True,
    ) -> AgentTurn:
        """One turn of a tool loop. With allow_tools=False the model must answer now."""
        ...

    def session(self) -> AbstractContextManager[Any]:
        """Wrap one whole conversation (so a refusal fallback sticks for all of its turns)."""
        ...


class BedrockClaudeLLM:
    """Claude on AWS Bedrock, through Anthropic's official Python SDK.

    AnthropicBedrockMantle talks to Bedrock's Messages API endpoint, which takes exactly the same
    request shape as Anthropic's own API: only the client and the model ID (an `anthropic.`
    prefix) change. AWS credentials come from the usual places (env vars, ~/.aws, an IAM role).

    Things that are easy to get wrong with current Claude models:
      - There is no temperature. How hard the model thinks is set with output_config.effort;
        "low" suits a short answer grounded in a few tickets.
      - Structured outputs: output_config.format with a JSON schema makes the API return JSON
        that follows the schema, instead of us hoping the model does.
      - Always check stop_reason before reading the answer: "refusal" means the model declined,
        "max_tokens" means the answer was cut off.
      - Refusal fallback: if the main model declines, the SDK middleware retries once on the
        fallback model. That's why LLMReply.model can differ from model_id.
    """

    def __init__(
        self,
        model_id: str,
        region: str = "us-east-1",
        *,
        fallback_model_id: str | None = None,
        effort: str = "low",
        max_tokens: int = 8000,
        client: Any | None = None,
    ) -> None:
        if client is None:
            from anthropic import AsyncAnthropicBedrockMantle, BetaRefusalFallbackMiddleware

            middleware = []
            if fallback_model_id:
                middleware.append(BetaRefusalFallbackMiddleware([{"model": fallback_model_id}]))
            client = AsyncAnthropicBedrockMantle(aws_region=region, middleware=middleware)
        self._client = client
        self.model_id = model_id
        self.effort = effort
        # Thinking tokens count towards max_tokens, so leave room above the ~600-token answer.
        self.max_tokens = max_tokens

    def session(self) -> AbstractContextManager[Any]:
        # BetaFallbackState pins a conversation to the model that accepted it: if the main
        # model refuses on turn 1, turns 2, 3, ... go straight to the fallback model.
        from anthropic import BetaFallbackState

        return BetaFallbackState()

    def _params(
        self,
        messages: list[dict[str, Any]],
        system: str | None,
        output_format: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        output_config: dict[str, Any] = {"effort": self.effort}
        if output_format is not None:
            output_config["format"] = output_format
        params: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": self.max_tokens,
            "output_config": output_config,
            "messages": messages,
        }
        if system:
            params["system"] = system
        return params

    async def _send(self, params: dict[str, Any]) -> Any:
        """Send one request and check stop_reason. Returns the SDK's message."""
        from anthropic import APIConnectionError, APIStatusError

        try:
            # client.beta.messages: the refusal-fallback middleware only handles beta requests.
            res = await self._client.beta.messages.create(**params)
        except APIStatusError as exc:  # 4xx/5xx after the SDK's own retries (429, 5xx)
            raise LLMError(f"Bedrock returned {exc.status_code}: {exc.message}") from exc
        except APIConnectionError as exc:
            raise LLMError(f"Could not reach Bedrock: {exc}") from exc

        if res.stop_reason == "refusal":
            raise LLMRefusal("The model declined to answer this request.")
        if res.stop_reason == "max_tokens":
            raise LLMError("The answer was cut off (max_tokens). Raise LLM_MAX_TOKENS.")
        return res

    @staticmethod
    def _text(res: Any) -> str:
        # Content can hold thinking and tool_use blocks too; the answer is the text blocks.
        return "".join(block.text for block in res.content if block.type == "text")

    async def _create(
        self, prompt: str, system: str | None, output_format: Mapping[str, Any] | None
    ) -> LLMReply:
        params = self._params([{"role": "user", "content": prompt}], system, output_format)
        # A fresh fallback state per question: each one-shot Ask AI is its own conversation,
        # so a refusal on one ticket doesn't pin later, unrelated tickets to the fallback.
        with self.session():
            res = await self._send(params)
        return LLMReply(
            text=self._text(res),
            model=res.model,
            input_tokens=res.usage.input_tokens,
            output_tokens=res.usage.output_tokens,
        )

    @staticmethod
    def _messages(conversation: Conversation) -> list[dict[str, Any]]:
        """Our conversation types -> Anthropic Messages API messages."""
        messages: list[dict[str, Any]] = []
        for item in conversation:
            if isinstance(item, UserMessage):
                messages.append({"role": "user", "content": item.text})
            elif isinstance(item, AgentTurn):
                # The reply's content blocks exactly as received (thinking blocks included).
                messages.append({"role": "assistant", "content": item.raw})
            else:
                # All results of one turn go back together, in one user message.
                content = [
                    {
                        "type": "tool_result",
                        "tool_use_id": r.call.id,
                        "content": r.content,
                        "is_error": r.is_error,
                    }
                    for r in item.results
                ]
                messages.append({"role": "user", "content": content})
        return messages

    async def tool_turn(
        self,
        conversation: Conversation,
        *,
        system: str,
        tools: Sequence[ToolSpec],
        schema: Mapping[str, Any],
        allow_tools: bool = True,
    ) -> AgentTurn:
        params = self._params(
            self._messages(conversation), system, {"type": "json_schema", "schema": schema}
        )
        params["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in tools
        ]
        # "auto": the model decides whether to call a tool. "none": the tools stay listed (so
        # the earlier tool calls still make sense) but the model must answer now.
        params["tool_choice"] = {"type": "auto" if allow_tools else "none"}
        res = await self._send(params)
        calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in res.content
            if block.type == "tool_use"
        ]
        return AgentTurn(
            text="" if calls else self._text(res),
            model=res.model,
            input_tokens=res.usage.input_tokens,
            output_tokens=res.usage.output_tokens,
            tool_calls=calls,
            raw=res.content,
        )

    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        return (await self._create(prompt, system, None)).text

    async def complete_json(
        self, prompt: str, *, system: str, schema: Mapping[str, Any]
    ) -> LLMReply:
        return await self._create(prompt, system, {"type": "json_schema", "schema": schema})

    async def aclose(self) -> None:
        await self._client.close()


class OllamaLLM:
    """Talks to a local Ollama server (https://ollama.com), using its /api/chat endpoint."""

    def __init__(
        self, base_url: str, model: str, temperature: float = 0.7, timeout: float = 120
    ) -> None:
        self.model = model
        self.model_id = f"ollama/{model}"
        self.temperature = temperature
        self.client = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def _chat(
        self, prompt: str, system: str | None, fmt: Any, temperature: float
    ) -> dict[str, Any]:
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature},
        }
        if fmt is not None:
            body["format"] = fmt
        try:
            res = await self.client.post("/api/chat", json=body)
            res.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama request failed: {exc}") from exc
        return res.json()

    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        data = await self._chat(prompt, system, "json" if json_output else None, self.temperature)
        return data["message"]["content"]

    async def complete_json(
        self, prompt: str, *, system: str, schema: Mapping[str, Any]
    ) -> LLMReply:
        # Ollama takes a JSON schema in "format" and constrains the output to it.
        # Temperature 0: we want the most likely grounded answer, not variety.
        data = await self._chat(prompt, system, dict(schema), 0.0)
        return LLMReply(
            text=data["message"]["content"],
            model=self.model_id,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
        )

    def session(self) -> AbstractContextManager[Any]:
        return contextlib.nullcontext()

    async def tool_turn(
        self,
        conversation: Conversation,
        *,
        system: str,
        tools: Sequence[ToolSpec],
        schema: Mapping[str, Any],
        allow_tools: bool = True,
    ) -> AgentTurn:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for item in conversation:
            if isinstance(item, UserMessage):
                messages.append({"role": "user", "content": item.text})
            elif isinstance(item, AgentTurn):
                messages.append(item.raw)
            else:
                messages += [
                    {"role": "tool", "content": r.content, "tool_name": r.call.name}
                    for r in item.results
                ]
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.0},
        }
        if allow_tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ]
        else:
            # A JSON schema in "format" would stop the model writing tool calls, so it's only
            # sent on the turn where the model has to give its final answer.
            body["format"] = dict(schema)
        try:
            res = await self.client.post("/api/chat", json=body)
            res.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama request failed: {exc}") from exc
        data = res.json()
        message = data["message"]
        calls = [
            ToolCall(
                id=uuid.uuid4().hex,  # Ollama has no call ids; results are matched by order
                name=c["function"]["name"],
                arguments=c["function"].get("arguments") or {},
            )
            for c in message.get("tool_calls") or []
        ]
        return AgentTurn(
            text="" if calls else message.get("content", ""),
            model=self.model_id,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            tool_calls=calls,
            raw=message,
        )

    async def aclose(self) -> None:
        await self.client.aclose()


class FakeLLM:
    """Returns replies from a function you give it, and records every prompt it was sent."""

    model_id = "fake"

    def __init__(
        self,
        reply: Callable[[str], str] = lambda prompt: "fake reply",
        script: Callable[[Conversation, bool], AgentTurn] | None = None,
    ) -> None:
        self.reply = reply
        # For tool loops: a function (conversation, allow_tools) -> AgentTurn.
        self.script = script or fake_agent
        self.prompts: list[str] = []
        self.systems: list[str | None] = []
        self.turns: list[tuple[Conversation, bool]] = []  # what each tool_turn was sent

    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        self.prompts.append(prompt)
        self.systems.append(system)
        return self.reply(prompt)

    async def complete_json(
        self, prompt: str, *, system: str, schema: Mapping[str, Any]
    ) -> LLMReply:
        text = await self.complete(prompt, system=system, json_output=True)
        return LLMReply(
            text=text,
            model=self.model_id,
            input_tokens=len(prompt) // 4,
            output_tokens=len(text) // 4,
        )

    def session(self) -> AbstractContextManager[Any]:
        return contextlib.nullcontext()

    async def tool_turn(
        self,
        conversation: Conversation,
        *,
        system: str,
        tools: Sequence[ToolSpec],
        schema: Mapping[str, Any],
        allow_tools: bool = True,
    ) -> AgentTurn:
        self.systems.append(system)
        self.turns.append((list(conversation), allow_tools))
        return self.script(conversation, allow_tools)


def fake_agent(conversation: Conversation, allow_tools: bool) -> AgentTurn:
    """FakeLLM's default agent: search once with the ticket's title, then answer, citing the
    first past ticket it has seen (from the first message or from the search results)."""
    first = conversation[0]
    assert isinstance(first, UserMessage)
    searched = any(isinstance(item, ToolResults) for item in conversation)
    if allow_tools and not searched:
        title = re.search(r"Short description: (.+)", first.text)
        query = title.group(1) if title else "error"
        call = ToolCall(id="call_1", name="search_tickets", arguments={"query": query})
        return AgentTurn(text="", model="fake", tool_calls=[call])
    seen = "\n".join(
        [first.text]
        + [
            r.content
            for item in conversation
            if isinstance(item, ToolResults)
            for r in item.results
        ]
    )
    numbers = re.findall(r'<past_ticket number="(INC\d{7})"', seen)
    numbers += re.findall(r'"number": "(INC\d{7})"', seen)
    text = fake_answer("".join(f'<past_ticket number="{n}"' for n in numbers[:1]))
    return AgentTurn(text=text, model="fake", input_tokens=len(seen) // 4, output_tokens=40)


def fake_answer(prompt: str) -> str:
    """FakeLLM's default for Ask AI: one step citing the first past ticket in the prompt."""
    numbers = re.findall(r'<past_ticket number="(INC\d{7})"', prompt)
    if not numbers:
        return json.dumps(
            {
                "summary": "No similar resolved ticket was found.",
                "steps": [
                    {
                        "text": "Collect the exact error message and when it started.",
                        "citations": [],
                    }
                ],
                "confidence": "low",
                "no_good_match": True,
            }
        )
    return json.dumps(
        {
            "summary": f"Looks like the same problem as {numbers[0]}.",
            "steps": [{"text": f"Apply the fix from {numbers[0]}.", "citations": [numbers[0]]}],
            "confidence": "medium",
            "no_good_match": False,
        }
    )


def get_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "bedrock":
        return BedrockClaudeLLM(
            settings.bedrock_llm_model_id,
            settings.aws_region,
            fallback_model_id=settings.bedrock_llm_fallback_model_id or None,
            effort=settings.llm_effort,
            max_tokens=settings.llm_max_tokens,
        )
    if settings.llm_provider == "ollama":
        return OllamaLLM(settings.ollama_url, settings.ollama_model)
    if settings.llm_provider == "fake":
        return FakeLLM(fake_answer)
    raise ValueError(f"Unknown LLM_PROVIDER: {settings.llm_provider!r}")
