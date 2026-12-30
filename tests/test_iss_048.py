"""ISS-048 — every schema write in the library was a silent no-op (nops-patch-C).

`DataSourceOperations.update_schema` built `{"properties": {...}}` and handed it to
`api.databases.update`. On notion-client 3.1.0 that endpoint composes its body as
`pick(kwargs, "parent", "title", "description", "is_inline", "icon", "cover", "in_trash", "is_locked")`
— `properties` is not in the list, so it was dropped with no error and the PATCH went out
with an empty body. Notion returned the unchanged object, `from_api_response` parsed it, and
the caller received a result indistinguishable from a successful schema change.

**Why 628 green tests never saw it.** `tests/test_operations/conftest.py` replaces the whole
SDK client with `MagicMock`/`AsyncMock`, which accepts any kwarg. The drop happens one layer
deeper, inside `pick()`, when the body is composed. A mock that accepts `**kwargs` cannot
witness a discard that happens below it — so every test in this module drives the **real**
`notion_client.Client`/`AsyncClient` over an `httpx.MockTransport` and asserts on the captured
request: method, path, the exact JSON body, and the `Notion-Version` header (spec D-C8).

No network, no workspace, and provably no API key: the `_no_notion_key` autouse fixture
removes `NOTION_API_KEY`/`NOTION_TOKEN` from the environment for every test here, so a key in
a developer's shell cannot leak into a captured request (spec §5).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from notion_client import AsyncClient, Client

from notion_ops.client import AsyncNotionOps, NotionOps
from notion_ops.models.properties import PropertyDefinition, PropertyType

EXPECTED_NOTION_VERSION = "2025-09-03"

#: Notion ids as the API issues them — 32 hex characters. `extract_notion_id` strips
#: dashes, so a short label like "ds-1" would arrive at the wire as "ds1"; these ids keep
#: the captured path readable AND honest about what the library actually sends.
DS_ID = "d5" * 16
DB_ID = "db" * 16


# ---------------------------------------------------------------------------
# The transport-boundary harness
# ---------------------------------------------------------------------------


class Captured:
    """One request as it was composed by the real SDK, before it hit the wire."""

    def __init__(self, request: httpx.Request):
        self.method = request.method
        #: Path including the `/v1` prefix, e.g. `/v1/data_sources/<32-hex>`.
        self.path = request.url.path
        self.headers = request.headers
        raw = request.content
        self.body: Any = json.loads(raw) if raw else None

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"<{self.method} {self.path} body={self.body!r}>"


def _data_source_body(data_source_id: str = DS_ID, properties: dict[str, Any] | None = None) -> dict[str, Any]:
    """A data-source object as `GET`/`PATCH /v1/data_sources/{id}` returns one."""
    return {
        "object": "data_source",
        "id": data_source_id,
        "database_id": DB_ID,
        "title": [{"type": "text", "text": {"content": "Tasks"}, "plain_text": "Tasks"}],
        "description": [],
        "created_time": "2026-01-10T10:00:00.000Z",
        "last_edited_time": "2026-01-15T14:30:00.000Z",
        "parent": {"type": "database_id", "database_id": DB_ID},
        "icon": None,
        "cover": None,
        "archived": False,
        "url": f"https://www.notion.so/{DS_ID}",
        "properties": properties if properties is not None else {"Name": {"id": "title", "name": "Name", "type": "title", "title": {}}},
    }


def _database_body(database_id: str = DB_ID, data_sources: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """A database object as `GET`/`PATCH /v1/databases/{id}` and `POST /v1/databases` return one."""
    return {
        "object": "database",
        "id": database_id,
        "title": [{"type": "text", "text": {"content": "Projects"}, "plain_text": "Projects"}],
        "description": [],
        "data_sources": data_sources if data_sources is not None else [{"id": DS_ID, "name": "Tasks"}],
        "created_time": "2026-01-10T10:00:00.000Z",
        "last_edited_time": "2026-01-15T14:30:00.000Z",
        "parent": {"type": "page_id", "page_id": "page-parent-001"},
        "icon": None,
        "cover": None,
        "archived": False,
        "is_inline": False,
        "url": f"https://www.notion.so/{DB_ID}",
    }


def _route(request: httpx.Request) -> dict[str, Any]:
    """Answer any Notion path with a well-formed object of the right kind.

    The handler deliberately does NOT inspect what the library sent when choosing its
    reply: a test proves its claim from the *captured* request, never from a reply the
    handler tailored to the request it was hoping for.
    """
    path = request.url.path
    if path.startswith("/v1/data_sources"):
        return _data_source_body()
    if path.startswith("/v1/databases"):
        return _database_body()
    raise AssertionError(f"the library addressed an unexpected path: {request.method} {path}")


@contextmanager
def wire_sync(responder: Callable[[httpx.Request], dict[str, Any]] = _route) -> Iterator[tuple[NotionOps, list[Captured]]]:
    """A real sync `NotionOps` whose SDK client composes bodies onto a fake transport."""
    captured: list[Captured] = []

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(Captured(request))
        return httpx.Response(200, json=responder(request))

    transport = httpx.MockTransport(handle)

    def factory(**kwargs: Any) -> Client:
        # The real SDK Client, constructed with every kwarg NotionOps passes it (auth,
        # timeout_ms, notion_version) — only the HTTP transport is faked. This is what
        # makes the Notion-Version assertion meaningful: the header under test is the
        # one notion_ops.client asked for, not one the test wrote.
        return Client(client=httpx.Client(transport=transport), **kwargs)

    with patch("notion_ops.client.Client", factory):
        yield NotionOps(auth="wire-test-token"), captured


@contextmanager
def wire_async(responder: Callable[[httpx.Request], dict[str, Any]] = _route) -> Iterator[tuple[AsyncNotionOps, list[Captured]]]:
    """A real async `AsyncNotionOps` over the same fake transport."""
    captured: list[Captured] = []

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(Captured(request))
        return httpx.Response(200, json=responder(request))

    transport = httpx.MockTransport(handle)

    def factory(**kwargs: Any) -> AsyncClient:
        return AsyncClient(client=httpx.AsyncClient(transport=transport), **kwargs)

    with patch("notion_ops.client.AsyncClient", factory):
        yield AsyncNotionOps(auth="wire-test-token"), captured


@pytest.fixture(autouse=True)
def _no_notion_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Spec §5: a wire test must not read a real key out of the environment."""
    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    monkeypatch.delenv("NOTION_TOKEN", raising=False)


