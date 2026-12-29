"""Config and options flow tests for the Parallel provider."""

import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents.config_flow import (
    NullableNumberSelector,
    get_parallel_schema,
)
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

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PARALLEL_MAX_CHARS_PER_RESULT: 1500}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY

    data = result["result"].data
    assert data[CONF_SEARCH_PROVIDER] == CONF_SEARCH_PROVIDER_PARALLEL
    assert data[CONF_PARALLEL_NUM_RESULTS] == 3
    assert data[CONF_PARALLEL_MAX_CHARS_PER_RESULT] == 1500


async def test_parallel_schema_allows_clearing_the_character_cap(
    hass: HomeAssistant,
) -> None:
    """The cap can be cleared for no cap, but not set to a useless size."""
    schema = await get_parallel_schema(hass)
    fields = {str(key): (key, value) for key, value in schema.schema.items()}

    cap_key, cap_selector = fields[CONF_PARALLEL_MAX_CHARS_PER_RESULT]
    assert isinstance(cap_key, vol.Optional)
    assert cap_key.description == {"suggested_value": 1500}
    assert isinstance(cap_selector, NullableNumberSelector)
    assert cap_selector("") is None
    assert cap_selector(None) is None
    assert cap_selector(1500) == 1500.0
    for too_small in (0, 99):
        with pytest.raises(vol.Invalid):
            cap_selector(too_small)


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
        {CONF_PARALLEL_NUM_RESULTS: 5, CONF_PARALLEL_MAX_CHARS_PER_RESULT: 500},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SEARCH_PROVIDER] == CONF_SEARCH_PROVIDER_PARALLEL
    assert entry.options[CONF_PARALLEL_NUM_RESULTS] == 5
    assert entry.options[CONF_PARALLEL_MAX_CHARS_PER_RESULT] == 500
    assert entry.options[CONF_KEENABLE_NUM_RESULTS] == 4
    assert entry.options[CONF_PROVIDER_API_KEYS] == {"keenable": "stored"}


async def test_options_flow_clears_the_character_cap(
    recorder_mock: None,
    enable_custom_integrations: None,
    hass: HomeAssistant,
) -> None:
    """Clearing the cap in the options flow stores no cap at all."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={
            CONF_SEARCH_PROVIDER: CONF_SEARCH_PROVIDER_PARALLEL,
            CONF_PARALLEL_NUM_RESULTS: 3,
            CONF_PARALLEL_MAX_CHARS_PER_RESULT: 1500,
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
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PARALLEL_NUM_RESULTS: 3}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PARALLEL_MAX_CHARS_PER_RESULT] is None
