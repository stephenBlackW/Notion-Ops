"""ISS-045 — the serializer could not construct relation, formula or rollup (nops-patch-C).

`PropertyDefinition.to_api_format()` emitted `{self.type.value: {}}` and filled the payload
only for `SELECT`, `MULTI_SELECT` and `STATUS`. The three types were declarable but not
constructible: a caller who built a relation got `{"relation": {}}`, which Notion rejects,
and whose only escape was to drop to `client.api` and hand-build the payload — verbatim the
failure ISS-045 describes.

Rollup is the load-bearing half, not an afterthought. Typed relations exist so formulas and
rollups can be addressed *at* a relationship kind, and a Notion rollup names exactly one
relation property, so a fix covering relation without rollup leaves the mechanism half-built.

Payload shapes are from `developers.notion.com/reference/property-object` (read 2026-12-29),
recorded in spec §3. Nothing here is live-confirmed: these tests prove what the library
*builds*, and `tests/test_iss_048.py` proves what it *sends*. What Notion accepts is the
`ISS-046` release path, an owner action.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from notion_ops.exceptions import ValidationError
from notion_ops.models.database import DataSourceSchema
from notion_ops.models.properties import (
    ROLLUP_FUNCTIONS,
    PropertyDefinition,
    PropertyType,
)


def relation(name: str = "Derived From", **options: Any) -> PropertyDefinition:
    return PropertyDefinition(name=name, type=PropertyType.RELATION, options=dict(options) or None)


def rollup(name: str = "Total Hours", **options: Any) -> PropertyDefinition:
    return PropertyDefinition(name=name, type=PropertyType.ROLLUP, options=dict(options) or None)


# ---------------------------------------------------------------------------
# T-01 / T-02 / T-03 / AC-1 — relation serialises its target
# ---------------------------------------------------------------------------


class TestRelationSerialisation:
    def test_relation_serialises_its_target(self):
        """The reproducing regression: this returned `{"relation": {}}` at f8b129c."""
        payload = relation(data_source_id="ds-1", type="single_property").to_api_format()

        assert payload == {"relation": {"data_source_id": "ds-1", "type": "single_property", "single_property": {}}}
        assert payload != {"relation": {}}

    def test_relation_kind_key_is_emitted(self):
        """`dual_property` creates the matching property on the target, so the kind key matters."""
        payload = relation(data_source_id="ds-1", type="dual_property").to_api_format()

        assert payload == {"relation": {"data_source_id": "ds-1", "type": "dual_property", "dual_property": {}}}

    def test_relation_defaults_to_single_property(self):
        """D-C2: `dual_property` is the side-effecting option; a serializer must not infer it."""
        payload = relation(data_source_id="ds-1").to_api_format()

        assert payload == {"relation": {"data_source_id": "ds-1", "type": "single_property", "single_property": {}}}

    @pytest.mark.parametrize(
        "options",
        [
            pytest.param(None, id="options-none"),
            pytest.param({}, id="options-empty"),
            pytest.param({"type": "single_property"}, id="no-target"),
            pytest.param({"data_source_id": ""}, id="empty-target"),
            pytest.param({"data_source_id": 17}, id="non-string-target"),
        ],
    )
    def test_relation_without_a_usable_target_is_refused(self, options):
        prop = PropertyDefinition(name="Derived From", type=PropertyType.RELATION, options=options)

        with pytest.raises(ValidationError) as exc_info:
            prop.to_api_format()

        assert exc_info.value.field == "Derived From"
        assert "Derived From" in str(exc_info.value)


# ---------------------------------------------------------------------------
# T-04 / AC-2 — formula serialises its expression
# ---------------------------------------------------------------------------


class TestFormulaSerialisation:
    def test_formula_serialises_its_expression(self):
        prop = PropertyDefinition(name="Doubled", type=PropertyType.FORMULA, options={"expression": 'prop("Hours") * 2'})

        assert prop.to_api_format() == {"formula": {"expression": 'prop("Hours") * 2'}}

    @pytest.mark.parametrize(
        "options",
        [
            pytest.param(None, id="options-none"),
            pytest.param({}, id="options-empty"),
            pytest.param({"formula": 'prop("Hours")'}, id="wrong-key"),
            pytest.param({"expression": ""}, id="empty-expression"),
            pytest.param({"expression": 42}, id="non-string-expression"),
        ],
    )
    def test_formula_without_a_usable_expression_is_refused(self, options):
        prop = PropertyDefinition(name="Doubled", type=PropertyType.FORMULA, options=options)

        with pytest.raises(ValidationError) as exc_info:
            prop.to_api_format()

        assert exc_info.value.field == "Doubled"


# ---------------------------------------------------------------------------
# T-05 / T-06 / T-06b / T-06c / T-07 / AC-3 — rollup
# ---------------------------------------------------------------------------


class TestRollupSerialisation:
    def test_rollup_serialises_its_addressing_triple(self):
        payload = rollup(relation_property_name="Derived From", rollup_property_name="Hours", function="sum").to_api_format()

        assert payload == {"rollup": {"relation_property_name": "Derived From", "rollup_property_name": "Hours", "function": "sum"}}

    def test_rollup_accepts_the_id_spellings_and_emits_them_as_given(self):
        payload = rollup(relation_property_id="a%3Ab", rollup_property_id="hh", function="sum").to_api_format()

        assert payload == {"rollup": {"relation_property_id": "a%3Ab", "rollup_property_id": "hh", "function": "sum"}}

    @pytest.mark.parametrize(
        "options",
        [
            pytest.param({"relation_property_name": "Derived From", "rollup_property_name": "Hours"}, id="function-missing"),
            pytest.param({"relation_property_name": "Derived From", "rollup_property_name": "Hours", "function": ""}, id="function-empty"),
            pytest.param({"relation_property_name": "Derived From", "rollup_property_name": "Hours", "function": None}, id="function-none"),
            pytest.param({"relation_property_name": "Derived From", "rollup_property_name": "Hours", "function": ["sum"]}, id="function-non-string"),
        ],
    )
    def test_rollup_function_is_required_and_non_empty(self, options):
        """The docs state `function` is required in a request — that is the real contract."""
        prop = PropertyDefinition(name="Total Hours", type=PropertyType.ROLLUP, options=options)

        with pytest.raises(ValidationError) as exc_info:
            prop.to_api_format()

        assert exc_info.value.field == "Total Hours"
        assert "function" in str(exc_info.value)

    @pytest.mark.parametrize(
        "options",
        [
            pytest.param({"rollup_property_name": "Hours", "function": "sum"}, id="no-relation-addressing"),
            pytest.param({"relation_property_name": "Derived From", "function": "sum"}, id="no-target-addressing"),
            pytest.param({"relation_property_name": "", "rollup_property_name": "Hours", "function": "sum"}, id="empty-relation-addressing"),
            pytest.param(None, id="options-none"),
        ],
    )
    def test_rollup_without_its_addressing_pair_is_refused(self, options):
        prop = PropertyDefinition(name="Total Hours", type=PropertyType.ROLLUP, options=options)

        with pytest.raises(ValidationError) as exc_info:
            prop.to_api_format()

        assert exc_info.value.field == "Total Hours"

    def test_unknown_rollup_function_is_passed_through(self):
        """D-C6: presence and non-emptiness only. Notion is the authority on which names are valid.

        Revert-sensitive against anyone reintroducing a membership gate. A closed allowlist
        here would be the same defect class this cycle fixes, shipped in the cycle that fixes
        it: the list in this spec's own first revision was transcribed from a truncated
        extract and omitted `show_original`, so a gate would have refused a VALID rollup with
        no caller-side escape.
        """
        payload = rollup(
            relation_property_name="Derived From",
            rollup_property_name="Hours",
            function="a_function_notion_adds_in_2027",
        ).to_api_format()

        assert payload == {
            "rollup": {
                "relation_property_name": "Derived From",
                "rollup_property_name": "Hours",
                "function": "a_function_notion_adds_in_2027",
            }
        }

    @pytest.mark.parametrize("function", sorted(ROLLUP_FUNCTIONS))
    def test_documented_rollup_functions_serialise_unchanged(self, function):
        payload = rollup(relation_property_name="Derived From", rollup_property_name="Hours", function=function).to_api_format()

        assert payload["rollup"]["function"] == function

    def test_the_documented_function_list_has_all_twenty_four_members(self):
        """`show_original` was the one a truncated extract dropped; the count pins it."""
        assert len(ROLLUP_FUNCTIONS) == 24
        assert "show_original" in ROLLUP_FUNCTIONS
        assert "count_per_group" in ROLLUP_FUNCTIONS

    def test_two_rollups_address_two_distinct_relations(self):
        """The ISS-045 escalation note's mechanism: a rollup names exactly ONE relation
        property, so one undifferentiated `Related` field admits exactly one rollup."""
        by_derived = rollup(name="Hours Derived", relation_property_name="Derived From", rollup_property_name="Hours", function="sum").to_api_format()
        by_blocked = rollup(name="Hours Blocking", relation_property_name="Blocked By", rollup_property_name="Hours", function="sum").to_api_format()

        assert by_derived != by_blocked
        assert by_derived["rollup"]["relation_property_name"] == "Derived From"
        assert by_blocked["rollup"]["relation_property_name"] == "Blocked By"


# ---------------------------------------------------------------------------
# Idempotency / purity (spec §4)
# ---------------------------------------------------------------------------


class TestSerialiserPurity:
    def test_to_api_format_is_idempotent(self):
        prop = relation(data_source_id="ds-1", type="dual_property")

        assert prop.to_api_format() == prop.to_api_format()

    def test_a_parsed_schema_is_not_a_prerequisite(self):
        """The serializer is pure: no I/O, no client, no response needed."""
        schema = DataSourceSchema(properties={"Derived From": relation(data_source_id="ds-1")})

        assert schema.properties["Derived From"].to_api_format()["relation"]["data_source_id"] == "ds-1"


# ---------------------------------------------------------------------------
# T-08 / T-08b / T-09 / AC-4 — a read schema round-trips to a write-legal payload
# ---------------------------------------------------------------------------


#: A data-source `properties` response CONSTRUCTED FROM DOCUMENTED SHAPES, not recorded from
#: a live workspace — no recorded live response exists anywhere in this repo (CONTEXT Q2), and
#: saying "live-shaped" would overstate it. Every response-only key the reference names is
#: present here precisely so the round-trip has something to drop.
DOC_SHAPED_RESPONSE: dict[str, Any] = {
    "Derived From": {
        "id": "ab%3Dc",
        "name": "Derived From",
        "type": "relation",
        "relation": {
            "database_id": "db-1",
            "data_source_id": "ds-1",
            "limit": 25,
            "type": "dual_property",
            "dual_property": {"synced_property_name": "Derivatives", "synced_property_id": "xy%7C"},
        },
    },
    "Doubled": {
        "id": "dbl",
        "name": "Doubled",
        "type": "formula",
        "formula": {"expression": 'prop("Hours") * 2'},
    },
    "Total Hours": {
        "id": "tot",
        "name": "Total Hours",
        "type": "rollup",
        "rollup": {
            "relation_property_name": "Derived From",
            "relation_property_id": "ab%3Dc",
            "rollup_property_name": "Hours",
            "rollup_property_id": "hh",
            "function": "sum",
        },
    },
}


class TestReadWriteRoundTrip:
    """The asymmetry: `from_api_response` parks a retrieved config in `options` verbatim, so
    the write path has to drop what the response carries and a request must not."""

    def _round_trip(self) -> dict[str, dict[str, Any]]:
        schema = DataSourceSchema.from_api_response(DOC_SHAPED_RESPONSE)
        return {name: prop.to_api_format() for name, prop in schema.properties.items()}

    def test_read_schema_round_trips_to_a_write_legal_payload(self):
        payloads = self._round_trip()

        # Exact dicts: `database_id`, `limit` and the `synced_property_*` pair are PROVABLY
        # absent, not merely unasserted.
        assert payloads["Derived From"] == {
            "relation": {"data_source_id": "ds-1", "type": "dual_property", "dual_property": {}}
        }
        assert payloads["Doubled"] == {"formula": {"expression": 'prop("Hours") * 2'}}
        assert payloads["Total Hours"] == {
            "rollup": {
                "relation_property_name": "Derived From",
                "relation_property_id": "ab%3Dc",
                "rollup_property_name": "Hours",
                "rollup_property_id": "hh",
                "function": "sum",
            }
        }

    @pytest.mark.parametrize("dropped", ["database_id", "limit", "synced_property_name", "synced_property_id"])
    def test_no_response_only_key_survives_the_round_trip(self, dropped):
        """Named one per case, so a failure says WHICH key leaked rather than just 'not equal'."""
        relation_payload = self._round_trip()["Derived From"]["relation"]

        assert dropped not in relation_payload
        assert dropped not in relation_payload.get("dual_property", {})

    def test_the_round_trip_preserves_the_relation_target_and_kind(self):
        relation_payload = self._round_trip()["Derived From"]["relation"]

        assert relation_payload["data_source_id"] == "ds-1"
        assert relation_payload["type"] == "dual_property"
        assert "dual_property" in relation_payload

    def test_normalisation_is_idempotent(self):
        schema = DataSourceSchema.from_api_response(DOC_SHAPED_RESPONSE)
        once = {name: prop.to_api_format() for name, prop in schema.properties.items()}
        twice = {name: prop.to_api_format() for name, prop in schema.properties.items()}

        assert once == twice
        # And feeding a normalised relation back in is a fixed point.
        again = PropertyDefinition(name="Derived From", type=PropertyType.RELATION, options=once["Derived From"]["relation"]).to_api_format()
        assert again == once["Derived From"]

    def test_normalisation_does_not_mutate_caller_options(self):
        """The select/status path hands the caller's own dict object back, so an in-place
        normaliser would corrupt data the caller still holds."""
        schema = DataSourceSchema.from_api_response(DOC_SHAPED_RESPONSE)
        before = {name: deepcopy(prop.options) for name, prop in schema.properties.items()}

        for prop in schema.properties.values():
            prop.to_api_format()

        after = {name: prop.options for name, prop in schema.properties.items()}
        assert after == before
        # The parsed config is still the response's own, response-only keys and all.
        assert after["Derived From"]["database_id"] == "db-1"
        assert after["Derived From"]["limit"] == 25

    def test_database_id_only_config_is_refused(self):
        """D-C3: a response carrying only the response-only id is refused, not relabelled."""
        response = {
            "Derived From": {
                "type": "relation",
                "relation": {"database_id": "db-1", "type": "single_property", "single_property": {}},
            }
        }
        schema = DataSourceSchema.from_api_response(response)

        with pytest.raises(ValidationError) as exc_info:
            schema.properties["Derived From"].to_api_format()

        assert exc_info.value.field == "Derived From"
        assert "database_id" in str(exc_info.value)
