"""FastAPI application factory. Everything is served from localhost; nothing is hosted."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from ttw_app.deps import STATIC_DIR, data_dir
from ttw_app.jobs import JobRunner


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.runner = JobRunner(data_dir())
    app.state.runner.start()
    yield
    app.state.runner.stop()


def create_app() -> FastAPI:
    app = FastAPI(title="ttw-toolkit", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    from ttw_app.routes import archiver, dashboard, jobs, reports, settings, tools_pending

    app.include_router(dashboard.router)
    app.include_router(archiver.router)
    app.include_router(jobs.router)
    app.include_router(reports.router)
    app.include_router(settings.router)
    for name in ("brief", "bsky", "telegram", "watch", "reddit", "trace", "domains", "runner"):
        try:
            module = __import__(f"ttw_app.routes.{name}", fromlist=["router"])
            app.include_router(module.router)
        except ImportError:
            app.include_router(tools_pending.make_router(name))
    try:
        from ttw_app.routes import search, story

        app.include_router(story.router)
        app.include_router(search.router)
    except ImportError:
        pass
    try:
        from ttw_app.routes import evidence

        app.include_router(evidence.router)
    except ImportError:
        pass
    try:
        from ttw_app.routes import cite

        app.include_router(cite.router)
    except ImportError:
        app.include_router(tools_pending.make_router("cite"))
    return app


app = create_app()
