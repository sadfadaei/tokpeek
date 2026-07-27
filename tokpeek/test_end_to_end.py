"""End-to-end check: a mock upstream, a real proxy hop, and the numbers that come out."""

import asyncio
import json
import os
import tempfile
import threading
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

os.environ["TOKPEEK_DB"] = tempfile.mktemp(suffix=".db")
os.environ["OPENAI_API_KEY"] = "REAL-UPSTREAM-KEY"
os.environ["ANTHROPIC_API_KEY"] = "REAL-ANTHROPIC-KEY"
os.environ["TOKPEEK_OPENAI_BASE_URL"] = "http://127.0.0.1:9999"
os.environ["TOKPEEK_ANTHROPIC_BASE_URL"] = "http://127.0.0.1:9999"

upstream = FastAPI()


@upstream.post("/v1/chat/completions")
async def chat(request: Request):
    """Stand in for any OpenAI-compatible endpoint."""
    body = await request.json()
    assert request.headers["authorization"] == "Bearer REAL-UPSTREAM-KEY"
    if body.get("stream"):

        async def gen():
            yield b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
            await asyncio.sleep(0.01)
            yield b'data: {"usage":{"prompt_tokens":100,"completion_tokens":40,"prompt_tokens_details":{"cached_tokens":20}}}\n\n'
            yield b"data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")
    return JSONResponse(
        {
            "choices": [{"message": {"content": "hello"}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 300, "prompt_tokens_details": {"cached_tokens": 200}},
        }
    )


@upstream.post("/v1/messages")
async def messages(request: Request):
    """Stand in for the Anthropic Messages API."""
    assert request.headers["x-api-key"] == "REAL-ANTHROPIC-KEY"
    return JSONResponse(
        {"content": [{"text": "hey"}], "usage": {"input_tokens": 500, "output_tokens": 250, "cache_read_input_tokens": 100}}
    )


def start_upstream():
    """Run the mock provider on a background thread."""
    server = uvicorn.Server(uvicorn.Config(upstream, port=9999, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    time.sleep(1.5)


def main():
    start_upstream()
    from fastapi.testclient import TestClient

    from tokpeek import pricing, storage
    from tokpeek.server import app

    storage.init()
    key = storage.add_member("alice", "platform")
    client = TestClient(app)
    checks = []

    r = client.post(
        "/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    checks.append(("openai non-streaming passthrough", r.status_code == 200 and "choices" in r.json()))

    r = client.post(
        "/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "gpt-4o-mini", "stream": True, "messages": []},
    )
    checks.append(("openai streaming passthrough", r.status_code == 200 and b"[DONE]" in r.content))

    r = client.post("/anthropic/v1/messages", headers={"x-api-key": key}, json={"model": "claude-sonnet-4-5", "messages": []})
    checks.append(("anthropic passthrough", r.status_code == 200))

    r = client.post("/openai/v1/chat/completions", headers={"Authorization": "Bearer nope"}, json={})
    checks.append(("unknown key rejected", r.status_code == 401))

    r = client.post("/nosuch/v1/x", headers={"Authorization": f"Bearer {key}"}, json={})
    checks.append(("unknown provider rejected", r.status_code == 404))

    time.sleep(0.3)
    snap = client.get("/api/snapshot?hours=24").json()
    totals = snap["totals"]
    checks.append(("three requests metered", totals["requests"] == 3))
    # OpenAI folds cached tokens into prompt_tokens; Anthropic reports them alongside input_tokens.
    checks.append(("input tokens summed", totals["input_tokens"] == 1200 + 100 + 600))
    checks.append(("output tokens summed", totals["output_tokens"] == 300 + 40 + 250))
    checks.append(("models broken out", {r["label"] for r in snap["by_model"]} == {"gpt-4o-mini", "claude-sonnet-4-5"}))
    checks.append(("team attributed", snap["by_member"][0]["label"] == "alice"))
    checks.append(("unpriced models flagged", len(snap["unpriced"]) == 2 and totals["cost_usd"] == 0))

    table = {"gpt-4o-mini": {"input": 0.15, "output": 0.60, "cached_input": 0.075}}
    priced = pricing.cost_usd("gpt-4o-mini", type("U", (), {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cached_input_tokens": 0})(), table)
    checks.append(("pricing math", priced == 0.75))
    prefix = pricing.match_model("claude-sonnet-4-5-20250929", {"claude-sonnet": {"input": 3.0, "output": 15.0}})
    checks.append(("prefix price matching", prefix is not None))

    checks.append(("dashboard served", client.get("/").status_code == 200))
    checks.append(("team filter", client.get("/api/snapshot?team=platform").json()["totals"]["requests"] == 3))
    checks.append(("team filter excludes others", client.get("/api/snapshot?team=other").json()["totals"]["requests"] == 0))

    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    failed = [n for n, ok in checks if not ok]
    print(json.dumps(totals, indent=2))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
