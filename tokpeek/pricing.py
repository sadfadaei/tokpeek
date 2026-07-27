"""Turn token counts into dollars using a price table you control."""

from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path

from .providers import Usage

DEFAULT_TABLE = Path(__file__).parent / "prices.toml"


@lru_cache(maxsize=8)
def load_table(path: str | None = None) -> dict[str, dict[str, float]]:
    """Read the price table from disk once and cache it for the process."""
    target = Path(path) if path else DEFAULT_TABLE
    if not target.exists():
        return {}
    return tomllib.loads(target.read_text())


def match_model(model: str, table: dict) -> dict | None:
    """Find a price row by exact name, then by longest matching prefix."""
    if model in table:
        return table[model]
    candidates = [name for name in table if model.startswith(name)]
    return table[max(candidates, key=len)] if candidates else None


def cost_usd(model: str, usage: Usage, table: dict | None = None) -> float | None:
    """Price one request, or return None when the model has no entry."""
    row = match_model(model, table if table is not None else load_table())
    if row is None:
        return None
    per_million = (
        usage.input_tokens * row.get("input", 0.0)
        + usage.output_tokens * row.get("output", 0.0)
        + usage.cached_input_tokens * row.get("cached_input", row.get("input", 0.0))
    )
    return round(per_million / 1_000_000, 8)


def unpriced_models(models: list[str], table: dict | None = None) -> list[str]:
    """List the models currently being metered without a price, for warnings."""
    active = table if table is not None else load_table()
    return sorted({m for m in models if match_model(m, active) is None})
