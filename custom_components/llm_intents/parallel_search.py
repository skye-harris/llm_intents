"""Parallel web search tool, using Parallel's free keyless MCP server."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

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

MIN_QUERY_WORDS = 3
MAX_QUERY_WORDS = 6
MAX_SEARCH_QUERIES = 3
MAX_OBJECTIVE_CHARS = 1000

_SITE_RE = re.compile(r"(?<!\S)site:(\S*)", re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$"
)
_WORD_STRIP_RE = re.compile(r"^[^\w]+|[^\w+#%]+$")
_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "please",
        "should",
        "tell",
        "than",
        "that",
        "the",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


def _site_domain(value: str) -> str | None:
    """Return the bare domain of a site: filter, or None when it is not one."""
    value = value.strip("\"'").lower()
    if "://" in value:
        value = value.split("://", 1)[1]
    host = re.split(r"[/?#:]", value, maxsplit=1)[0].rstrip(".")
    host = host.removeprefix("www.")
    return host if _DOMAIN_RE.match(host) else None


def _clean_words(words: list[str]) -> list[str]:
    """Strip surrounding punctuation from each word."""
    cleaned = [_WORD_STRIP_RE.sub("", word) for word in words]
    return [word for word in cleaned if word]


def _keywords(words: list[str]) -> list[str]:
    """Strip punctuation and filler words, keeping the searchable terms."""
    cleaned = _clean_words(words)
    keywords = [word for word in cleaned if word.lower() not in _STOPWORDS]
    return keywords or cleaned


def build_search_request(query: str) -> tuple[str, list[str], list[str]]:
    """
    Turn the LLM's query into Parallel's objective and search_queries.

    Returns the objective, 1-3 keyword queries of 3-6 words each, and any
    site: domains, which the caller also enforces on the results.
    """
    domains: list[str] = []
    for match in _SITE_RE.finditer(query):
        domain = _site_domain(match.group(1))
        if domain and domain not in domains:
            domains.append(domain)

    text = " ".join(_SITE_RE.sub(" ", query).replace('"', " ").split())
    words = _clean_words(text.split())
    if not words and not domains:
        msg = "Web search needs a query with words to search for"
        raise ValueError(msg)

    keywords = _keywords(words)
    site_prefix = [f"site:{domain}" for domain in domains]
    per_query = MAX_QUERY_WORDS - (1 if domains else 0)

    # Padding words stay neutral, so a bare topic is not turned into a
    # request for news or recent pages the user never asked for.
    if not words:
        objective = f"Find useful pages from {', '.join(domains)}."
        groups = [["overview", "guide", "information"]]
    elif len(keywords) < MIN_QUERY_WORDS:
        topic = " ".join(words)
        objective = f"Find reliable information about {topic}."
        groups = [[*keywords, "overview", "explained"], [*keywords, "key", "facts"]]
    elif len(words) <= per_query:
        objective = text
        groups = [words]
        if keywords != groups[0]:
            groups.append(keywords)
    else:
        objective = text
        groups = [
            keywords[start : start + per_query]
            for start in range(0, len(keywords), per_query)
        ]
        groups = [groups[0]] + [g for g in groups[1:] if len(g) >= MIN_QUERY_WORDS]

    if domains and words:
        if objective[-1] not in ".?!":
            objective += "."
        objective = f"{objective} Only use results from {', '.join(domains)}."

    search_queries: list[str] = []
    for index, group in enumerate(groups[:MAX_SEARCH_QUERIES]):
        prefix = [site_prefix[index % len(site_prefix)]] if site_prefix else []
        search_query = " ".join([*prefix, *group[:per_query]])
        if search_query not in search_queries:
            search_queries.append(search_query)

    return objective[:MAX_OBJECTIVE_CHARS], search_queries, domains


def _host_allowed(url: str | None, domains: list[str]) -> bool:
    """Return whether a result URL is on one of the requested domains."""
    if not domains:
        return True
    host = (urlsplit(url or "").hostname or "").lower()
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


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
        text_parts = [
            part.get("text", "")
            for part in result.get("content") or []
            if isinstance(part, dict) and part.get("type") == "text"
        ]
        if result.get("isError"):
            detail = " ".join(text_parts).strip()[:200] or "no details"
            msg = f"Parallel web search failed: {detail}"
            raise RuntimeError(msg)

        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        for text in text_parts:
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
        msg = "Parallel web search returned no readable results"
        raise RuntimeError(msg)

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
            if resp.content_type == "text/event-stream":
                async for message in self._async_iter_sse(resp):
                    if _is_response_to(message, request_id):
                        return message
                msg = "Parallel closed the stream without a response"
                raise RuntimeError(msg)

            if resp.content_type == "application/json":
                body = b"".join([chunk async for chunk in self._async_iter_bytes(resp)])
                try:
                    payload = json.loads(body)
                except ValueError as err:
                    msg = "Parallel returned a malformed response"
                    raise RuntimeError(msg) from err
                messages = payload if isinstance(payload, list) else [payload]
                for message in messages:
                    if _is_response_to(message, request_id):
                        return message
                msg = "Parallel returned no response for the request"
                raise RuntimeError(msg)

            msg = f"Parallel returned an unexpected content type: {resp.content_type}"
            raise RuntimeError(msg)
        finally:
            # The stream may stay open after the answer, so drop it now rather
            # than waiting for the server to end it.
            resp.close()

    async def _async_iter_bytes(
        self, resp: aiohttp.ClientResponse
    ) -> AsyncIterator[bytes]:
        async for chunk in resp.content.iter_any():
            self._bytes_read += len(chunk)
            if self._bytes_read > MAX_RESPONSE_BYTES:
                msg = "Parallel returned more data than expected"
                raise RuntimeError(msg)
            yield chunk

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
        max_chars = int(
            self.config.get(
                CONF_PARALLEL_MAX_CHARS_PER_RESULT,
                SERVICE_DEFAULTS[CONF_PARALLEL_MAX_CHARS_PER_RESULT],
            )
            or 0
        )
        objective, search_queries, domains = build_search_request(query)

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
                    {"objective": objective, "search_queries": search_queries},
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
        for result in payload.get("results") or []:
            if not isinstance(result, dict) or not _host_allowed(
                result.get("url"), domains
            ):
                continue
            excerpts = [
                await self.cleanup_text(excerpt)
                for excerpt in result.get("excerpts") or []
                if isinstance(excerpt, str)
            ]
            content = "\n".join(excerpt for excerpt in excerpts if excerpt)
            if max_chars and len(content) > max_chars:
                content = content[:max_chars].rstrip() + "…"
            results.append(
                {
                    "title": result.get("title") or "",
                    "content": content,
                    "url": result.get("url"),
                }
            )
            if len(results) >= num_results:
                break
        return results
