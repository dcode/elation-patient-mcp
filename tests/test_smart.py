import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from elation_patient_mcp.errors import ApiError, AuthError, ConfigError, ConnectivityError
from elation_patient_mcp.smart import (
    DEFAULT_LIFETIME,
    Pkce,
    SmartConfiguration,
    authorization_url,
    discover,
    exchange_code,
    new_state,
    refresh_tokens,
    require_https,
)

from .conftest import (
    AUTHORIZE_URL,
    BASE_URL,
    CLIENT_ID,
    NOW,
    PATIENT_ID,
    TOKEN_URL,
    FakeElation,
    tokens,
)

CONFIG = SmartConfiguration(authorization_endpoint=AUTHORIZE_URL, token_endpoint=TOKEN_URL)


def test_pkce_challenge_is_s256_of_the_verifier() -> None:
    pkce = Pkce.new()
    assert 43 <= len(pkce.verifier) <= 128
    digest = hashlib.sha256(pkce.verifier.encode()).digest()
    assert pkce.challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert Pkce.new().verifier != pkce.verifier


def test_state_has_enough_entropy() -> None:
    assert len(new_state()) >= 40
    assert new_state() != new_state()


def test_require_https() -> None:
    assert require_https("https://a.example", "x") == "https://a.example"
    with pytest.raises(ConfigError, match="must start with https"):
        require_https("http://a.example", "FHIR base URL")


async def test_discover(http: httpx.AsyncClient) -> None:
    config = await discover(http, BASE_URL)
    assert config.token_endpoint == TOKEN_URL
    assert config.revocation_endpoint is None


@pytest.mark.parametrize(
    ("reply", "error", "match"),
    [
        (httpx.Response(500), ApiError, "HTTP 500"),
        (httpx.Response(200, json={"nope": 1}), ConfigError, "usable SMART"),
        (
            httpx.Response(
                200,
                json={"authorization_endpoint": "http://x.example", "token_endpoint": TOKEN_URL},
            ),
            ConfigError,
            "authorization endpoint",
        ),
    ],
)
async def test_discover_failures(
    http: httpx.AsyncClient,
    fake: FakeElation,
    reply: httpx.Response,
    error: type[Exception],
    match: str,
) -> None:
    fake.overrides["GET", "/fhir/.well-known/smart-configuration"] = reply
    with pytest.raises(error, match=match):
        await discover(http, BASE_URL)


async def test_discover_unreachable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        with pytest.raises(ConnectivityError, match="Could not reach"):
            await discover(http, BASE_URL)


@pytest.mark.parametrize("endpoint", [AUTHORIZE_URL, AUTHORIZE_URL + "?tenant=1"])
def test_authorization_url(endpoint: str) -> None:
    pkce = Pkce.new()
    url = authorization_url(
        SmartConfiguration(authorization_endpoint=endpoint, token_endpoint=TOKEN_URL),
        client_id=CLIENT_ID,
        redirect_uri="http://127.0.0.1:8765/callback",
        scopes=("openid", "launch/patient"),
        state="s",
        pkce=pkce,
        audience=BASE_URL,
    )
    query = parse_qs(urlsplit(url).query)
    assert query["scope"] == ["openid launch/patient"]
    assert query["code_challenge"] == [pkce.challenge]
    assert query["code_challenge_method"] == ["S256"]
    assert query["aud"] == [BASE_URL]
    assert url.count("?") == 1


async def test_exchange_code(http: httpx.AsyncClient, fake: FakeElation) -> None:
    pkce = Pkce.new()
    result = await exchange_code(
        http, CONFIG, client_id=CLIENT_ID, code="c", redirect_uri="r", pkce=pkce, now=NOW
    )
    assert result.patient == PATIENT_ID
    assert result.expires_at == NOW + timedelta(seconds=3600)
    assert result.refresh_token is not None
    form = parse_qs(fake.requests[-1].content.decode())
    assert form["code_verifier"] == [pkce.verifier]
    assert form["grant_type"] == ["authorization_code"]
    assert "access-2" not in repr(result)


