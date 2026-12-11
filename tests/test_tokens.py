import stat
from pathlib import Path

import pytest

from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.tokens import FileTokenStore, default_token_path

from .conftest import tokens


def test_missing_file_means_not_signed_in(tmp_path: Path) -> None:
    assert FileTokenStore(tmp_path / "none.json").load() is None


def test_round_trip_is_private(tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path / "a" / "tokens.json")
    store.save(tokens())
    store.save(tokens("access-9"))
    loaded = store.load()
    assert loaded is not None
    assert loaded.access_token.get_secret_value() == "access-9"
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert list(store.path.parent.iterdir()) == [store.path]


@pytest.mark.parametrize("content", ["{not json", '{"patient": "x"}'])
def test_unreadable_file(tmp_path: Path, content: str) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(content)
    with pytest.raises(AuthError, match="unreadable"):
        FileTokenStore(path).load()


def test_clear(tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path / "tokens.json")
    store.save(tokens())
    assert store.clear() is True
    assert store.clear() is False
    assert store.load() is None


def test_default_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert default_token_path() == tmp_path / "elation-patient-mcp" / "tokens.json"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert (
        default_token_path()
        == tmp_path / "home" / ".config" / "elation-patient-mcp" / "tokens.json"
    )
