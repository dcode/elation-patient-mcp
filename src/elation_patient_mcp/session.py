"""Keeps a valid access token on hand, refreshing and saving it as needed."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import structlog

from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.smart import SmartConfiguration, TokenSet, discover, refresh_tokens
from elation_patient_mcp.tokens import TokenStore

type Clock = Callable[[], datetime]

log = structlog.get_logger(__name__)


def utc_now() -> datetime:
    """Return the current time in UTC.

    Returns:
        A timezone-aware datetime.
    """
    return datetime.now(UTC)


class SmartSession:
    """The signed-in patient's tokens for one FHIR server.

    Attributes:
        fhir_base_url: The FHIR base URL, without a trailing slash.
        client_id: The registered client id.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        fhir_base_url: str,
        client_id: str,
        store: TokenStore,
        clock: Clock = utc_now,
    ) -> None:
        """Create the session; nothing is read until a token is needed.

        Args:
            http: The HTTP client, shared with the FHIR adapter.
            fhir_base_url: The FHIR base URL.
            client_id: The registered client id.
            store: Where the tokens are kept.
            clock: Source of the current time, replaced in tests.
        """
        self.fhir_base_url = fhir_base_url.rstrip("/")
        self.client_id = client_id
        self._http = http
        self._store = store
        self._clock = clock
        self._config: SmartConfiguration | None = None
        self._lock = asyncio.Lock()

    async def tokens(self) -> TokenSet:
        """Return the saved tokens, as they are.

        Returns:
            The tokens.

        Raises:
            AuthError: Nobody has signed in.
        """
        tokens = await asyncio.to_thread(self._store.load)
        if tokens is None:
            raise AuthError(
                "Not signed in to Elation yet. Run `elation-patient-mcp login` in a terminal."
            )
        return tokens

    async def access_token(self) -> str:
        """Return an access token that is good for at least another minute.

        Returns:
            The bearer token.
        """
        async with self._lock:
            tokens = await self.tokens()
            if tokens.expired(self._clock()):
                tokens = await self._refresh(tokens)
            return tokens.access_token.get_secret_value()

    async def force_refresh(self) -> str:
        """Refresh now, after the server rejected the current token.

        Returns:
            The new bearer token.
        """
        async with self._lock:
            tokens = await self._refresh(await self.tokens())
            return tokens.access_token.get_secret_value()

    async def _refresh(self, tokens: TokenSet) -> TokenSet:
        if self._config is None:
            self._config = await discover(self._http, self.fhir_base_url)
        fresh = await refresh_tokens(
            self._http, self._config, client_id=self.client_id, tokens=tokens, now=self._clock()
        )
        await asyncio.to_thread(self._store.save, fresh)
        log.info("token_refreshed", expires_at=fresh.expires_at.isoformat())
        return fresh
