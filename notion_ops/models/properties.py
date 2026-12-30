"""Property type definitions for Notion pages and databases."""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel

# Explicitly from notion_ops.exceptions: pydantic ships a ValidationError of the same name,
# and the one this module raises is the library's own (a NotionOpsError carrying `field`).
from notion_ops.exceptions import ValidationError


class PropertyType(str, Enum):
    """Notion property types."""

    TITLE = "title"
    RICH_TEXT = "rich_text"
    NUMBER = "number"
    SELECT = "select"
    MULTI_SELECT = "multi_select"
    DATE = "date"
    PEOPLE = "people"
    FILES = "files"
    CHECKBOX = "checkbox"
    URL = "url"
    EMAIL = "email"
    PHONE_NUMBER = "phone_number"
    FORMULA = "formula"
    RELATION = "relation"
    ROLLUP = "rollup"
    CREATED_TIME = "created_time"
    CREATED_BY = "created_by"
    LAST_EDITED_TIME = "last_edited_time"
    LAST_EDITED_BY = "last_edited_by"
    STATUS = "status"
    UNIQUE_ID = "unique_id"
    VERIFICATION = "verification"


class PropertyValue(BaseModel):
    """Base class for property values."""

    type: PropertyType
    value: Any

    def to_api_format(self) -> dict[str, Any]:
        """Convert to Notion API format."""
        raise NotImplementedError("Subclasses must implement to_api_format")


class TitleProperty(PropertyValue):
    """Title property value."""

    type: PropertyType = PropertyType.TITLE
    value: str

    def to_api_format(self) -> dict[str, Any]:
        return {"title": [{"type": "text", "text": {"content": self.value}}]}


class RichTextProperty(PropertyValue):
    """Rich text property value."""

    type: PropertyType = PropertyType.RICH_TEXT
    value: str

    def to_api_format(self) -> dict[str, Any]:
        return {"rich_text": [{"type": "text", "text": {"content": self.value}}]}


class NumberProperty(PropertyValue):
    """Number property value."""

    type: PropertyType = PropertyType.NUMBER
    value: float | int

    def to_api_format(self) -> dict[str, Any]:
        return {"number": self.value}


class SelectProperty(PropertyValue):
    """Select property value."""

    type: PropertyType = PropertyType.SELECT
    value: str  # Option name

    def to_api_format(self) -> dict[str, Any]:
        return {"select": {"name": self.value}}


class MultiSelectProperty(PropertyValue):
    """Multi-select property value."""

    type: PropertyType = PropertyType.MULTI_SELECT
    value: list[str]  # List of option names

    def to_api_format(self) -> dict[str, Any]:
        return {"multi_select": [{"name": name} for name in self.value]}


class DateProperty(PropertyValue):
    """Date property value."""

    type: PropertyType = PropertyType.DATE
    value: datetime | str | None
    end: datetime | str | None = None

    def to_api_format(self) -> dict[str, Any]:
        if self.value is None:
            return {"date": None}

        start = self.value.isoformat() if isinstance(self.value, datetime) else self.value
        date_obj: dict[str, Any] = {"start": start}

        if self.end is not None:
            date_obj["end"] = self.end.isoformat() if isinstance(self.end, datetime) else self.end

        return {"date": date_obj}


class CheckboxProperty(PropertyValue):
    """Checkbox property value."""

    type: PropertyType = PropertyType.CHECKBOX
    value: bool

    def to_api_format(self) -> dict[str, Any]:
        return {"checkbox": self.value}


class URLProperty(PropertyValue):
    """URL property value."""

    type: PropertyType = PropertyType.URL
    value: str

    def to_api_format(self) -> dict[str, Any]:
        return {"url": self.value}


class EmailProperty(PropertyValue):
    """Email property value."""

    type: PropertyType = PropertyType.EMAIL
    value: str

    def to_api_format(self) -> dict[str, Any]:
        return {"email": self.value}


class PhoneProperty(PropertyValue):
    """Phone number property value."""

    type: PropertyType = PropertyType.PHONE_NUMBER
    value: str

    def to_api_format(self) -> dict[str, Any]:
        return {"phone_number": self.value}


class PeopleProperty(PropertyValue):
    """People property value."""

    type: PropertyType = PropertyType.PEOPLE
    value: list[str]  # List of user IDs

    def to_api_format(self) -> dict[str, Any]:
        return {"people": [{"id": user_id} for user_id in self.value]}


class RelationProperty(PropertyValue):
    """Relation property value."""

    type: PropertyType = PropertyType.RELATION
    value: list[str]  # List of page IDs

    def to_api_format(self) -> dict[str, Any]:
        return {"relation": [{"id": page_id} for page_id in self.value]}


