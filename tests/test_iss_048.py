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

import ast
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from notion_client import AsyncClient, Client

from notion_ops.client import AsyncNotionOps, NotionOps
from notion_ops.exceptions import ValidationError
from notion_ops.models.database import Database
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
        # An exact key set, not `"properties" in request.body`: membership about a
        # serialised schema payload is the assertion shape that let both issues ship.
        assert set(request.body) == {"properties"}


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


# ---------------------------------------------------------------------------
# T-21 / T-22 / AC-12 — `Database` parses the documented `data_sources` shape
# ---------------------------------------------------------------------------


class TestDatabaseDataSourcesShape:
    """`data_sources: list[str]` raised on the shape the 2025-09-03 API documents.

    No test saw it because `tests/conftest.py::mock_database_response` omitted the field
    entirely, so every test took the id-only fallback and the object shape was never
    parsed — the same blindness as ISS-048, in a different place.
    """

    def test_database_parses_documented_data_sources_shape(self):
        database = Database.from_api_response(_database_body(data_sources=[{"id": DS_ID, "name": "Tasks"}]))

        assert [ref.id for ref in database.data_sources] == [DS_ID]
        assert [ref.name for ref in database.data_sources] == ["Tasks"]

    def test_database_parses_several_data_sources(self):
        body = _database_body(data_sources=[{"id": DS_ID, "name": "Tasks"}, {"id": "e7" * 16, "name": "Archive"}])
        database = Database.from_api_response(body)

        assert [ref.id for ref in database.data_sources] == [DS_ID, "e7" * 16]

    def test_database_without_data_sources_falls_back_to_its_own_id(self):
        """An older response shape, with no `data_sources` key at all, still parses."""
        body = _database_body()
        del body["data_sources"]

        database = Database.from_api_response(body)

        assert [ref.id for ref in database.data_sources] == [DB_ID]

    def test_database_with_an_explicitly_empty_list_has_no_data_sources(self):
        """`[]` is a statement, not a gap: the fallback answers an ABSENT key only.

        Conflating the two would make a database the API says has no data source look
        like one whose single data source is the database itself — which is precisely the
        silent-wrong-write class ISS-048 belongs to, and it would make D-C7's zero case
        unreachable.
        """
        database = Database.from_api_response(_database_body(data_sources=[]))

        assert database.data_sources == []


# ---------------------------------------------------------------------------
# AC-8 (part) — `databases.create` carries its schema under `initial_data_source`
# ---------------------------------------------------------------------------


class TestDatabaseCreateAtTheWire:
    """`properties` is absent from `DatabasesEndpoint.create`'s allowlist; the schema an
    initial data source gets goes under `initial_data_source`."""

    def _schema(self) -> dict[str, PropertyDefinition]:
        return {
            "Name": PropertyDefinition(name="Name", type=PropertyType.TITLE),
            "Priority": PropertyDefinition(name="Priority", type=PropertyType.SELECT, options={"options": [{"name": "High", "color": "red"}]}),
        }

    def test_create_puts_the_schema_under_initial_data_source(self):
        with wire_sync() as (client, captured):
            client.databases.create(parent_id="page-parent-001", title="Projects", schema=self._schema())

        request = only(captured)
        assert request.method == "POST"
        assert request.path == "/v1/databases"
        assert request.headers["Notion-Version"] == EXPECTED_NOTION_VERSION
        assert request.body == {
            "parent": {"type": "page_id", "page_id": "page-parent-001"},
            "title": [{"type": "text", "text": {"content": "Projects"}}],
            "initial_data_source": {
                "properties": {
                    "Name": {"title": {}},
                    "Priority": {"select": {"options": [{"name": "High", "color": "red"}]}},
                }
            },
            "is_inline": False,
        }

    async def test_create_puts_the_schema_under_initial_data_source_async(self):
        with wire_async() as (client, captured):
            await client.databases.create(parent_id="page-parent-001", title="Projects", schema=self._schema())

        request = only(captured)
        assert request.path == "/v1/databases"
        assert request.body is not None
        assert request.body["initial_data_source"] == {
            "properties": {
                "Name": {"title": {}},
                "Priority": {"select": {"options": [{"name": "High", "color": "red"}]}},
            }
        }
        assert "properties" not in request.body, "a top-level `properties` is discarded by the SDK — this is ISS-048"

    def test_create_without_a_schema_still_carries_the_title_default(self):
        with wire_sync() as (client, captured):
            client.databases.create(parent_id="page-parent-001", title="Projects")

        request = only(captured)
        assert request.body is not None
        assert request.body["initial_data_source"] == {"properties": {"Name": {"title": {}}}}


