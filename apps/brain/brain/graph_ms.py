"""Shared Microsoft Graph helpers for brain intake (plan_pm_message_intake.md 1.3).

App-only (client-credentials) token from the same Entra app the web uses, a
retrying GET (429 and 5xx, honouring Retry-After) and a paging helper that
follows ``@odata.nextLink`` and refuses to loop or to return one item twice.

Environment: AZURE_TENANT_ID, AZURE_GRAPH_CLIENT_ID, AZURE_GRAPH_CLIENT_SECRET.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

GRAPH_HOST = "graph.microsoft.com"
GRAPH = f"https://{GRAPH_HOST}/v1.0"


class GraphPagingError(RuntimeError):
    """Paging repeated a link or an item. The caller stops; it must not retry."""


def item_unreadable(exc: Exception) -> bool:
    """True when Graph refused this one item, so skipping past it is safe.

    A sign-in outage, throttling or an unavailable service says nothing about
    the item: the caller must stop and try again later (#1831).
    """
    if isinstance(exc, GraphPagingError):
        return True
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.request.url.host == GRAPH_HOST
        and exc.response.status_code not in (401, 429, 502, 503, 504)
    )


def graph_token() -> str:
    """App-only Graph access token from the client-credentials grant."""
    r = httpx.post(
        f"https://login.microsoftonline.com/{os.environ['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": os.environ["AZURE_GRAPH_CLIENT_ID"],
            "client_secret": os.environ["AZURE_GRAPH_CLIENT_SECRET"],
            "scope": "https://graph.microsoft.com/.default",
        },
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["access_token"]


class GraphAuth(httpx.Auth):
    """Bearer auth that re-mints the token and retries once on HTTP 401.

    Graph intermittently rejects a freshly minted app-only token (seen three
    times on #768, Dec 15-16, 4-16 min into ordinary delta passes); one fresh
    token clears it instead of marking the whole email origin auth_expired.

    The token goes to Graph only. File downloads lead to pre-signed links on
    other hosts, which must never receive it (#1831).
    """

    def __init__(self) -> None:
        self._token: str | None = None

    def auth_flow(self, request: httpx.Request):  # type: ignore[override]
        if request.url.host != GRAPH_HOST:
            yield request
            return
        if self._token is None:
            self._token = graph_token()
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:
            self._token = graph_token()
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


def get_retry(
    client: httpx.Client, url: str, *, remaining: Callable[[], float] | None = None, **kw: Any
) -> httpx.Response:
    """GET with up to eight tries on 429 and 5xx; other errors raise at once."""
    for attempt in range(8):
        if remaining is not None:
            kw["timeout"] = min(60.0, remaining())
        r = client.get(url, **kw)
        if remaining is not None:
            remaining()
        if r.status_code != 429 and r.status_code < 500:
            r.raise_for_status()
            return r
        wait = r.headers.get("Retry-After")
        reset = r.headers.get("X-RateLimit-Reset")
        if wait:
            delay = min(max(float(wait), 1.0), 60.0)
        elif reset:
            delay = min(max(float(reset) - time.time(), 1.0), 60.0)
        else:
            delay = min(2**attempt, 60)
        if remaining is not None and delay >= remaining():
            raise TimeoutError("Graph retry exceeds collection deadline")
        time.sleep(delay)
    r.raise_for_status()
    return r


PAGING_DUPLICATES = [0]


def graph_pages(
    client: httpx.Client, url: str, params: dict | None = None, *, require_value: bool = False,
    remaining: Callable[[], float] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield every ``value`` item across pages, following ``@odata.nextLink``.

    Raises GraphPagingError if a link repeats (a loop). An item id seen on an
    earlier page is skipped and counted in ``PAGING_DUPLICATES``: live Graph
    chat paging returns some messages again on a later page (seen on #607);
    the repeat has the same id, so it is the same message, not a second one. Lazy: stop iterating to
    stop requesting pages.
    """
    seen_links: set[str] = set()
    seen_ids: set[str] = set()
    while url:
        if url in seen_links:
            raise GraphPagingError("Graph paging loop: a nextLink repeated")
        seen_links.add(url)
        body = get_retry(client, url, params=params, remaining=remaining).json()
        if require_value and not isinstance(body.get("value"), list):
            raise GraphPagingError("Graph collection page is missing its items")
        params = None  # the nextLink already carries the query
        for item in body.get("value", []):
            if remaining is not None:
                remaining()
            item_id = item.get("id") if isinstance(item, dict) else None
            if item_id is not None:
                if item_id in seen_ids:
                    PAGING_DUPLICATES[0] += 1
                    continue
                seen_ids.add(item_id)
            yield item
        url = body.get("@odata.nextLink")
