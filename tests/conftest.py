"""Shared fixtures: a fake Elation FHIR server on httpx.MockTransport, with synthetic data.

No fixture here holds real patient data; every name, id and value is made up.
"""

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
import structlog
from pydantic import SecretStr

from elation_patient_mcp.fhir import HttpFhirClient
from elation_patient_mcp.session import SmartSession
from elation_patient_mcp.smart import TokenSet
from elation_patient_mcp.tokens import FileTokenStore

BASE_URL = "https://fhir.example.test/fhir"
AUTHORIZE_URL = "https://fhir.example.test/smart/authorize"
TOKEN_URL = "https://fhir.example.test/smart/token"  # noqa: S105 - an endpoint URL, not a secret
CLIENT_ID = "test-client"
PATIENT_ID = "pat-1"
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

type Json = dict[str, Any]


def synthetic_records() -> dict[str, list[Json]]:
    """Return a small made-up record for one patient, plus one for another patient."""
    other = {"reference": "Patient/pat-2"}
    me = {"reference": f"Patient/{PATIENT_ID}"}
    return {
        "Patient": [
            {
                "resourceType": "Patient",
                "id": PATIENT_ID,
                "name": [{"use": "official", "given": ["Alex", "Q"], "family": "Example"}],
                "birthDate": "1980-01-02",
                "gender": "unknown",
            }
        ],
        "Condition": [
            {
                "resourceType": "Condition",
                "id": "c1",
                "subject": me,
                "code": {"text": "Seasonal allergic rhinitis"},
                "clinicalStatus": {"coding": [{"code": "active"}]},
                "onsetDateTime": "2019-04-01",
            },
            {
                "resourceType": "Condition",
                "id": "c2",
                "subject": me,
                "code": {"coding": [{"display": "Sprained ankle"}]},
                "clinicalStatus": {"coding": [{"code": "resolved"}]},
                "recordedDate": "2024-08-15",
            },
            {
                "resourceType": "Condition",
                "id": "c3",
                "subject": me,
                "code": {"coding": [{"code": "Z00.00"}]},
            },
            {
                "resourceType": "Condition",
                "id": "c-other",
                "subject": other,
                "code": {"text": "Someone else's problem"},
            },
        ],
        "Observation": [
            {
                "resourceType": "Observation",
                "id": "o1",
                "subject": me,
                "status": "final",
                "category": [{"coding": [{"code": "vital-signs"}]}],
                "code": {"text": "Body weight", "coding": [{"code": "29463-7"}]},
                "effectiveDateTime": "2025-03-04T09:30:00Z",
                "valueQuantity": {"value": 72.5, "unit": "kg"},
            },
            {
                "resourceType": "Observation",
                "id": "o2",
                "subject": me,
                "status": "final",
                "category": [{"coding": [{"code": "vital-signs"}]}],
                "code": {"text": "Blood pressure", "coding": [{"code": "85354-9"}]},
                "effectiveDateTime": "2024-01-10",
                "component": [
                    {"code": {"text": "Systolic"}, "valueQuantity": {"value": 118, "unit": "mmHg"}},
                    {"code": {"text": "Diastolic"}, "valueQuantity": {"value": 76, "unit": "mmHg"}},
                ],
            },
            {
                "resourceType": "Observation",
                "id": "o3",
                "subject": me,
                "status": "final",
                "category": [{"coding": [{"code": "laboratory"}]}],
                "code": {"text": "Test result"},
                "effectiveDateTime": "2025-05-05",
                "valueString": "Negative",
            },
        ],
        "DocumentReference": [
            {
                "resourceType": "DocumentReference",
                "id": "d-inline",
                "subject": me,
                "status": "current",
                "type": {"text": "Visit note"},
                "date": "2025-02-01T15:00:00Z",
                "content": [
                    {
                        "attachment": {
                            "contentType": "text/plain",
                            "data": "UGF0aWVudCBkb2luZyB3ZWxsLg==",
                        }
                    }
                ],
            },
            {
                "resourceType": "DocumentReference",
                "id": "d-html",
                "subject": me,
                "status": "current",
                "date": "2025-01-01",
                "content": [{"attachment": {"url": "Binary/b-html", "title": "Summary"}}],
            },
            {
                "resourceType": "DocumentReference",
                "id": "d-pdf",
                "subject": me,
                "status": "current",
                "description": "Scanned letter",
                "content": [
                    {
                        "attachment": {
                            "contentType": "application/pdf",
                            "url": f"{BASE_URL}/Binary/b-pdf",
                        }
                    }
                ],
            },
            {
                "resourceType": "DocumentReference",
                "id": "d-empty",
                "subject": me,
                "status": "current",
                "content": [{}],
            },
            {
                "resourceType": "DocumentReference",
                "id": "d-elsewhere",
                "subject": me,
                "status": "current",
                "content": [{"attachment": {"url": "https://files.example.org/doc/1"}}],
            },
        ],
        "Binary": [
            {
                "resourceType": "Binary",
                "id": "b-html",
                "contentType": "text/html",
                # "<p>Hello &amp; welcome</p><script>x()</script>"
                "data": "PHA+SGVsbG8gJmFtcDsgd2VsY29tZTwvcD48c2NyaXB0PngoKTwvc2NyaXB0Pg==",
            },
        ],
    }


