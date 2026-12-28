"""Tests for the SearchApi web search tool."""

import asyncio
import json
from collections.abc import Generator
from unittest.mock import Mock, patch

import pytest
from aiohttp import ClientConnectionError
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from custom_components.llm_intents.cache import InMemoryCache
from custom_components.llm_intents.const import (
    CONF_PROVIDER_API_KEYS,
    CONF_SEARCHAPI_COUNTRY_CODE,
    CONF_SEARCHAPI_NUM_RESULTS,
    PROVIDER_SEARCHAPI,
    TOOL_DOMAIN_SEARCH,
)
from custom_components.llm_intents.searchapi_search import SearchApiSearchTool

from .utils import mock_session

API_KEY = "secret-test-key"
IMAGE = "data:image/png;base64,iVBORw0KGgo="
SUCCESS = {"search_metadata": {"status": "Success"}}


@pytest.fixture(autouse=True)
def empty_cache() -> Generator[None]:
    """Start every test without cached results."""
    with patch.object(InMemoryCache, "_store", {}):
        yield


def make_tool(hass: HomeAssistant, **config: object) -> SearchApiSearchTool:
    """Create a SearchApiSearchTool instance."""
    return SearchApiSearchTool(
        {CONF_PROVIDER_API_KEYS: {PROVIDER_SEARCHAPI: API_KEY}, **config},
        hass,
        tool_domain=TOOL_DOMAIN_SEARCH,
    )


def patch_session(session: object) -> object:
    """Make the tool use the given session."""
    return patch(
        "custom_components.llm_intents.searchapi_search.async_get_clientsession",
        return_value=session,
    )


async def call(
    hass: HomeAssistant, tool: SearchApiSearchTool, query: str = "test query"
) -> llm.ToolResult:
    """Call the tool the way Home Assistant does."""
    return await tool.async_call(
        hass, llm.ToolInput(tool_name=tool.name, tool_args={"query": query}), Mock()
    )


async def test_searchapi_only_returns_text_fields(hass: HomeAssistant) -> None:
    """Images and other fields in the response never reach the LLM."""
    session = mock_session(
        status=200,
        data={
            **SUCCESS,
            "organic_results": [
                {
                    "position": 1,
                    "title": "Result 1",
                    "link": "https://example.com/1",
                    "domain": "example.com",
                    "snippet": "First <b>result</b>.",
                    "date": "2 days ago",
                    "favicon": IMAGE,
                    "thumbnail": IMAGE,
                    "sitelinks": {"inline": [{"title": "Nested", "image": IMAGE}]},
                },
                "not a result",
                {"title": "No link"},
                {"link": "https://example.com/2", "domain": "example.com"},
            ],
            "knowledge_graph": {"image": IMAGE},
        },
    )
    with patch_session(session):
        result = await call(hass, make_tool(hass))

    assert not result.error
    assert result.data == {
        "results": [
            {
                "title": "Result 1",
                "content": "First result.",
                "url": "https://example.com/1",
                "date": "2 days ago",
            },
            {
                "title": "https://example.com/2",
                "content": "",
                "url": "https://example.com/2",
            },
        ]
    }
    assert "data:image" not in json.dumps(result.data)


async def test_searchapi_names_the_site_of_redirect_links(hass: HomeAssistant) -> None:
    """A Google redirect link hides the site, so the title shows it if known."""
    link = "https://www.google.com/goto?url=abc"
    session = mock_session(
        status=200,
        data={
            **SUCCESS,
            "organic_results": [
                {"title": "Known", "link": link, "domain": "example.com"},
                {"title": "Unknown", "link": link},
            ],
        },
    )
    with patch_session(session):
        results = await make_tool(hass).async_search("test query")

    assert [result["title"] for result in results] == ["Known (example.com)", "Unknown"]
    assert [result["url"] for result in results] == [link, link]


