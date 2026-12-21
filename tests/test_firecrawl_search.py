"""Tests for the Firecrawl web search tool."""

from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.llm_intents.const import (
    CONF_FIRECRAWL_NUM_RESULTS,
    CONF_PROVIDER_API_KEYS,
    PROVIDER_FIRECRAWL,
)
from custom_components.llm_intents.firecrawl_search import FirecrawlSearchTool

from .utils import mock_session


@pytest.fixture
def config() -> dict:
    """Return a default config without a key."""
    return {
        CONF_FIRECRAWL_NUM_RESULTS: 5,
        CONF_PROVIDER_API_KEYS: {},
    }


@pytest.fixture
def tool(config: dict, hass: HomeAssistant) -> FirecrawlSearchTool:
    """Create a FirecrawlSearchTool instance."""
    return FirecrawlSearchTool(config, hass)


@pytest.fixture
def success_response() -> dict:
    """Return a successful Firecrawl response."""
    return {
        "success": True,
        "data": {
            "web": [
                {
                    "title": "Test Result 1",
                    "description": "This is the content for result 1.",
                    "url": "http://example.com/1",
                    "position": 1,
                },
                {
                    "title": "Test Result 2",
                    "description": "This is the content for result 2.",
                    "url": "http://example.com/2",
                },
            ]
        },
    }


async def test_firecrawl_search_without_key(
    tool: FirecrawlSearchTool, success_response: dict
) -> None:
    """Without a key, search posts to /v2/search with no Authorization header."""
    session = mock_session(status=200, data=success_response)
    with patch(
        "custom_components.llm_intents.firecrawl_search.async_get_clientsession",
        return_value=session,
    ):
        result = await tool.async_search("test query")

    assert len(result) == 2
    assert result[0]["title"] == "Test Result 1"
    assert result[0]["content"] == "This is the content for result 1."
    assert result[0]["url"] == "http://example.com/1"
    assert result[1]["content"] == "This is the content for result 2."
    session.post.assert_called_once()
    args, kwargs = session.post.call_args
    assert args[0] == "https://api.firecrawl.dev/v2/search"
    assert "Authorization" not in kwargs["headers"]
    assert kwargs["json"] == {"query": "test query", "limit": 5}
    assert kwargs["allow_redirects"] is False


async def test_firecrawl_search_with_key(
    hass: HomeAssistant, success_response: dict
) -> None:
    """A key is sent as a Bearer token and redirects are not followed."""
    tool = FirecrawlSearchTool(
        {
            CONF_FIRECRAWL_NUM_RESULTS: 3,
            CONF_PROVIDER_API_KEYS: {PROVIDER_FIRECRAWL: "secret"},
        },
        hass,
    )
    session = mock_session(status=200, data=success_response)
    with patch(
        "custom_components.llm_intents.firecrawl_search.async_get_clientsession",
        return_value=session,
    ):
        await tool.async_search("test query")

    args, kwargs = session.post.call_args
    assert args[0] == "https://api.firecrawl.dev/v2/search"
    assert kwargs["headers"]["Authorization"] == "Bearer secret"
    assert kwargs["allow_redirects"] is False
    assert kwargs["json"]["limit"] == 3


async def test_firecrawl_search_http_error(tool: FirecrawlSearchTool) -> None:
    """Non-OK responses raise RuntimeError without the raw body."""
    session = mock_session(status=500, data={"error": "nope"}, text="secret body")
    with (
        patch(
            "custom_components.llm_intents.firecrawl_search.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(RuntimeError, match="HTTP 500"),
    ):
        await tool.async_search("test query")
