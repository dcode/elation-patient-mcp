from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elation_patient_mcp.fhir import HttpFhirClient
from elation_patient_mcp.server import build_server
from elation_patient_mcp.session import SmartSession
from elation_patient_mcp.tokens import FileTokenStore

from .conftest import BASE_URL, CLIENT_ID, PATIENT_ID, FakeElation


def structured(result: Any) -> dict[str, Any]:
    """Pull the structured payload out of a tool call result."""
    assert not result.is_error, result.content
    return dict(result.structured_content)


async def call(api: HttpFhirClient, tool: str, **arguments: Any) -> dict[str, Any]:
    return structured(await build_server(api).call_tool(tool, arguments))


async def test_every_tool_only_reads(api: HttpFhirClient) -> None:
    tools = await build_server(api).list_tools()
    assert {t.name for t in tools} == {
        "connection_status",
        "my_profile",
        "list_records",
        "list_observations",
        "get_record",
        "read_document",
    }
    for tool in tools:
        assert tool.annotations is not None, tool.name
        assert tool.annotations.read_only_hint is True, tool.name


async def test_connection_status(api: HttpFhirClient) -> None:
    assert await call(api, "connection_status") == {
        "fhir_base_url": BASE_URL,
        "patient_id": PATIENT_ID,
        "name": "Alex Q Example",
    }


async def test_my_profile(api: HttpFhirClient) -> None:
    profile = await call(api, "my_profile")
    assert (profile["birth_date"], profile["gender"]) == ("1980-01-02", "unknown")


async def test_list_records_newest_first(api: HttpFhirClient) -> None:
    listed = await call(api, "list_records", record_type="Condition")
    assert [r["id"] for r in listed["records"]] == ["c2", "c1", "c3"]
    assert (listed["record_type"], listed["count"], listed["truncated"]) == ("Condition", 3, False)


async def test_list_records_since_and_limit(api: HttpFhirClient) -> None:
    listed = await call(api, "list_records", record_type="Condition", since="2020-01-01")
    assert [r["id"] for r in listed["records"]] == ["c2"]
    capped = await call(api, "list_records", record_type="Condition", limit=1)
    assert (capped["count"], capped["truncated"]) == (1, True)


async def test_list_records_empty(api: HttpFhirClient) -> None:
    listed = await call(api, "list_records", record_type="Goal")
    assert listed == {"record_type": "Goal", "count": 0, "records": [], "truncated": False}


async def test_list_observations_filters(api: HttpFhirClient, fake: FakeElation) -> None:
    labs = await call(api, "list_observations", category="laboratory")
    assert [(r["id"], r["value"]) for r in labs["records"]] == [("o3", "Negative")]
    weight = await call(api, "list_observations", code="29463-7", since="2025-01-01")
    assert [r["value"] for r in weight["records"]] == ["72.5 kg"]
    assert fake.requests[-1].url.params["date"] == "ge2025-01-01"
    everything = await call(api, "list_observations")
    assert everything["count"] == 3


async def test_get_record(api: HttpFhirClient) -> None:
    record = await call(api, "get_record", record_type="Condition", record_id="c1")
    assert record["resource"]["code"]["text"] == "Seasonal allergic rhinitis"


@pytest.mark.parametrize(
    ("arguments", "match"),
    [
        ({"record_type": "Binary", "record_id": "b"}, "read_document"),
        ({"record_type": "Condition", "record_id": "missing"}, "has no Condition/missing"),
    ],
)
async def test_get_record_errors(
    api: HttpFhirClient, arguments: dict[str, str], match: str
) -> None:
    with pytest.raises(ToolError, match=match):
        await build_server(api).call_tool("get_record", arguments)


async def test_read_inline_text_document(api: HttpFhirClient) -> None:
    document = await call(api, "read_document", document_id="d-inline")
    assert document["text"] == "Patient doing well."
    assert (document["title"], document["truncated"]) == ("Visit note", False)


async def test_read_html_document_from_binary(api: HttpFhirClient) -> None:
    document = await call(api, "read_document", document_id="d-html", max_chars=100)
    assert document["text"] == "Hello & welcome"
    assert document["content_type"] == "text/html"


async def test_long_text_is_cut(api: HttpFhirClient, fake: FakeElation) -> None:
    fake.records["Binary"][0]["data"] = "QUJD" * 100  # "ABC" * 100
    fake.records["Binary"][0]["contentType"] = "text/plain; charset=utf-8"
    document = await call(api, "read_document", document_id="d-html", max_chars=100)
    assert (len(document["text"]), document["truncated"]) == (100, True)


async def test_pdf_is_described_not_read(api: HttpFhirClient) -> None:
    document = await call(api, "read_document", document_id="d-pdf")
    assert document["text"] is None
    assert document["size_bytes"] == len(b"%PDF-1.7 fake")
    assert "application/pdf" in document["note"]
    assert document["title"] == "Scanned letter"


async def test_document_without_content(api: HttpFhirClient) -> None:
    document = await call(api, "read_document", document_id="d-empty")
    assert document["note"] == "This document has no content attached."


async def test_document_elsewhere_is_refused(api: HttpFhirClient) -> None:
    with pytest.raises(ToolError, match="another server"):
        await build_server(api).call_tool("read_document", {"document_id": "d-elsewhere"})


async def test_not_signed_in_reaches_the_model(http: httpx.AsyncClient, tmp_path: Path) -> None:
    session = SmartSession(
        http, fhir_base_url=BASE_URL, client_id=CLIENT_ID, store=FileTokenStore(tmp_path / "x")
    )
    with pytest.raises(ToolError, match="elation-patient-mcp login"):
        await build_server(HttpFhirClient(http, session)).call_tool("connection_status", {})
