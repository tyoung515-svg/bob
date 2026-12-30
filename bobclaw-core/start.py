"""
BoBClaw Core — entry point

Initialises the SQLite hot-path cache and the Postgres pool on startup,
builds the aiohttp application via :func:`api.server.build_app`, and
runs the HTTP server on ``config.HOST:config.PORT``.

Run directly::

    python start.py

or with overrides::

    python start.py --host 127.0.0.1 --port 7825
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import Optional

from aiohttp import web

from api.server import GRAPH_KEY, POOL_KEY, ROUTER_KEY, build_app
from core.config import config
from core.db import close_sqlite, init_postgres, init_sqlite
from core.graph import create_graph
from core.lane_config import configured_mode

logger = logging.getLogger(__name__)
MODEL_LISTS_KEY = web.AppKey("model_lists", asyncio.Task)


# ─── Lifecycle hooks ──────────────────────────────────────────────────────────

async def _on_startup(app: web.Application) -> None:
    try:
        await _initialize(app)
    except BaseException:
        # aiohttp does not guarantee on_cleanup after an incomplete startup.
        # An open aiosqlite connection owns a non-daemon thread and prevents exit.
        await _on_cleanup(app)
        raise


async def _initialize(app: web.Application) -> None:
    """Open SQLite and Postgres connections before serving traffic."""
    logger.info("bobclaw-core: initialising SQLite cache")
    await init_sqlite()

    logger.info("bobclaw-core: initialising Postgres pool")
    pool = await init_postgres()
    app[POOL_KEY] = pool

    logger.info("bobclaw-core: compiling LangGraph")
    app[GRAPH_KEY] = await create_graph()

    # JOAT v1: wire the LIVE health-walk probe into teams.resolve (per-backend
    # health_check() + Redis throttle pins, cached + fail-open). Done HERE — the
    # production server lifecycle — not at import, so tests / server-less imports keep
    # the no-op default and the JOAT v0 passthrough contract. Only bites under an
    # active team (the default per-face path never probes).
    from core.health_probe import install_live_probe

    # A3 (JOAT v1.1): Redis-share the reachability cache across the multi-process core
    # fleet (one worker's probe is reused by siblings within the TTL). Opt-in env, turned
    # on HERE (the live server) — an operator can force it off with =0. Unit tests never
    # run this hook, so they keep the process-local-only, offline behaviour.
    os.environ.setdefault("BOBCLAW_HEALTH_PROBE_REDIS", "1")
    install_live_probe()

    if config.MEMORY_ENABLED:
        from core.memory.bootstrap import (
            MemoryBootstrapConfig,
            bootstrap_memory,
        )
        from core.memory.exceptions import MemoryConfigError

        logger.info("bobclaw-core: bootstraping memory subsystem")
        try:
            bootstrap_config = MemoryBootstrapConfig.from_env(config)
            bootstrap_memory(bootstrap_config)
        except MemoryConfigError as exc:
            logger.error("Memory bootstrap failed: %s", exc)
            raise
        _index_notebook()

    from core.execution.api import initialize as initialize_execution, not_open
    await initialize_execution(app, pool, app[ROUTER_KEY])

    if configured_mode():
        from core.model_lists import keep_current
        app[MODEL_LISTS_KEY] = asyncio.create_task(keep_current(), name="model-lists")

    if waiting := not_open(app):
        logger.warning("bobclaw-core: started only half, still waiting for: %s", ", ".join(waiting))
    else:
        logger.info("bobclaw-core: ready")


def _index_notebook() -> None:
    """Start embedding the owner's notebook in the background, so the first question finds it by meaning."""
    try:
        from core import notebook
        from core.lane_config import get_lane
        from core.memory.bootstrap import get_memory
        notebook.warm(get_lane().root.parent.name, get_memory().retriever._embedder)
    except Exception as exc:
        logger.warning("Notebook indexing not started (%s)", type(exc).__name__)


async def _on_cleanup(app: web.Application) -> None:
    """Release database resources on shutdown and on partial startup failure."""
    if task := app.get(MODEL_LISTS_KEY):
        task.cancel()  # A sign-in renewal in flight still ends first, within about 20 seconds.
        await asyncio.gather(task, return_exceptions=True)
    from core.execution.api import cleanup as cleanup_execution
    await cleanup_execution(app)
    pool = app.get(POOL_KEY)
    try:
        if pool is not None:
            logger.info("bobclaw-core: closing Postgres pool")
            try:
                await asyncio.wait_for(pool.close(), timeout=10)
            finally:
                pool.terminate()
                app[POOL_KEY] = None
    finally:
        await close_sqlite()


# ─── App construction ─────────────────────────────────────────────────────────

def create_app() -> web.Application:
    """Factory used by both ``python start.py`` and gunicorn-style runners."""
    app = build_app()
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


# ─── CLI ──────────────────────────────────────────────────────────────────────

def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BoBClaw Core HTTP server")
    parser.add_argument("--host", default=config.HOST, help="Bind host")
    parser.add_argument("--port", type=int, default=config.PORT, help="Bind port")
    parser.add_argument(
        "--log-level", default=config.LOG_LEVEL, help="Python logging level"
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> None:
    args = _parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config.validate()
    except ValueError as exc:
        logger.error("config validation failed: %s", exc)
        sys.exit(2)

    app = create_app()
    # Pre-create an event loop so _on_startup hooks run under the same loop
    # that will serve requests — matches aiohttp's default but keeps behaviour
    # explicit if the caller has already configured a policy.
    asyncio.set_event_loop(asyncio.new_event_loop())
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
