"""Turn FHIR resources into short, readable records for the agent.

Raw FHIR is verbose; an agent reading a list needs a name, a date, a status
and, for measurements, a value. The full resource stays one tool call away.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

from pydantic import BaseModel, ConfigDict


class RecordSummary(BaseModel):
    """One record, shortened.

    Attributes:
        id: The FHIR id; pass it to ``get_record`` for the full resource.
        resource_type: The FHIR resource type.
        title: What it is, in words.
        status: Its status, if it has one.
        date: The date that matters most for this kind of record (ISO 8601).
        value: The result, for a measurement.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    resource_type: str
    title: str | None = None
    status: str | None = None
    date: str | None = None
    value: str | None = None


@dataclass(frozen=True, slots=True)
class _Fields:
    """Where to find the title, date and status in one kind of resource."""

    title: tuple[str, ...]
    date: tuple[str, ...]
    status: tuple[str, ...]


_FIELDS: Mapping[str, _Fields] = {
    "AllergyIntolerance": _Fields(
        ("code",), ("recordedDate", "onsetDateTime"), ("clinicalStatus",)
    ),
    "CarePlan": _Fields(
        ("title", "category", "description"), ("period.start", "created"), ("status",)
    ),
    "CareTeam": _Fields(("name", "category"), ("period.start",), ("status",)),
    "Condition": _Fields(
        ("code",), ("onsetDateTime", "recordedDate", "onsetPeriod.start"), ("clinicalStatus",)
    ),
    "Device": _Fields(("deviceName.name", "type"), ("manufactureDate",), ("status",)),
    "DiagnosticReport": _Fields(("code",), ("effectiveDateTime", "issued"), ("status",)),
    "DocumentReference": _Fields(
        ("description", "type", "content.attachment.title"),
        ("date", "context.period.start"),
        ("status",),
    ),
    "Encounter": _Fields(("type", "class.display", "class.code"), ("period.start",), ("status",)),
    "Goal": _Fields(("description",), ("startDate", "target.dueDate"), ("lifecycleStatus",)),
    "Immunization": _Fields(("vaccineCode",), ("occurrenceDateTime",), ("status",)),
    "MedicationRequest": _Fields(
        ("medicationCodeableConcept", "medicationReference.display"), ("authoredOn",), ("status",)
    ),
    "Observation": _Fields(
        ("code",), ("effectiveDateTime", "effectivePeriod.start", "issued"), ("status",)
    ),
    "Procedure": _Fields(("code",), ("performedDateTime", "performedPeriod.start"), ("status",)),
    "ServiceRequest": _Fields(("code",), ("authoredOn", "occurrenceDateTime"), ("status",)),
}
_GENERIC = _Fields(("code", "name", "title"), ("date", "meta.lastUpdated"), ("status",))


def _get(resource: Mapping[str, Any], path: str) -> object:
    """Follow a dotted path, taking the first item of any list on the way."""
    value: object = resource
    for key in path.split("."):
        if isinstance(value, list):
            value = value[0] if value else None
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    if isinstance(value, list):
        return value[0] if value else None
    return value


def concept_text(value: object) -> str | None:
    """Say what a CodeableConcept, Coding or plain string means, in words.

    Args:
        value: A FHIR value.

    Returns:
        Its text, its first coding's display, its code, or None.
    """
    if isinstance(value, str):
        return value or None
    if not isinstance(value, Mapping):
        return None
    for key in ("text", "display"):
        text = value.get(key)
        if isinstance(text, str) and text:
            return text
    codings = value.get("coding")
    if isinstance(codings, list):
        for coding in codings:
            text = concept_text(coding)
            if text:
                return text
    code = value.get("code")
    return code if isinstance(code, str) and code else None


def _first(resource: Mapping[str, Any], paths: tuple[str, ...]) -> str | None:
    for path in paths:
        text = concept_text(_get(resource, path))
        if text:
            return text
    return None


def _quantity(value: Mapping[str, Any]) -> str | None:
    number = value.get("value")
    if number is None:
        return None
    unit = value.get("unit") or value.get("code") or ""
    comparator = value.get("comparator") or ""
    return f"{comparator}{number} {unit}".strip()


def observation_value(resource: Mapping[str, Any]) -> str | None:
    """Say an Observation's result in words, including multi-part results.

    Args:
        resource: An Observation, or one of its components.

    Returns:
        The value, or None when there is none.
    """
    match resource:
        case {"valueQuantity": Mapping() as quantity}:
            return _quantity(quantity)
        case {"valueString": str(text)}:
            return text
        case {"valueBoolean": bool(flag)}:
            return "yes" if flag else "no"
        case {"valueInteger": int(number)}:
            return str(number)
        case {"valueCodeableConcept": concept}:
            return concept_text(concept)
        case {"component": [*components]} if components:
            parts = [
                f"{concept_text(part.get('code')) or 'value'}: {observation_value(part) or '-'}"
                for part in components
                if isinstance(part, Mapping)
            ]
            return "; ".join(parts) or None
        case _:
            return None


def summarize(resource: Mapping[str, Any]) -> RecordSummary:
    """Shorten any resource to a ``RecordSummary``.

    Args:
        resource: A FHIR resource.

    Returns:
        The summary.
    """
    resource_type = str(resource.get("resourceType", "Unknown"))
    fields = _FIELDS.get(resource_type, _GENERIC)
    return RecordSummary(
        id=str(resource.get("id", "")),
        resource_type=resource_type,
        title=_first(resource, fields.title),
        status=_first(resource, fields.status),
        date=_first(resource, fields.date),
        value=observation_value(resource) if resource_type == "Observation" else None,
    )


class PatientProfile(BaseModel):
    """The signed-in patient's demographics.

    Attributes:
        id: The patient's FHIR id.
        name: Their name as the practice records it.
        birth_date: Date of birth (ISO 8601).
        gender: Administrative gender.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    name: str | None = None
    birth_date: str | None = None
    gender: str | None = None


def patient_profile(resource: Mapping[str, Any]) -> PatientProfile:
    """Shorten a Patient resource.

    Args:
        resource: A Patient.

    Returns:
        The profile.
    """
    names = [n for n in resource.get("name") or [] if isinstance(n, Mapping)]
    chosen = next((n for n in names if n.get("use") == "official"), names[0] if names else None)
    name: str | None = None
    if chosen is not None:
        given = " ".join(g for g in chosen.get("given") or [] if isinstance(g, str))
        name = (
            chosen.get("text")
            or " ".join(part for part in (given, chosen.get("family") or "") if part)
            or None
        )
    return PatientProfile(
        id=str(resource.get("id", "")),
        name=name,
        birth_date=resource.get("birthDate"),
        gender=resource.get("gender"),
    )


class _TextExtractor(HTMLParser):
    """Collect the visible text of an HTML document."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in {"br", "p", "div", "li", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Strip HTML to readable text.

    Args:
        markup: An HTML document or fragment.

    Returns:
        The text, with runs of blank lines collapsed.
    """
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()