async def test_exchange_needs_a_patient(http: httpx.AsyncClient, fake: FakeElation) -> None:
    fake.token_replies.append(httpx.Response(200, json={"access_token": "a"}))
    with pytest.raises(AuthError, match="launch/patient"):
        await exchange_code(
            http, CONFIG, client_id=CLIENT_ID, code="c", redirect_uri="r", pkce=Pkce.new(), now=NOW
        )


async def test_refresh_keeps_what_the_server_omits(
    http: httpx.AsyncClient, fake: FakeElation
) -> None:
    fake.token_replies.append(httpx.Response(200, json={"access_token": "a2"}))
    result = await refresh_tokens(http, CONFIG, client_id=CLIENT_ID, tokens=tokens(), now=NOW)
    assert result.access_token.get_secret_value() == "a2"
    assert result.refresh_token == SecretStr("refresh-1")
    assert result.patient == PATIENT_ID
    assert result.scope == "patient/*.read"
    assert result.expires_at == NOW + DEFAULT_LIFETIME


async def test_refresh_replaces_a_rotated_token(http: httpx.AsyncClient) -> None:
    result = await refresh_tokens(http, CONFIG, client_id=CLIENT_ID, tokens=tokens(), now=NOW)
    assert result.refresh_token == SecretStr("refresh-2")


async def test_refresh_with_no_refresh_token_or_previous_scope(
    http: httpx.AsyncClient, fake: FakeElation
) -> None:
    previous = tokens(refresh=False).model_copy(update={"scope": ""})
    with pytest.raises(AuthError, match="no refresh token"):
        await refresh_tokens(http, CONFIG, client_id=CLIENT_ID, tokens=previous, now=NOW)
    fake.token_replies.append(
        httpx.Response(200, json={"access_token": "a", "patient": "p", "expires_in": 60})
    )
    pkce = Pkce.new()
    result = await exchange_code(
        http, CONFIG, client_id=CLIENT_ID, code="c", redirect_uri="r", pkce=pkce, now=NOW
    )
    assert (result.refresh_token, result.scope) == (None, "")


@pytest.mark.parametrize(
    ("reply", "error", "match"),
    [
        (httpx.Response(400, json={"error": "invalid_grant"}), AuthError, "login"),
        (httpx.Response(401), AuthError, "refused"),
        (httpx.Response(503), ApiError, "HTTP 503"),
        (httpx.Response(200, content=b"not json"), ApiError, "not JSON"),
        (httpx.Response(200, json=[1]), ApiError, "not an object"),
        (httpx.Response(200, json={"access_token": ""}), AuthError, "no access token"),
    ],
)
async def test_token_endpoint_failures(
    http: httpx.AsyncClient,
    fake: FakeElation,
    reply: httpx.Response,
    error: type[Exception],
    match: str,
) -> None:
    fake.token_replies.append(reply)
    with pytest.raises(error, match=match):
        await refresh_tokens(http, CONFIG, client_id=CLIENT_ID, tokens=tokens(), now=NOW)


async def test_token_endpoint_unreachable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        with pytest.raises(ConnectivityError, match="sign-in server"):
            await refresh_tokens(http, CONFIG, client_id=CLIENT_ID, tokens=tokens(), now=NOW)


def test_expiry_has_a_safety_margin() -> None:
    assert not tokens(expires_at=NOW + timedelta(minutes=5)).expired(NOW)
    assert tokens(expires_at=NOW + timedelta(seconds=30)).expired(NOW)


def test_dump_reveals_secrets_for_the_store_only() -> None:
    dumped = tokens().dump()
    assert dumped["access_token"] == "access-1"  # noqa: S105 - synthetic test token
    assert tokens(refresh=False).dump()["refresh_token"] is None
    assert "access-1" not in str(tokens())
