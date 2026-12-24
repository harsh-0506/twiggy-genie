"""Stateless Streamable HTTP on a single exact Starlette route."""

import logging
import re

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared import session as sdk_session
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Message, Receive, Scope, Send

from app.auth import authenticate
from app.core.config import Settings
from app.mcp_tools import create_server


def safe_sdk_record(record: logging.LogRecord) -> bool:
    # SDK 1.30 logs malformed request bodies via the root logger.
    if record.pathname == sdk_session.__file__ and record.funcName == "_receive_loop":
        record.msg = "MCP session diagnostic (payload withheld)"
        record.args = ()
        record.exc_info = None
        record.exc_text = None
    return True


logging.getLogger().addFilter(safe_sdk_record)
logging.getLogger("mcp.server.lowlevel.server").setLevel(logging.WARNING)


def create_manager(settings: Settings) -> StreamableHTTPSessionManager:
    return StreamableHTTPSessionManager(
        app=create_server(),
        json_response=True,
        stateless=True,
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_hosts,
            allowed_origins=settings.mcp_allowed_origins,
        ),
    )


class MCPRoute:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        state = request.app.state
        headers = request.headers
        # Reject duplicated headers and ambiguous localhost wildcard ports.
        hosts = headers.getlist("host")
        origins = headers.getlist("origin")
        if len(hosts) != 1 or not re.fullmatch(
            r"(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::[0-9]{1,5})?", hosts[0]
        ):
            await JSONResponse({"detail": "Invalid host"}, 421)(scope, receive, send)
            return
        if origins and (
            len(origins) != 1 or origins[0] not in state.settings.mcp_allowed_origins
        ):
            await JSONResponse({"detail": "Invalid origin"}, 403)(scope, receive, send)
            return
        credentials = headers.getlist("authorization")
        scheme, _, raw = (
            credentials[0].partition(" ") if len(credentials) == 1 else ("", "", "")
        )
        async with state.session_factory() as session:
            token = (
                await authenticate(session, raw) if scheme.lower() == "bearer" else None
            )
            if token is None:
                await JSONResponse(
                    {"detail": "Invalid authentication"},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )(scope, receive, send)
                return
            # The SDK passes this request's scope to its tool callback. Keep
            # credentials out of the transport and never cache a principal.
            scope = dict(
                scope,
                headers=[
                    pair
                    for pair in scope["headers"]
                    if pair[0].lower() != b"authorization"
                ],
                state={**scope.get("state", {}), "mcp_identity": (session, token.user)},
            )
            if request.method != "POST":
                await session.close()

            async def private_send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    message["headers"].append((b"cache-control", b"no-store"))
                await send(message)

            await state.mcp_manager.handle_request(scope, receive, private_send)
