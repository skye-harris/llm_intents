"""Tests for the Wikipedia tool."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from custom_components.llm_intents.cache import InMemoryCache
from custom_components.llm_intents.const import (
    CONF_WIKIPEDIA_LANGUAGE,
    CONF_WIKIPEDIA_NUM_RESULTS,
    TOOL_DOMAIN_SEARCH,
)
from custom_components.llm_intents.utils import get_default_wikipedia_language
from custom_components.llm_intents.wikipedia import SearchWikipediaTool

from .utils import mock_session

# Answers both the search request and the summary request.
RESPONSE = {
    "query": {"search": [{"title": "Kölner Dom", "snippet": "snippet"}]},
    "extract": "Der Kölner Dom ist eine Kirche.",
}


@pytest.fixture(autouse=True)
def clear_cache() -> Generator[None]:
    """Keep results of one test out of the next, as the cache is class-level."""
    InMemoryCache._store.clear()
    yield
    InMemoryCache._store.clear()


async def search(hass: HomeAssistant, config: dict) -> tuple[llm.ToolResult, AsyncMock]:
    """Run a search and return its result and the session it used."""
    tool = SearchWikipediaTool(
        {CONF_WIKIPEDIA_NUM_RESULTS: 1, **config}, hass, TOOL_DOMAIN_SEARCH
    )
    session = mock_session(status=200, data=RESPONSE)

    with patch(
        "custom_components.llm_intents.wikipedia.async_get_clientsession",
        return_value=session,
    ):
        result = await tool.async_call(
            hass,
            llm.ToolInput(tool_name=tool.name, tool_args={"query": "Kölner Dom"}),
            None,
        )

    return result, session


def requested_urls(session: AsyncMock) -> list[str]:
    """Return the URLs requested through a mock session."""
    return [call.args[0] for call in session.get.call_args_list]


@pytest.mark.parametrize(
    ("language", "subdomain"),
    [("de", "de"), ("en", "en"), ("gsw", "als"), ("nb", "no")],
)
async def test_configured_language_is_searched(
    hass: HomeAssistant, language: str, subdomain: str
) -> None:
    """Test both requests go to the Wikipedia of the configured language."""
    result, session = await search(hass, {CONF_WIKIPEDIA_LANGUAGE: language})

    assert requested_urls(session) == [
        f"https://{subdomain}.wikipedia.org/w/api.php",
        f"https://{subdomain}.wikipedia.org/api/rest_v1/page/summary/K%C3%B6lner%20Dom",
    ]
    assert result.data == {
        "results": [{"title": "Kölner Dom", "summary": RESPONSE["extract"]}]
    }


async def test_missing_option_uses_home_assistant_language(
    hass: HomeAssistant,
) -> None:
    """Test entries saved before the option existed follow Home Assistant."""
    hass.config.language = "de"

    _, session = await search(hass, {})

    assert requested_urls(session)[0] == "https://de.wikipedia.org/w/api.php"


async def test_languages_do_not_share_cached_results(hass: HomeAssistant) -> None:
    """Test a cached result is only reused for the same language."""
    await search(hass, {CONF_WIKIPEDIA_LANGUAGE: "de"})

    _, same_language = await search(hass, {CONF_WIKIPEDIA_LANGUAGE: "de"})
    _, other_language = await search(hass, {CONF_WIKIPEDIA_LANGUAGE: "en"})

    assert requested_urls(same_language) == []
    assert requested_urls(other_language)[0] == "https://en.wikipedia.org/w/api.php"


@pytest.mark.parametrize(
    ("home_assistant_language", "expected"),
    [
        ("de", "de"),
        ("pt-BR", "pt"),
        ("zh-Hans", "zh"),
        ("gsw", "gsw"),
        ("xx", "en"),
        (None, "en"),
    ],
)
async def test_default_language(
    hass: HomeAssistant, home_assistant_language: str | None, expected: str
) -> None:
    """Test the default is derived from the Home Assistant language."""
    hass.config.language = home_assistant_language

    assert get_default_wikipedia_language(hass) == expected
