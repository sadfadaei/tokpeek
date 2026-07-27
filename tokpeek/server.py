"""Assembles the single process that serves the dashboard, the API, and the proxy."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from . import api, proxy, storage

STATIC = Path(__file__).parent / "static"


def create_app() -> FastAPI:
    """Build the ASGI app; route order matters because the proxy is a catch-all."""
    app = FastAPI(title="TokPeek", docs_url="/api/docs", openapi_url="/api/openapi.json")
    storage.init()

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        """Serve the dashboard shell."""
        return FileResponse(STATIC / "index.html")

    app.include_router(api.router)
    app.include_router(proxy.router)
    return app


app = create_app()
