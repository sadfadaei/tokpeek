"""Provider definitions: where to forward a request and how to read usage back out."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Usage:
    """Token counts for one request, normalised across every provider."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0

    def is_empty(self) -> bool:
        """True when the upstream told us nothing we can meter."""
        return not (self.input_tokens or self.output_tokens or self.cached_input_tokens)


@dataclass
class Provider:
    """One upstream API, plus the two functions that make it meterable."""

    name: str
    base_url: str
    auth: Callable[[str], dict[str, str]]
    read_usage: Callable[[dict], Usage]
    read_stream: Callable[[list[dict]], Usage]
    model_field: str = "model"
    extra_headers: dict[str, str] = field(default_factory=dict)

    def env_key(self) -> str | None:
        """The upstream credential, read from the environment at request time."""
        return os.getenv(f"{self.name.upper()}_API_KEY")

    def url(self) -> str:
        """Base URL, overridable with TOKPEEK_<NAME>_BASE_URL for gateways and mocks."""
        return os.getenv(f"TOKPEEK_{self.name.upper()}_BASE_URL", self.base_url).rstrip("/")


def _bearer(key: str) -> dict[str, str]:
    """Authorization header used by OpenAI and every OpenAI-compatible clone."""
    return {"authorization": f"Bearer {key}"}


def _x_api_key(key: str) -> dict[str, str]:
    """Header style used by the Anthropic Messages API."""
    return {"x-api-key": key, "anthropic-version": "2023-06-01"}


def _goog_api_key(key: str) -> dict[str, str]:
    """Header style used by the Google Generative Language API."""
    return {"x-goog-api-key": key}


def _openai_usage(body: dict) -> Usage:
    """Read the `usage` block returned by OpenAI-shaped chat completions."""
    u = body.get("usage") or {}
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    return Usage(
        input_tokens=u.get("prompt_tokens", 0) - cached,
        output_tokens=u.get("completion_tokens", 0),
        cached_input_tokens=cached,
    )


def _openai_stream(chunks: list[dict]) -> Usage:
    """Pick the trailing usage chunk out of an OpenAI SSE stream."""
    for chunk in reversed(chunks):
        if chunk.get("usage"):
            return _openai_usage(chunk)
    return Usage()


def _anthropic_usage(body: dict) -> Usage:
    """Read the `usage` block returned by the Anthropic Messages API."""
    u = body.get("usage") or {}
    return Usage(
        input_tokens=u.get("input_tokens", 0),
        output_tokens=u.get("output_tokens", 0),
        cached_input_tokens=u.get("cache_read_input_tokens", 0),
    )


def _anthropic_stream(chunks: list[dict]) -> Usage:
    """Merge Anthropic's split stream accounting: inputs arrive first, outputs last."""
    total = Usage()
    for chunk in chunks:
        source = chunk.get("message", chunk)
        part = _anthropic_usage(source)
        total.input_tokens = max(total.input_tokens, part.input_tokens)
        total.cached_input_tokens = max(total.cached_input_tokens, part.cached_input_tokens)
        total.output_tokens = max(total.output_tokens, part.output_tokens)
    return total


def _gemini_usage(body: dict) -> Usage:
    """Read `usageMetadata` returned by the Google Generative Language API."""
    u = body.get("usageMetadata") or {}
    cached = u.get("cachedContentTokenCount", 0)
    return Usage(
        input_tokens=u.get("promptTokenCount", 0) - cached,
        output_tokens=u.get("candidatesTokenCount", 0),
        cached_input_tokens=cached,
    )


def _gemini_stream(chunks: list[dict]) -> Usage:
    """Gemini repeats cumulative usage on every chunk, so the last one wins."""
    for chunk in reversed(chunks):
        if chunk.get("usageMetadata"):
            return _gemini_usage(chunk)
    return Usage()


#: Built-in upstreams. Anything OpenAI-compatible only needs a new base URL.
REGISTRY: dict[str, Provider] = {
    p.name: p
    for p in [
        Provider("openai", "https://api.openai.com", _bearer, _openai_usage, _openai_stream),
        Provider("anthropic", "https://api.anthropic.com", _x_api_key, _anthropic_usage, _anthropic_stream),
        Provider("groq", "https://api.groq.com/openai", _bearer, _openai_usage, _openai_stream),
        Provider("mistral", "https://api.mistral.ai", _bearer, _openai_usage, _openai_stream),
        Provider("deepseek", "https://api.deepseek.com", _bearer, _openai_usage, _openai_stream),
        Provider("together", "https://api.together.xyz", _bearer, _openai_usage, _openai_stream),
        Provider("openrouter", "https://openrouter.ai/api", _bearer, _openai_usage, _openai_stream),
        Provider("ollama", "http://localhost:11434", _bearer, _openai_usage, _openai_stream),
        Provider("gemini", "https://generativelanguage.googleapis.com", _goog_api_key, _gemini_usage, _gemini_stream),
    ]
}


def register(name: str, base_url: str, dialect: str = "openai") -> Provider:
    """Add an upstream at runtime; `dialect` picks which usage parser to reuse."""
    template = REGISTRY[dialect]
    provider = Provider(name, base_url.rstrip("/"), template.auth, template.read_usage, template.read_stream)
    REGISTRY[name] = provider
    return provider


def parse_sse(raw: bytes) -> list[dict]:
    """Turn a captured SSE body into the JSON payloads it carried."""
    payloads = []
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        blob = line[5:].strip()
        if blob and blob != "[DONE]":
            try:
                payloads.append(json.loads(blob))
            except json.JSONDecodeError:
                continue
    return payloads
