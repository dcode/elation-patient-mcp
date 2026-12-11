import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.login import LoopbackReceiver, run_login
from elation_patient_mcp.tokens import FileTokenStore

from .conftest import BASE_URL, CLIENT_ID, NOW, PATIENT_ID, FakeElation

type Browser = Callable[[str], Awaitable[None]]


async def visit(url: str, method: str = "GET") -> httpx.Response:
    # A real loopback request, as the browser would make; no proxy for 127.0.0.1.
    async with httpx.AsyncClient(trust_env=False) as browser:
        return await browser.request(method, url)


def browser_returning(extra: Callable[[dict[str, str]], dict[str, str]]) -> Browser:
    """Act as the browser: read the sign-in URL, then call the redirect with chosen params."""

    async def show(url: str) -> None:
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        reply = await visit(str(httpx.URL(query["redirect_uri"], params=extra(query))))
        assert reply.status_code == 200
        assert b"close this window" in reply.content

    return show


async def login(http: httpx.AsyncClient, store: FileTokenStore, show: Browser) -> None:
    await run_login(
        http,
        fhir_base_url=BASE_URL + "/",
        client_id=CLIENT_ID,
        scopes=("launch/patient",),
        port=0,
        store=store,
        show_url=show,
        wait_seconds=5,
        clock=lambda: NOW,
    )


async def test_full_sign_in(http: httpx.AsyncClient, tmp_path: Path, fake: FakeElation) -> None:
    store = FileTokenStore(tmp_path / "t.json")
    await login(http, store, browser_returning(lambda q: {"code": "abc", "state": q["state"]}))
    saved = store.load()
    assert saved is not None
    assert (saved.patient, saved.access_token.get_secret_value()) == (PATIENT_ID, "access-2")
    form = parse_qs(fake.requests[-1].content.decode())
    assert form["code"] == ["abc"]
    assert form["redirect_uri"][0].startswith("http://127.0.0.1:")


@pytest.mark.parametrize(
    ("reply", "match"),
    [
        (lambda q: {"error": "access_denied <b>", "state": q["state"]}, r"\(access_denied\)"),
        (lambda q: {"error": "<>", "state": q["state"]}, "no reason given"),
        (lambda q: {"code": "abc", "state": "forged"}, "did not match"),
        (lambda q: {"state": q["state"]}, "no authorization code"),
    ],
)
async def test_bad_replies_are_refused(
    http: httpx.AsyncClient,
    tmp_path: Path,
    reply: Callable[[dict[str, str]], dict[str, str]],
    match: str,
) -> None:
    store = FileTokenStore(tmp_path / "t.json")
    with pytest.raises(AuthError, match=match):
        await login(http, store, browser_returning(reply))
    assert store.load() is None


async def test_receiver_ignores_other_requests_and_times_out() -> None:
    receiver = LoopbackReceiver(0)
    with pytest.raises(RuntimeError, match="start the receiver"):
        _ = receiver.redirect_uri
    async with receiver:
        base = receiver.redirect_uri.removesuffix("/callback")
        assert (await visit(base + "/favicon.ico")).status_code == 404
        reader, writer = await asyncio.open_connection("127.0.0.1", int(base.rsplit(":", 1)[1]))
        writer.write(b"\r\n")
        await writer.drain()
        assert (await reader.read()).startswith(b"HTTP/1.1 404")
        writer.close()
        receiver.read_seconds = 0.05
        reader, writer = await asyncio.open_connection("127.0.0.1", int(base.rsplit(":", 1)[1]))
        assert (await reader.read()).startswith(b"HTTP/1.1 404"), "a silent client is dropped"
        writer.close()
        assert (await visit(base + "/callback", method="POST")).status_code == 404
        with pytest.raises(AuthError, match="timed out"):
            await receiver.wait(0.05)


async def test_only_the_first_reply_counts() -> None:
    async with LoopbackReceiver(0) as receiver:
        await visit(receiver.redirect_uri + "?code=1")
        await visit(receiver.redirect_uri + "?code=2")
        assert await receiver.wait(1) == {"code": "1"}


async def test_exit_without_start_is_harmless() -> None:
    await LoopbackReceiver(0).__aexit__(None, None, None)