def only(captured: list[Captured]) -> Captured:
    """The single request the library made — fails loudly on none and on several.

    Anti-vacuity: a wire test that indexes `captured[0]` without this check passes when
    the library made a request the test never intended to examine, and crashes rather
    than fails when it made none at all.
    """
    assert len(captured) == 1, f"expected exactly one request, got {captured!r}"
    return captured[0]


# ---------------------------------------------------------------------------
# T-17 / AC-9 — a data-source read returns a schema
# ---------------------------------------------------------------------------


class TestDataSourceGetAtTheWire:
    """`get` must address the data-source endpoint, which is the only one that answers with a schema."""

    def test_data_source_get_retrieves_a_data_source(self):
        relation_config = {"data_source_id": "ds-2", "type": "single_property", "single_property": {}}
        body = _data_source_body(properties={"Derived From": {"id": "ab%3Dc", "name": "Derived From", "type": "relation", "relation": relation_config}})

        with wire_sync(lambda request: body) as (client, captured):
            data_source = client.data_sources.get(DS_ID)

        request = only(captured)
        assert request.method == "GET"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.headers["Notion-Version"] == EXPECTED_NOTION_VERSION
        # The round-trip AC-4 asserts is reachable through the library, not only through a fixture.
        assert data_source.schema_.properties["Derived From"].type is PropertyType.RELATION
        assert data_source.schema_.properties["Derived From"].options == relation_config

    async def test_data_source_get_retrieves_a_data_source_async(self):
        with wire_async() as (client, captured):
            await client.data_sources.get(DS_ID)

        request = only(captured)
        assert request.method == "GET"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.headers["Notion-Version"] == EXPECTED_NOTION_VERSION

    def test_data_source_get_does_not_address_a_database(self):
        """A `GET /v1/databases/{id}` fails this AC: that response carries no `properties`."""
        with wire_sync() as (client, captured):
            client.data_sources.get(DS_ID)

        assert [r.path for r in captured] == [f"/v1/data_sources/{DS_ID}"]
        assert not any(r.path.startswith("/v1/databases") for r in captured)


# ---------------------------------------------------------------------------
# AC-8 (part) — update_schema reaches the data source carrying its payload
# ---------------------------------------------------------------------------


class TestUpdateSchemaAtTheWire:
    """The headline discard: a `SELECT` with options, sent and silently dropped."""

    def _priority(self) -> PropertyDefinition:
        return PropertyDefinition(
            name="Priority",
            type=PropertyType.SELECT,
            options={"options": [{"name": "High", "color": "red"}, {"name": "Low", "color": "green"}]},
        )

    def test_update_schema_body_carries_the_select_payload(self):
        with wire_sync() as (client, captured):
            client.data_sources.update_schema(DS_ID, properties={"Priority": self._priority()})

        request = only(captured)
        assert request.method == "PATCH"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.headers["Notion-Version"] == EXPECTED_NOTION_VERSION
        assert request.body == {
            "properties": {
                "Priority": {"select": {"options": [{"name": "High", "color": "red"}, {"name": "Low", "color": "green"}]}}
            }
        }

    async def test_update_schema_body_carries_the_select_payload_async(self):
        with wire_async() as (client, captured):
            await client.data_sources.update_schema(DS_ID, properties={"Priority": self._priority()})

        request = only(captured)
        assert request.method == "PATCH"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.body == {
            "properties": {
                "Priority": {"select": {"options": [{"name": "High", "color": "red"}, {"name": "Low", "color": "green"}]}}
            }
        }

    def test_update_schema_body_is_never_empty(self):
        """`{}` at `/v1/databases/{id}` is the defect, stated as its own assertion."""
        with wire_sync() as (client, captured):
            client.data_sources.update_schema(DS_ID, properties={"Priority": self._priority()})

        request = only(captured)
        assert request.body != {}, "the payload was discarded — this is ISS-048"
        assert request.body is not None
        assert "properties" in request.body


# ---------------------------------------------------------------------------
# T-18 / AC-10 — delete_property actually deletes
# ---------------------------------------------------------------------------


class TestDeletePropertyAtTheWire:
    """The same assertion the mocked suite already made, moved to where it means something."""

    def test_delete_property_reaches_the_data_source(self):
        with wire_sync() as (client, captured):
            client.data_sources.delete_property(DS_ID, "ObsoleteColumn")

        request = only(captured)
        assert request.method == "PATCH"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.body == {"properties": {"ObsoleteColumn": None}}

    async def test_delete_property_reaches_the_data_source_async(self):
        with wire_async() as (client, captured):
            await client.data_sources.delete_property(DS_ID, "ObsoleteColumn")

        request = only(captured)
        assert request.method == "PATCH"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.body == {"properties": {"ObsoleteColumn": None}}
