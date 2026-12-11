"""The seam between the MCP tools and the FHIR server.

Tools depend only on the ``FhirApi`` protocol. ``HttpFhirClient`` is the real
adapter: it adds the bearer token, scopes every search to the signed-in
patient, follows paging links only on the same server, and turns HTTP
failures into this package's errors.
"""

import base64
import re
from collections.abc import Mapping
from typing import Any, Protocol, Self

import httpx
import structlog

from elation_patient_mcp.errors import ApiError, AuthError, ConnectivityError
from elation_patient_mcp.session import SmartSession

type JsonObject = dict[str, Any]

log = structlog.get_logger(__name__)

FHIR_JSON = "application/fhir+json"

# FHIR R4 id syntax; checking it keeps a tool argument from becoming a path.
_ID = re.compile(r"[A-Za-z0-9\-.]{1,64}")

# Resource types Elation's certified API serves (its ONC (g)(10) article).
READABLE_TYPES: frozenset[str] = frozenset(
    {
        "AllergyIntolerance",
        "Binary",
        "CarePlan",
        "CareTeam",
        "Condition",
        "Device",
        "DiagnosticReport",
        "DocumentReference",
        "Encounter",
        "Goal",
        "Immunization",
        "Location",
        "Medication",
        "MedicationRequest",
        "Observation",
        "Patient",
        "Practitioner",
        "PractitionerRole",
        "Procedure",
        "Provenance",
        "QuestionnaireResponse",
        "RelatedPerson",
        "ServiceRequest",
    }
)

# Page size and page cap: enough for a personal record, bounded for safety.
PAGE_SIZE = 100
MAX_PAGES = 20


class FhirApi(Protocol):
    """What a tool may ask of the FHIR server."""

    base_url: str

    async def patient_id(self) -> str:
        """Return the signed-in patient's FHIR id."""
        ...

    async def read(self, resource_type: str, resource_id: str) -> JsonObject:
        """Read one resource by type and id."""
        ...

    async def search(
        self, resource_type: str, params: Mapping[str, str], *, limit: int
    ) -> list[JsonObject]:
        """Search the signed-in patient's resources of one type."""
        ...

    async def attachment(self, reference: str) -> tuple[str, bytes]:
        """Fetch the content an attachment URL points to."""
        ...

    async def aclose(self) -> None:
        """Release the connection."""
        ...


def check_reference(resource_type: str, resource_id: str) -> str:
    """Validate a type and id and join them into a relative path.

    Args:
        resource_type: The FHIR resource type.
        resource_id: The resource id.

    Returns:
        ``Type/id``.

    Raises:
        ApiError: The type is not served or the id is malformed.
    """
    if resource_type not in READABLE_TYPES:
        raise ApiError(400, f"{resource_type!r} is not a resource type this server offers.")
    if not _ID.fullmatch(resource_id):
        raise ApiError(400, f"{resource_id!r} is not a valid FHIR id.")
    return f"{resource_type}/{resource_id}"