# ---------------------------------------------------------------------------
# T-19 / T-20 / AC-11 — `databases.update(properties=…)` resolves or refuses (D-C7)
# ---------------------------------------------------------------------------


def _responder_for(database: dict[str, Any]) -> Callable[[httpx.Request], dict[str, Any]]:
    """Answer data-source paths with a data source and database paths with *database*."""

    def responder(request: httpx.Request) -> dict[str, Any]:
        if request.url.path.startswith("/v1/data_sources"):
            return _data_source_body()
        return database

    return responder


class TestDatabaseUpdateResolvesItsDataSource:
    """Under 2025-09-03 a database has N data sources, so a database id plus a `properties`
    dict no longer names a unique destination. D-C7: resolve the one, refuse on ambiguity."""

    def _priority(self) -> dict[str, PropertyDefinition]:
        return {"Priority": PropertyDefinition(name="Priority", type=PropertyType.SELECT, options={"options": [{"name": "High", "color": "red"}]})}

    def test_database_update_resolves_its_single_data_source(self):
        with wire_sync(_responder_for(_database_body())) as (client, captured):
            client.databases.update(DB_ID, properties=self._priority())

        assert [(r.method, r.path) for r in captured] == [
            ("GET", f"/v1/databases/{DB_ID}"),
            ("PATCH", f"/v1/data_sources/{DS_ID}"),
        ]
        assert captured[-1].body == {"properties": {"Priority": {"select": {"options": [{"name": "High", "color": "red"}]}}}}

    async def test_database_update_resolves_its_single_data_source_async(self):
        with wire_async(_responder_for(_database_body())) as (client, captured):
            await client.databases.update(DB_ID, properties=self._priority())

        assert [(r.method, r.path) for r in captured] == [
            ("GET", f"/v1/databases/{DB_ID}"),
            ("PATCH", f"/v1/data_sources/{DS_ID}"),
        ]
        assert captured[-1].body == {"properties": {"Priority": {"select": {"options": [{"name": "High", "color": "red"}]}}}}

    def test_database_update_sends_metadata_to_the_database_and_schema_to_the_data_source(self):
        with wire_sync(_responder_for(_database_body())) as (client, captured):
            client.databases.update(DB_ID, title="Renamed", properties=self._priority())

        assert [(r.method, r.path) for r in captured] == [
            ("GET", f"/v1/databases/{DB_ID}"),
            ("PATCH", f"/v1/databases/{DB_ID}"),
            ("PATCH", f"/v1/data_sources/{DS_ID}"),
        ]
        assert captured[1].body == {"title": [{"type": "text", "text": {"content": "Renamed"}}]}
        assert "properties" not in (captured[1].body or {})

    def test_database_update_refuses_an_ambiguous_database(self):
        ambiguous = _database_body(data_sources=[{"id": DS_ID, "name": "Tasks"}, {"id": "e7" * 16, "name": "Archive"}])

        with wire_sync(_responder_for(ambiguous)) as (client, captured):
            with pytest.raises(ValidationError) as exc_info:
                client.databases.update(DB_ID, properties=self._priority())

        message = str(exc_info.value)
        assert DB_ID in message
        assert DS_ID in message and "e7" * 16 in message
        # Refused BEFORE anything was written: the read happened, no write did.
        assert [(r.method, r.path) for r in captured] == [("GET", f"/v1/databases/{DB_ID}")]
        assert not any(r.method == "PATCH" for r in captured)

    async def test_database_update_refuses_an_ambiguous_database_async(self):
        ambiguous = _database_body(data_sources=[{"id": DS_ID, "name": "Tasks"}, {"id": "e7" * 16, "name": "Archive"}])

        with wire_async(_responder_for(ambiguous)) as (client, captured):
            with pytest.raises(ValidationError):
                await client.databases.update(DB_ID, properties=self._priority())

        assert not any(r.method == "PATCH" for r in captured)

    def test_database_update_refuses_a_database_with_no_data_source(self):
        with wire_sync(_responder_for(_database_body(data_sources=[]))) as (client, captured):
            with pytest.raises(ValidationError) as exc_info:
                client.databases.update(DB_ID, properties=self._priority())

        assert "0 data sources" in str(exc_info.value)
        assert not any(r.method == "PATCH" for r in captured)

    def test_database_update_never_picks_the_first_data_source(self):
        """The rejected alternative, asserted: picking one of several is a silent wrong write."""
        ambiguous = _database_body(data_sources=[{"id": DS_ID, "name": "Tasks"}, {"id": "e7" * 16, "name": "Archive"}])

        with wire_sync(_responder_for(ambiguous)) as (client, captured):
            with pytest.raises(ValidationError):
                client.databases.update(DB_ID, properties=self._priority())

        assert f"/v1/data_sources/{DS_ID}" not in [r.path for r in captured]

    async def test_database_update_sends_metadata_to_the_database_and_schema_to_the_data_source_async(self):
        """H-2: AC-11 claims sync AND async, and every other async test of this path passes
        `properties` alone — so `update_data` is empty, there is no metadata PATCH, and the
        "no PATCH" assertions hold vacuously. They assert silence where there was nothing to
        silence. This is the async twin of the sync ordering test above, and it is the only
        async test that can see a reordering of the resolve against the metadata write."""
        with wire_async(_responder_for(_database_body())) as (client, captured):
            await client.databases.update(DB_ID, title="Renamed", properties=self._priority())

        assert [(r.method, r.path) for r in captured] == [
            ("GET", f"/v1/databases/{DB_ID}"),
            ("PATCH", f"/v1/databases/{DB_ID}"),
            ("PATCH", f"/v1/data_sources/{DS_ID}"),
        ]
        assert captured[1].body == {"title": [{"type": "text", "text": {"content": "Renamed"}}]}
        assert "properties" not in (captured[1].body or {})

    async def test_database_update_refuses_a_database_with_no_data_source_async(self):
        with wire_async(_responder_for(_database_body(data_sources=[]))) as (client, captured):
            with pytest.raises(ValidationError) as exc_info:
                await client.databases.update(DB_ID, properties=self._priority())

        assert "0 data sources" in str(exc_info.value)
        assert not any(r.method == "PATCH" for r in captured)

    async def test_database_update_never_picks_the_first_data_source_async(self):
        ambiguous = _database_body(data_sources=[{"id": DS_ID, "name": "Tasks"}, {"id": "e7" * 16, "name": "Archive"}])

        with wire_async(_responder_for(ambiguous)) as (client, captured):
            with pytest.raises(ValidationError):
                await client.databases.update(DB_ID, properties=self._priority())

        assert f"/v1/data_sources/{DS_ID}" not in [r.path for r in captured]

    async def test_metadata_only_update_does_not_read_the_database_first_async(self):
        with wire_async(_responder_for(_database_body())) as (client, captured):
            await client.databases.update(DB_ID, title="Renamed")

        request = only(captured)
        assert (request.method, request.path) == ("PATCH", f"/v1/databases/{DB_ID}")

    def test_metadata_only_update_does_not_read_the_database_first(self):
        """No `properties`, no resolution: a title-only update costs exactly what it used to."""
        with wire_sync(_responder_for(_database_body())) as (client, captured):
            client.databases.update(DB_ID, title="Renamed")

        request = only(captured)
        assert (request.method, request.path) == ("PATCH", f"/v1/databases/{DB_ID}")


