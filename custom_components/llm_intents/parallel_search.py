"""Parallel web search tool, using Parallel's free keyless MCP server."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import Any

import aiohttp
from homeassistant.helpers.aiohttp_client import (
    SERVER_SOFTWARE,
    async_get_clientsession,
)
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .base_web_search import SearchWebTool
from .const import (
    CONF_PARALLEL_MAX_CHARS_PER_RESULT,
    CONF_PARALLEL_NUM_RESULTS,
    DOMAIN,
    SERVICE_DEFAULTS,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_MCP_URL = "https://mcp.parallel.ai/mcp"
PARALLEL_TOOL_NAME = "web_search"
PROJECT_NAME = "HomeAssistant-llm_intents"
PROJECT_URL = "https://github.com/skye-harris/llm_intents"

MCP_PROTOCOL_VERSION = "2025-06-18"
MCP_SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")

# One deadline for the whole exchange (handshake and search), so a voice
# reply is never left waiting longer than this.
SEARCH_TIMEOUT = 8
SESSION_CLOSE_TIMEOUT = 3
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
# A 429 is retried once, only when Parallel asks for a short wait.
MAX_RETRY_AFTER = 2


def build_user_agent(version: str | None) -> str:
    """Identify this integration, keeping Home Assistant's own tokens."""
    name = f"{PROJECT_NAME}/{version}" if version else PROJECT_NAME
    return f"{name} ({PROJECT_URL}) {SERVER_SOFTWARE}"


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse a Retry-After header as seconds, or None when unusable."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - dt_util.utcnow()).total_seconds()
        except (TypeError, ValueError):
            return None
    return max(seconds, 0.0)


class ParallelMcpClient:
    """Minimal Streamable HTTP MCP client for Parallel's web_search tool."""

    def __init__(self, session: aiohttp.ClientSession, user_agent: str) -> None:
        """Initialise the client."""
        self._session = session
        self._user_agent = user_agent
        self._session_id: str | None = None
        self._protocol_version: str | None = None
        self._next_id = 0
        self._bytes_read = 0

    @property
    def has_session(self) -> bool:
        """Return whether the server issued a session to close."""
        return self._session_id is not None

    def _headers(self, *, has_body: bool = True) -> dict[str, str]:
        headers = {
            "User-Agent": self._user_agent,
            "Accept": "application/json, text/event-stream",
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    async def async_initialize(self, client_version: str | None) -> None:
        """Run the MCP handshake."""
        result = await self._async_request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": DOMAIN, "version": client_version or "unknown"},
            },
        )
        version = result.get("protocolVersion")
        if version not in MCP_SUPPORTED_PROTOCOL_VERSIONS:
            msg = f"Parallel offered an unsupported MCP protocol version: {version}"
            raise RuntimeError(msg)
        self._protocol_version = version
        await self._async_post(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )

    async def async_call_tool(self, name: str, arguments: dict) -> dict:
        """Call a tool and return its structured result."""
        result = await self._async_request(
            "tools/call", {"name": name, "arguments": arguments}
        )
        if result.get("isError"):
            detail = " ".join(
                part.get("text", "")
                for part in result.get("content") or []
                if isinstance(part, dict)
            ).strip()[:200]
            msg = f"Parallel web search failed: {detail or 'no details'}"
            raise RuntimeError(msg)

        # web_search declares an output schema, so its results always arrive as
        # structured content.
        structured = result.get("structuredContent")
        if not structured:
            msg = "Parallel web search returned no readable results"
            raise RuntimeError(msg)
        return structured

    async def async_close(self) -> None:
        """End the MCP session. Best effort: failures are only logged."""
        if not self._session_id:
            return
        try:
            async with (
                asyncio.timeout(SESSION_CLOSE_TIMEOUT),
                self._session.delete(
                    PARALLEL_MCP_URL,
                    headers=self._headers(has_body=False),
                    allow_redirects=False,
                ) as resp,
            ):
                _LOGGER.debug("Parallel MCP session closed with HTTP %s", resp.status)
        except (TimeoutError, aiohttp.ClientError) as err:
            _LOGGER.debug("Could not close the Parallel MCP session: %s", err)
        finally:
            self._session_id = None

    async def _async_request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        message = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": method,
            "params": params,
        }
        response = await self._async_post(message)
        if response is None:
            msg = f"Parallel sent no response to {method}"
            raise RuntimeError(msg)
        if "error" in response:
            error = response.get("error") or {}
            detail = str(error.get("message") or "unknown error")[:200]
            msg = f"Parallel web search failed: {detail}"
            raise RuntimeError(msg)
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    async def _async_post(self, message: dict) -> dict | None:
        """POST one JSON-RPC message and return the matching response, if any."""
        body = json.dumps(message)
        for attempt in (1, 2):
            async with self._session.post(
                PARALLEL_MCP_URL,
                headers=self._headers(),
                data=body,
                allow_redirects=False,
            ) as resp:
                retry_after = None
                if resp.status == HTTPStatus.TOO_MANY_REQUESTS and attempt == 1:
                    retry_after = _retry_after_seconds(resp.headers.get("Retry-After"))
                    if retry_after is not None and retry_after > MAX_RETRY_AFTER:
                        retry_after = None
                if retry_after is None:
                    return await self._async_read_response(resp, message.get("id"))
            await asyncio.sleep(retry_after)
        return None  # pragma: no cover

    async def _async_read_response(
        self, resp: aiohttp.ClientResponse, request_id: int | None
    ) -> dict | None:
        if resp.status == HTTPStatus.TOO_MANY_REQUESTS:
            msg = (
                "Web search was rate limited by Parallel (HTTP 429), try again shortly"
            )
            raise RuntimeError(msg)
        if request_id is None and resp.status in (HTTPStatus.ACCEPTED, HTTPStatus.OK):
            return None
        if resp.status != HTTPStatus.OK:
            msg = f"Web search received a HTTP {resp.status} error from Parallel"
            raise RuntimeError(msg)

        if self._session_id is None and (
            session_id := resp.headers.get("Mcp-Session-Id")
        ):
            self._session_id = session_id

        try:
            async for message in self._async_iter_messages(resp):
                if _is_response_to(message, request_id):
                    return message
        finally:
            # The stream may stay open after the answer, so drop it now rather
            # than waiting for the server to end it.
            resp.close()

        msg = "Parallel sent no response for the request"
        raise RuntimeError(msg)

    async def _async_iter_bytes(
        self, resp: aiohttp.ClientResponse
    ) -> AsyncIterator[bytes]:
        async for chunk in resp.content.iter_any():
            self._bytes_read += len(chunk)
            if self._bytes_read > MAX_RESPONSE_BYTES:
                msg = "Parallel returned more data than expected"
                raise RuntimeError(msg)
            yield chunk

    async def _async_iter_messages(
        self, resp: aiohttp.ClientResponse
    ) -> AsyncIterator[Any]:
        """Yield each JSON-RPC message in the response."""
        # Streamable HTTP lets the server answer with a JSON body or an event
        # stream, and Parallel uses the stream.
        if resp.content_type != "text/event-stream":
            body = b"".join([chunk async for chunk in self._async_iter_bytes(resp)])
            try:
                payload = json.loads(body)
            except ValueError as err:
                msg = "Parallel returned a malformed response"
                raise RuntimeError(msg) from err
            for message in payload if isinstance(payload, list) else [payload]:
                yield message
            return

        async for message in self._async_iter_sse(resp):
            yield message

    async def _async_iter_sse(self, resp: aiohttp.ClientResponse) -> AsyncIterator[Any]:
        """Yield each JSON-RPC message from an event stream as it arrives."""
        buffer = b""
        data_lines: list[str] = []

        def dispatch() -> Any:
            data = "\n".join(data_lines)
            data_lines.clear()
            if not data:
                return None
            try:
                return json.loads(data)
            except ValueError as err:
                msg = "Parallel returned a malformed event"
                raise RuntimeError(msg) from err

        async for chunk in self._async_iter_bytes(resp):
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            for raw_line in lines:
                line = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")
                if not line:
                    if (message := dispatch()) is not None:
                        yield message
                elif line.startswith("data:"):
                    data_lines.append(line[5:].removeprefix(" "))

        if buffer.rstrip(b"\r").startswith(b"data:"):
            data_lines.append(
                buffer.rstrip(b"\r").decode("utf-8")[5:].removeprefix(" ")
            )
        if (message := dispatch()) is not None:
            yield message


