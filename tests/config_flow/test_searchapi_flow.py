"""Tests for the SearchApi step of the options flow."""

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents.const import (
    CONF_PROVIDER_API_KEYS,
    CONF_SEARCH_PROVIDER,
    CONF_SEARCH_PROVIDER_SEARCHAPI,
    CONF_SEARCHAPI_API_KEY,
    CONF_SEARCHAPI_COUNTRY_CODE,
    CONF_SEARCHAPI_NUM_RESULTS,
    DOMAIN,
    PROVIDER_SEARCHAPI,
)
from custom_components.llm_intents.llm_functions import SearchAPI
from custom_components.llm_intents.searchapi_search import SearchApiSearchTool


async def submit_searchapi_step(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict
) -> None:
    """Select SearchApi in the options flow and submit its step."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for step_input in (
        {"next_step_id": "configure"},
        {CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_SEARCHAPI},
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], step_input
        )
    assert result["step_id"] == "searchapi"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] == "create_entry"


async def test_searchapi_options_flow(
    recorder_mock: None, enable_custom_integrations: None, hass: HomeAssistant
) -> None:
    """The settings are stored, select the tool, and the country can be cleared."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={})
    entry.add_to_hass(hass)
    settings = {CONF_SEARCHAPI_API_KEY: "key", CONF_SEARCHAPI_NUM_RESULTS: 3}

    await submit_searchapi_step(
        hass, entry, {**settings, CONF_SEARCHAPI_COUNTRY_CODE: "DE"}
    )

    assert entry.options[CONF_PROVIDER_API_KEYS][PROVIDER_SEARCHAPI] == "key"
    assert CONF_SEARCHAPI_API_KEY not in entry.options
    assert entry.options[CONF_SEARCHAPI_NUM_RESULTS] == 3
    assert entry.options[CONF_SEARCHAPI_COUNTRY_CODE] == "DE"
    enabled = [
        tool
        for condition, tool in SearchAPI._TOOLS_CONF_MAP
        if callable(condition) and condition(entry.options)
    ]
    assert enabled == [SearchApiSearchTool]

    await submit_searchapi_step(hass, entry, settings)

    assert entry.options[CONF_SEARCHAPI_COUNTRY_CODE] is None
