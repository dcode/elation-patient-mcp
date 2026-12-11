import httpx
import pytest

from elation_patient_mcp.errors import ApiError, AuthError, ConnectivityError
from elation_patient_mcp.fhir import HttpFhirClient, check_reference
from elation_patient_mcp.session import SmartSession

from .conftest import BASE_URL, PATIENT_ID, FakeElation


async def test_read(api: HttpFhirClient) -> None:
    patient = await api.read("Patient", PATIENT_ID)
    assert patient["birthDate"] == "1980-01-02"
    assert api.base_url == BASE_URL


@pytest.mark.parametrize(
    ("resource_type", "resource_id", "match"),
    [("Secret", "1", "not a resource type"), ("Patient", "../admin", "not a valid FHIR id")],
)
def test_check_reference(resource_type: str, resource_id: str, match: str) -> None:
    with pytest.raises(ApiError, match=match):
        check_reference(resource_type, resource_id)


async def test_search_is_scoped_to_the_patient(api: HttpFhirClient, fake: FakeElation) -> None:
    found = await api.search("Condition", {}, limit=50)
    assert [r["id"] for r in found] == ["c1", "c2", "c3"]
    sent = fake.requests[-1].url.params
    assert (sent["patient"], sent["_count"]) == (PATIENT_ID, "100")


async def test_search_follows_pages_up_to_the_limit(api: HttpFhirClient, fake: FakeElation) -> None:
    fake.page_size = 1
    assert [r["id"] for r in await api.search("Condition", {}, limit=50)] == ["c1", "c2", "c3"]
    assert [r["id"] for r in await api.search("Condition", {}, limit=2)] == ["c1", "c2"]


async def test_search_stops_at_the_page_cap(
    api: HttpFhirClient, fake: FakeElation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("elation_patient_mcp.fhir.MAX_PAGES", 2)
    fake.page_size = 1
    assert [r["id"] for r in await api.search("Condition", {}, limit=50)] == ["c1", "c2"]


async def test_search_skips_included_resources_and_foreign_next_links(
    api: HttpFhirClient, fake: FakeElation
) -> None:
    fake.overrides["GET", "/fhir/Condition"] = httpx.Response(
        200,
        json={
            "resourceType": "Bundle",
            "entry": [
                {"resource": {"resourceType": "Condition", "id": "c1"}},
                {"resource": {"id": "p"}, "search": {"mode": "include"}},
                {"search": {"mode": "match"}},
            ],
            "link": [
                {"relation": "self", "url": "x"},
                {"relation": "next", "url": "https://elsewhere.example/fhir/Condition?p=2"},
            ],
        },
    )
    assert [r["id"] for r in await api.search("Condition", {}, limit=10)] == ["c1"]
    assert len(fake.requests) == 1


async def test_search_refuses_unknown_types(api: HttpFhirClient) -> None:
    with pytest.raises(ApiError, match="not a resource type"):
        await api.search("Secret", {}, limit=1)


async def test_a_rejected_token_is_refreshed_once(api: HttpFhirClient, fake: FakeElation) -> None:
    fake.valid_tokens = set()  # access-1 is rejected; the refresh issues access-2
    patient = await api.read("Patient", PATIENT_ID)
    assert patient["id"] == PATIENT_ID
    auth = [
        r.headers["authorization"]
        for r in fake.requests
        if r.url.path == f"/fhir/Patient/{PATIENT_ID}"
    ]
    assert auth == ["Bearer access-1", "Bearer access-2"]


@pytest.mark.parametrize(
    ("reply", "error", "match"),
    [
        (httpx.Response(401), AuthError, "login"),
        (httpx.Response(403), ApiError, "scope"),
        (httpx.Response(404), ApiError, "has no"),
        (httpx.Response(502), ApiError, "HTTP 502"),
        (httpx.Response(200, content=b"<html>"), ApiError, "not JSON"),
        (httpx.Response(200, json=[]), ApiError, "not a FHIR resource"),
    ],
)
async def test_read_failures(
    api: HttpFhirClient,
    fake: FakeElation,
    reply: httpx.Response,
    error: type[Exception],
    match: str,
) -> None:
    fake.overrides["GET", f"/fhir/Patient/{PATIENT_ID}"] = reply
    with pytest.raises(error, match=match):
        await api.read("Patient", PATIENT_ID)


async def test_unreachable(session: SmartSession) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with HttpFhirClient(
        httpx.AsyncClient(transport=httpx.MockTransport(refuse)), session
    ) as api:
        with pytest.raises(ConnectivityError, match="Could not reach"):
            await api.read("Patient", PATIENT_ID)


@pytest.mark.parametrize(
    "reference", ["Binary/b-html", f"{BASE_URL}/Binary/b-html", "/Binary/b-html"]
)
async def test_attachment_from_a_binary_resource(api: HttpFhirClient, reference: str) -> None:
    content_type, data = await api.attachment(reference)
    assert content_type == "text/html"
    assert data.startswith(b"<p>Hello")


async def test_attachment_as_raw_bytes(api: HttpFhirClient) -> None:
    assert await api.attachment("Binary/b-pdf") == ("application/pdf", b"%PDF-1.7 fake")


async def test_attachment_json_that_is_not_a_binary(api: HttpFhirClient, fake: FakeElation) -> None:
    fake.overrides["GET", "/fhir/Binary/j"] = httpx.Response(
        200, json={"resourceType": "Other"}, headers={"content-type": "application/json"}
    )
    content_type, data = await api.attachment("Binary/j")
    assert content_type == "application/json"
    assert data == b'{"resourceType":"Other"}'


async def test_binary_without_types_or_data(api: HttpFhirClient, fake: FakeElation) -> None:
    fake.overrides["GET", "/fhir/Binary/e"] = httpx.Response(
        200, json={"resourceType": "Binary"}, headers={"content-type": "application/fhir+json"}
    )
    assert await api.attachment("Binary/e") == ("application/octet-stream", b"")
    fake.overrides["GET", "/fhir/Binary/n"] = httpx.Response(200, content=b"x", headers={})
    content_type, _ = await api.attachment("Binary/n")
    assert content_type == "application/octet-stream"


async def test_attachment_elsewhere_is_refused(api: HttpFhirClient, fake: FakeElation) -> None:
    with pytest.raises(ApiError, match="another server"):
        await api.attachment("https://files.example.org/doc/1")
    assert fake.requests == []