# ---------------------------------------------------------------------------
# T-14 / AC-7 — the keystone: the composed request body at the transport boundary
# ---------------------------------------------------------------------------


class TestTheKeystoneRequestBody:
    """The one criterion that both bound issues have to pass through.

    It is revert-sensitive against each independently:

    - restore the old endpoint (`api.databases.update`) and the captured request becomes
      `PATCH /v1/databases/{id}` with body `{}`;
    - restore the old serializer (the `SELECT/MULTI_SELECT/STATUS` allowlist) and the body
      carries `{"relation": {}}`.

    Neither mutation can be hidden by a mock, because there is no mock below the library
    here — only a fake socket. The body asserted is the WHOLE body, by equality: a substring
    or membership assertion would pass on both reversions and prove nothing.
    """

    def test_update_schema_request_body_at_the_wire(self):
        relation = PropertyDefinition(
            name="Derived From",
            type=PropertyType.RELATION,
            options={"data_source_id": "ds-1", "type": "single_property"},
        )

        with wire_sync() as (client, captured):
            client.data_sources.update_schema(DS_ID, properties={"Derived From": relation})

        request = only(captured)
        assert request.method == "PATCH"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.headers["Notion-Version"] == EXPECTED_NOTION_VERSION
        assert request.body == {
            "properties": {
                "Derived From": {
                    "relation": {"data_source_id": "ds-1", "type": "single_property", "single_property": {}}
                }
            }
        }

    async def test_update_schema_request_body_at_the_wire_async(self):
        relation = PropertyDefinition(
            name="Derived From",
            type=PropertyType.RELATION,
            options={"data_source_id": "ds-1", "type": "single_property"},
        )

        with wire_async() as (client, captured):
            await client.data_sources.update_schema(DS_ID, properties={"Derived From": relation})

        request = only(captured)
        assert request.method == "PATCH"
        assert request.path == f"/v1/data_sources/{DS_ID}"
        assert request.headers["Notion-Version"] == EXPECTED_NOTION_VERSION
        assert request.body == {
            "properties": {
                "Derived From": {
                    "relation": {"data_source_id": "ds-1", "type": "single_property", "single_property": {}}
                }
            }
        }

    def test_the_keystone_harness_is_not_vacuous(self):
        """Anti-vacuity: the harness captures a request at all, and would see a wrong one.

        A wire test that silently captures nothing, or that examines a request the library
        would never make, is the failure mode the hostile seat is briefed to look for. This
        asserts the harness itself: one request, composed by the real SDK, carrying the real
        auth header the wrapper passed, with a non-empty body.
        """
        relation = PropertyDefinition(name="Derived From", type=PropertyType.RELATION, options={"data_source_id": "ds-1"})

        with wire_sync() as (client, captured):
            assert captured == [], "nothing should have been sent before the call"
            client.data_sources.update_schema(DS_ID, properties={"Derived From": relation})

        request = only(captured)
        assert request.headers["Authorization"] == "Bearer wire-test-token"
        assert request.body not in ({}, None)
        assert json.dumps(request.body)  # it really is JSON that went onto the wire


