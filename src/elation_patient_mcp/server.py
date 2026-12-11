"""Assembles the MCP server."""

from mcp.server.mcpserver import MCPServer

from elation_patient_mcp import __version__
from elation_patient_mcp.fhir import FhirApi
from elation_patient_mcp.tools import register_tools

INSTRUCTIONS = (
    "Read-only access to the user's own medical record at their Elation Health practice. "
    "This is private health information: use it only to answer the user's own questions, "
    "and do not send it anywhere else. Call connection_status first if a tool fails."
)


def build_server(api: FhirApi) -> MCPServer:
    """Create the MCP server with every tool registered.

    Args:
        api: The FHIR server the tools read.

    Returns:
        The server, ready to run.
    """
    server = MCPServer("elation-patient-mcp", instructions=INSTRUCTIONS, version=__version__)
    register_tools(server, api)
    return server