class FakeElation:
    """In-process stand-in for Elation's SMART and FHIR endpoints."""

    def __init__(self) -> None:
        self.records = synthetic_records()
        self.valid_tokens: set[str] = {"access-1"}
        self.token_replies: list[httpx.Response] = []
        self.overrides: dict[tuple[str, str], httpx.Response] = {}
        self.requests: list[httpx.Request] = []
        self.page_size = 100
        self.issued = 1

    def smart_configuration(self) -> Json:
        return {
            "authorization_endpoint": AUTHORIZE_URL,
            "token_endpoint": TOKEN_URL,
            "capabilities": ["launch-standalone", "client-public"],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if (request.method, path) in self.overrides:
            return self.overrides[request.method, path]
        if path == "/fhir/.well-known/smart-configuration":
            return httpx.Response(200, json=self.smart_configuration())
        if path == "/smart/token":
            return self._token()
        if path == "/fhir/Binary/b-pdf" and self._authorized(request):
            return httpx.Response(
                200, content=b"%PDF-1.7 fake", headers={"content-type": "application/pdf"}
            )
        if path.startswith("/fhir/"):
            if not self._authorized(request):
                return httpx.Response(401)
            return self._fhir(request, path.removeprefix("/fhir/").split("/"))
        return httpx.Response(404)

    def _authorized(self, request: httpx.Request) -> bool:
        header = request.headers.get("authorization", "")
        return header.removeprefix("Bearer ") in self.valid_tokens

    def _token(self) -> httpx.Response:
        if self.token_replies:
            return self.token_replies.pop(0)
        self.issued += 1
        token = f"access-{self.issued}"
        self.valid_tokens.add(token)
        return httpx.Response(
            200,
            json={
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": f"refresh-{self.issued}",
                "scope": "launch/patient patient/*.read offline_access",
                "patient": PATIENT_ID,
            },
        )

    def _fhir(self, request: httpx.Request, parts: list[str]) -> httpx.Response:
        resources = self.records.get(parts[0], [])
        if len(parts) == 2:
            for resource in resources:
                if resource["id"] == parts[1]:
                    return httpx.Response(200, json=resource)
            return httpx.Response(404, json={"resourceType": "OperationOutcome"})
        params = request.url.params
        patient = f"Patient/{params.get('patient')}"
        matches = [r for r in resources if r.get("subject", {}).get("reference") == patient]
        if category := params.get("category"):
            matches = [r for r in matches if r["category"][0]["coding"][0]["code"] == category]
        if code := params.get("code"):
            matches = [
                r
                for r in matches
                if any(c.get("code") == code for c in r["code"].get("coding", []))
            ]
        page = int(params.get("_page", "1"))
        start = (page - 1) * self.page_size
        chunk = matches[start : start + self.page_size]
        bundle: Json = {
            "resourceType": "Bundle",
            "type": "searchset",
            "entry": [{"resource": r, "search": {"mode": "match"}} for r in chunk],
            "link": [{"relation": "self", "url": str(request.url)}],
        }
        if start + self.page_size < len(matches):
            query = urlencode({"patient": params.get("patient"), "_page": page + 1})
            bundle["link"].append({"relation": "next", "url": f"{BASE_URL}/{parts[0]}?{query}"})
        return httpx.Response(200, json=bundle)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


def tokens(
    access: str = "access-1",
    *,
    expires_at: datetime = NOW + timedelta(hours=1),
    refresh: bool = True,
) -> TokenSet:
    return TokenSet(
        access_token=SecretStr(access),
        refresh_token=SecretStr("refresh-1") if refresh else None,
        expires_at=expires_at,
        patient=PATIENT_ID,
        scope="patient/*.read",
    )


@pytest.fixture(autouse=True)
def default_logging() -> None:
    # A test that configures logging binds it to a captured stream; start each test clean.
    structlog.reset_defaults()


@pytest.fixture
def fake() -> FakeElation:
    return FakeElation()


@pytest.fixture
def store(tmp_path: Path) -> FileTokenStore:
    token_store = FileTokenStore(tmp_path / "cfg" / "tokens.json")
    token_store.save(tokens())
    return token_store


@pytest.fixture
def clock() -> Callable[[], datetime]:
    return lambda: NOW


@pytest.fixture
async def http(fake: FakeElation) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=fake.transport) as client:
        yield client


@pytest.fixture
def session(
    http: httpx.AsyncClient, store: FileTokenStore, clock: Callable[[], datetime]
) -> SmartSession:
    return SmartSession(
        http, fhir_base_url=BASE_URL + "/", client_id=CLIENT_ID, store=store, clock=clock
    )


@pytest.fixture
async def api(http: httpx.AsyncClient, session: SmartSession) -> HttpFhirClient:
    return HttpFhirClient(http, session)
