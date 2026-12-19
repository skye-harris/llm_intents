"""Config and options flow tests for the Parallel provider."""

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents.const import (
    CONF_KEENABLE_NUM_RESULTS,
    CONF_PARALLEL_MAX_CHARS_PER_RESULT,
    CONF_PARALLEL_NUM_RESULTS,
    CONF_PROVIDER_API_KEYS,
    CONF_SEARCH_PROVIDER,
    CONF_SEARCH_PROVIDER_KEENABLE,
    CONF_SEARCH_PROVIDER_PARALLEL,
    DOMAIN,
)


async def test_parallel_config_flow_creates_entry(
    recorder_mock: None,
    enable_custom_integrations: None,
    hass: HomeAssistant,
) -> None:
    """Walk the user flow through the Parallel step, which needs no key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_PARALLEL},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "parallel"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY

    data = result["result"].data
    assert data[CONF_SEARCH_PROVIDER] == CONF_SEARCH_PROVIDER_PARALLEL
    assert data[CONF_PARALLEL_NUM_RESULTS] == 3
    assert data[CONF_PARALLEL_MAX_CHARS_PER_RESULT] == 1500


async def test_options_flow_switches_to_parallel(
    recorder_mock: None,
    enable_custom_integrations: None,
    hass: HomeAssistant,
) -> None:
    """Switching an existing entry to Parallel keeps unrelated settings."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_KEENABLE,
            CONF_KEENABLE_NUM_RESULTS: 4,
            CONF_PROVIDER_API_KEYS: {"keenable": "stored"},
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "configure"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_PARALLEL}
    )
    assert result["step_id"] == "parallel"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_PARALLEL_NUM_RESULTS: 5, CONF_PARALLEL_MAX_CHARS_PER_RESULT: 0},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SEARCH_PROVIDER] == CONF_SEARCH_PROVIDER_PARALLEL
    assert entry.options[CONF_PARALLEL_NUM_RESULTS] == 5
    assert entry.options[CONF_PARALLEL_MAX_CHARS_PER_RESULT] == 0
    assert entry.options[CONF_KEENABLE_NUM_RESULTS] == 4
    assert entry.options[CONF_PROVIDER_API_KEYS] == {"keenable": "stored"}
