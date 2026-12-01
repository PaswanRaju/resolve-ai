"""One small interface for every text-generation model the app uses.

Code that needs an LLM depends on `LLM`, not on a vendor. That gives three setups:
  - OllamaLLM: a free local model, for development (and pass 2 of the seed data)
  - FakeLLM:   deterministic canned replies, for tests and CI (no network, no cost)
  - BedrockLLM: Claude on AWS Bedrock, for production (added in step 5)
Switching is one setting (LLM_PROVIDER).
"""

from collections.abc import Callable
from typing import Protocol

import httpx

from app.config import Settings


class LLM(Protocol):
    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        """Return the model's reply to `prompt`. json_output asks the model for JSON only."""
        ...


class OllamaLLM:
    """Talks to a local Ollama server (https://ollama.com), using its /api/chat endpoint."""

    def __init__(
        self, base_url: str, model: str, temperature: float = 0.7, timeout: float = 120
    ) -> None:
        self.model = model
        self.temperature = temperature
        self.client = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": self.temperature},
        }
        if json_output:
            body["format"] = "json"
        res = await self.client.post("/api/chat", json=body)
        res.raise_for_status()
        return res.json()["message"]["content"]

    async def aclose(self) -> None:
        await self.client.aclose()


class FakeLLM:
    """Returns replies from a function you give it, and records every prompt it was sent."""

    def __init__(self, reply: Callable[[str], str] = lambda prompt: "fake reply") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def complete(
        self, prompt: str, *, system: str | None = None, json_output: bool = False
    ) -> str:
        self.prompts.append(prompt)
        return self.reply(prompt)


def get_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "ollama":
        return OllamaLLM(settings.ollama_url, settings.ollama_model)
    if settings.llm_provider == "fake":
        return FakeLLM()
    raise ValueError(f"Unknown LLM_PROVIDER: {settings.llm_provider!r}")
