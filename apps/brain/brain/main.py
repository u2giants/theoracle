"""FastAPI app for the brain service."""

from __future__ import annotations

import asyncio
import functools
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from falkordb import FalkorDB
from fastapi import FastAPI

from brain import ai_cost
from brain.api.answer import router as answer_router
from brain.api.auth_entra import router as auth_entra_router
from brain.api.authority import router as authority_router
from brain.api.colab import router as colab_router
from brain.api.constitution import router as constitution_router
from brain.api.conversations import router as conversations_router
from brain.api.correction_notes import router as correction_notes_router
from brain.api.decisions import router as decisions_router
from brain.api.entities import router as entities_router
from brain.api.eval import router as eval_router
from brain.api.flags import router as flags_router
from brain.api.flows import router as flows_router
from brain.api.functions import router as functions_router
from brain.api.gaps import router as gaps_router
from brain.api.insights import router as insights_router
from brain.api.intake import router as intake_router
from brain.api.interview import router as interview_router
from brain.api.learnings import router as learnings_router
from brain.api.logs import router as logs_router
from brain.api.map import router as map_router
from brain.api.mcp import router as mcp_router
from brain.api.meetings import router as meetings_router
from brain.api.metrics import router as metrics_router
from brain.api.models import router as models_router
from brain.api.onboarding import router as onboarding_router
from brain.api.playbook import router as playbook_router
from brain.api.proactive import router as proactive_router
from brain.api.process_reality import router as process_reality_router
from brain.api.recommend import router as recommend_router
from brain.api.relation_quality import router as relation_quality_router
from brain.api.sources import router as sources_router
from brain.api.structured import router as structured_router
from brain.api.worker import router as worker_router
from brain.config import Settings, get_settings
from brain.db import check_database, page_connections
from brain.intake.private_talk import money_stop
from brain.mail_privacy import MailPrivacyMiddleware
from brain.provider_registry import flush_observations, observation_stats
from ops.api.routes import router as ops_router


def flush_runtime_observations() -> None:
    flush_observations()
    # Not the jobs' connections: a stopping process gives them no new work.
    with page_connections():
        ai_cost.flush()


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    # Not after uvicorn.run: uvicorn raises the stop signal again as it returns.
    await asyncio.to_thread(flush_runtime_observations)
    _close_health_graph_clients()


_docs = get_settings().brain_api_docs
app = FastAPI(
    title="brain",
    lifespan=_lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)
# Owner ruling 2026-12-13 (#768 B1): no user reads raw mail on any route.
app.add_middleware(MailPrivacyMiddleware)
app.include_router(sources_router)
app.include_router(auth_entra_router)
app.include_router(structured_router)
app.include_router(colab_router)
app.include_router(flags_router)
app.include_router(correction_notes_router)
app.include_router(answer_router)
app.include_router(constitution_router)
app.include_router(onboarding_router)
app.include_router(map_router)
app.include_router(mcp_router)
app.include_router(meetings_router)
app.include_router(entities_router)
app.include_router(eval_router)
app.include_router(functions_router)
app.include_router(flows_router)
app.include_router(metrics_router)
app.include_router(insights_router)
app.include_router(gaps_router)
app.include_router(playbook_router)
app.include_router(conversations_router)
app.include_router(authority_router)
app.include_router(decisions_router)
app.include_router(proactive_router)
app.include_router(learnings_router)
app.include_router(intake_router)
app.include_router(logs_router)
app.include_router(interview_router)
app.include_router(models_router)
app.include_router(recommend_router)
app.include_router(relation_quality_router)
app.include_router(process_reality_router)
app.include_router(worker_router)
app.include_router(ops_router)


_health_graph_clients: dict[str, FalkorDB] = {}
_health_graph_clients_lock = threading.Lock()


@functools.lru_cache(maxsize=4)
def _health_graph_client(url: str) -> FalkorDB:
    """Return a cached bounded-timeout FalkorDB client for health probes."""
    client = FalkorDB.from_url(
        url,
        socket_timeout=2.0,
        socket_connect_timeout=2.0,
        max_connections=8,
    )
    with _health_graph_clients_lock:
        _health_graph_clients[url] = client
    return client


def _close_graph_client(client: Any) -> None:
    """Best-effort disconnect of a cached FalkorDB health client's pool."""
    try:
        conn = getattr(client, "connection", None)
        pool = getattr(conn, "connection_pool", None)
        if pool is not None:
            pool.disconnect()
        elif hasattr(client, "close"):
            client.close()
    except Exception:
        pass


def _close_health_graph_clients() -> None:
    """Disconnect cached FalkorDB health clients and clear the cache."""
    with _health_graph_clients_lock:
        clients = list(_health_graph_clients.values())
        _health_graph_clients.clear()
        _health_graph_client.cache_clear()
    for client in clients:
        _close_graph_client(client)


def check_graph(settings: Settings | None = None) -> bool:
    """Return True when FalkorDB answers a ping within a bounded timeout."""
    cfg = settings if settings is not None else get_settings()
    try:
        client = _health_graph_client(cfg.falkordb_url)
        client.execute_command("PING")
    except Exception:
        return False
    return True


@app.get("/health")
def health() -> dict[str, Any]:
    """Report process and dependency reachability.

    ``ok`` and ``db`` track the required Postgres store; ``graph`` is
    advisory because FalkorDB is rebuildable from Postgres.
    ``provider_reports`` counts AI provider outcomes since start-up.
    ``private_talk`` appears when the month's money for that check is spent.
    """
    settings = get_settings()
    db_ok = check_database(settings)
    graph_ok = check_graph(settings)
    body = {
        "ok": db_ok,
        "db": db_ok,
        "graph": graph_ok,
        "provider_reports": observation_stats(),
    }
    if stopped := money_stop():
        body["private_talk"] = stopped
    return body
