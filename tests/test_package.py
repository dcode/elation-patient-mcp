import re

import pytest

import elation_patient_mcp
from elation_patient_mcp.errors import ConfigError, ElationPatientMcpError


def test_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", elation_patient_mcp.__version__)


def test_errors_share_one_base() -> None:
    with pytest.raises(ElationPatientMcpError, match="bad setting"):
        raise ConfigError("bad setting")