# ---------------------------------------------------------------------------
# T-15 / AC-8 — every schema write targets a data-source path, all ten call sites
# ---------------------------------------------------------------------------


def _drive_sync(client: NotionOps, call_site: str) -> None:
    schema = {"Priority": PropertyDefinition(name="Priority", type=PropertyType.SELECT, options={"options": [{"name": "High"}]})}
    if call_site == "data_sources.get":
        client.data_sources.get(DS_ID)
    elif call_site == "data_sources.update_schema":
        client.data_sources.update_schema(DS_ID, properties=schema)
    elif call_site == "data_sources.delete_property":
        client.data_sources.delete_property(DS_ID, "ObsoleteColumn")
    elif call_site == "databases.create":
        client.databases.create(parent_id="page-parent-001", title="Projects", schema=schema)
    elif call_site == "databases.update":
        client.databases.update(DB_ID, properties=schema)
    else:  # pragma: no cover - guards a typo in the parametrisation
        raise AssertionError(f"unknown call site {call_site}")


async def _drive_async(client: AsyncNotionOps, call_site: str) -> None:
    schema = {"Priority": PropertyDefinition(name="Priority", type=PropertyType.SELECT, options={"options": [{"name": "High"}]})}
    if call_site == "data_sources.get":
        await client.data_sources.get(DS_ID)
    elif call_site == "data_sources.update_schema":
        await client.data_sources.update_schema(DS_ID, properties=schema)
    elif call_site == "data_sources.delete_property":
        await client.data_sources.delete_property(DS_ID, "ObsoleteColumn")
    elif call_site == "databases.create":
        await client.databases.create(parent_id="page-parent-001", title="Projects", schema=schema)
    elif call_site == "databases.update":
        await client.databases.update(DB_ID, properties=schema)
    else:  # pragma: no cover
        raise AssertionError(f"unknown call site {call_site}")


