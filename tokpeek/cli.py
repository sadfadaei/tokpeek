"""Command line entry points. `tokpeek watch` is the terminal twin of the dashboard."""

from __future__ import annotations

import time
from pathlib import Path

import typer
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import storage
from .pricing import DEFAULT_TABLE, load_table, unpriced_models
from .providers import REGISTRY, register

app = typer.Typer(add_completion=False, help="Meter every LLM call your team makes.")
keys = typer.Typer(help="Issue and revoke TokPeek keys.")
pricing = typer.Typer(help="Inspect and edit the price table.")
app.add_typer(keys, name="keys")
app.add_typer(pricing, name="pricing")
console = Console()

BLOCKS = " ▁▂▃▄▅▆▇█"


def money(value: float | None) -> str:
    """Format dollars, or a dash when the model has no price."""
    return "—" if value is None else f"${value:,.4f}"


def compact(number: int | None) -> str:
    """Shorten token counts so columns stay narrow."""
    n = number or 0
    for limit, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if n >= limit:
            return f"{n / limit:.1f}{suffix}"
    return str(n)


def sparkline(values: list[int]) -> str:
    """Draw a one-line histogram of the window."""
    if not values:
        return ""
    peak = max(values) or 1
    return "".join(BLOCKS[min(len(BLOCKS) - 1, round(v / peak * (len(BLOCKS) - 1)))] for v in values)


def headline(hours: int, team: str | None) -> Panel:
    """Top panel: the numbers you check first."""
    t = storage.totals(hours, team)
    trend = sparkline([row["tokens"] or 0 for row in storage.timeline(hours, team)])
    body = Text.assemble(
        (f"{t['requests']:,}", "bold"), " requests   ",
        (compact(t["input_tokens"]), "bold cyan"), " in   ",
        (compact(t["output_tokens"]), "bold magenta"), " out   ",
        (money(t["cost_usd"]), "bold green"), "   ",
        (f"{t['avg_latency_ms'] or 0} ms avg", "dim"),
        "\n", (trend, "green"),
    )
    scope = team or "all teams"
    return Panel(body, title=f"last {hours}h · {scope}", border_style="grey37")


def ranking(field: str, hours: int, team: str | None) -> Table:
    """Grouped table for one dimension of the window."""
    table = Table(title=f"by {field}", box=None, title_style="dim", header_style="dim", expand=True)
    for column in (field, "reqs", "tokens", "cost"):
        table.add_column(column, justify="left" if column == field else "right")
    for row in storage.breakdown(field, hours, team, limit=8):
        table.add_row(row["label"], str(row["requests"]), compact(row["tokens"]), money(row["cost_usd"]))
    return table


def tail(hours: int, team: str | None) -> Table:
    """The most recent calls, newest at the top."""
    table = Table(title="latest calls", box=None, title_style="dim", header_style="dim", expand=True)
    for column in ("time", "who", "model", "in", "out", "ms", "cost"):
        table.add_column(column, justify="right" if column != "who" else "left")
    for row in storage.recent(8, team):
        table.add_row(
            row["ts"][11:19],
            row["member"],
            row["model"],
            compact(row["input_tokens"] + row["cached_input_tokens"]),
            compact(row["output_tokens"]),
            str(row["latency_ms"] or ""),
            money(row["cost_usd"]),
        )
    return table


def frame(hours: int, team: str | None) -> Group:
    """One full render of the terminal monitor."""
    return Group(headline(hours, team), ranking("model", hours, team), tail(hours, team))


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8787, reload: bool = False) -> None:
    """Run the proxy, the JSON API, and the dashboard on one port."""
    import uvicorn

    console.print(f"[bold green]TokPeek[/] dashboard on http://{host}:{port}")
    uvicorn.run("tokpeek.server:app", host=host, port=port, reload=reload, log_level="warning")


@app.command()
def watch(hours: int = 24, team: str | None = None, interval: float = 2.0) -> None:
    """Live usage in the terminal, refreshed on a timer."""
    storage.init()
    with Live(frame(hours, team), console=console, refresh_per_second=4, screen=True) as live:
        while True:
            time.sleep(interval)
            live.update(frame(hours, team))


@app.command()
def report(hours: int = 24, team: str | None = None, by: str = "model") -> None:
    """Print a one-off summary and exit."""
    storage.init()
    console.print(headline(hours, team))
    console.print(ranking(by, hours, team))
    missing = unpriced_models(storage.seen_models(hours))
    if missing:
        console.print(f"[yellow]{len(missing)} model(s) have no price[/] — run [bold]tokpeek pricing missing[/]")


@keys.command("add")
def keys_add(name: str, team: str = "default") -> None:
    """Create a key for one person and print it once."""
    storage.init()
    console.print(f"[bold green]{storage.add_member(name, team)}[/]  →  {name} ({team})")


@keys.command("list")
def keys_list() -> None:
    """Show every issued key, masked."""
    storage.init()
    table = Table(box=None, header_style="dim")
    for column in ("name", "team", "key", "created"):
        table.add_column(column)
    for row in storage.list_members():
        table.add_row(row["name"], row["team"], f"{row['key'][:9]}…{row['key'][-4:]}", row["created_at"][:10])
    console.print(table)


@keys.command("revoke")
def keys_revoke(key: str) -> None:
    """Stop accepting a key; its recorded usage is kept."""
    storage.init()
    console.print("revoked" if storage.revoke_member(key) else "[red]no such key[/]")


@pricing.command("missing")
def pricing_missing(hours: int = 720) -> None:
    """List metered models that have no price, ready to paste into prices.toml."""
    storage.init()
    missing = unpriced_models(storage.seen_models(hours))
    if not missing:
        console.print("[green]every metered model has a price[/]")
        return
    for model in missing:
        console.print(f"[dim]# add to {DEFAULT_TABLE}[/]\n[{model}]\ninput = 0.00\noutput = 0.00\n")


@pricing.command("set")
def pricing_set(
    model: str,
    input: float = typer.Option(..., help="USD per million input tokens."),
    output: float = typer.Option(..., help="USD per million output tokens."),
    cached_input: float | None = typer.Option(None, help="USD per million cached input tokens."),
) -> None:
    """Append or update a price row, in USD per million tokens."""
    path = Path(DEFAULT_TABLE)
    lines = [f"\n[{model}]", f"input = {input}", f"output = {output}"]
    if cached_input is not None:
        lines.append(f"cached_input = {cached_input}")
    path.write_text(path.read_text() + "\n".join(lines) + "\n")
    load_table.cache_clear()
    console.print(f"priced [bold]{model}[/] at ${input}/M in, ${output}/M out")


@app.command()
def providers(add: str = "", url: str = "", dialect: str = "openai") -> None:
    """List built-in upstreams, or register another OpenAI-compatible one."""
    if add:
        register(add, url, dialect)
        console.print(f"[yellow]add {add} = {{ url = \"{url}\", dialect = \"{dialect}\" }} to your config to persist[/]")
    table = Table(box=None, header_style="dim")
    for column in ("provider", "base url", "credential"):
        table.add_column(column)
    for provider in REGISTRY.values():
        found = "set" if provider.env_key() else "[red]missing[/]"
        table.add_row(provider.name, provider.base_url, f"{provider.name.upper()}_API_KEY {found}")
    console.print(table)


if __name__ == "__main__":
    app()
