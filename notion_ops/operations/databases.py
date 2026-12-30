"""Database CRUD operations for Notion Operations library."""

from typing import TYPE_CHECKING, Any, Literal

from notion_client import APIResponseError

from notion_ops.exceptions import ValidationError, map_api_error
from notion_ops.models.database import Database, DataSource, DataSourceSchema
from notion_ops.models.properties import PropertyDefinition
from notion_ops.utils.ids import extract_notion_id
from notion_ops.utils.retry import retry_on_transient, retry_on_transient_async
from notion_ops.utils.responses import sync_dict

if TYPE_CHECKING:
    from notion_ops.client import AsyncNotionOps, NotionOps


def _ambiguous_data_source(database_id: str, candidates: list[str]) -> ValidationError:
    """The refusal both `update` twins raise when a schema has no unique destination."""
    return ValidationError(
        f"database {database_id} has {len(candidates)} data sources, so a schema write "
        f"has no unique destination: {candidates}. Address one directly with "
        f"data_sources.update_schema(<data source id>, properties=...).",
        field="properties",
    )


class DatabaseOperations:
    """CRUD operations for Notion databases (containers)."""

    def __init__(self, client: "NotionOps"):
        self._client = client

    @retry_on_transient
    def create(
        self,
        parent_id: str,
        title: str,
        *,
        parent_type: Literal["page", "workspace"] = "page",
        description: str | None = None,
        schema: dict[str, PropertyDefinition] | None = None,
        icon: str | dict[str, Any] | None = None,
        cover: str | None = None,
        is_inline: bool = False,
    ) -> Database:
        """
        Create a new database.

        Args:
            parent_id: Parent page ID
            title: Database title
            parent_type: Type of parent ("page" or "workspace")
            description: Optional description
            schema: Property definitions for the database
            icon: Emoji string or icon dict
            cover: URL for cover image
            is_inline: Whether this is an inline database

        Returns:
            Created Database object

        Example:
            db = client.databases.create(
                parent_id="page_abc123",
                title="Project Tasks",
                schema={
                    "Name": PropertyDefinition(name="Name", type=PropertyType.TITLE),
                    "Status": PropertyDefinition(
                        name="Status",
                        type=PropertyType.STATUS,
                        options={"options": [{"name": "Done", "color": "green"}]}
                    ),
                }
            )
        """
        # Build parent
        if parent_type == "workspace":
            parent = {"type": "workspace", "workspace": True}
        else:
            parent = {"type": "page_id", "page_id": parent_id}

        # Build properties schema
        properties: dict[str, Any] = {}
        if schema:
            for name, prop_def in schema.items():
                properties[name] = prop_def.to_api_format()
        else:
            # At minimum, need a title property
            properties["Name"] = {"title": {}}

        # Build request
        # `properties` is not in DatabasesEndpoint.create's body allowlist — a top-level
        # schema was dropped on the floor. Under 2025-09-03 a database is created WITH its
        # first data source, and that data source's schema travels under
        # `initial_data_source` (ISS-048).
        create_data: dict[str, Any] = {
            "parent": parent,
            "title": [{"type": "text", "text": {"content": title}}],
            "initial_data_source": {"properties": properties},
            "is_inline": is_inline,
        }

        if description:
            create_data["description"] = [{"type": "text", "text": {"content": description}}]

        if icon:
            if isinstance(icon, str):
                create_data["icon"] = {"type": "emoji", "emoji": icon}
            else:
                create_data["icon"] = icon

        if cover:
            create_data["cover"] = {"type": "external", "external": {"url": cover}}

        try:
            response = self._client.api.databases.create(**create_data)
            response = sync_dict(response)
            return Database.from_api_response(response)
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=parent_id
            ) from e

    @retry_on_transient
    def get(self, database_id: str) -> Database:
        """
        Retrieve a database by ID.

        Args:
            database_id: The database ID

        Returns:
            Database object
        """
        database_id = extract_notion_id(database_id)

        try:
            response = self._client.api.databases.retrieve(database_id=database_id)
            response = sync_dict(response)
            return Database.from_api_response(response)
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=database_id
            ) from e

    @retry_on_transient
    def update(
        self,
        database_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        properties: dict[str, PropertyDefinition] | None = None,
        icon: str | dict[str, Any] | None = None,
        cover: str | None = None,
    ) -> Database:
        """
        Update database metadata and schema.

        Args:
            database_id: The database ID
            title: New title
            description: New description
            properties: Properties to add or modify
            icon: Update icon
            cover: Update cover image

        Returns:
            Updated Database object
        """
        database_id = extract_notion_id(database_id)

        update_data: dict[str, Any] = {}

        if title is not None:
            update_data["title"] = [{"type": "text", "text": {"content": title}}]

        if description is not None:
            update_data["description"] = [{"type": "text", "text": {"content": description}}]

        if icon is not None:
            if isinstance(icon, str):
                update_data["icon"] = {"type": "emoji", "emoji": icon}
            else:
                update_data["icon"] = icon

        if cover is not None:
            update_data["cover"] = {"type": "external", "external": {"url": cover}}

        if not update_data and not properties:
            return self.get(database_id)

        # EVERY local refusal fires before any request leaves. Serialising inside the
        # `data_sources.update` call below put `to_api_format()` AFTER the metadata PATCH
        # had already committed, so a serializer ValidationError left the database renamed
        # and told the caller nothing had happened (H-1). Spec §4 classifies these failures
        # as permanent, local and PRE-FLIGHT, and §9 names "a refusal that has already
        # half-written" as the failure mode to avoid: D-C7's resolve-first discipline was
        # built against it and this is the second refusal it has to cover. Built here, the
        # refusal costs zero requests — not one read, not one write.
        schema_payload: dict[str, Any] | None = None
        if properties:
            schema_payload = {
                name: prop_def.to_api_format() for name, prop_def in properties.items()
            }

        try:
            # A schema has no unique destination on a database any more (D-C7): resolve
            # the one data source, or refuse. The resolution reads FIRST, so an ambiguous
            # database is refused before anything at all has been written.
            database_response: dict[str, Any] | None = None
            data_source_id: str | None = None
            if properties:
                database_response, data_source_id = self._resolve_single_data_source(database_id)

            if update_data:
                database_response = sync_dict(
                    self._client.api.databases.update(
                        database_id=database_id,
                        **update_data,
                    )
                )

            if schema_payload is not None and data_source_id is not None:
                schema_response = sync_dict(
                    self._client.api.data_sources.update(
                        data_source_id=data_source_id,
                        properties=schema_payload,
                    )
                )
                # The data-source reply IS the post-write schema; the surrounding database
                # metadata comes from the request that last touched it.
                database_response = {
                    **(database_response or {}),
                    "properties": schema_response.get("properties", {}),
                }

            return Database.from_api_response(database_response or {})
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=database_id
            ) from e

    def _resolve_single_data_source(self, database_id: str) -> tuple[dict[str, Any], str]:
        """The database's one data source, or a refusal (D-C7).

        Returns the database response alongside the id so the caller does not pay for a
        second read. Raises :class:`ValidationError` on zero or several candidates and
        issues no write: picking the first would be a silent write to a data source the
        caller never named, which is the defect class ISS-048 belongs to.
        """
        response = sync_dict(self._client.api.databases.retrieve(database_id=database_id))
        candidates = [ref.id for ref in Database.from_api_response(response).data_sources]
        if len(candidates) != 1:
            raise _ambiguous_data_source(database_id, candidates)
        return response, candidates[0]

    @retry_on_transient
    def list_data_sources(self, database_id: str) -> list[DataSource]:
        """
        List all data sources in a database.

        Note: In the current API version, a database typically has one data source.

        Args:
            database_id: The database ID

        Returns:
            List of DataSource objects
        """
        db = self.get(database_id)

        # In the 2025-09-03 API, databases can have multiple data sources
        # For now, we return the database itself as a data source
        return [
            DataSource(
                id=db.id,
                database_id=db.id,
                title=db.title,
                description=db.description,
                schema=DataSourceSchema(properties={}),
                created_time=db.created_time,
                last_edited_time=db.last_edited_time,
                parent=db.parent,
                icon=db.icon,
                cover=db.cover,
                archived=db.archived,
                url=db.url,
            )
        ]

    @retry_on_transient
    def archive(self, database_id: str) -> Database:
        """
        Archive a database.

        Args:
            database_id: The database ID

        Returns:
            Updated Database object
        """
        database_id = extract_notion_id(database_id)

        try:
            response = self._client.api.databases.update(
                database_id=database_id,
                archived=True,
            )
            response = sync_dict(response)
            return Database.from_api_response(response)
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=database_id
            ) from e



