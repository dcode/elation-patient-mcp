"""MCP tool definitions. Every tool only reads; none can change the record."""

import base64
import functools
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from elation_patient_mcp.errors import ApiError, ElationPatientMcpError
from elation_patient_mcp.fhir import FhirApi
from elation_patient_mcp.summaries import (
    PatientProfile,
    RecordSummary,
    concept_text,
    html_to_text,
    patient_profile,
    summarize,
)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)

type ListableType = Literal[
    "AllergyIntolerance",
    "CarePlan",
    "CareTeam",
    "Condition",
    "Device",
    "DiagnosticReport",
    "DocumentReference",
    "Encounter",
    "Goal",
    "Immunization",
    "MedicationRequest",
    "Procedure",
    "ServiceRequest",
]
type ObservationCategory = Literal[
    "vital-signs", "laboratory", "social-history", "survey", "exam", "imaging", "procedure"
]
type Limit = Annotated[int, Field(ge=1, le=500)]

# Content types read back as text; anything else is described, not decoded.
_TEXT_TYPES = {"application/json", "application/xml", "application/fhir+json"}


def anticipated[**P, R](tool: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Pass this package's own errors to the model with their message intact.

    The MCP SDK hides the text of unexpected exceptions from the model. Errors
    raised on purpose carry plain-language guidance, so they are re-raised as
    the SDK's ``ToolError``, whose message is passed through.

    Args:
        tool: The async tool function to wrap.

    Returns:
        The wrapped tool, with the same signature.
    """

    @functools.wraps(tool)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await tool(*args, **kwargs)
        except ElationPatientMcpError as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


class ConnectionStatus(BaseModel):
    """Whether the server is signed in, without revealing any token.

    Attributes:
        fhir_base_url: The FHIR server.
        patient_id: The signed-in patient's FHIR id.
        name: The patient's name, read from Elation just now.
    """

    model_config = ConfigDict(frozen=True)

    fhir_base_url: str
    patient_id: str
    name: str | None


class RecordList(BaseModel):
    """A page of shortened records, newest first.

    Attributes:
        record_type: The FHIR resource type listed.
        count: How many records are in ``records``.
        records: The records.
        truncated: True when more matched than ``limit`` allowed.
    """

    model_config = ConfigDict(frozen=True)

    record_type: str
    count: int
    records: list[RecordSummary]
    truncated: bool


class FullRecord(BaseModel):
    """One resource exactly as Elation returned it.

    Attributes:
        resource: The FHIR resource.
    """

    model_config = ConfigDict(frozen=True)

    resource: dict[str, Any]


class Document(BaseModel):
    """A clinical document's details and, when it is text, its content.

    Attributes:
        id: The DocumentReference id.
        title: What the document is.
        date: When it was written.
        content_type: The format of the content.
        size_bytes: The content's size.
        text: The content as text, cut to ``max_chars``; None when not text.
        truncated: True when ``text`` was cut.
        note: Why there is no text, when there is none.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    title: str | None
    date: str | None
    content_type: str | None
    size_bytes: int
    text: str | None
    truncated: bool = False
    note: str | None = None


def _newest_first(
    record_type: str, records: list[RecordSummary], since: date | None, limit: int
) -> RecordList:
    """Filter by date, sort newest first and cap; undated records sort last."""
    if since is not None:
        records = [r for r in records if r.date is not None and r.date >= since.isoformat()]
    records = sorted(records, key=lambda r: r.date or "", reverse=True)
    return RecordList(
        record_type=record_type,
        count=min(len(records), limit),
        records=records[:limit],
        truncated=len(records) > limit,
    )


def _decode_text(content_type: str, data: bytes) -> str | None:
    """Decode document bytes as text when the type is textual."""
    mime = content_type.split(";")[0].strip().lower()
    if not (mime.startswith("text/") or mime in _TEXT_TYPES):
        return None
    text = data.decode("utf-8", errors="replace")
    return html_to_text(text) if mime == "text/html" else text


def register_tools(server: MCPServer, api: FhirApi) -> None:
    """Register every tool on an MCP server.

    Args:
        server: The MCP server to add tools to.
        api: The FHIR server the tools read.
    """

    @server.tool(annotations=READ)
    @anticipated
    async def connection_status() -> ConnectionStatus:
        """Check that the server is signed in to Elation and whose record it reads.

        Call this first if another tool fails. If it says you are not signed in,
        tell the user to run `elation-patient-mcp login` in a terminal.
        """
        patient_id = await api.patient_id()
        profile = patient_profile(await api.read("Patient", patient_id))
        return ConnectionStatus(
            fhir_base_url=api.base_url, patient_id=patient_id, name=profile.name
        )

    @server.tool(annotations=READ)
    @anticipated
    async def my_profile() -> PatientProfile:
        """Return the signed-in patient's name, date of birth and gender, as the practice has them.

        Call this when the user asks who the record belongs to or for their demographics.
        """
        return patient_profile(await api.read("Patient", await api.patient_id()))

    @server.tool(annotations=READ)
    @anticipated
    async def list_records(
        record_type: ListableType, since: date | None = None, limit: Limit = 25
    ) -> RecordList:
        """List the patient's records of one kind, newest first, as short summaries.

        Kinds: Condition (problems and diagnoses), MedicationRequest (prescriptions),
        AllergyIntolerance, Immunization, Procedure, Encounter (visits),
        DiagnosticReport (lab and imaging reports), DocumentReference (visit notes and
        other documents; read one with read_document), CarePlan, CareTeam, Goal,
        ServiceRequest (referrals and orders), Device. For measurements and lab values
        use list_observations. Use get_record with an id for every detail.

        Args:
            record_type: The kind of record.
            since: Only records dated on or after this day; undated records are left out.
            limit: The most records to return.
        """
        resources = await api.search(record_type, {}, limit=500)
        return _newest_first(record_type, [summarize(r) for r in resources], since, limit)

    @server.tool(annotations=READ)
    @anticipated
    async def list_observations(
        category: ObservationCategory | None = None,
        code: str | None = None,
        since: date | None = None,
        limit: Limit = 25,
    ) -> RecordList:
        """List measurements and results (vitals, labs, smoking status and so on), newest first.

        Each record has a value, such as "72 kg" or "Systolic: 120 mmHg; Diastolic: 80 mmHg".
        Filter by category, by a LOINC code (for example 29463-7 for body weight), or both.

        Args:
            category: The kind of observation.
            code: A LOINC code, optionally as system|code.
            since: Only observations on or after this day.
            limit: The most observations to return.
        """
        params: dict[str, str] = {}
        if category:
            params["category"] = category
        if code:
            params["code"] = code
        if since:
            params["date"] = f"ge{since.isoformat()}"
        resources = await api.search("Observation", params, limit=500)
        return _newest_first("Observation", [summarize(r) for r in resources], since, limit)

    @server.tool(annotations=READ)
    @anticipated
    async def get_record(record_type: str, record_id: str) -> FullRecord:
        """Return one record in full, as FHIR JSON, by its type and id from a list.

        Args:
            record_type: The FHIR resource type, as in the list's resource_type.
            record_id: The id from the list.
        """
        if record_type == "Binary":
            raise ApiError(400, "Use read_document to read a document's content.")
        return FullRecord(resource=await api.read(record_type, record_id))

    @server.tool(annotations=READ)
    @anticipated
    async def read_document(
        document_id: str, max_chars: Annotated[int, Field(ge=100, le=200_000)] = 20_000
    ) -> Document:
        """Read a clinical document (a DocumentReference id from list_records).

        Returns its text when it is text or HTML. For other formats, such as PDF, it
        returns the type and size with a note, and no text.

        Args:
            document_id: The DocumentReference id.
            max_chars: The most characters of text to return.
        """
        reference = await api.read("DocumentReference", document_id)
        summary = summarize(reference)
        contents = reference.get("content") or [{}]
        attachment = contents[0].get("attachment") or {}
        content_type = attachment.get("contentType")
        if attachment.get("data"):
            data = base64.b64decode(attachment["data"])
        elif attachment.get("url"):
            fetched_type, data = await api.attachment(attachment["url"])
            content_type = content_type or fetched_type
        else:
            return Document(
                id=document_id,
                title=summary.title,
                date=summary.date,
                content_type=content_type,
                size_bytes=0,
                text=None,
                note="This document has no content attached.",
            )
        text = _decode_text(content_type or "", data)
        return Document(
            id=document_id,
            title=summary.title or concept_text(attachment.get("title")),
            date=summary.date,
            content_type=content_type,
            size_bytes=len(data),
            text=text[:max_chars] if text is not None else None,
            truncated=text is not None and len(text) > max_chars,
            note=None if text is not None else f"{content_type} content is not read as text yet.",
        )
