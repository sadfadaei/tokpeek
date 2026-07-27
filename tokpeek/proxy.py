"""The metering hop: forward the call, read the usage the provider reports, log it."""

from __future__ import annotations

import json
import re
import time

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import storage
from .pricing import cost_usd
from .providers import REGISTRY, Usage, parse_sse

router = APIRouter()

#: Headers that belong to the hop between client and TokPeek, not to the upstream.
HOP_HEADERS = {"host", "authorization", "x-api-key", "content-length", "connection", "accept-encoding"}

MODEL_IN_PATH = re.compile(r"models/([^:/?]+)")


def client_key(request: Request) -> str | None:
    """Pull the TokPeek key out of whichever header the SDK happened to use."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key")


def forward_headers(request: Request, auth: dict[str, str]) -> dict[str, str]:
    """Copy the caller's headers, swapping their TokPeek key for the real one."""
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_HEADERS}
    headers.update(auth)
    return headers


def resolve_model(body: bytes, path: str, field: str) -> tuple[str, bool]:
    """Find the model name and whether the caller asked for a stream."""
    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        payload = {}
    match = MODEL_IN_PATH.search(path)
    model = payload.get(field) or (match.group(1) if match else "unknown")
    streaming = bool(payload.get("stream")) or ":streamGenerateContent" in path
    return model, streaming


def log(provider, member, model, usage: Usage, started: float, status: int, streamed: bool) -> None:
    """Persist one metered request, skipping calls the upstream never priced."""
    if usage.is_empty():
        return
    storage.record(
        provider=provider.name,
        model=model,
        member=member["name"],
        team=member["team"],
        input_tokens=usage.input_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=cost_usd(model, usage),
        latency_ms=int((time.monotonic() - started) * 1000),
        status=status,
        streamed=int(streamed),
    )


@router.api_route("/{provider_name}/{path:path}", methods=["GET", "POST"])
async def meter(provider_name: str, path: str, request: Request):
    """Proxy one call to `provider_name` and record what it consumed."""
    provider = REGISTRY.get(provider_name)
    if provider is None:
        return JSONResponse({"error": f"unknown provider {provider_name!r}"}, status_code=404)

    member = storage.find_member(client_key(request) or "")
    if member is None:
        return JSONResponse({"error": "unknown or missing TokPeek key"}, status_code=401)

    upstream_key = provider.env_key()
    if not upstream_key:
        return JSONResponse(
            {"error": f"set {provider.name.upper()}_API_KEY where TokPeek runs"}, status_code=503
        )

    body = await request.body()
    model, streaming = resolve_model(body, path, provider.model_field)
    url = f"{provider.url()}/{path}"
    headers = forward_headers(request, provider.auth(upstream_key))
    started = time.monotonic()
    client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))

    if not streaming:
        try:
            upstream = await client.request(
                request.method, url, content=body, headers=headers, params=request.query_params
            )
        finally:
            await client.aclose()
        try:
            log(provider, member, model, provider.read_usage(upstream.json()), started, upstream.status_code, False)
        except (json.JSONDecodeError, ValueError):
            pass
        return Response(
            upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type"),
        )

    async def relay():
        """Pass stream chunks straight through while keeping a copy to meter."""
        captured = bytearray()
        try:
            req = client.build_request(
                request.method, url, content=body, headers=headers, params=request.query_params
            )
            upstream = await client.send(req, stream=True)
            async for chunk in upstream.aiter_bytes():
                captured.extend(chunk)
                yield chunk
            await upstream.aclose()
            log(provider, member, model, provider.read_stream(parse_sse(bytes(captured))), started, upstream.status_code, True)
        finally:
            await client.aclose()

    return StreamingResponse(relay(), media_type="text/event-stream")
