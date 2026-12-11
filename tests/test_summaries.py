from typing import Any

import pytest

from elation_patient_mcp.summaries import (
    concept_text,
    html_to_text,
    observation_value,
    patient_profile,
    summarize,
)

from .conftest import synthetic_records


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("plain", "plain"),
        ("", None),
        (None, None),
        ({"text": "T", "coding": [{"display": "D"}]}, "T"),
        ({"coding": [{"system": "s"}, {"display": "D"}]}, "D"),
        ({"coding": [{"code": "C"}]}, "C"),
        ({"display": "Coding display"}, "Coding display"),
        ({"code": ""}, None),
        ({"coding": "not a list"}, None),
        ({"coding": [{"system": "s"}], "code": "X"}, "X"),
    ],
)
def test_concept_text(value: object, expected: str | None) -> None:
    assert concept_text(value) == expected


@pytest.mark.parametrize(
    ("observation", "expected"),
    [
        ({"valueQuantity": {"value": 5, "code": "mg"}}, "5 mg"),
        ({"valueQuantity": {"value": 5, "comparator": "<"}}, "<5"),
        ({"valueQuantity": {"unit": "kg"}}, None),
        ({"valueString": "Negative"}, "Negative"),
        ({"valueBoolean": False}, "no"),
        ({"valueBoolean": True}, "yes"),
        ({"valueInteger": 3}, "3"),
        ({"valueCodeableConcept": {"text": "Never smoker"}}, "Never smoker"),
        ({"component": [{"valueString": "x"}, "junk"]}, "value: x"),
        ({"component": [{"code": {"text": "A"}}]}, "A: -"),
        ({"component": ["junk"]}, None),
        ({"component": []}, None),
        ({}, None),
    ],
)
def test_observation_value(observation: dict[str, Any], expected: str | None) -> None:
    assert observation_value(observation) == expected


def test_summaries_of_the_synthetic_record() -> None:
    records = synthetic_records()
    condition = summarize(records["Condition"][0])
    assert (condition.title, condition.status, condition.date) == (
        "Seasonal allergic rhinitis",
        "active",
        "2019-04-01",
    )
    bp = summarize(records["Observation"][1])
    assert bp.value == "Systolic: 118 mmHg; Diastolic: 76 mmHg"
    document = summarize(records["DocumentReference"][1])
    assert document.title == "Summary"
    assert summarize(records["Condition"][2]).date is None


def test_unknown_types_get_generic_fields() -> None:
    summary = summarize({"resourceType": "Provenance", "id": "x", "date": "2020"})
    assert (summary.resource_type, summary.date, summary.title) == ("Provenance", "2020", None)
    assert summarize({}).resource_type == "Unknown"


def test_paths_through_empty_lists_and_scalars() -> None:
    assert summarize({"resourceType": "Encounter", "type": []}).title is None
    assert summarize({"resourceType": "Encounter", "period": "odd"}).date is None
    assert summarize({"resourceType": "DocumentReference", "content": []}).title is None


@pytest.mark.parametrize(
    ("patient", "name"),
    [
        ({"name": [{"use": "usual", "given": ["Al"]}, {"use": "official", "family": "Ex"}]}, "Ex"),
        ({"name": [{"text": "Alex Example"}]}, "Alex Example"),
        ({"name": [{"given": ["A", 3], "family": "B"}]}, "A B"),
        ({"name": [{}]}, None),
        ({"name": ["junk"]}, None),
        ({}, None),
    ],
)
def test_patient_profile_names(patient: dict[str, Any], name: str | None) -> None:
    assert patient_profile({"id": "p", **patient}).name == name


def test_html_to_text() -> None:
    markup = "<h1>Note</h1><p><b>Line</b> &amp; more</p><style>p{}</style><br>End</script>"
    assert html_to_text(markup) == "Note\nLine & more\nEnd"
    assert html_to_text("<p>a</p>\n\n\n<p>b</p>") == "a\n\nb"
