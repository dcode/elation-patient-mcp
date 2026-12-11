import re
import runpy
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from elation_patient_mcp import __version__, cli
from elation_patient_mcp.cli import (
    PRODUCTION_FHIR_BASE_URL,
    Settings,
    login_async,
    main,
    serve_stdio,
)
from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.tokens import FileTokenStore, default_token_path

from .conftest import BASE_URL, CLIENT_ID, PATIENT_ID, FakeElation, tokens
from .test_login import browser_returning


def run(*args: str) -> int | str | None:
    with pytest.raises(SystemExit) as exit_:
        main(args)
    return exit_.value.code


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("ELATION_CLIENT_ID", "ELATION_FHIR_BASE_URL", "ELATION_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--version") == 0
    assert capsys.readouterr().out.strip() == __version__


def test_settings_defaults(tmp_path: Path) -> None:
    settings = Settings(client_id="c")
    assert settings.base_url() == PRODUCTION_FHIR_BASE_URL
    assert settings.store().path == default_token_path()
    assert Settings(client_id="c", token_file=tmp_path / "t").store().path == tmp_path / "t"


def test_serve_needs_a_client_id() -> None:
    assert run("serve") != 0


@pytest.mark.parametrize("from_env", [False, True])
def test_serve_runs_the_server(monkeypatch: pytest.MonkeyPatch, from_env: bool) -> None:
    served = AsyncMock()
    monkeypatch.setattr(cli, "serve_stdio", served)
    args = ["serve", "--log-level", "debug"]
    if from_env:
        monkeypatch.setenv("ELATION_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("ELATION_FHIR_BASE_URL", BASE_URL)
    else:
        args += ["--client-id", CLIENT_ID, "--fhir-base-url", BASE_URL]
    assert run(*args) == 0
    assert served.await_args is not None
    (settings,) = served.await_args.args
    assert (settings.client_id, settings.fhir_base_url) == (CLIENT_ID, BASE_URL)


def test_serve_refuses_plain_http(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("serve", "--client-id", "c", "--fhir-base-url", "http://x.example/fhir") == 1
    assert "https://" in capsys.readouterr().err


async def test_serve_stdio_closes_the_client(
    monkeypatch: pytest.MonkeyPatch, fake: FakeElation, tmp_path: Path
) -> None:
    monkeypatch.setattr("mcp.server.mcpserver.MCPServer.run_stdio_async", AsyncMock())
    await serve_stdio(Settings(client_id=CLIENT_ID, fhir_base_url=BASE_URL), fake.transport)


async def test_login_async_saves_the_sign_in(fake: FakeElation, tmp_path: Path) -> None:
    settings = Settings(client_id=CLIENT_ID, fhir_base_url=BASE_URL, token_file=tmp_path / "t")
    patient = await login_async(
        settings,
        port=0,
        scopes=("launch/patient",),
        transport=fake.transport,
        show_url=browser_returning(lambda q: {"code": "abc", "state": q["state"]}),
    )
    assert patient == PATIENT_ID
    assert settings.store().load() is not None


async def test_login_async(fake: FakeElation, tmp_path: Path) -> None:
    async def browser(url: str) -> None:
        raise AuthError(f"stopped at {url.split('?')[0]}")

    with pytest.raises(
        AuthError, match=re.escape("stopped at https://fhir.example.test/smart/authorize")
    ):
        await login_async(
            Settings(client_id=CLIENT_ID, fhir_base_url=BASE_URL, token_file=tmp_path / "t"),
            port=0,
            scopes=("openid",),
            transport=fake.transport,
            show_url=browser,
        )


def test_login_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    signed_in = AsyncMock(return_value=PATIENT_ID)
    monkeypatch.setattr(cli, "login_async", signed_in)
    assert (
        run("login", "--client-id", "c", "--port", "9000", "--scope", "openid", "launch/patient")
        == 0
    )
    assert PATIENT_ID in capsys.readouterr().err
    assert signed_in.await_args is not None
    assert signed_in.await_args.kwargs == {"port": 9000, "scopes": ("openid", "launch/patient")}


def test_login_command_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "login_async", AsyncMock(side_effect=AuthError("nope")))
    assert run("login", "--client-id", "c") == 1
    assert "error: nope" in capsys.readouterr().err


async def test_show_in_browser(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened = Mock()
    monkeypatch.setattr(cli.webbrowser, "open", opened)
    await cli._show_in_browser("https://fhir.example.test/smart/authorize?x=1")
    opened.assert_called_once_with("https://fhir.example.test/smart/authorize?x=1")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "authorize?x=1" in captured.err


def test_status_and_logout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = str(tmp_path / "t.json")
    assert run("status", "--token-file", path) == 1
    assert "Not signed in" in capsys.readouterr().err
    FileTokenStore(Path(path)).save(tokens())
    assert run("status", "--token-file", path) == 0
    out = capsys.readouterr().out
    assert PATIENT_ID in out
    assert "Can refresh: yes" in out
    assert "access-1" not in out
    assert run("logout", "--token-file", path) == 0
    assert "Signed out." in capsys.readouterr().err
    assert run("logout", "--token-file", path) == 0
    assert "no saved sign-in" in capsys.readouterr().err


def test_status_without_refresh_or_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "t.json"
    FileTokenStore(path).save(tokens(refresh=False).model_copy(update={"scope": ""}))
    assert run("status", "--token-file", str(path)) == 0
    out = capsys.readouterr().out
    assert "Can refresh: no" in out
    assert "(not reported)" in out


def test_status_with_a_broken_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "t.json"
    path.write_text("{")
    assert run("status", "--token-file", str(path)) == 1
    assert "unreadable" in capsys.readouterr().err


def test_runs_as_a_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["elation_patient_mcp", "--version"])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_module("elation_patient_mcp", run_name="__main__")
    assert exit_.value.code == 0