class HttpFhirClient:
    """``FhirApi`` over HTTP with the signed-in patient's token."""

    def __init__(self, http: httpx.AsyncClient, session: SmartSession) -> None:
        """Create the adapter.

        Args:
            http: The HTTP client; this adapter closes it.
            session: Supplies access tokens.
        """
        self.base_url = session.fhir_base_url
        self._http = http
        self._session = session

    async def __aenter__(self) -> Self:
        """Enter the context; the client is already open."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Close the client on leaving the context."""
        await self.aclose()

    async def aclose(self) -> None:
        """Release the connection."""
        await self._http.aclose()

    async def patient_id(self) -> str:
        """Return the signed-in patient's FHIR id.

        Returns:
            The id chosen at sign-in.
        """
        return (await self._session.tokens()).patient

    def _local(self, url: str) -> str | None:
        """Return ``url`` as a path under the base URL, or None if it is elsewhere."""
        prefix = self.base_url + "/"
        if url.startswith(prefix):
            return url.removeprefix(prefix)
        if "://" in url:
            return None
        return url.lstrip("/")

    async def _get(
        self, path: str, params: Mapping[str, str] | None = None, *, accept: str = FHIR_JSON
    ) -> httpx.Response:
        """GET a path under the base URL, refreshing the token once on HTTP 401.

        Args:
            path: Path relative to the base URL.
            params: Query parameters.
            accept: The ``Accept`` header.

        Returns:
            The successful response.

        Raises:
            ConnectivityError: The server could not be reached.
            AuthError: The server still refuses the token after a refresh.
            ApiError: The server answered with another error.
        """
        url = f"{self.base_url}/{path}"
        response = await self._send(url, params, accept, await self._session.access_token())
        if response.status_code == 401:
            response = await self._send(url, params, accept, await self._session.force_refresh())
        # Log the resource path only; queries can name the patient.
        log.debug("fhir_response", path=path.split("?")[0], status=response.status_code)
        if response.status_code == 401:
            raise AuthError("Elation refused the sign-in. Run `elation-patient-mcp login` again.")
        if response.status_code == 403:
            raise ApiError(
                403, f"Elation did not allow reading {path}; the sign-in may lack that scope."
            )
        if response.status_code == 404:
            raise ApiError(404, f"Elation has no {path} for this patient.")
        if response.is_error:
            raise ApiError(response.status_code, f"Elation answered HTTP {response.status_code}.")
        return response

    async def _send(
        self, url: str, params: Mapping[str, str] | None, accept: str, token: str
    ) -> httpx.Response:
        try:
            return await self._http.get(
                url,
                # None, not {}: an empty mapping would drop a next link's own query.
                params=dict(params) if params else None,
                headers={"Authorization": f"Bearer {token}", "Accept": accept},
            )
        except httpx.HTTPError as exc:
            raise ConnectivityError(
                f"Could not reach {self.base_url}: {exc.__class__.__name__}. "
                "Check your network connection."
            ) from exc

    @staticmethod
    def _json(response: httpx.Response) -> JsonObject:
        try:
            body = response.json()
        except ValueError as exc:
            raise ApiError(response.status_code, "Elation's answer was not JSON.") from exc
        if not isinstance(body, dict):
            raise ApiError(response.status_code, "Elation's answer was not a FHIR resource.")
        return body

    async def read(self, resource_type: str, resource_id: str) -> JsonObject:
        """Read one resource by type and id.

        Args:
            resource_type: The FHIR resource type.
            resource_id: The resource id.

        Returns:
            The resource.
        """
        return self._json(await self._get(check_reference(resource_type, resource_id)))

    async def search(
        self, resource_type: str, params: Mapping[str, str], *, limit: int
    ) -> list[JsonObject]:
        """Search the signed-in patient's resources of one type, across pages.

        Args:
            resource_type: The FHIR resource type.
            params: Search parameters besides the patient.
            limit: The most resources to return.

        Returns:
            The matching resources (``include`` entries left out).

        Raises:
            ApiError: The type is not served.
        """
        if resource_type not in READABLE_TYPES:
            raise ApiError(400, f"{resource_type!r} is not a resource type this server offers.")
        query = {**params, "patient": await self.patient_id(), "_count": str(PAGE_SIZE)}
        path: str | None = resource_type
        found: list[JsonObject] = []
        for _ in range(MAX_PAGES):
            if path is None or len(found) >= limit:
                break
            bundle = self._json(await self._get(path, query))
            for entry in bundle.get("entry") or []:
                resource = entry.get("resource")
                mode = (entry.get("search") or {}).get("mode", "match")
                if isinstance(resource, dict) and mode == "match":
                    found.append(resource)
            path, query = self._next_page(bundle), {}
        return found[:limit]

    def _next_page(self, bundle: JsonObject) -> str | None:
        """Return the bundle's next-page path, if it is on this server."""
        for link in bundle.get("link") or []:
            if link.get("relation") == "next" and isinstance(link.get("url"), str):
                local = self._local(link["url"])
                if local is None:
                    # Never send the patient's token to another host.
                    log.warning("next_link_elsewhere_ignored")
                return local
        return None

    async def attachment(self, reference: str) -> tuple[str, bytes]:
        """Fetch the content an attachment URL points to, on this server only.

        Args:
            reference: An absolute URL under the base URL, or a relative path.

        Returns:
            The content type and the bytes.

        Raises:
            ApiError: The URL is on another server.
        """
        path = self._local(reference)
        if path is None:
            raise ApiError(
                400, "That document is stored on another server, which this tool won't contact."
            )
        response = await self._get(path, accept=f"{FHIR_JSON}, */*;q=0.5")
        content_type = response.headers.get("content-type", "application/octet-stream")
        if content_type.split(";")[0].strip() in {FHIR_JSON, "application/json"}:
            body = self._json(response)
            if body.get("resourceType") == "Binary":
                data = body.get("data") or ""
                return str(body.get("contentType") or "application/octet-stream"), (
                    base64.b64decode(data)
                )
        return content_type, response.content
