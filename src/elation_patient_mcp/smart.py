"""SMART on FHIR patient standalone launch: discovery, PKCE and token exchange.

The flow follows the HL7 SMART App Launch framework as Elation documents it:
a public client (no secret) proves possession with PKCE ``S256``, asks for
``launch/patient`` so the patient picks their own record, and asks for
``offline_access`` to get a refresh token.
"""

import base64
import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from elation_patient_mcp.errors import ApiError, AuthError, ConfigError, ConnectivityError

type JsonObject = dict[str, Any]

DEFAULT_SCOPES: tuple[str, ...] = (
    "openid",
    "fhirUser",
    "launch/patient",
    "offline_access",
    "patient/*.read",
)

# Elation's access tokens last about an hour; refresh a minute early so a
# request never leaves with a token that expires on the way.
EXPIRY_SKEW = timedelta(seconds=60)
DEFAULT_LIFETIME = timedelta(hours=1)


class SmartConfiguration(BaseModel):
    """The endpoints a FHIR server publishes at ``.well-known/smart-configuration``.

    Attributes:
        authorization_endpoint: Where the browser signs in.
        token_endpoint: Where codes and refresh tokens become access tokens.
        revocation_endpoint: Where tokens can be revoked, if the server offers it.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: str | None = None


class TokenSet(BaseModel):
    """The tokens from one sign-in, and the patient they are for.

    ``SecretStr`` keeps the token values out of ``repr`` and logs.

    Attributes:
        access_token: Bearer token for FHIR requests.
        refresh_token: Token that gets a new access token, if granted.
        expires_at: When the access token stops working.
        patient: FHIR id of the patient chosen at sign-in.
        scope: Space-separated scopes the server granted.
    """

    model_config = ConfigDict(frozen=True)

    access_token: SecretStr
    refresh_token: SecretStr | None = None
    expires_at: datetime
    patient: str
    scope: str = ""

    def expired(self, now: datetime) -> bool:
        """Say whether the access token is expired or about to be.

        Args:
            now: The current time, timezone-aware.

        Returns:
            True when the token should be refreshed before use.
        """
        return now + EXPIRY_SKEW >= self.expires_at

    def dump(self) -> JsonObject:
        """Return a JSON-ready mapping with the secret values revealed, for the token store.

        Returns:
            The token set as plain values.
        """
        return {
            "access_token": self.access_token.get_secret_value(),
            "refresh_token": (
                self.refresh_token.get_secret_value() if self.refresh_token else None
            ),
            "expires_at": self.expires_at.isoformat(),
            "patient": self.patient,
            "scope": self.scope,
        }


@dataclass(frozen=True, slots=True)
class Pkce:
    """A PKCE verifier and its ``S256`` challenge.

    Attributes:
        verifier: Kept by the client and sent at the token exchange.
        challenge: Sent with the authorization request.
    """

    verifier: str
    challenge: str

    @classmethod
    def new(cls) -> Pkce:
        """Make a fresh verifier (86 characters, inside RFC 7636's 43-128 range).

        Returns:
            The verifier and its challenge.
        """
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return cls(verifier=verifier, challenge=challenge)


def new_state() -> str:
    """Make an unguessable ``state`` value (256 bits; SMART asks for at least 122).

    Returns:
        A URL-safe random string.
    """
    return secrets.token_urlsafe(32)


def require_https(url: str, what: str) -> str:
    """Refuse a URL that would send tokens in the clear.

    Args:
        url: The URL to check.
        what: What the URL is, for the message.

    Returns:
        The URL, unchanged.

    Raises:
        ConfigError: The URL is not https.
    """
    if not url.startswith("https://"):
        raise ConfigError(f"The {what} must start with https:// (got {url!r}).")
    return url


async def discover(http: httpx.AsyncClient, fhir_base_url: str) -> SmartConfiguration:
    """Read the server's SMART configuration.

    Args:
        http: The HTTP client.
        fhir_base_url: The FHIR base URL, without a trailing slash.

    Returns:
        The endpoints to use.

    Raises:
        ConnectivityError: The server could not be reached.
        ApiError: The server answered with an error.
        ConfigError: The answer is not a usable SMART configuration.
    """
    url = f"{fhir_base_url}/.well-known/smart-configuration"
    try:
        response = await http.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise ConnectivityError(
            f"Could not reach {fhir_base_url}: {exc.__class__.__name__}. "
            "Check the address and your network connection."
        ) from exc
    if response.is_error:
        raise ApiError(
            response.status_code,
            f"{fhir_base_url} answered HTTP {response.status_code} for its SMART configuration.",
        )
    try:
        config = SmartConfiguration.model_validate_json(response.content)
    except ValidationError as exc:
        raise ConfigError(
            f"{fhir_base_url} does not publish a usable SMART configuration."
        ) from exc
    require_https(config.authorization_endpoint, "authorization endpoint")
    require_https(config.token_endpoint, "token endpoint")
    return config


def authorization_url(
    config: SmartConfiguration,
    *,
    client_id: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    state: str,
    pkce: Pkce,
    audience: str,
) -> str:
    """Build the URL the browser opens to sign in.

    Args:
        config: The server's endpoints.
        client_id: The registered client id.
        redirect_uri: Where the server sends the browser back.
        scopes: The scopes to ask for.
        state: The anti-forgery value to check on return.
        pkce: The PKCE pair; only the challenge is sent.
        audience: The FHIR base URL the token is for (``aud``).

    Returns:
        The full authorization URL.
    """
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(scopes),
            "state": state,
            "aud": audience,
            "code_challenge": pkce.challenge,
            "code_challenge_method": "S256",
        }
    )
    separator = "&" if "?" in config.authorization_endpoint else "?"
    return f"{config.authorization_endpoint}{separator}{query}"


def _token_set(body: Mapping[str, Any], now: datetime, previous: TokenSet | None) -> TokenSet:
    """Turn a token response into a ``TokenSet``, keeping what a refresh may omit.

    Args:
        body: The decoded token response.
        now: The current time, for the expiry.
        previous: The tokens being refreshed, if any.

    Returns:
        The new tokens.

    Raises:
        AuthError: The response lacks an access token or a patient.
    """
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise AuthError("The sign-in server returned no access token. Run login again.")
    refresh = body.get("refresh_token")
    lifetime = body.get("expires_in")
    patient = body.get("patient")
    scope = body.get("scope")
    if not isinstance(patient, str) or not patient:
        if previous is None:
            raise AuthError(
                "The sign-in server returned no patient. "
                "The login must ask for the launch/patient scope."
            )
        patient = previous.patient
    if isinstance(refresh, str) and refresh:
        refresh_secret: SecretStr | None = SecretStr(refresh)
    else:
        refresh_secret = previous.refresh_token if previous else None
    expires_in = (
        timedelta(seconds=lifetime) if isinstance(lifetime, int | float) else DEFAULT_LIFETIME
    )
    return TokenSet(
        access_token=SecretStr(access),
        refresh_token=refresh_secret,
        expires_at=now + expires_in,
        patient=patient,
        scope=scope if isinstance(scope, str) else (previous.scope if previous else ""),
    )


async def _post_token(
    http: httpx.AsyncClient, config: SmartConfiguration, form: Mapping[str, str]
) -> JsonObject:
    """POST a form to the token endpoint.

    Args:
        http: The HTTP client.
        config: The server's endpoints.
        form: The form fields.

    Returns:
        The decoded token response.

    Raises:
        ConnectivityError: The token endpoint could not be reached.
        AuthError: The server refused the grant.
        ApiError: The server failed in another way.
    """
    try:
        response = await http.post(
            config.token_endpoint, data=dict(form), headers={"Accept": "application/json"}
        )
    except httpx.HTTPError as exc:
        raise ConnectivityError(
            f"Could not reach the sign-in server: {exc.__class__.__name__}."
        ) from exc
    if response.status_code in {400, 401}:
        raise AuthError(
            "The sign-in server refused the request (it may have expired or been revoked). "
            "Run `elation-patient-mcp login` again."
        )
    if response.is_error:
        raise ApiError(
            response.status_code,
            f"The sign-in server answered HTTP {response.status_code}.",
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise ApiError(response.status_code, "The sign-in server's answer was not JSON.") from exc
    if not isinstance(body, dict):
        raise ApiError(response.status_code, "The sign-in server's answer was not an object.")
    return body


async def exchange_code(
    http: httpx.AsyncClient,
    config: SmartConfiguration,
    *,
    client_id: str,
    code: str,
    redirect_uri: str,
    pkce: Pkce,
    now: datetime,
) -> TokenSet:
    """Exchange an authorization code for tokens.

    Args:
        http: The HTTP client.
        config: The server's endpoints.
        client_id: The registered client id.
        code: The code from the redirect.
        redirect_uri: The same redirect URI used to sign in.
        pkce: The PKCE pair used to sign in.
        now: The current time.

    Returns:
        The tokens.
    """
    body = await _post_token(
        http,
        config,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": pkce.verifier,
        },
    )
    return _token_set(body, now, None)


async def refresh_tokens(
    http: httpx.AsyncClient,
    config: SmartConfiguration,
    *,
    client_id: str,
    tokens: TokenSet,
    now: datetime,
) -> TokenSet:
    """Get a new access token with the refresh token.

    Args:
        http: The HTTP client.
        config: The server's endpoints.
        client_id: The registered client id.
        tokens: The current tokens.
        now: The current time.

    Returns:
        The new tokens; a rotated refresh token replaces the old one.

    Raises:
        AuthError: There is no refresh token.
    """
    if tokens.refresh_token is None:
        raise AuthError(
            "The sign-in has expired and has no refresh token. Run `elation-patient-mcp login`."
        )
    body = await _post_token(
        http,
        config,
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens.refresh_token.get_secret_value(),
            "client_id": client_id,
        },
    )
    return _token_set(body, now, tokens)