def _is_response_to(message: Any, request_id: int | None) -> bool:
    return (
        isinstance(message, dict)
        and message.get("id") == request_id
        and ("result" in message or "error" in message)
    )


class ParallelSearchTool(SearchWebTool):
    """Parallel web search tool, using the free keyless MCP server."""

    async def async_search(self, query: str, **kwargs: Any) -> list:
        """Call the tool."""
        num_results = int(
            self.config.get(
                CONF_PARALLEL_NUM_RESULTS,
                SERVICE_DEFAULTS[CONF_PARALLEL_NUM_RESULTS],
            )
        )
        # An unset cap means the excerpts are passed on in full.
        max_chars = int(self.config.get(CONF_PARALLEL_MAX_CHARS_PER_RESULT) or 0)

        integration = await async_get_integration(self.hass, DOMAIN)
        version = str(integration.version) if integration.version else None
        client = ParallelMcpClient(
            async_get_clientsession(self.hass), build_user_agent(version)
        )
        try:
            async with asyncio.timeout(SEARCH_TIMEOUT):
                await client.async_initialize(version)
                payload = await client.async_call_tool(
                    PARALLEL_TOOL_NAME,
                    {"objective": query, "search_queries": [query]},
                )
        except TimeoutError as err:
            msg = f"Web search timed out after {SEARCH_TIMEOUT} seconds waiting for Parallel"
            raise RuntimeError(msg) from err
        finally:
            if client.has_session:
                self.hass.async_create_background_task(
                    client.async_close(), "llm_intents Parallel MCP session close"
                )

        results = []
        for result in payload.get("results", [])[0:num_results]:
            excerpts = [
                await self.cleanup_text(excerpt)
                for excerpt in result.get("excerpts") or []
            ]
            content = "\n".join(excerpt for excerpt in excerpts if excerpt)
            if max_chars:
                content = content[:max_chars]
            results.append(
                {
                    "title": result.get("title") or "",
                    "content": content,
                    "url": result.get("url"),
                }
            )
        return results
