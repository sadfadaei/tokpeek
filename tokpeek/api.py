"""One snapshot endpoint feeds the dashboard, so the browser makes a single request."""

from __future__ import annotations

from fastapi import APIRouter

from . import storage
from .pricing import unpriced_models

router = APIRouter(prefix="/api")


@router.get("/snapshot")
def snapshot(hours: int = 24, team: str | None = None) -> dict:
    """Everything one dashboard refresh needs, in a single round trip."""
    return {
        "window_hours": hours,
        "team": team,
        "totals": storage.totals(hours, team),
        "by_model": storage.breakdown("model", hours, team),
        "by_provider": storage.breakdown("provider", hours, team),
        "by_member": storage.breakdown("member", hours, team),
        "timeline": storage.timeline(hours, team),
        "recent": storage.recent(40, team),
        "teams": [row["label"] for row in storage.breakdown("team", hours * 30)],
        "unpriced": unpriced_models(storage.seen_models(hours)),
    }


@router.get("/recent")
def recent(after_id: int = 0, team: str | None = None, limit: int = 40) -> list[dict]:
    """Just the newest requests, for tailing without refetching aggregates."""
    return storage.recent(limit, team, after_id)


@router.get("/health")
def health() -> dict:
    """Liveness plus the database this instance is writing to."""
    return {"status": "ok", "database": str(storage.db_path())}