class StatusProperty(PropertyValue):
    """Status property value."""

    type: PropertyType = PropertyType.STATUS
    value: str  # Status option name

    def to_api_format(self) -> dict[str, Any]:
        return {"status": {"name": self.value}}


class FilesProperty(PropertyValue):
    """Files property value."""

    type: PropertyType = PropertyType.FILES
    value: list[dict[str, Any]]  # List of file objects

    def to_api_format(self) -> dict[str, Any]:
        return {"files": self.value}


#: The rollup functions Notion documents (property-object reference, read 2026-12-29).
#:
#: **A reference and a typing aid, NOT a gate (D-C6).** ``function`` is validated for
#: presence and non-emptiness only; an unrecognised but well-formed name is passed through
#: to Notion, which is the authority on which names are valid. A closed allowlist here would
#: be the same defect class ISS-045 and ISS-048 are — a library belief about the API,
#: narrower than the API — and this list has already been transcribed wrong once: a
#: truncated extract cut off mid-word and omitted ``show_original``, which as a gate would
#: have refused a valid rollup with no escape short of hand-building the payload.
ROLLUP_FUNCTIONS: frozenset[str] = frozenset(
    {
        "count", "count_values", "empty", "not_empty",
        "unique", "show_unique", "percent_empty", "percent_not_empty",
        "sum", "average", "median", "min",
        "max", "range", "earliest_date", "latest_date",
        "date_range", "checked", "unchecked", "percent_checked",
        "percent_unchecked", "count_per_group", "percent_per_group", "show_original",
    }
)

#: Relation kinds the API documents. Like ROLLUP_FUNCTIONS this is NOT a gate: an
#: unrecognised kind is emitted as given, with its matching key, rather than refused.
_RELATION_KINDS = ("single_property", "dual_property")

#: Types whose ``options`` the API takes verbatim (an ``{"options": [...]}`` envelope).
_PASS_THROUGH_TYPES = (PropertyType.SELECT, PropertyType.MULTI_SELECT, PropertyType.STATUS)

#: Keys a read response carries that a write must not send back (spec §3). Normalisation
#: drops these by an explicit list, never by a blanket "keys I recognise" allowlist, so the
#: drop set is enumerated and visible rather than a wildcard filter.
_RELATION_RESPONSE_ONLY = ("database_id", "limit")

#: Rollup addressing: each pair takes a name OR an id in a request, and a response carries
#: both. Every spelling present is emitted as given — the docs do not say whether a request
#: carrying both is accepted, and choosing for the caller would silently drop their data.
_ROLLUP_RELATION_KEYS = ("relation_property_name", "relation_property_id")
_ROLLUP_TARGET_KEYS = ("rollup_property_name", "rollup_property_id")


def _non_empty_str(value: Any) -> bool:
    """A structurally usable string: present, of the right type, and not empty."""
    return isinstance(value, str) and bool(value)


