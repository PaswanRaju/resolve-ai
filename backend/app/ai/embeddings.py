"""One small interface for every embedding model the app uses.

An embedding model turns text into a list of numbers (a vector) so that texts with similar
meaning get vectors that point in a similar direction. Similar-ticket search compares those
vectors with cosine similarity.

Three setups, chosen with one setting (EMBEDDING_PROVIDER), like the LLM interface:
  - LocalEmbedder:        fastembed + BAAI/bge-small-en-v1.5 (384 numbers) on the CPU. Free,
                          offline, and uses ONNX instead of PyTorch so the Docker image stays small.
  - BedrockTitanEmbedder: Amazon Titan Text Embeddings V2 on Bedrock (1,024 numbers). Production.
  - FakeEmbedder:         a deterministic word-hashing vector. Tests and CI: no model download.

Vectors from two different models can't be compared. That's why every embedder has a
`model_id`, which is stored on each ticket next to its vector.
"""

import asyncio
import hashlib
import json
import math
import re
from collections.abc import Sequence
from typing import Any, Protocol

from app.config import Settings


class Embedder(Protocol):
    model_id: str
    dimensions: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, in the same order."""
        ...


class LocalEmbedder:
    """fastembed on the CPU. The model (about 70 MB) downloads on first use and is cached."""

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        from fastembed import TextEmbedding  # imported here so tests don't need it

        self._model = TextEmbedding(model_name)
        self.model_id = model_name
        self.dimensions = len(next(iter(self._model.embed(["dimension check"]))))

    def _embed_sync(self, texts: Sequence[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.embed(list(texts), batch_size=64)]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # The model is CPU-bound, so it runs in a worker thread instead of blocking the event loop.
        return await asyncio.to_thread(self._embed_sync, texts)


class BedrockTitanEmbedder:
    """Amazon Titan Text Embeddings V2. Titan takes one text per request, so we send a few
    requests at a time. AWS credentials come from the usual places (env vars, IAM role)."""

    def __init__(
        self,
        model_id: str,
        dimensions: int = 1024,
        region: str = "us-east-1",
        client: Any | None = None,
        concurrency: int = 8,
    ) -> None:
        if client is None:
            import boto3  # imported here so local development doesn't need AWS

            client = boto3.client("bedrock-runtime", region_name=region)
        self._client = client
        self._limit = asyncio.Semaphore(concurrency)
        self.model_id = model_id
        self.dimensions = dimensions

    def _embed_one_sync(self, text: str) -> list[float]:
        body = {"inputText": text, "dimensions": self.dimensions, "normalize": True}
        res = self._client.invoke_model(modelId=self.model_id, body=json.dumps(body))
        return json.loads(res["body"].read())["embedding"]

    async def _embed_one(self, text: str) -> list[float]:
        async with self._limit:
            return await asyncio.to_thread(self._embed_one_sync, text)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return list(await asyncio.gather(*(self._embed_one(t) for t in texts)))


_WORD = re.compile(r"[a-z0-9]+")


class FakeEmbedder:
    """Hashes each word into one of `dimensions` slots and normalises the counts.

    Texts that share words get similar vectors, which is enough to test the search plumbing
    end to end. It knows nothing about meaning ("VPN" and "GlobalProtect" are unrelated to it).
    hashlib is used instead of hash() because hash() changes between Python runs.
    """

    def __init__(self, dimensions: int = 64) -> None:
        self.model_id = f"fake-{dimensions}"
        self.dimensions = dimensions

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for word in _WORD.findall(text.lower()):
            slot = int.from_bytes(hashlib.md5(word.encode()).digest()[:4], "big")
            vector[slot % self.dimensions] += 1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        return [x / norm for x in vector]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


def get_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "local":
        return LocalEmbedder(settings.local_embedding_model)
    if settings.embedding_provider == "bedrock":
        return BedrockTitanEmbedder(
            settings.bedrock_embedding_model_id,
            settings.bedrock_embedding_dimensions,
            settings.aws_region,
        )
    if settings.embedding_provider == "fake":
        return FakeEmbedder()
    raise ValueError(f"Unknown EMBEDDING_PROVIDER: {settings.embedding_provider!r}")