#: The schema `_drive_sync`/`_drive_async` send, as it must appear in the composed body.
_DRIVEN_SCHEMA = {"Priority": {"select": {"options": [{"name": "High"}]}}}

#: call site -> (method, path of the request that must carry the schema, dotted body key
#: under which the schema travels, the exact payload under that key). `get` carries no
#: schema; its entry pins the read path alone.
TEN_CALL_SITES: dict[str, tuple[str, str, str | None, dict[str, Any] | None]] = {
    "data_sources.get": ("GET", f"/v1/data_sources/{DS_ID}", None, None),
    "data_sources.update_schema": ("PATCH", f"/v1/data_sources/{DS_ID}", "properties", _DRIVEN_SCHEMA),
    "data_sources.delete_property": ("PATCH", f"/v1/data_sources/{DS_ID}", "properties", {"ObsoleteColumn": None}),
    "databases.create": ("POST", "/v1/databases", "initial_data_source.properties", _DRIVEN_SCHEMA),
    "databases.update": ("PATCH", f"/v1/data_sources/{DS_ID}", "properties", _DRIVEN_SCHEMA),
}


def _dig(body: Any, dotted: str) -> Any:
    """Navigate to a dotted body key, failing with the whole body when it is not there."""
    for key in dotted.split("."):
        if not isinstance(body, dict) or key not in body:
            raise AssertionError(f"{dotted!r} is absent from the composed body: {body!r}")
        body = body[key]
    return body


class TestEverySchemaWriteTargetsADataSourcePath:
    """AC-8 over all ten call sites: the five operations, each sync and async."""

    @pytest.mark.parametrize("call_site", sorted(TEN_CALL_SITES))
    def test_sync_call_site_targets_its_endpoint(self, call_site):
        with wire_sync(_responder_for(_database_body())) as (client, captured):
            _drive_sync(client, call_site)

        self._assert(captured, *TEN_CALL_SITES[call_site])

    @pytest.mark.parametrize("call_site", sorted(TEN_CALL_SITES))
    async def test_async_call_site_targets_its_endpoint(self, call_site):
        with wire_async(_responder_for(_database_body())) as (client, captured):
            await _drive_async(client, call_site)

        self._assert(captured, *TEN_CALL_SITES[call_site])

    def _assert(self, captured: list[Captured], method: str, path: str, schema_key: str | None, schema: dict[str, Any] | None) -> None:
        assert captured, "the library sent nothing at all"
        carrier = captured[-1]
        assert (carrier.method, carrier.path) == (method, path)
        if schema_key is None:
            return
        # "A captured body of {} fails this AC, as does any request to /v1/databases/{id}
        # carrying a schema." The payload is compared by EQUALITY, so a body that merely
        # has the key cannot satisfy it.
        assert carrier.body not in ({}, None), "the schema payload was discarded — this is ISS-048"
        assert _dig(carrier.body, schema_key) == schema
        for request in captured:
            if request.path.startswith("/v1/databases/") and request.body:
                assert "properties" not in request.body, f"a schema reached a database path: {request!r}"


# ---------------------------------------------------------------------------
# T-16 / AC-8 — the AST probe over every `.to_api_format()` call site
# ---------------------------------------------------------------------------


