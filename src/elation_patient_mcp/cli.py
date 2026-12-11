"""Command-line entry point: sign in, check the sign-in, and run the MCP server."""

import asyncio
import sys
import webbrowser
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, NoReturn

import httpx
from cyclopts import App, Parameter

from elation_patient_mcp import __version__
from elation_patient_mcp.errors import ElationPatientMcpError
from elation_patient_mcp.fhir import HttpFhirClient
from elation_patient_mcp.login import run_login
from elation_patient_mcp.logs import LogLevel, configure_logging
from elation_patient_mcp.server import build_server
from elation_patient_mcp.session import SmartSession
from elation_patient_mcp.smart import DEFAULT_SCOPES, require_https
from elation_patient_mcp.tokens import FileTokenStore, default_token_path

# From Elation's "FHIR service base URLs" help article.
PRODUCTION_FHIR_BASE_URL = "https://fhir.elationemr.com/fhir"
DEFAULT_PORT = 8765
HTTP_TIMEOUT = 30.0

app = App(
    name="elation-patient-mcp",
    help="Read-only MCP server for your own patient record at an Elation Health practice.",
    version=__version__,
)


@Parameter(name="*")
@dataclass(frozen=True, kw_only=True)
class Settings:
    """Connection settings shared by every command.

    Attributes:
        client_id: The client id Elation issued for this app.
        fhir_base_url: Elation's FHIR base URL (production by default).
        token_file: Where the sign-in is kept.
    """

    client_id: Annotated[str, Parameter(env_var="ELATION_CLIENT_ID")]
    fhir_base_url: Annotated[str, Parameter(env_var="ELATION_FHIR_BASE_URL")] = (
        PRODUCTION_FHIR_BASE_URL
    )
    token_file: Annotated[Path | None, Parameter(env_var="ELATION_TOKEN_FILE")] = None

    def store(self) -> FileTokenStore:
        """Return the token store at the configured or default path.

        Returns:
            The store.
        """
        return FileTokenStore(self.token_file or default_token_path())

    def base_url(self) -> str:
        """Return the FHIR base URL, checked to be https and without a trailing slash.

        Returns:
            The base URL.
        """
        return require_https(self.fhir_base_url, "FHIR base URL").rstrip("/")


def _http(transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT, transport=transport)


async def _show_in_browser(url: str) -> None:
    print("Opening Elation's sign-in page. If no browser opens, visit:", file=sys.stderr)
    print(url, file=sys.stderr)
    await asyncio.to_thread(webbrowser.open, url)


async def login_async(
    settings: Settings,
    *,
    port: int,
    scopes: tuple[str, ...],
    transport: httpx.AsyncBaseTransport | None = None,
    show_url: Callable[[str], Awaitable[None]] = _show_in_browser,
) -> str:
    """Sign in and save the tokens.

    Args:
        settings: Connection settings.
        port: Loopback port of the registered redirect URI.
        scopes: The scopes to ask for.
        transport: Replacement HTTP transport, used by tests.
        show_url: Opens the sign-in page, replaced in tests.

    Returns:
        The signed-in patient's FHIR id.
    """
    async with _http(transport) as http:
        tokens = await run_login(
            http,
            fhir_base_url=settings.base_url(),
            client_id=settings.client_id,
            scopes=scopes,
            port=port,
            store=settings.store(),
            show_url=show_url,
        )
    return tokens.patient


async def serve_stdio(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    """Run the MCP server over stdio until the client disconnects.

    Args:
        settings: Connection settings.
        transport: Replacement HTTP transport, used by tests.
    """
    http = _http(transport)
    session = SmartSession(
        http,
        fhir_base_url=settings.base_url(),
        client_id=settings.client_id,
        store=settings.store(),
    )
    async with HttpFhirClient(http, session) as api:
        await build_server(api).run_stdio_async()


def _fail(exc: ElationPatientMcpError) -> NoReturn:
    print(f"error: {exc}", file=sys.stderr)
    sys.exit(1)


@app.command
def login(
    settings: Settings,
    *,
    port: Annotated[int, Parameter(env_var="ELATION_REDIRECT_PORT")] = DEFAULT_PORT,
    scope: Annotated[tuple[str, ...], Parameter(consume_multiple=True)] = DEFAULT_SCOPES,
) -> None:
    """Sign in to Elation in your browser and save the sign-in for the server.

    The redirect URI registered with Elation must be http://127.0.0.1:<port>/callback.

    Args:
        settings: Connection settings.
        port: Loopback port of the registered redirect URI.
        scope: Scopes to ask for.
    """
    try:
        patient = asyncio.run(login_async(settings, port=port, scopes=scope))
    except ElationPatientMcpError as exc:
        _fail(exc)
    else:
        print(f"Signed in. Patient id: {patient}", file=sys.stderr)


@app.command
def logout(
    *, token_file: Annotated[Path | None, Parameter(env_var="ELATION_TOKEN_FILE")] = None
) -> None:
    """Forget the saved sign-in on this computer.

    Args:
        token_file: Where the sign-in is kept.
    """
    removed = FileTokenStore(token_file or default_token_path()).clear()
    print("Signed out." if removed else "There was no saved sign-in.", file=sys.stderr)


@app.command
def status(
    *, token_file: Annotated[Path | None, Parameter(env_var="ELATION_TOKEN_FILE")] = None
) -> None:
    """Show the saved sign-in (never the tokens themselves).

    Args:
        token_file: Where the sign-in is kept.
    """
    try:
        tokens = FileTokenStore(token_file or default_token_path()).load()
    except ElationPatientMcpError as exc:
        _fail(exc)
    if tokens is None:
        print("Not signed in. Run `elation-patient-mcp login`.", file=sys.stderr)
        sys.exit(1)
    print(f"Patient id: {tokens.patient}")
    print(f"Access token expires: {tokens.expires_at.isoformat()}")
    print(f"Can refresh: {'yes' if tokens.refresh_token else 'no'}")
    print(f"Scopes: {tokens.scope or '(not reported)'}")


@app.command
def serve(settings: Settings, *, log_level: LogLevel = "info") -> None:
    """Run the MCP server over stdio. Agent hosts start this command.

    Args:
        settings: Connection settings.
        log_level: Lowest log level written to stderr.
    """
    configure_logging(log_level)
    try:
        asyncio.run(serve_stdio(settings))
    except ElationPatientMcpError as exc:
        _fail(exc)


def main(argv: Sequence[str] | None = None) -> None:
    """Run the command line and exit with its status.

    Args:
        argv: Arguments without the program name; defaults to ``sys.argv[1:]``.
    """
    app(sys.argv[1:] if argv is None else argv)
