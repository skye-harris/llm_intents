"""Tests for the Parallel web search tool."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from custom_components.llm_intents.const import (
    CONF_KEENABLE_NUM_RESULTS,
    CONF_PARALLEL_MAX_CHARS_PER_RESULT,
    CONF_PARALLEL_NUM_RESULTS,
    CONF_PROVIDER_API_KEYS,
    CONF_SEARCH_PROVIDER,
    CONF_SEARCH_PROVIDER_BRAVE,
    CONF_SEARCH_PROVIDER_PARALLEL,
)
from custom_components.llm_intents.keenable_search import KeenableSearchTool
from custom_components.llm_intents.llm_functions import SearchAPI
from custom_components.llm_intents.parallel_search import (
    ParallelSearchTool,
    build_search_request,
)

from .utils import mock_session

MODULE = "custom_components.llm_intents.parallel_search"
MANIFEST = (
    Path(__file__).parent.parent / "custom_components" / "llm_intents" / "manifest.json"
)
SESSION_ID = "test-session-1"

SEARCH_PAYLOAD = {
    "search_id": "search_1",
    "session_id": "session_1",
    "results": [
        {
            "url": "https://www.home-assistant.io/docs/assist",
            "title": "Assist",
            "publish_date": None,
            "excerpts": [
                "Assist is the <b>voice assistant</b>\n\nbuilt into Home Assistant.",
                "It can run fully on your own hardware.",
            ],
        },
        {
            "url": "https://example.com/other",
            "title": "Other",
            "excerpts": ["Another page."],
        },
        {
            "url": "https://community.home-assistant.io/t/1",
            "title": "Community",
            "excerpts": ["A forum thread."],
        },
    ],
}


def expected_user_agent() -> str:
    """Build the expected User-Agent from the manifest, independently of the tool."""
    version = json.loads(MANIFEST.read_text())["version"]
    return (
        f"HomeAssistant-llm_intents/{version} "
        "(https://github.com/skye-harris/llm_intents) HomeAssistant/"
    )


class FakeMcpServer:
    """A local Streamable HTTP MCP server that records every request."""

    def __init__(self) -> None:
        """Set the default behaviour."""
        self.requests: list[dict[str, Any]] = []
        self.release = asyncio.Event()
        self.call_seen = asyncio.Event()
        self.json_mode = False
        self.issue_session = True
        self.keep_open = True
        self.call_statuses: list[tuple[int, dict]] = []
        self.call_message: dict | None = None
        self.call_raw: bytes | None = None
        self.call_delay = False
        self.payload: dict = SEARCH_PAYLOAD
        self.url = ""

    def rpc(self, method: str) -> list[dict[str, Any]]:
        """Return the recorded requests for one JSON-RPC method."""
        return [r for r in self.requests if r["rpc"] == method]

    async def handle(self, request: web.Request) -> web.StreamResponse:
        """Answer one request."""
        body = await request.json() if request.method == "POST" else None
        self.requests.append(
            {
                "method": request.method,
                "rpc": body.get("method") if body else None,
                "headers": dict(request.headers),
                "body": body,
            }
        )
        if request.method == "DELETE":
            return web.Response(status=200)
        if "id" not in body:
            return web.Response(status=202)

        headers = {"Mcp-Session-Id": SESSION_ID} if self.issue_session else {}
        if body["method"] == "initialize":
            message = {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake", "version": "1"},
                },
            }
            return await self._reply(request, message, headers)

        self.call_seen.set()
        if self.call_statuses:
            status, extra = self.call_statuses.pop(0)
            if status in (302, 307):
                extra = {"Location": self.url.replace("/mcp", "/elsewhere")}
            return web.Response(status=status, headers=extra, text="private detail")
        if self.call_delay:
            await self.release.wait()
        if self.call_raw is not None:
            return await self._stream(request, [self.call_raw], headers)
        message = self.call_message or {
            "jsonrpc": "2.0",
            "id": body["id"],
            "result": {
                "content": [{"type": "text", "text": json.dumps(self.payload)}],
                "isError": False,
            },
        }
        message["id"] = body["id"]
        return await self._reply(request, message, headers)

    async def _reply(
        self, request: web.Request, message: dict, headers: dict
    ) -> web.StreamResponse:
        if self.json_mode:
            return web.json_response(message, headers=headers)
        notice = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
        event = f"event: message\r\ndata: {json.dumps(message)}\r\n\r\n".encode()
        half = len(event) // 2
        chunks = [
            f"data: {json.dumps(notice)}\n\n".encode(),
            event[:half],
            event[half:],
        ]
        return await self._stream(request, chunks, headers)

    async def _stream(
        self, request: web.Request, chunks: list[bytes], headers: dict
    ) -> web.StreamResponse:
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", **headers}
        )
        await response.prepare(request)
        for chunk in chunks:
            await response.write(chunk)
            await asyncio.sleep(0.01)
        if self.keep_open:
            await self.release.wait()
        return response

    async def handle_elsewhere(self, request: web.Request) -> web.Response:
        """Record any request that followed a redirect."""
        self.requests.append({"method": request.method, "rpc": "redirected"})
        return web.Response(status=200)


@pytest.fixture
async def mcp_server(socket_enabled: None) -> AsyncIterator[FakeMcpServer]:
    """Run the fake MCP server and point the tool at it."""
    fake = FakeMcpServer()
    app = web.Application()
    app.router.add_route("*", "/mcp", fake.handle)
    app.router.add_route("*", "/elsewhere", fake.handle_elsewhere)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url("/mcp"))
    with patch(f"{MODULE}.PARALLEL_MCP_URL", fake.url):
        yield fake
    fake.release.set()
    await server.close()


@pytest.fixture
def tool(enable_custom_integrations: None, hass: HomeAssistant) -> ParallelSearchTool:
    """Create a ParallelSearchTool with the default settings."""
    return ParallelSearchTool({CONF_SEARCH_PROVIDER: "Parallel"}, hass)


def assert_identified_without_auth(fake: FakeMcpServer) -> None:
    """Every request carries the project User-Agent and no credentials."""
    assert fake.requests
    agents = {r["headers"]["User-Agent"] for r in fake.requests}
    assert len(agents) == 1
    assert agents.pop().startswith(expected_user_agent())
    for request in fake.requests:
        assert "Authorization" not in request["headers"]
        assert "Cookie" not in request["headers"]


async def test_search_through_async_call(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """A search runs the handshake, returns sources, and closes the session."""
    result = await asyncio.wait_for(
        tool.async_call(
            hass,
            llm.ToolInput(
                tool_name="search_web",
                tool_args={"query": "what is home assistant assist"},
            ),
            None,
        ),
        timeout=5,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not result.error
    results = result.data["results"]
    assert [r["url"] for r in results] == [
        "https://www.home-assistant.io/docs/assist",
        "https://example.com/other",
        "https://community.home-assistant.io/t/1",
    ]
    assert results[0]["title"] == "Assist"
    assert results[0]["content"] == (
        "Assist is the voice assistant built into Home Assistant.\n"
        "It can run fully on your own hardware."
    )

    assert [(r["method"], r["rpc"]) for r in mcp_server.requests] == [
        ("POST", "initialize"),
        ("POST", "notifications/initialized"),
        ("POST", "tools/call"),
        ("DELETE", None),
    ]
    assert_identified_without_auth(mcp_server)
    for request in mcp_server.requests[1:]:
        assert request["headers"]["Mcp-Session-Id"] == SESSION_ID
        assert request["headers"]["MCP-Protocol-Version"] == "2025-06-18"

    call = mcp_server.rpc("tools/call")[0]["body"]["params"]
    assert call["name"] == "web_search"
    assert call["arguments"] == {
        "objective": "what is home assistant assist",
        "search_queries": ["what is home assistant assist", "home assistant assist"],
    }


async def test_json_response_without_session(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """Plain JSON replies work, and no DELETE is sent without a session."""
    mcp_server.json_mode = True
    mcp_server.issue_session = False

    results = await tool.async_search("solar eclipse")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(results) == 3
    assert [r["method"] for r in mcp_server.requests] == ["POST", "POST", "POST"]
    assert "Mcp-Session-Id" not in mcp_server.requests[2]["headers"]
    assert_identified_without_auth(mcp_server)


async def test_settings_cap_results_and_characters(
    hass: HomeAssistant, enable_custom_integrations: None, mcp_server: FakeMcpServer
) -> None:
    """The number of results and the per-result character cap are honoured."""
    tool = ParallelSearchTool(
        {CONF_PARALLEL_NUM_RESULTS: 1, CONF_PARALLEL_MAX_CHARS_PER_RESULT: 10}, hass
    )
    results = await tool.async_search("home assistant voice")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(results) == 1
    assert results[0]["content"] == "Assist is…"


async def test_site_filter_is_enforced_locally(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """Results outside a site: domain are dropped, even if Parallel returns them."""
    results = await tool.async_search("assist voice setup site:home-assistant.io/docs")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [r["url"] for r in results] == [
        "https://www.home-assistant.io/docs/assist",
        "https://community.home-assistant.io/t/1",
    ]
    arguments = mcp_server.rpc("tools/call")[0]["body"]["params"]["arguments"]
    assert arguments["search_queries"] == ["site:home-assistant.io assist voice setup"]


async def test_retries_a_short_rate_limit(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """A 429 with a short Retry-After is retried once with the same headers."""
    mcp_server.call_statuses = [(429, {"Retry-After": "0"})]

    results = await tool.async_search("home assistant voice")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(results) == 3
    assert len(mcp_server.rpc("tools/call")) == 2
    assert_identified_without_auth(mcp_server)


@pytest.mark.parametrize(
    ("statuses", "error"),
    [
        ([(429, {"Retry-After": "30"})], "rate limited by Parallel"),
        ([(429, {}), (429, {})], "rate limited by Parallel"),
        ([(500, {})], "HTTP 500 error from Parallel"),
        ([(307, {})], "HTTP 307 error from Parallel"),
    ],
)
async def test_http_errors(
    hass: HomeAssistant,
    tool: ParallelSearchTool,
    mcp_server: FakeMcpServer,
    statuses: list,
    error: str,
) -> None:
    """HTTP errors raise without the body, redirects are not followed, and the session is closed."""
    mcp_server.call_statuses = statuses

    with pytest.raises(RuntimeError, match=error) as err:
        await tool.async_search("home assistant voice")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "private detail" not in str(err.value)
    assert "redirected" not in [r["rpc"] for r in mcp_server.requests]
    assert mcp_server.requests[-1]["method"] == "DELETE"
    assert_identified_without_auth(mcp_server)


@pytest.mark.parametrize(
    ("message", "raw", "error"),
    [
        (
            {"jsonrpc": "2.0", "error": {"code": -32602, "message": "bad input"}},
            None,
            "Parallel web search failed: bad input",
        ),
        (
            {
                "jsonrpc": "2.0",
                "result": {
                    "content": [{"type": "text", "text": "quota exceeded"}],
                    "isError": True,
                },
            },
            None,
            "Parallel web search failed: quota exceeded",
        ),
        (None, b"data: {not json\n\n", "malformed event"),
        (None, b": keep-alive\n\n", None),
    ],
)
async def test_rpc_and_malformed_errors(
    hass: HomeAssistant,
    tool: ParallelSearchTool,
    mcp_server: FakeMcpServer,
    message: dict | None,
    raw: bytes | None,
    error: str | None,
) -> None:
    """JSON-RPC errors, tool errors and malformed events fail cleanly."""
    mcp_server.call_message = message
    mcp_server.call_raw = raw
    if raw == b": keep-alive\n\n":
        # A stream that never answers is bounded by the overall deadline.
        error = "timed out"
        patcher = patch(f"{MODULE}.SEARCH_TIMEOUT", 0.3)
    else:
        patcher = patch(f"{MODULE}.SEARCH_TIMEOUT", 5)

    with patcher, pytest.raises(RuntimeError, match=error):
        await tool.async_search("home assistant voice")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mcp_server.requests[-1]["method"] == "DELETE"


async def test_slow_search_times_out_and_closes(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """A slow search hits the single deadline and still closes the session."""
    mcp_server.call_delay = True

    with (
        patch(f"{MODULE}.SEARCH_TIMEOUT", 0.3),
        pytest.raises(RuntimeError, match=r"timed out after 0\.3 seconds"),
    ):
        await tool.async_search("home assistant voice")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mcp_server.requests[-1]["method"] == "DELETE"
    assert_identified_without_auth(mcp_server)


async def test_response_size_is_bounded(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """An oversized reply is rejected rather than read in full."""
    with (
        patch(f"{MODULE}.MAX_RESPONSE_BYTES", 600),
        pytest.raises(RuntimeError, match="more data than expected"),
    ):
        await tool.async_search("home assistant voice")
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_cancellation_still_closes_the_session(
    hass: HomeAssistant, tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """Cancelling a search mid-flight still ends the MCP session."""
    mcp_server.call_delay = True
    task = hass.async_create_task(tool.async_search("home assistant voice"))
    await asyncio.wait_for(mcp_server.call_seen.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mcp_server.requests[-1]["method"] == "DELETE"


async def test_query_without_words_is_not_sent(
    tool: ParallelSearchTool, mcp_server: FakeMcpServer
) -> None:
    """Punctuation-only input fails locally without contacting Parallel."""
    with pytest.raises(ValueError, match="needs a query"):
        await tool.async_search("?!")
    assert mcp_server.requests == []


@pytest.mark.parametrize(
    ("query", "objective", "search_queries", "domains"),
    [
        (
            "Tokyo",
            "Find reliable information about Tokyo.",
            ["Tokyo overview explained", "Tokyo key facts"],
            [],
        ),
        (
            "solar eclipse?!",
            "Find reliable information about solar eclipse.",
            ["solar eclipse overview explained", "solar eclipse key facts"],
            [],
        ),
        (
            "site:home-assistant.io",
            "Find useful pages from home-assistant.io.",
            ["site:home-assistant.io overview guide information"],
            ["home-assistant.io"],
        ),
        (
            "... ? site:home-assistant.io",
            "Find useful pages from home-assistant.io.",
            ["site:home-assistant.io overview guide information"],
            ["home-assistant.io"],
        ),
        (
            "When is the next full moon?",
            "When is the next full moon?",
            ["When is the next full moon", "next full moon"],
            [],
        ),
        (
            (
                'What changed in the "2026.12" Home Assistant release for voice '
                "satellites and wake words site:https://www.home-assistant.io/blog/ "
                "site:github.com"
            ),
            (
                "What changed in the 2026.12 Home Assistant release for voice "
                "satellites and wake words. Only use results from "
                "home-assistant.io, github.com."
            ),
            [
                "site:home-assistant.io changed 2026.12 Home Assistant release",
                "site:github.com voice satellites wake words",
            ],
            ["home-assistant.io", "github.com"],
        ),
    ],
)
def test_build_search_request(
    query: str, objective: str, search_queries: list, domains: list
) -> None:
    """Queries become one objective and 1-3 focused searches of 3-6 words."""
    assert build_search_request(query) == (objective, search_queries, domains)
    for search_query in search_queries:
        assert 3 <= len(search_query.split()) <= 6
        assert '"' not in search_query


@pytest.mark.parametrize("query", ["  ", "?", "... !!", '" "', "site:", "?? site:nope"])
def test_build_search_request_rejects_query_without_words(query: str) -> None:
    """A query with nothing to search for is an error rather than a request."""
    with pytest.raises(ValueError, match="needs a query"):
        build_search_request(query)


@pytest.mark.parametrize(
    "query", ["Tokyo", "solar eclipse", "site:home-assistant.io", "weather?"]
)
def test_build_search_request_adds_no_time_intent(query: str) -> None:
    """Short queries are padded with neutral words, never news or dates."""
    objective, search_queries, _ = build_search_request(query)
    sent = " ".join([objective, *search_queries]).lower()
    for word in ("latest", "news", "recent", "current", "today", "update"):
        assert word not in sent


async def test_parallel_is_only_offered_when_selected(hass: HomeAssistant) -> None:
    """Only the Parallel provider setting registers the Parallel tool."""
    selected = SearchAPI(
        hass, {CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_PARALLEL}, "Search"
    )
    assert [type(t) for t in selected.get_enabled_tools()] == [ParallelSearchTool]

    for config in ({}, {CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_BRAVE}):
        api = SearchAPI(hass, config, "Search")
        assert not any(
            isinstance(t, ParallelSearchTool) for t in api.get_enabled_tools()
        )


async def test_other_providers_do_not_contact_parallel(
    hass: HomeAssistant, mcp_server: FakeMcpServer
) -> None:
    """A search through another provider sends nothing to Parallel."""
    tool = KeenableSearchTool(
        {CONF_KEENABLE_NUM_RESULTS: 5, CONF_PROVIDER_API_KEYS: {}}, hass
    )
    session = mock_session(status=200, data={"results": []})
    with patch(
        "custom_components.llm_intents.keenable_search.async_get_clientsession",
        return_value=session,
    ):
        await tool.async_search("test query")

    assert mcp_server.requests == []