class PropertyDefinition(BaseModel):
    """Defines a property in a database/data source schema."""

    name: str
    type: PropertyType
    options: dict[str, Any] | None = None  # The property config, whatever its type takes

    def to_api_format(self) -> dict[str, Any]:
        """Convert to Notion API format for a schema definition.

        The dispatch is total over :class:`PropertyType`: relation, formula and rollup
        build their documented config, select/multi-select/status pass ``options`` through,
        and every remaining type emits ``{type: {}}``.

        Raises:
            ValidationError: the options for this type cannot be serialised into a payload
                the Notion API will accept (``field`` is this property's name). The fault is
                always **structural** — a required key absent, empty, or of the wrong type.
                A well-formed value the library does not recognise is never refused: that
                judgement is Notion's (D-C6).
        """
        if self.type is PropertyType.RELATION:
            return {"relation": self._relation_config()}

        if self.type is PropertyType.FORMULA:
            return {"formula": self._formula_config()}

        if self.type is PropertyType.ROLLUP:
            return {"rollup": self._rollup_config()}

        if self.options and self.type in _PASS_THROUGH_TYPES:
            return {self.type.value: self.options}

        return {self.type.value: {}}

    # -- per-type configs ---------------------------------------------------
    #
    # Each builds a NEW dict. None of them mutates `self.options`: the pass-through above
    # hands the caller's own dict object back, so an in-place normaliser would corrupt the
    # caller's data (spec §4 idempotency).

    def _relation_config(self) -> dict[str, Any]:
        options = self.options or {}
        data_source_id = options.get("data_source_id")

        if not _non_empty_str(data_source_id):
            if options.get("database_id"):
                # D-C3: `database_id` is response-only and names a DIFFERENT object.
                # Relabelling it would turn a loud 400 into a relation pointed somewhere
                # the caller never asked for — strictly worse than the defect being fixed.
                raise self._refusal(
                    "carries only the response-only `database_id`; a relation request needs "
                    "`data_source_id`, which names a different object and cannot be inferred from it"
                )
            raise self._refusal("needs a non-empty string `data_source_id` naming the relation's target")

        kind = options.get("type", _RELATION_KINDS[0]) or _RELATION_KINDS[0]
        if not _non_empty_str(kind):
            raise self._refusal("has a `type` that is not a string; expected one of " + ", ".join(_RELATION_KINDS))

        # The matching key carries `{}` on a request. On a read it carries
        # `synced_property_name` / `synced_property_id`, which are response-only — emitting
        # `{}` is both the create shape and the normalisation (AC-4).
        return {"data_source_id": data_source_id, "type": kind, kind: {}}

    def _formula_config(self) -> dict[str, Any]:
        expression = (self.options or {}).get("expression")
        if not _non_empty_str(expression):
            raise self._refusal("needs a non-empty string `expression`")
        return {"expression": expression}

    def _rollup_config(self) -> dict[str, Any]:
        options = self.options or {}
        config: dict[str, Any] = {}

        for keys, what in ((_ROLLUP_RELATION_KEYS, "relation"), (_ROLLUP_TARGET_KEYS, "target")):
            present = {key: options[key] for key in keys if _non_empty_str(options.get(key))}
            if not present:
                raise self._refusal(f"needs a {what} addressing key: one of {', '.join(keys)}")
            config.update(present)

        function = options.get("function")
        if not _non_empty_str(function):
            # Presence and non-emptiness is the whole contract the docs state: `function`
            # is required in a request. Membership in ROLLUP_FUNCTIONS is NOT checked.
            raise self._refusal("needs a non-empty string `function`")
        config["function"] = function

        return config

    def _refusal(self, problem: str) -> "ValidationError":
        """A refusal naming the property and the offending key — never the whole config.

        Spec §5: a caller's config may carry workspace ids they would not choose to put in
        a log file, so the message names the key at fault, not `options` verbatim.
        """
        return ValidationError(f"property {self.name!r} of type {self.type.value}: {problem}", field=self.name)


def parse_property_value(property_data: dict[str, Any]) -> Any:
    """Parse a property value from Notion API response format."""
    prop_type = property_data.get("type")

    if prop_type == "title":
        title_arr = property_data.get("title", [])
        return "".join(t.get("plain_text", "") for t in title_arr)

    elif prop_type == "rich_text":
        text_arr = property_data.get("rich_text", [])
        return "".join(t.get("plain_text", "") for t in text_arr)

    elif prop_type == "number":
        return property_data.get("number")

    elif prop_type == "select":
        select = property_data.get("select")
        return select.get("name") if select else None

    elif prop_type == "multi_select":
        return [opt.get("name") for opt in property_data.get("multi_select", [])]

    elif prop_type == "date":
        date = property_data.get("date")
        return date if date else None

    elif prop_type == "checkbox":
        return property_data.get("checkbox", False)

    elif prop_type == "url":
        return property_data.get("url")

    elif prop_type == "email":
        return property_data.get("email")

    elif prop_type == "phone_number":
        return property_data.get("phone_number")

    elif prop_type == "people":
        return [p.get("id") for p in property_data.get("people", [])]

    elif prop_type == "relation":
        return [r.get("id") for r in property_data.get("relation", [])]

    elif prop_type == "status":
        status = property_data.get("status")
        return status.get("name") if status else None

    elif prop_type == "files":
        return property_data.get("files", [])

    elif prop_type == "formula":
        formula = property_data.get("formula", {})
        formula_type = formula.get("type")
        return formula.get(formula_type) if formula_type else None

    elif prop_type == "rollup":
        rollup = property_data.get("rollup", {})
        rollup_type = rollup.get("type")
        return rollup.get(rollup_type) if rollup_type else None

    elif prop_type == "created_time":
        return property_data.get("created_time")

    elif prop_type == "last_edited_time":
        return property_data.get("last_edited_time")

    elif prop_type == "created_by":
        return property_data.get("created_by", {}).get("id")

    elif prop_type == "last_edited_by":
        return property_data.get("last_edited_by", {}).get("id")

    elif prop_type == "unique_id":
        unique_id = property_data.get("unique_id", {})
        prefix = unique_id.get("prefix", "")
        number = unique_id.get("number", 0)
        return f"{prefix}-{number}" if prefix else str(number)

    return property_data
