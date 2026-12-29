"""Tests for the Wikipedia options flow."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, InvalidData
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents.const import (
    CONF_WIKIPEDIA_ENABLED,
    CONF_WIKIPEDIA_LANGUAGE,
    CONF_WIKIPEDIA_NUM_RESULTS,
    DOMAIN,
)


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Mock ConfigEntry saved before the language option existed."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_wikipedia_options_entry",
        data={},
        options={CONF_WIKIPEDIA_ENABLED: True, CONF_WIKIPEDIA_NUM_RESULTS: 2},
    )


async def open_wikipedia_step(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> FlowResult:
    """Open the options flow and stop at the Wikipedia step."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"next_step_id": "configure"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_WIKIPEDIA_ENABLED: True},
    )

    assert result["step_id"] == "wikipedia"
    return result


async def test_language_defaults_to_home_assistant_language(
    recorder_mock: None,
    enable_custom_integrations: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test an entry without the option is offered the Home Assistant language."""
    hass.config.language = "pt-BR"
    form = await open_wikipedia_step(hass, config_entry)

    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_WIKIPEDIA_NUM_RESULTS: 2}
    )

    assert result["type"] == "create_entry"
    assert config_entry.options[CONF_WIKIPEDIA_LANGUAGE] == "pt"


async def test_a_chosen_language_is_stored_and_suggested(
    recorder_mock: None,
    enable_custom_integrations: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test a language other than the default is stored and shown again."""
    form = await open_wikipedia_step(hass, config_entry)
    await hass.config_entries.options.async_configure(
        form["flow_id"],
        {CONF_WIKIPEDIA_LANGUAGE: "de", CONF_WIKIPEDIA_NUM_RESULTS: 2},
    )
    assert config_entry.options[CONF_WIKIPEDIA_LANGUAGE] == "de"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "configure"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_WIKIPEDIA_ENABLED: True}
    )

    marker = next(
        key for key in result["data_schema"].schema if key == CONF_WIKIPEDIA_LANGUAGE
    )
    assert marker.description["suggested_value"] == "de"


async def test_an_unknown_language_is_rejected(
    recorder_mock: None,
    enable_custom_integrations: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test a value that would end up as a wrong host is not accepted."""
    form = await open_wikipedia_step(hass, config_entry)

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            form["flow_id"],
            {CONF_WIKIPEDIA_LANGUAGE: "xx", CONF_WIKIPEDIA_NUM_RESULTS: 2},
        )
