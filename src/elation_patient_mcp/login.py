"""Interactive sign-in: open the browser, catch the redirect on loopback, save tokens.

The patient signs in on Elation's own page and picks their record. This
module never sees their password; it only receives the one-time code on
``http://127.0.0.1:<port>/callback`` and exchanges it with the PKCE verifier.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Self
from urllib.parse import parse_qsl, urlsplit

import httpx
import structlog

from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.session import Clock, utc_now
from elation_patient_mcp.smart import (
    Pkce,
    TokenSet,
    authorization_url,
    discover,
    exchange_code,
    new_state,
)
from elation_patient_mcp.tokens import TokenStore

log = structlog.get_logger(__name__)

CALLBACK_PATH = "/callback"
_DONE_PAGE = (
    b"<!doctype html><title>Signed in</title>"
    b"<p>Sign-in received. You can close this window and go back to the terminal.</p>"
)


def _callback_query(request_line: bytes) -> dict[str, str] | None:
    """Return the query of a ``GET /callback`` request line, or None for anything else."""
    parts = request_line.decode("latin-1").split()
    if len(parts) < 2 or parts[0] != "GET":
        return None
    target = urlsplit(parts[1])
    return dict(parse_qsl(target.query)) if target.path == CALLBACK_PATH else None


class LoopbackReceiver:
    """A one-shot HTTP listener on 127.0.0.1 for the OAuth redirect.

    Attributes:
        read_seconds: How long one client may take to send its request.
    """

    read_seconds: float = 10.0

    def __init__(self, port: int) -> None:
        """Create the receiver; ``start`` binds the port.

        Args:
            port: Port to listen on; 0 picks a free one (tests only, since the
                redirect URI must match the registered one exactly).
        """
        self._port = port
        self._server: asyncio.Server | None = None
        self._result: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

    @property
    def redirect_uri(self) -> str:
        """The redirect URI to register and send, once started."""
        if self._server is None:
            raise RuntimeError("start the receiver first")
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}{CALLBACK_PATH}"

    async def __aenter__(self) -> Self:
        """Bind the port."""
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self._port)
        return self

    async def __aexit__(self, *_: object) -> None:
        """Stop listening."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            # A stray or slow client must not hold the listener open.
            async with asyncio.timeout(self.read_seconds):
                request_line = await reader.readline()
                while request_line.strip() and (await reader.readline()).strip():
                    pass
        except TimeoutError:
            request_line = b""
        query = _callback_query(request_line)
        if query is None:
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
        else:
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                + f"Content-Length: {len(_DONE_PAGE)}\r\nConnection: close\r\n\r\n".encode()
                + _DONE_PAGE
            )
            if not self._result.done():
                self._result.set_result(query)
        await writer.drain()
        writer.close()

    async def wait(self, wait_seconds: float) -> dict[str, str]:
        """Wait for the browser to come back.

        Args:
            wait_seconds: Seconds to wait.

        Returns:
            The redirect's query parameters.

        Raises:
            AuthError: Nobody came back in time.
        """
        try:
            async with asyncio.timeout(wait_seconds):
                return await asyncio.shield(self._result)
        except TimeoutError as exc:
            raise AuthError("Sign-in timed out before the browser came back.") from exc


async def run_login(
    http: httpx.AsyncClient,
    *,
    fhir_base_url: str,
    client_id: str,
    scopes: tuple[str, ...],
    port: int,
    store: TokenStore,
    show_url: Callable[[str], Awaitable[None]],
    wait_seconds: float = 300.0,
    clock: Clock = utc_now,
) -> TokenSet:
    """Sign the patient in and save their tokens.

    Args:
        http: The HTTP client.
        fhir_base_url: The FHIR base URL.
        client_id: The registered client id.
        scopes: The scopes to ask for.
        port: Loopback port of the registered redirect URI.
        store: Where to save the tokens.
        show_url: Opens or prints the sign-in URL for the person.
        wait_seconds: Seconds to wait for the browser.
        clock: Source of the current time.

    Returns:
        The saved tokens.

    Raises:
        AuthError: The sign-in was refused, forged or timed out.
    """
    fhir_base_url = fhir_base_url.rstrip("/")
    config = await discover(http, fhir_base_url)
    pkce, state = Pkce.new(), new_state()
    async with LoopbackReceiver(port) as receiver:
        redirect_uri = receiver.redirect_uri
        await show_url(
            authorization_url(
                config,
                client_id=client_id,
                redirect_uri=redirect_uri,
                scopes=scopes,
                state=state,
                pkce=pkce,
                audience=fhir_base_url,
            )
        )
        reply = await receiver.wait(wait_seconds)
    if "error" in reply:
        # Echo only an OAuth error code's characters; the query is not trusted text.
        found = re.match(r"[A-Za-z0-9_]{1,40}", reply["error"])
        reason = found.group() if found else "no reason given"
        raise AuthError(f"Elation refused the sign-in ({reason}).")
    if reply.get("state") != state:
        raise AuthError("The sign-in reply did not match this request, so it was ignored.")
    code = reply.get("code")
    if not code:
        raise AuthError("The sign-in reply had no authorization code.")
    tokens = await exchange_code(
        http,
        config,
        client_id=client_id,
        code=code,
        redirect_uri=redirect_uri,
        pkce=pkce,
        now=clock(),
    )
    await asyncio.to_thread(store.save, tokens)
    log.info("signed_in", expires_at=tokens.expires_at.isoformat())
    return tokens
