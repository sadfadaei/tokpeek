# TokPeek

One meter for every LLM your team calls.

You are probably paying four or five providers at once. Each of them has a usage
dashboard, each dashboard covers only that provider, most of them lag by hours,
and none of them can tell you which person or which service burned the tokens.
TokPeek sits in front of the calls instead of behind them, so the numbers are
yours: per person, per team, per model, in real time.

It runs on your machine. There is no hosted service, no account to create, and
nothing to pay for.

```
$ tokpeek watch

╭──────────────────── last 24h · platform ────────────────────╮
│ 1,284 requests   3.9M in   612k out   $14.7031   842 ms avg │
│ ▂▃▂▁▄▇█▅▃▂▂▁▁▂▃▅▆█▇▄▃▂▁▁                                    │
╰─────────────────────────────────────────────────────────────╯
```

## How it works

TokPeek is a reverse proxy. Your code keeps using the official SDK; you only
change the base URL and the key.

```
your app  ──►  TokPeek  ──►  OpenAI / Anthropic / Groq / Ollama / …
                   │
                   └──►  SQLite  ──►  dashboard + CLI
```

Every provider returns a `usage` block on the response. TokPeek reads it,
normalises it, attributes it to whoever's key made the call, prices it, and
writes one row. The response body is passed through untouched, streaming
included — the meter never sits between your user and their tokens.

This is deliberately not the same thing as polling a provider's billing API.
Those exist (OpenAI has a Usage and Costs API, Anthropic has `usage_report` and
`cost_report`), but they need organisation admin credentials, they report at the
org or workspace level, and they settle on a delay. They are good for
reconciling the invoice at month end. They cannot tell you that the retrieval
service has been looping since 03:00. TokPeek can, and it can do it for
providers that publish no usage API at all.

## Install

```bash
pip install tokpeek        # or: uv pip install tokpeek
```

Python 3.11 or newer. Five dependencies, all of them ordinary: FastAPI, uvicorn,
httpx, Typer, Rich.

## Getting started

Put the upstream keys where TokPeek runs — it is the only process that needs
them, which is the point.

```bash
export OPENAI_API_KEY=sk-...
export ANTHROPIC_API_KEY=sk-ant-...

tokpeek keys add alice --team platform
# tm_gBy0kuMIVYOAgliNf2_Mz7sUUfxwo-7b  →  alice (platform)

tokpeek serve
# TokPeek dashboard on http://127.0.0.1:8787
```

Hand out the `tm_…` key, not the real one. Then point any client at the proxy:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8787/openai/v1", api_key="tm_gBy0ku...")
client.chat.completions.create(model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])
```

```python
from anthropic import Anthropic

client = Anthropic(base_url="http://localhost:8787/anthropic", api_key="tm_gBy0ku...")
```

The call appears on the dashboard within three seconds. Nothing else changes.

## Commands

```
tokpeek serve                        proxy, JSON API and dashboard on one port
tokpeek watch --team platform        live monitor in the terminal
tokpeek report --hours 168 --by member
tokpeek keys add|list|revoke
tokpeek pricing missing|set
tokpeek providers
```

`watch` is the same data as the browser, drawn with Rich. Useful in a tmux pane
next to whatever you are running.

## Teams

A team is a label on a key. That is the whole model, and it is enough for the
size of group that needs this.

```bash
tokpeek keys add alice  --team platform
tokpeek keys add bob    --team research
tokpeek keys add ci-bot --team platform
```

Revoking a key stops it being accepted immediately and keeps its history, so
someone leaving does not put a hole in last quarter's numbers. Give a service
its own key and it shows up as its own line — CI running at 3am is much easier
to spot when it is not averaged in with three humans.

For anything larger, put TokPeek behind your own auth and treat the key as an
internal identifier.

## Prices

`prices.toml` ships empty, on purpose. Model prices change often, vary by
region and tier, and are exactly the sort of thing that is worse wrong than
absent. TokPeek will not invent them.

Until a model has a row, it is metered in tokens and reported as uncosted — the
dashboard says so rather than quietly showing you a low number.

```bash
tokpeek pricing missing
tokpeek pricing set gpt-4o-mini --input 0.15 --output 0.60 --cached-input 0.075
```

Rates are USD per million tokens, taken from your provider's pricing page. Names
match exactly first and then by longest prefix, so one `claude-sonnet` row
covers every dated snapshot that follows.

## Providers

Built in: OpenAI, Anthropic, Gemini, Groq, Mistral, DeepSeek, Together,
OpenRouter, Ollama.

Anything speaking the OpenAI wire format works with one line, which in practice
means anything — vLLM, LM Studio, LiteLLM, an internal gateway:

```python
from tokpeek.providers import register

register("vllm", "http://gpu-box.internal:8000")
```

Override a built-in base URL without touching code by setting
`TOKPEEK_OPENAI_BASE_URL` and friends. Providers that report usage in their
own shape need a parser, which is about ten lines; `providers.py` has the
existing ones side by side to copy from.

## Cost of running it

Nothing, in every sense that matters.

There is no paid dependency, no license tier, and no telemetry. Storage is
SQLite, so a year of moderate traffic is a file you can email. On a laptop it
idles at around 60 MB of RAM and adds a low single-digit millisecond to each
call — the proxy hop, not the model.

If you want it reachable by a team, it is one container on the smallest instance
any host sells, or a free tier if your host still has one. Mount a volume for
the database and it survives restarts. Requirements are one Python process and
one writable directory.

## What it does not do

Being clear about this is cheaper than disappointing you later.

It only sees traffic that goes through it. Calls made directly to a provider, or
from Claude Code, ChatGPT, and other first-party apps, are invisible to it.
Those are consumer surfaces with no proxy seam; use the vendor's own dashboard.

It reports what the provider reports. If an upstream omits `usage` on a
streaming response, that request is counted as unmetered rather than guessed at.
TokPeek never estimates token counts by tokenising the prompt itself.

It is not your invoice. Providers round, batch, and apply discounts TokPeek
knows nothing about. Treat the number as an operational signal that should track
the bill closely, not as accounting.

It stores metadata, never message content. Prompts and completions pass through
and are dropped. That is a design constraint, not a setting.

## Layout

```
tokpeek/
  providers.py   upstream definitions and the usage parsers, one per API shape
  proxy.py       the metering hop
  pricing.py     token counts to dollars
  storage.py     schema and every query the UI needs
  api.py         one snapshot endpoint
  server.py      app assembly
  cli.py         serve, watch, report, keys, pricing
  static/        the dashboard, one file, no build step
```

Roughly 800 lines. `tests/test_end_to_end.py` runs a mock provider and pushes
real requests through the real proxy:

```bash
python tests/test_end_to_end.py
```

## Contributing

The most useful contribution is a provider. If you use something that isn't in
the list, add it to `REGISTRY` and, if it reports usage in its own shape, a
parser next to the others. Two functions and a line in a dict.

Bug reports are more useful with the provider, the model, and whether the call
was streaming — that combination is where the edge cases live.

MIT.
