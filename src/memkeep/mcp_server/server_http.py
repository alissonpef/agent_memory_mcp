"""MCP streamable HTTP mounted at ``/mcp`` inside the daemon's FastAPI app (PRD 5.1, 5.8).

The SDK's own DNS-rebinding guard stays on with the exact loopback origins of this port; the
outer ``SecurityMiddleware`` already enforced Host, Origin and the bearer token.
"""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import BaseRoute

from memkeep.mcp_server.tools import Backend, build_server
from memkeep.web.security import allowed_origins

MCP_PATH = "/mcp"


def build_http_mcp(backend: Backend, *, port: int) -> tuple[MCPServer, list[BaseRoute]]:
    """Return the server (its ``session_manager.run()`` must wrap the app lifespan) and the
    routes to add to the host app."""
    server = build_server(backend)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"],
        allowed_origins=sorted(allowed_origins(port)),
    )
    star = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        transport_security=security,
        host="127.0.0.1",
        json_response=True,
    )
    return server, list(star.routes)
