"""One small interface for every text-generation model the app uses.

Code that needs an LLM depends on `LLM`, not on a vendor. That gives three setups:
  - BedrockClaudeLLM: Claude on AWS Bedrock, for production and the demo (step 5)
  - OllamaLLM:        a free local model, for development (and pass 2 of the seed data)
  - FakeLLM:          deterministic canned replies, for tests and CI (no network, no cost)
Switching is one setting (LLM_PROVIDER).

Two methods:
  - complete():      plain text in, plain text out (the seed paraphraser uses it)
  - complete_json(): text in, JSON that follows a JSON schema out, plus token counts.
                     Ask AI uses it, so the answer can be checked field by field.
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import Settings


@dataclass
class LLMReply:
    text: str  # the model's answer (JSON text for complete_json)
    model: str  # which model actually answered (it can differ after a refusal fallback)
    input_tokens: int = 0
    output_tokens: int = 0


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

    async def _create(
        self, prompt: str, system: str | None, output_format: Mapping[str, Any] | None
    ) -> LLMReply:
        from anthropic import APIConnectionError, APIStatusError, BetaFallbackState

        output_config: dict[str, Any] = {"effort": self.effort}
        if output_format is not None:
            output_config["format"] = output_format
        params: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": self.max_tokens,
            "output_config": output_config,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            params["system"] = system
        try:
            # client.beta.messages: the refusal-fallback middleware only handles beta requests.
            # A fresh BetaFallbackState per question: each Ask AI is a one-off request, so a
            # refusal on one ticket shouldn't pin later, unrelated tickets to the fallback model.
            with BetaFallbackState():
                res = await self._client.beta.messages.create(**params)
        except APIStatusError as exc:  # 4xx/5xx after the SDK's own retries (429, 5xx)
            raise LLMError(f"Bedrock returned {exc.status_code}: {exc.message}") from exc
        except APIConnectionError as exc:
            raise LLMError(f"Could not reach Bedrock: {exc}") from exc

        if res.stop_reason == "refusal":
            raise LLMRefusal("The model declined to answer this request.")
        if res.stop_reason == "max_tokens":
            raise LLMError("The answer was cut off (max_tokens). Raise LLM_MAX_TOKENS.")
        # Content can hold thinking blocks too; the answer is the text block.
        text = "".join(block.text for block in res.content if block.type == "text")
        return LLMReply(
            text=text,
            model=res.model,
            input_tokens=res.usage.input_tokens,
            output_tokens=res.usage.output_tokens,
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

    async def aclose(self) -> None:
        await self.client.aclose()


class FakeLLM:
    """Returns replies from a function you give it, and records every prompt it was sent."""

    model_id = "fake"

    def __init__(self, reply: Callable[[str], str] = lambda prompt: "fake reply") -> None:
        self.reply = reply
        self.prompts: list[str] = []
        self.systems: list[str | None] = []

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