#: Every `.to_api_format()` call in the package, as `(module path, qualified function)`.
#: Pinned as the FULL set of 17 rather than filtered on the receiver's variable name: an AST
#: walk cannot infer receiver type, and all six schema sites happen to use the name
#: `prop_def`, so a name filter would let a seventh site with another variable through
#: (CONTEXT Q3's trap). Adding an 18th call site anywhere turns this red, which is the point:
#: a new site is a new place a payload can be built and sent to the wrong endpoint.
PINNED_TO_API_FORMAT_SITES = frozenset(
    {
        ("notion_ops/models/block.py", "Block.to_api_format"),
        ("notion_ops/models/page.py", "PageCreate.to_api_format"),
        ("notion_ops/models/page.py", "PageUpdate.to_api_format"),
        ("notion_ops/operations/blocks.py", "BlockOperations.append"),
        ("notion_ops/operations/blocks.py", "AsyncBlockOperations.append"),
        ("notion_ops/operations/data_sources.py", "DataSourceOperations.update_schema"),
        ("notion_ops/operations/data_sources.py", "AsyncDataSourceOperations.update_schema"),
        ("notion_ops/operations/databases.py", "DatabaseOperations.create"),
        ("notion_ops/operations/databases.py", "DatabaseOperations.update"),
        ("notion_ops/operations/databases.py", "AsyncDatabaseOperations.create"),
        ("notion_ops/operations/databases.py", "AsyncDatabaseOperations.update"),
        ("notion_ops/operations/pages.py", "PageOperations.create"),
        ("notion_ops/operations/pages.py", "PageOperations.update"),
        ("notion_ops/operations/pages.py", "AsyncPageOperations.create"),
        ("notion_ops/operations/pages.py", "AsyncPageOperations.update"),
        ("notion_ops/utils/markdown.py", "markdown_to_blocks"),
    }
)

#: 17 calls across 16 distinct (file, function) pairs — `PageCreate.to_api_format` makes two.
EXPECTED_TO_API_FORMAT_CALLS = 17

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def _to_api_format_sites(source: str, module: str) -> list[tuple[str, str]]:
    """Every `.to_api_format()` call in *source*, as `(module, qualified function)`."""
    found: list[tuple[str, str]] = []
    scope: list[str] = []

    class Walker(ast.NodeVisitor):
        def _scoped(self, node: Any) -> None:
            scope.append(node.name)
            self.generic_visit(node)
            scope.pop()

        visit_FunctionDef = _scoped
        visit_AsyncFunctionDef = _scoped
        visit_ClassDef = _scoped

        def visit_Call(self, node: ast.Call) -> None:
            if isinstance(node.func, ast.Attribute) and node.func.attr == "to_api_format":
                found.append((module, ".".join(scope)))
            self.generic_visit(node)

    Walker().visit(ast.parse(source))
    return found


def _walk_package() -> list[tuple[str, str]]:
    sources = sorted((_PACKAGE_ROOT / "notion_ops").rglob("*.py"))
    assert sources, "no library sources found — the probe would be vacuous"
    sites: list[tuple[str, str]] = []
    for path in sources:
        sites.extend(_to_api_format_sites(path.read_text(), str(path.relative_to(_PACKAGE_ROOT))))
    return sites


class TestToApiFormatCallSitesArePinned:
    def test_to_api_format_call_sites_are_the_pinned_seventeen(self):
        sites = _walk_package()

        assert len(sites) == EXPECTED_TO_API_FORMAT_CALLS, f"the package's `.to_api_format()` call count moved: {sorted(sites)}"
        assert set(sites) == PINNED_TO_API_FORMAT_SITES, (
            "a `.to_api_format()` call site appeared or moved. Every one of them builds a "
            "payload that then has to reach the right endpoint — add it here and prove where "
            f"it goes: {sorted(set(sites) ^ PINNED_TO_API_FORMAT_SITES)}"
        )

    def test_the_probe_finds_a_planted_eighteenth(self):
        """Anti-vacuity: a walk that found nothing would pass the assertions above by luck."""
        planted = "class Smuggler:\n    def write(self, prop_def):\n        return prop_def.to_api_format()\n"

        sites = _to_api_format_sites(planted, "notion_ops/smuggler.py")

        assert sites == [("notion_ops/smuggler.py", "Smuggler.write")]
        assert set(sites) - PINNED_TO_API_FORMAT_SITES == {("notion_ops/smuggler.py", "Smuggler.write")}

    def test_the_probe_sees_a_module_level_call(self):
        """A call outside any function has an empty qualified name and is still reported."""
        assert _to_api_format_sites("prop_def.to_api_format()\n", "notion_ops/loose.py") == [("notion_ops/loose.py", "")]


# ---------------------------------------------------------------------------
# H-1 — a local refusal must never fire after a request has mutated anything
# ---------------------------------------------------------------------------


