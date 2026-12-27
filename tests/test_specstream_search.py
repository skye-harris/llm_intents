"""Tests for the SpecStream web search tool."""

from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.llm_intents.const import (
    CONF_PROVIDER_API_KEYS,
    CONF_SPECSTREAM_MAX_HIGHLIGHTS,
    CONF_SPECSTREAM_NUM_RESULTS,
    PROVIDER_SPECSTREAM,
    TOOL_DOMAIN_SEARCH,
)
from custom_components.llm_intents.specstream_search import SpecStreamSearchTool

from .utils import mock_session


@pytest.fixture
def config() -> dict:
    """Return a default config."""
    return {
        CONF_SPECSTREAM_NUM_RESULTS: 5,
        CONF_PROVIDER_API_KEYS: {PROVIDER_SPECSTREAM: "test_api_key"},
    }


@pytest.fixture
def tool(config: dict, hass: HomeAssistant) -> SpecStreamSearchTool:
    """Create a SpecStreamSearchTool instance."""
    return SpecStreamSearchTool(
        config=config, hass=hass, tool_domain=TOOL_DOMAIN_SEARCH
    )


@pytest.fixture
def success_response() -> dict:
    """Return a successful SpecStream response."""
    return {
        "data": {
            "sources": [
                {
                    "title": "Test Result 1",
                    "url": "http://example.com/1",
                    "snippet": "Short snippet 1.",
                    "highlights": ["First <b>passage</b>.", "Second passage."],
                },
                {
                    "title": "Test Result 2",
                    "url": "http://example.com/2",
                    "snippet": "This is the content for result 2.",
                    "highlights": None,
                },
                {
                    "title": "Test Result 3",
                    "url": "http://example.com/3",
                    "snippet": "This is the content for result 3.",
                },
            ],
            "passages": [],
            "answer": None,
        }
    }


async def test_specstream_search_success(
    tool: SpecStreamSearchTool, success_response: dict
) -> None:
    """Search sends a GET with the key and maps highlights, else the snippet."""
    session = mock_session(status=200, data=success_response)
    with patch(
        "custom_components.llm_intents.specstream_search.async_get_clientsession",
        return_value=session,
    ):
        result = await tool.async_search("test query")

    assert result == [
        {
            "title": "Test Result 1",
            "content": "First passage.\n\nSecond passage.",
            "url": "http://example.com/1",
        },
        {
            "title": "Test Result 2",
            "content": "This is the content for result 2.",
            "url": "http://example.com/2",
        },
        {
            "title": "Test Result 3",
            "content": "This is the content for result 3.",
            "url": "http://example.com/3",
        },
    ]
    session.get.assert_called_once()
    args, kwargs = session.get.call_args
    assert args[0] == "https://api.specstream.ai/v1/web-search"
    assert kwargs["headers"]["Authorization"] == "Bearer test_api_key"
    assert kwargs["params"] == {
        "q": "test query",
        "num": "5",
        "speed": "fast",
        "passages": "true",
    }


async def test_specstream_search_limits_results(
    hass: HomeAssistant, success_response: dict
) -> None:
    """The configured number of results is requested and applied."""
    tool = SpecStreamSearchTool(
        {
            CONF_SPECSTREAM_NUM_RESULTS: 2,
            CONF_PROVIDER_API_KEYS: {PROVIDER_SPECSTREAM: "test_api_key"},
        },
        hass,
        tool_domain=TOOL_DOMAIN_SEARCH,
    )
    session = mock_session(status=200, data=success_response)
    with patch(
        "custom_components.llm_intents.specstream_search.async_get_clientsession",
        return_value=session,
    ):
        result = await tool.async_search("test query")

    assert len(result) == 2
    _, kwargs = session.get.call_args
    assert kwargs["params"]["num"] == "2"


async def test_specstream_search_no_results(tool: SpecStreamSearchTool) -> None:
    """A response without sources returns an empty list."""
    session = mock_session(status=200, data={"data": {"sources": []}})
    with patch(
        "custom_components.llm_intents.specstream_search.async_get_clientsession",
        return_value=session,
    ):
        result = await tool.async_search("test query")

    assert result == []


async def test_specstream_search_missing_api_key(hass: HomeAssistant) -> None:
    """A missing key raises before any request is made."""
    tool = SpecStreamSearchTool(
        {CONF_SPECSTREAM_NUM_RESULTS: 5, CONF_PROVIDER_API_KEYS: {}},
        hass,
        tool_domain=TOOL_DOMAIN_SEARCH,
    )
    session = mock_session(status=200, data={})
    with (
        patch(
            "custom_components.llm_intents.specstream_search.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(RuntimeError, match="API key not configured"),
    ):
        await tool.async_search("test query")

    session.get.assert_not_called()


@pytest.mark.parametrize("status", [401, 402, 429, 500])
async def test_specstream_search_http_error(
    tool: SpecStreamSearchTool, status: int
) -> None:
    """Non-OK responses raise RuntimeError without the raw body."""
    session = mock_session(
        status=status,
        data={"error": {"code": "error", "message": "nope", "details": None}},
        text="secret body",
    )
    with (
        patch(
            "custom_components.llm_intents.specstream_search.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(RuntimeError, match=f"HTTP {status}") as err,
    ):
        await tool.async_search("test query")

    assert "secret body" not in str(err.value)


async def test_specstream_search_caps_highlights(hass: HomeAssistant) -> None:
    """Highlights are cleaned individually, separated, and capped to the configured limit."""
    response = {
        "data": {
            "sources": [
                {
                    "title": "Many Highlights",
                    "url": "http://example.com/many",
                    "snippet": "Fallback snippet.",
                    "highlights": [
                        "One <b>bold</b>.",
                        "Two   spaced.",
                        "Three omitted.",
                        "Four omitted.",
                    ],
                }
            ]
        }
    }
    tool = SpecStreamSearchTool(
        {
            CONF_SPECSTREAM_NUM_RESULTS: 5,
            CONF_SPECSTREAM_MAX_HIGHLIGHTS: 2,
            CONF_PROVIDER_API_KEYS: {PROVIDER_SPECSTREAM: "test_api_key"},
        },
        hass,
        tool_domain=TOOL_DOMAIN_SEARCH,
    )
    session = mock_session(status=200, data=response)
    with patch(
        "custom_components.llm_intents.specstream_search.async_get_clientsession",
        return_value=session,
    ):
        result = await tool.async_search("test query")

    assert result == [
        {
            "title": "Many Highlights",
            "content": "One bold.\n\nTwo spaced.",
            "url": "http://example.com/many",
        }
    ]
