"""Tests for the Home Control options flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents.config_flow import LlmIntentsOptionsFlow
from custom_components.llm_intents.const import (
    CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
    CONF_HOME_CONTROL_DISABLED_TOOLS,
    CONF_HOME_CONTROL_ENABLED,
    CONF_HOME_CONTROL_PROMPT_TEMPLATE,
    DOMAIN,
)


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Mock ConfigEntry with home control settings including a stale disabled tool."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_home_control_options_entry",
        data={"some_config": "value"},
        options={
            CONF_HOME_CONTROL_ENABLED: True,
            CONF_HOME_CONTROL_DISABLED_TOOLS: ["HassTurnOn", "NonExistentTool"],
        },
    )


async def test_async_step_home_control_filters_stale_disabled_tools(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that stale disabled tools are filtered out before suggesting values."""
    config_entry.add_to_hass(hass)

    flow = LlmIntentsOptionsFlow(config_entry)
    flow.hass = hass

    mock_tool = MagicMock()
    mock_tool.name = "HassTurnOn"

    with patch(
        "custom_components.llm_intents.config_flow.enumerate_tools",
        AsyncMock(return_value=[mock_tool]),
    ):
        result = await flow.async_step_home_control()

    assert result["type"] == "form"
    assert result["step_id"] == "home_control"
    data_schema = result["data_schema"]

    # Find the disabled_tools key in the schema
    disabled_tools_key = None
    for key in data_schema.schema:
        if hasattr(key, "schema") and key.schema == CONF_HOME_CONTROL_DISABLED_TOOLS:
            disabled_tools_key = key
            break

    assert disabled_tools_key is not None
    suggested = disabled_tools_key.description.get("suggested_value")
    assert suggested == ["HassTurnOn"]
    assert "NonExistentTool" not in suggested


def _find_schema_key(data_schema: vol.Schema, key_name: str) -> Any:
    """Return the schema key marker matching key_name."""
    for key in data_schema.schema:
        if hasattr(key, "schema") and key.schema == key_name:
            return key
    return None


async def test_async_step_home_control_includes_custom_prompt_toggle(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that the schema includes the custom prompt toggle defaulting to False."""
    config_entry.add_to_hass(hass)

    flow = LlmIntentsOptionsFlow(config_entry)
    flow.hass = hass

    mock_tool = MagicMock()
    mock_tool.name = "HassTurnOn"

    with patch(
        "custom_components.llm_intents.config_flow.enumerate_tools",
        AsyncMock(return_value=[mock_tool]),
    ):
        result = await flow.async_step_home_control()

    toggle_key = _find_schema_key(
        result["data_schema"], CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED
    )
    assert toggle_key is not None
    assert toggle_key.default() is False


async def test_async_step_home_control_prompt_field_visibility(
    hass: HomeAssistant,
) -> None:
    """Test that the prompt field is only visible when the toggle is True."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_home_control_options_visibility",
        data={"some_config": "value"},
        options={
            CONF_HOME_CONTROL_ENABLED: True,
            CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED: True,
            CONF_HOME_CONTROL_PROMPT_TEMPLATE: "My custom prompt",
            CONF_HOME_CONTROL_DISABLED_TOOLS: [],
        },
    )
    config_entry.add_to_hass(hass)

    flow = LlmIntentsOptionsFlow(config_entry)
    flow.hass = hass

    mock_tool = MagicMock()
    mock_tool.name = "HassTurnOn"

    with patch(
        "custom_components.llm_intents.config_flow.enumerate_tools",
        AsyncMock(return_value=[mock_tool]),
    ):
        result = await flow.async_step_home_control()

    prompt_key = _find_schema_key(
        result["data_schema"], CONF_HOME_CONTROL_PROMPT_TEMPLATE
    )
    assert prompt_key is not None
    assert prompt_key.visible == {
        "field": CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
        "value": True,
    }


async def test_async_step_home_control_clears_stale_prompt_when_toggle_off(
    hass: HomeAssistant,
) -> None:
    """Test that a stored prompt is cleared when the toggle is submitted as False."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_home_control_options_stale_prompt",
        data={"some_config": "value"},
        options={
            CONF_HOME_CONTROL_ENABLED: True,
            CONF_HOME_CONTROL_PROMPT_TEMPLATE: "Old custom prompt",
            CONF_HOME_CONTROL_DISABLED_TOOLS: [],
        },
    )
    config_entry.add_to_hass(hass)

    flow = LlmIntentsOptionsFlow(config_entry)
    flow.hass = hass

    result = await flow.async_step_home_control(
        {
            CONF_HOME_CONTROL_ENABLED: True,
            CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED: False,
        }
    )

    assert result["type"] == "create_entry"
    assert CONF_HOME_CONTROL_PROMPT_TEMPLATE not in result["data"]


async def test_async_step_home_control_keeps_prompt_when_toggle_on(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test that a submitted prompt is stored when the toggle is True."""
    config_entry.add_to_hass(hass)

    flow = LlmIntentsOptionsFlow(config_entry)
    flow.hass = hass

    result = await flow.async_step_home_control(
        {
            CONF_HOME_CONTROL_ENABLED: True,
            CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED: True,
            CONF_HOME_CONTROL_PROMPT_TEMPLATE: "New custom prompt",
        }
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_HOME_CONTROL_PROMPT_TEMPLATE] == "New custom prompt"