class AsyncDatabaseOperations:
    """Async CRUD operations for Notion databases (containers)."""

    def __init__(self, client: "AsyncNotionOps") -> None:
        self._client = client

    @retry_on_transient_async
    async def create(
        self,
        parent_id: str,
        title: str,
        *,
        parent_type: Literal["page", "workspace"] = "page",
        description: str | None = None,
        schema: dict[str, PropertyDefinition] | None = None,
        icon: str | dict[str, Any] | None = None,
        cover: str | None = None,
        is_inline: bool = False,
    ) -> Database:
        """
        Create a new database (async).

        Args:
            parent_id: Parent page ID
            title: Database title
            parent_type: Type of parent ("page" or "workspace")
            description: Optional description
            schema: Property definitions for the database
            icon: Emoji string or icon dict
            cover: URL for cover image
            is_inline: Whether this is an inline database

        Returns:
            Created Database object
        """
        if parent_type == "workspace":
            parent = {"type": "workspace", "workspace": True}
        else:
            parent = {"type": "page_id", "page_id": parent_id}

        properties: dict[str, Any] = {}
        if schema:
            for name, prop_def in schema.items():
                properties[name] = prop_def.to_api_format()
        else:
            properties["Name"] = {"title": {}}

        # `properties` is not in DatabasesEndpoint.create's body allowlist — a top-level
        # schema was dropped on the floor. Under 2025-09-03 a database is created WITH its
        # first data source, and that data source's schema travels under
        # `initial_data_source` (ISS-048).
        create_data: dict[str, Any] = {
            "parent": parent,
            "title": [{"type": "text", "text": {"content": title}}],
            "initial_data_source": {"properties": properties},
            "is_inline": is_inline,
        }

        if description:
            create_data["description"] = [{"type": "text", "text": {"content": description}}]

        if icon:
            if isinstance(icon, str):
                create_data["icon"] = {"type": "emoji", "emoji": icon}
            else:
                create_data["icon"] = icon

        if cover:
            create_data["cover"] = {"type": "external", "external": {"url": cover}}

        try:
            response = await self._client.api.databases.create(**create_data)
            return Database.from_api_response(response)
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=parent_id
            ) from e

    @retry_on_transient_async
    async def get(self, database_id: str) -> Database:
        """
        Retrieve a database by ID (async).

        Args:
            database_id: The database ID

        Returns:
            Database object
        """
        database_id = extract_notion_id(database_id)

        try:
            response = await self._client.api.databases.retrieve(database_id=database_id)
            return Database.from_api_response(response)
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=database_id
            ) from e

    @retry_on_transient_async
    async def update(
        self,
        database_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        properties: dict[str, PropertyDefinition] | None = None,
        icon: str | dict[str, Any] | None = None,
        cover: str | None = None,
    ) -> Database:
        """
        Update database metadata and schema (async).

        Args:
            database_id: The database ID
            title: New title
            description: New description
            properties: Properties to add or modify
            icon: Update icon
            cover: Update cover image

        Returns:
            Updated Database object
        """
        database_id = extract_notion_id(database_id)

        update_data: dict[str, Any] = {}

        if title is not None:
            update_data["title"] = [{"type": "text", "text": {"content": title}}]

        if description is not None:
            update_data["description"] = [{"type": "text", "text": {"content": description}}]

        if icon is not None:
            if isinstance(icon, str):
                update_data["icon"] = {"type": "emoji", "emoji": icon}
            else:
                update_data["icon"] = icon

        if cover is not None:
            update_data["cover"] = {"type": "external", "external": {"url": cover}}

        if not update_data and not properties:
            return await self.get(database_id)

        # EVERY local refusal fires before any request leaves. Serialising inside the
        # `data_sources.update` call below put `to_api_format()` AFTER the metadata PATCH
        # had already committed, so a serializer ValidationError left the database renamed
        # and told the caller nothing had happened (H-1). Spec §4 classifies these failures
        # as permanent, local and PRE-FLIGHT, and §9 names "a refusal that has already
        # half-written" as the failure mode to avoid: D-C7's resolve-first discipline was
        # built against it and this is the second refusal it has to cover. Built here, the
        # refusal costs zero requests — not one read, not one write.
        schema_payload: dict[str, Any] | None = None
        if properties:
            schema_payload = {
                name: prop_def.to_api_format() for name, prop_def in properties.items()
            }

        try:
            database_response: dict[str, Any] | None = None
            data_source_id: str | None = None
            if properties:
                database_response, data_source_id = await self._resolve_single_data_source(database_id)

            if update_data:
                database_response = await self._client.api.databases.update(
                    database_id=database_id,
                    **update_data,
                )

            if schema_payload is not None and data_source_id is not None:
                schema_response = await self._client.api.data_sources.update(
                    data_source_id=data_source_id,
                    properties=schema_payload,
                )
                database_response = {
                    **(database_response or {}),
                    "properties": schema_response.get("properties", {}),
                }

            return Database.from_api_response(database_response or {})
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=database_id
            ) from e

    async def _resolve_single_data_source(self, database_id: str) -> tuple[dict[str, Any], str]:
        """The database's one data source, or a refusal (D-C7). See the sync twin."""
        response = await self._client.api.databases.retrieve(database_id=database_id)
        candidates = [ref.id for ref in Database.from_api_response(response).data_sources]
        if len(candidates) != 1:
            raise _ambiguous_data_source(database_id, candidates)
        return response, candidates[0]

    @retry_on_transient_async
    async def list_data_sources(self, database_id: str) -> list[DataSource]:
        """
        List all data sources in a database (async).

        Note: In the current API version, a database typically has one data source.

        Args:
            database_id: The database ID

        Returns:
            List of DataSource objects
        """
        db = await self.get(database_id)

        return [
            DataSource(
                id=db.id,
                database_id=db.id,
                title=db.title,
                description=db.description,
                schema=DataSourceSchema(properties={}),
                created_time=db.created_time,
                last_edited_time=db.last_edited_time,
                parent=db.parent,
                icon=db.icon,
                cover=db.cover,
                archived=db.archived,
                url=db.url,
            )
        ]

    @retry_on_transient_async
    async def archive(self, database_id: str) -> Database:
        """
        Archive a database (async).

        Args:
            database_id: The database ID

        Returns:
            Updated Database object
        """
        database_id = extract_notion_id(database_id)

        try:
            response = await self._client.api.databases.update(
                database_id=database_id,
                archived=True,
            )
            return Database.from_api_response(response)
        except APIResponseError as e:
            raise map_api_error(
                e, resource_type="Database", resource_id=database_id
            ) from e
