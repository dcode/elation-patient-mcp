from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from elation_patient_mcp.errors import AuthError
from elation_patient_mcp.session import SmartSession, utc_now
from elation_patient_mcp.tokens import FileTokenStore

from .conftest import BASE_URL, CLIENT_ID, NOW, FakeElation, tokens


async def test_not_signed_in(http: httpx.AsyncClient, tmp_path: Path) -> None:
    session = SmartSession(
        http, fhir_base_url=BASE_URL, client_id=CLIENT_ID, store=FileTokenStore(tmp_path / "x")
    )
    with pytest.raises(AuthError, match="login"):
        await session.access_token()


async def test_fresh_token_is_used_as_is(session: SmartSession, fake: FakeElation) -> None:
    assert await session.access_token() == "access-1"
    assert fake.requests == []


async def test_expired_token_is_refreshed_and_saved(
    session: SmartSession, store: FileTokenStore, fake: FakeElation
) -> None:
    store.save(tokens(expires_at=NOW - timedelta(minutes=1)))
    assert await session.access_token() == "access-2"
    assert await session.force_refresh() == "access-3"
    saved = store.load()
    assert saved is not None
    assert saved.access_token.get_secret_value() == "access-3"
    discovery = [r for r in fake.requests if r.url.path.endswith("smart-configuration")]
    assert len(discovery) == 1, "the SMART configuration is read once per session"


def test_utc_now_is_aware() -> None:
    assert utc_now().tzinfo is not None
