"""Self-check for the YAML -> form-input mapper (the only non-trivial logic)."""

from app import map_inputs

SAMPLE = """
name: Deploy
on:
  workflow_dispatch:
    inputs:
      service:
        description: Which service
        required: true
        type: string
      replicas:
        type: number
        default: 3
      dry_run:
        type: boolean
        default: true
      tier:
        type: choice
        options: [bronze, silver, gold]
        default: silver
      target_env:
        type: environment
      legacy_flag:
        description: no explicit type
        default: "x"
"""


def _by_name(fields):
    return {f["name"]: f for f in fields}


def test_maps_all_types_and_attributes():
    fields = map_inputs(SAMPLE)
    by = _by_name(fields)
    assert [f["name"] for f in fields] == [
        "service", "replicas", "dry_run", "tier", "target_env", "legacy_flag"
    ]

    assert by["service"]["control"] == "text"
    assert by["service"]["required"] is True

    assert by["replicas"]["control"] == "number"
    assert by["replicas"]["default"] == 3
    assert by["replicas"]["required"] is False

    assert by["dry_run"]["control"] == "checkbox"
    assert by["dry_run"]["default"] is True

    assert by["tier"]["control"] == "select"
    assert by["tier"]["options"] == ["bronze", "silver", "gold"]
    assert by["tier"]["default"] == "silver"

    # environment renders as text for MVP
    assert by["target_env"]["control"] == "text"

    # missing type falls back to string/text
    assert by["legacy_flag"]["type"] == "string"
    assert by["legacy_flag"]["control"] == "text"
    assert by["legacy_flag"]["description"] == "no explicit type"


def test_no_dispatch_returns_empty():
    assert map_inputs("name: x\non:\n  push:\n") == []
    assert map_inputs("") == []