@pytest.mark.parametrize(
    ("config", "expected_params", "expected_results"),
    [
        ({}, {"engine": "google", "q": "test query"}, 5),
        (
            {CONF_SEARCHAPI_NUM_RESULTS: 2.0, CONF_SEARCHAPI_COUNTRY_CODE: "GB"},
            {"engine": "google", "q": "test query", "gl": "GB"},
            2,
        ),
        (
            {CONF_SEARCHAPI_COUNTRY_CODE: None},
            {"engine": "google", "q": "test query"},
            5,
        ),
    ],
)
async def test_searchapi_applies_settings(
    hass: HomeAssistant,
    config: dict,
    expected_params: dict,
    expected_results: int,
) -> None:
    """The configured key, country and number of results are used."""
    session = mock_session(
        status=200,
        data={
            **SUCCESS,
            "organic_results": [
                {"title": str(i), "link": f"https://example.com/{i}"} for i in range(9)
            ],
        },
    )
    with patch_session(session):
        results = await make_tool(hass, **config).async_search("test query")

    assert len(results) == expected_results
    session.get.assert_called_once()
    args, kwargs = session.get.call_args
    assert args == ("https://www.searchapi.io/api/v1/search",)
    assert kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
    assert kwargs["params"] == expected_params
    assert kwargs["timeout"].total == 8


@pytest.mark.parametrize(
    "data",
    [
        SUCCESS,
        {**SUCCESS, "organic_results": []},
        {**SUCCESS, "error": "Google didn't return any results."},
    ],
)
async def test_searchapi_no_results(hass: HomeAssistant, data: dict) -> None:
    """A successful search without results is not an error."""
    with patch_session(mock_session(status=200, data=data)):
        result = await call(hass, make_tool(hass))

    assert not result.error
    assert result.data == {"results": "No results found"}


@pytest.mark.parametrize(
    ("status", "data", "expected"),
    [
        (401, {"error": "secret body"}, "HTTP 401 error from SearchApi, check the"),
        (429, {"error": "secret body"}, "HTTP 429"),
        (500, {}, "HTTP 500"),
        (200, {**SUCCESS, "error": "secret body"}, "did not succeed"),
        (200, {"search_metadata": {"status": "Error"}}, "did not succeed"),
        (200, {"organic_results": []}, "did not succeed"),
        (200, ["secret body"], "did not succeed"),
        (200, {**SUCCESS, "organic_results": ["secret body"]}, "unexpected format"),
        (200, {**SUCCESS, "organic_results": {"a": "b"}}, "unexpected format"),
    ],
)
async def test_searchapi_failures_are_errors(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    status: int,
    data: object,
    expected: str,
) -> None:
    """A failed search is never reported as an empty one, nor leaks details."""
    with patch_session(mock_session(status=status, data=data)):
        result = await call(hass, make_tool(hass))

    assert result.error
    assert expected in result.data["error"]
    for secret in (API_KEY, "secret body"):
        assert secret not in result.data["error"]
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (TimeoutError(), "did not answer in 8s"),
        (ClientConnectionError(API_KEY), "ClientConnectionError"),
        (ValueError(API_KEY), "not valid JSON"),
    ],
)
async def test_searchapi_request_errors(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    expected: str,
) -> None:
    """Timeouts, network errors and bad replies are reported clearly."""
    with patch_session(Mock(get=Mock(side_effect=exception))):
        result = await call(hass, make_tool(hass))

    assert result.error
    assert expected in result.data["error"]
    assert API_KEY not in result.data["error"]
    assert API_KEY not in caplog.text


@pytest.mark.parametrize(
    ("api_key", "expected"),
    [
        (None, "not configured"),
        ("  ", "not configured"),
        ("bad\nkey", "invalid characters"),
        ("chavé", "invalid characters"),
    ],
)
async def test_searchapi_unusable_api_key(
    hass: HomeAssistant, api_key: str | None, expected: str
) -> None:
    """An unusable key is reported before any request is made."""
    session = mock_session(status=200, data=SUCCESS)
    tool = make_tool(hass, **{CONF_PROVIDER_API_KEYS: {PROVIDER_SEARCHAPI: api_key}})
    with patch_session(session):
        result = await call(hass, tool)

    assert result.error
    assert expected in result.data["error"]
    session.get.assert_not_called()


async def test_searchapi_concurrent_searches(hass: HomeAssistant) -> None:
    """Two searches at the same time do not mix their results."""
    first, second = (
        mock_session(
            status=200,
            data={
                **SUCCESS,
                "organic_results": [
                    {"title": name, "link": f"https://example.com/{name}"}
                ],
            },
        )
        for name in ("first", "second")
    )
    session = Mock(
        get=lambda *args, **kwargs: (
            first if kwargs["params"]["q"] == "first" else second
        ).get(*args, **kwargs)
    )
    tool = make_tool(hass)
    with patch_session(session):
        results = await asyncio.gather(
            call(hass, tool, "first"), call(hass, tool, "second")
        )

    assert [result.data["results"][0]["title"] for result in results] == [
        "first",
        "second",
    ]
