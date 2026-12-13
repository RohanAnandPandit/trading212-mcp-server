"""Server factory and CLI. Importing never opens an account client."""

import logging
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Any

from mcp.server import MCPServer
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, InputRequiredResult
from mcp.types import Tool as MCPTool
from pydantic import AnyUrl, ValidationError

from . import __version__, prompts, resources, tools
from .cache import META_KEY, observations
from .client import Trading212Client
from .settings import Settings


def _is_read_tool(tool: MCPTool) -> bool:
    return tool.annotations is not None and tool.annotations.read_only_hint is True


class TradingServer(MCPServer[Trading212Client]):
    """Apply local tool permissions and attach per-call freshness metadata."""

    read_only = False

    async def list_tools(self) -> list[MCPTool]:
        registered = await super().list_tools()
        if self.read_only:
            return [tool for tool in registered if _is_read_tool(tool)]
        return registered

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Trading212Client, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        # The SDK drops undeclared arguments before calling the handler.
        for tool in await super().list_tools():
            if tool.name != name:
                continue
            if self.read_only and not _is_read_tool(tool):
                raise ToolError("Mutations are disabled in read-only mode.")
            if tool.annotations and tool.annotations.read_only_hint is False:
                if arguments.keys() - tool.input_schema.get("properties", {}).keys():
                    raise ToolError("Unexpected arguments for this write tool.")
            break
        events: list[dict[str, object]] = []
        token = observations.set(events)
        try:
            result = await super().call_tool(name, arguments, context)
            if isinstance(result, CallToolResult) and events:
                result.meta = {**(result.meta or {}), META_KEY: events}
            return result
        finally:
            observations.reset(token)

    async def read_resource(
        self,
        uri: AnyUrl | str,
        context: Context[Trading212Client, Any] | None = None,
    ) -> Iterable[ReadResourceContents] | InputRequiredResult:
        events: list[dict[str, object]] = []
        token = observations.set(events)
        try:
            result = await super().read_resource(uri, context)
            if isinstance(result, InputRequiredResult):
                return result
            contents = list(result)
            for item in contents:
                item.meta = {**(item.meta or {}), META_KEY: events}
            return contents
        finally:
            observations.reset(token)


def create_server(
    settings: Settings | None = None,
    client_factory: Callable[[Settings], Trading212Client] = Trading212Client,
) -> TradingServer:
    active: Trading212Client | None = None
    active_lifespans = 0

    def current_client() -> Trading212Client:
        if active is None:
            raise RuntimeError("Server lifespan is not running")
        return active

    @asynccontextmanager
    async def lifespan(
        _server: MCPServer[Trading212Client],
    ) -> AsyncIterator[Trading212Client]:
        nonlocal active, active_lifespans
        # SSE opens a lifespan per connection. Keep the shared client alive until
        # the last connection exits; streamable HTTP uses one application lifespan.
        if active is None:
            config = settings if settings is not None else Settings.from_env()
            active = client_factory(config)
            server.read_only = config.read_only
        client = active
        active_lifespans += 1
        try:
            yield client
        finally:
            active_lifespans -= 1
            if active_lifespans == 0:
                active = None
                client.close()

    server = TradingServer("Trading212", version=__version__, lifespan=lifespan)
    if settings is not None:
        server.read_only = settings.read_only
    tools.register(server, current_client)
    resources.register(server, current_client)
    prompts.register(server, current_client)
    return server


def main() -> None:
    logging.basicConfig(
        level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    for name in ("httpx", "httpcore", "hishel"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        settings = Settings.from_env()
    except ValidationError:
        raise SystemExit(
            "Invalid configuration. Check API credentials, ENVIRONMENT, TRANSPORT, "
            "TRADING212_READ_ONLY, TRADING212_HOST/TRADING212_PORT and cache settings."
        ) from None
    server = create_server(settings)
    if settings.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(
            transport=settings.transport,
            host=settings.host,
            port=settings.port,
            transport_security=http_security(settings.port),
        )


def http_security(port: int) -> TransportSecuritySettings:
    """DNS-rebinding protection that accepts only loopback names on ``port``."""
    hosts = [f"{name}:{port}" for name in ("127.0.0.1", "localhost", "[::1]")]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[f"http://{host}" for host in hosts],
    )
