"""Where the sign-in's tokens are kept between runs.

Tokens live in one JSON file that only the owner can read (mode 0600, in a
0700 directory), written atomically so a crash never leaves half a file. The
MCP server refreshes tokens on its own, and a refresh can rotate the refresh
token, so the store must be writable without a person present; that is why
this is a file rather than a desktop keychain prompt.
"""

import json
import os
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.smart import TokenSet

APP_DIR = "elation-patient-mcp"


def default_token_path() -> Path:
    """Return the token file under ``$XDG_CONFIG_HOME`` (or ``~/.config``).

    Returns:
        The path; it may not exist yet.
    """
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_DIR / "tokens.json"


class TokenStore(Protocol):
    """Somewhere to keep one ``TokenSet``."""

    def load(self) -> TokenSet | None:
        """Read the saved tokens.

        Returns:
            The tokens, or None when nobody has signed in.
        """
        ...

    def save(self, tokens: TokenSet) -> None:
        """Replace the saved tokens.

        Args:
            tokens: The tokens to keep.
        """
        ...

    def clear(self) -> bool:
        """Forget the saved tokens.

        Returns:
            True if there were tokens to forget.
        """
        ...


class FileTokenStore:
    """``TokenStore`` in a private JSON file.

    Attributes:
        path: The token file.
    """

    def __init__(self, path: Path) -> None:
        """Create the store.

        Args:
            path: The token file.
        """
        self.path = path

    def load(self) -> TokenSet | None:
        """Read the saved tokens.

        Returns:
            The tokens, or None when the file does not exist.

        Raises:
            AuthError: The file exists but cannot be used.
        """
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return TokenSet.model_validate(json.loads(raw))
        except (ValueError, ValidationError) as exc:
            raise AuthError(
                f"The saved sign-in at {self.path} is unreadable. "
                "Run `elation-patient-mcp login` again."
            ) from exc

    def save(self, tokens: TokenSet) -> None:
        """Write the tokens atomically, readable by the owner only.

        Args:
            tokens: The tokens to keep.
        """
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(tokens.dump(), handle)
        os.replace(temp, self.path)

    def clear(self) -> bool:
        """Delete the token file.

        Returns:
            True if there was a file to delete.
        """
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True
