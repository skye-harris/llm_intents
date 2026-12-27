"""Tests for HomeControlAPI."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.area_registry import AreaEntry, AreaRegistry
from homeassistant.helpers.device_registry import DeviceEntry, DeviceRegistry
from homeassistant.helpers.floor_registry import FloorEntry, FloorRegistry
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents.const import (
    CONF_ENTITY_HISTORY_ENABLED,
    CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
    CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
    CONF_HOME_CONTROL_DISABLED_TOOLS,
    CONF_HOME_CONTROL_PROMPT_TEMPLATE,
    DOMAIN,
    TOOL_DOMAIN_HOME_CONTROL,
)
from custom_components.llm_intents.home_control import HomeControlAPI


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Mock ConfigEntry with home control settings."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_home_control_entry",
        data={"some_config": "value"},
        options={
            CONF_HOME_CONTROL_PROMPT_TEMPLATE: CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
            CONF_HOME_CONTROL_DISABLED_TOOLS: [],
            CONF_ENTITY_HISTORY_ENABLED: True,
        },
    )


@pytest.fixture
def mock_llm_context_no_device() -> llm.LLMContext:
    """Mock LLMContext without device_id."""
    context = MagicMock(spec=llm.LLMContext)
    context.device_id = None
    return context


@pytest.fixture
def mock_llm_context_with_device() -> llm.LLMContext:
    """Mock LLMContext with device_id."""
    context = MagicMock(spec=llm.LLMContext)
    context.device_id = "device_123"
    return context


async def test_get_tools_filters_disabled_tools(
    hass: HomeAssistant,
    mock_llm_context_no_device: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test that tools in disabled_tools list are filtered out."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    config_entry.options[CONF_HOME_CONTROL_DISABLED_TOOLS].append("HassTimerStart")
    config_entry.add_to_hass(hass)

    mock_tool_timer_start = MagicMock()
    mock_tool_timer_start.name = "HassTimerStart"
    mock_tool_hass_turn_on = MagicMock()
    mock_tool_hass_turn_on.name = "HassTurnOn"

    mock_llm_tools = MagicMock()
    mock_llm_tools.tools = [mock_tool_timer_start, mock_tool_hass_turn_on]

    with (
        patch(
            "custom_components.llm_intents.home_control.async_get_tools",
            AsyncMock(return_value=mock_llm_tools),
        ),
        patch.object(
            HomeControlAPI, "_async_get_api_prompt", return_value="test prompt"
        ),
    ):
        api = HomeControlAPI(hass, config_entry.options)
        result = await api.async_get_api_instance(mock_llm_context_no_device)

        # super()._async_get_tools returns 2 mocked tools, EntityHistoryTool is appended (3 total)
        # HassTimerStart is filtered out by disabled_tools, leaving 2 tools
        assert len(result.tools) == 2
        names = [tool.name for tool in result.tools]
        assert "HassTurnOn" in names
        assert f"{TOOL_DOMAIN_HOME_CONTROL}__get_device_history_context" in names


async def test_get_tools_excludes_entity_history_when_disabled(
    hass: HomeAssistant,
    mock_llm_context_no_device: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test that EntityHistoryTool is excluded when CONF_ENTITY_HISTORY_ENABLED is False."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    disabled_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_home_control_entry_disabled",
        data={"some_config": "value"},
        options={
            CONF_HOME_CONTROL_PROMPT_TEMPLATE: CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
            CONF_HOME_CONTROL_DISABLED_TOOLS: [],
            CONF_ENTITY_HISTORY_ENABLED: False,
        },
    )
    disabled_entry.add_to_hass(hass)

    mock_tool_hass_turn_on = MagicMock()
    mock_tool_hass_turn_on.name = "HassTurnOn"

    mock_llm_tools = MagicMock()
    mock_llm_tools.tools = [mock_tool_hass_turn_on]

    with (
        patch(
            "custom_components.llm_intents.home_control.async_get_tools",
            AsyncMock(return_value=mock_llm_tools),
        ),
        patch.object(
            HomeControlAPI, "_async_get_api_prompt", return_value="test prompt"
        ),
    ):
        api = HomeControlAPI(hass, disabled_entry.options)
        result = await api.async_get_api_instance(mock_llm_context_no_device)

        assert len(result.tools) == 1
        names = [tool.name for tool in result.tools]
        assert "HassTurnOn" in names
        assert f"{TOOL_DOMAIN_HOME_CONTROL}__get_device_history_context" not in names


async def test_api_prompt_uses_upstream_prompt_when_custom_prompt_disabled(
    hass: HomeAssistant,
    mock_llm_context_no_device: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test that the upstream prompt is used when the custom prompt toggle is off."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    config_entry.add_to_hass(hass)

    mock_tool_hass_turn_on = MagicMock()
    mock_tool_hass_turn_on.name = "HassTurnOn"

    mock_llm_tools = MagicMock()
    mock_llm_tools.tools = [mock_tool_hass_turn_on]
    mock_llm_tools.prompt = "upstream assist prompt"

    with (
        patch(
            "custom_components.llm_intents.home_control.async_get_tools",
            AsyncMock(return_value=mock_llm_tools),
        ),
        patch.object(HomeControlAPI, "_async_get_api_prompt") as mock_prompt,
    ):
        api = HomeControlAPI(hass, config_entry.options)
        result = await api.async_get_api_instance(mock_llm_context_no_device)

        assert result.api_prompt == "upstream assist prompt"
        mock_prompt.assert_not_called()


async def test_api_prompt_uses_empty_string_when_upstream_prompt_is_none(
    hass: HomeAssistant,
    mock_llm_context_no_device: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test that an empty prompt is used when upstream provides no prompt."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    config_entry.add_to_hass(hass)

    mock_llm_tools = MagicMock()
    mock_llm_tools.tools = []
    mock_llm_tools.prompt = None

    with patch(
        "custom_components.llm_intents.home_control.async_get_tools",
        AsyncMock(return_value=mock_llm_tools),
    ):
        api = HomeControlAPI(hass, config_entry.options)
        result = await api.async_get_api_instance(mock_llm_context_no_device)

        assert result.api_prompt == ""


async def test_api_prompt_uses_template_when_custom_prompt_enabled(
    hass: HomeAssistant,
    mock_llm_context_no_device: llm.LLMContext,
) -> None:
    """Test that the custom template is rendered when the toggle is on."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    enabled_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="test_home_control_entry_custom_prompt",
        data={"some_config": "value"},
        options={
            CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED: True,
            CONF_HOME_CONTROL_PROMPT_TEMPLATE: "custom prompt template",
            CONF_HOME_CONTROL_DISABLED_TOOLS: [],
        },
    )
    enabled_entry.add_to_hass(hass)

    mock_llm_tools = MagicMock()
    mock_llm_tools.tools = []
    mock_llm_tools.prompt = "upstream assist prompt"

    with (
        patch(
            "custom_components.llm_intents.home_control.async_get_tools",
            AsyncMock(return_value=mock_llm_tools),
        ),
        patch.object(
            HomeControlAPI, "_async_get_api_prompt", return_value="rendered template"
        ),
    ):
        api = HomeControlAPI(hass, enabled_entry.options)
        result = await api.async_get_api_instance(mock_llm_context_no_device)

        assert result.api_prompt == "rendered template"