class TestALocalRefusalIsPreFlight:
    """The defect class H-1 belongs to, bound at the transport boundary.

    `DatabaseOperations.update` is three requests where it used to be one, and the serializer
    used to be evaluated *inside the third*. So a `ValidationError` on an unserialisable
    property fired after the metadata PATCH had committed: the database was renamed and the
    caller received an exception the spec classifies as "permanent, local and **pre-flight**"
    (§4), from which they would reasonably conclude nothing had happened.

    Spec §9 names this exact failure mode — "a refusal that has already half-written" — and
    D-C7's resolve-first discipline was built against it. It was applied to the ambiguity
    refusal and not to the serializer refusal eight lines away. Nothing in the suite could
    see the difference, because the only ordering test drove the refusal D-C7 *does* cover.
    Mira named the gap in her own harness: a mutation that sinks the serializer call back
    below the metadata write "would have come back MISS with an empty cascade".

    This class is that probe. It fails if the payload construction sinks below either write.
    """

    def _unserialisable(self) -> dict[str, PropertyDefinition]:
        """A RELATION with no target: a structural refusal, decided locally, no I/O needed."""
        return {"Derived From": PropertyDefinition(name="Derived From", type=PropertyType.RELATION, options={})}

    def test_a_serializer_refusal_on_a_title_and_properties_call_writes_nothing(self):
        with wire_sync(_responder_for(_database_body())) as (client, captured):
            with pytest.raises(ValidationError) as exc_info:
                client.databases.update(DB_ID, title="Renamed", properties=self._unserialisable())

        assert exc_info.value.field == "Derived From"
        # THE BINDING CLAIM: nothing that mutates state escaped. Sink the serialisation back
        # below `if update_data:` and the renaming PATCH appears here.
        assert [r for r in captured if r.method != "GET"] == [], f"a refusal half-applied: {captured!r}"
        # Stronger, and what this implementation delivers: the payload is built before the
        # resolve read too, so the refusal costs ZERO requests. If a later change moves it
        # back below the read, this assertion is the one that says so — deliberately, so
        # relaxing the guarantee takes an explicit edit rather than a silent drift.
        assert captured == [], f"a pre-flight refusal issued a request: {captured!r}"

    async def test_a_serializer_refusal_on_a_title_and_properties_call_writes_nothing_async(self):
        with wire_async(_responder_for(_database_body())) as (client, captured):
            with pytest.raises(ValidationError) as exc_info:
                await client.databases.update(DB_ID, title="Renamed", properties=self._unserialisable())

        assert exc_info.value.field == "Derived From"
        assert [r for r in captured if r.method != "GET"] == [], f"a refusal half-applied: {captured!r}"
        assert captured == [], f"a pre-flight refusal issued a request: {captured!r}"

    @pytest.mark.parametrize(
        "kwargs",
        [
            pytest.param({"title": "Renamed"}, id="title"),
            pytest.param({"description": "New description"}, id="description"),
            pytest.param({"icon": "x"}, id="icon"),
            pytest.param({"cover": "https://example.com/c.png"}, id="cover"),
        ],
    )
    def test_no_metadata_field_can_commit_ahead_of_a_serializer_refusal(self, kwargs):
        """Every field that composes a metadata PATCH, not just `title`."""
        with wire_sync(_responder_for(_database_body())) as (client, captured):
            with pytest.raises(ValidationError):
                client.databases.update(DB_ID, properties=self._unserialisable(), **kwargs)

        assert captured == [], f"{sorted(kwargs)} committed ahead of a local refusal: {captured!r}"

    def test_the_probe_sees_a_write_that_precedes_the_refusal(self):
        """Anti-vacuity: the assertions above would pass if the call never raised at all, or
        if the harness captured nothing by construction. Both are checked here — the same
        definition raises on its own, and the same harness captures a write when the call
        succeeds."""
        with pytest.raises(ValidationError):
            self._unserialisable()["Derived From"].to_api_format()

        with wire_sync(_responder_for(_database_body())) as (client, captured):
            client.databases.update(DB_ID, title="Renamed")

        assert [r.method for r in captured] == ["PATCH"], "the harness cannot see a write at all"
