"""Exception types raised on purpose by this package.

Each error carries a plain-language message that is safe to show to the agent
and the user. Messages never contain tokens or other secrets.
"""


class ElationPatientMcpError(Exception):
    """Base class for every error this package raises on purpose."""


class ConfigError(ElationPatientMcpError):
    """The configuration is missing or invalid."""


class ConnectivityError(ElationPatientMcpError):
    """The service could not be reached (network, DNS, TLS trust, timeout)."""


class AuthError(ElationPatientMcpError):
    """There is no usable sign-in: never signed in, expired, or refused."""


class ApiError(ElationPatientMcpError):
    """The service answered with an unexpected status or body.

    Attributes:
        status: HTTP status code of the response.
    """

    def __init__(self, status: int, message: str) -> None:
        """Create the error.

        Args:
            status: HTTP status code of the response.
            message: Plain-language description of what went wrong.
        """
        super().__init__(message)
        self.status = status