async def test_async_get_api_prompt_generates_correct_prompt(
    hass: HomeAssistant,
    mock_llm_context_with_device: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test that _async_get_api_prompt returns rendered prompt with context."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    config_entry.add_to_hass(hass)

    mock_llm_context_with_device.assistant = "assist_test"

    exposed_entities = {
        "light.living_room": {
            "entity_id": "light.living_room",
            "names": "Living Room Light",
        },
        "switch.garage": {"entity_id": "switch.garage", "names": "Garage Switch"},
    }

    # Mock device, area, and floor registry lookups
    device = MagicMock(spec=DeviceEntry)
    device.area_id = "area_1"

    device_reg = MagicMock(spec=DeviceRegistry)
    device_reg.async_get = MagicMock(return_value=device)

    area = MagicMock(spec=AreaEntry)
    area.id = "area_1"
    area.floor_id = "floor_1"
    area.name = "Living Room"

    area_reg = MagicMock(spec=AreaRegistry)
    area_reg.async_get_area = MagicMock(return_value=area)

    floor = MagicMock(spec=FloorEntry)
    floor.floor_id = "floor_1"
    floor.name = "Upstairs"

    floor_reg = MagicMock(spec=FloorRegistry)
    floor_reg.async_get_floor = MagicMock(return_value=floor)

    with (
        patch(
            "homeassistant.helpers.device_registry.async_get", return_value=device_reg
        ),
        patch("homeassistant.helpers.area_registry.async_get", return_value=area_reg),
        patch("homeassistant.helpers.floor_registry.async_get", return_value=floor_reg),
        patch(
            "custom_components.llm_intents.home_control.async_get_exposed_entities",
            return_value=exposed_entities,
        ),
        patch(
            "homeassistant.components.intent.async_device_supports_timers",
            return_value=False,
        ),
        patch(
            "custom_components.llm_intents.const.CONF_HOME_CONTROL_PROMPT_TEMPLATE",
            CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
        ),
    ):
        api = HomeControlAPI(hass, config_entry.options)
        result = api._async_get_api_prompt(mock_llm_context_with_device)

        assert result is not None
        assert "Living Room Light" in result
        assert "Garage Switch" in result
        assert (
            "You are in area Living Room (floor Upstairs) and all generic commands"
            in result
        )


async def test_async_get_api_prompt_encloses_entity_names_in_backticks(
    hass: HomeAssistant,
    mock_llm_context_with_device: llm.LLMContext,
    config_entry: MockConfigEntry,
) -> None:
    """Test that entity names/aliases are wrapped in backticks in the rendered prompt."""
    hass.data.setdefault(DOMAIN, {})["config"] = {}
    config_entry.add_to_hass(hass)

    mock_llm_context_with_device.assistant = "assist_test"

    exposed_entities = {
        "light.living_room": {
            "entity_id": "light.living_room",
            "names": "Living Room Light, Living Room Lamp, LR Light",
        },
        "switch.garage": {"entity_id": "switch.garage", "names": "Garage Switch"},
    }

    device = MagicMock(spec=DeviceEntry)
    device.area_id = "area_1"

    device_reg = MagicMock(spec=DeviceRegistry)
    device_reg.async_get = MagicMock(return_value=device)

    area = MagicMock(spec=AreaEntry)
    area.id = "area_1"
    area.floor_id = None
    area.name = "Living Room"

    area_reg = MagicMock(spec=AreaRegistry)
    area_reg.async_get_area = MagicMock(return_value=area)

    floor_reg = MagicMock(spec=FloorRegistry)
    floor_reg.async_get_floor = MagicMock(return_value=None)

    with (
        patch(
            "homeassistant.helpers.device_registry.async_get", return_value=device_reg
        ),
        patch("homeassistant.helpers.area_registry.async_get", return_value=area_reg),
        patch("homeassistant.helpers.floor_registry.async_get", return_value=floor_reg),
        patch(
            "custom_components.llm_intents.home_control.async_get_exposed_entities",
            return_value=exposed_entities,
        ),
        patch(
            "homeassistant.components.intent.async_device_supports_timers",
            return_value=False,
        ),
    ):
        api = HomeControlAPI(hass, config_entry.options)
        result = api._async_get_api_prompt(mock_llm_context_with_device)

        assert "`Living Room Light`, `Living Room Lamp`, `LR Light`" in result
        assert "`Garage Switch`" in result
        assert "names:" in result
