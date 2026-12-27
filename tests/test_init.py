"""Test the LLM Intents integration."""

from typing import Any
from unittest.mock import Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.llm_intents import (
    DOMAIN,
    async_migrate_entry,
    async_setup,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.llm_intents.const import (
    CONF_GOOGLE_PLACES_API_KEY,
    CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
    CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
    CONF_HOME_CONTROL_ENABLED,
    CONF_HOME_CONTROL_PROMPT_TEMPLATE,
    CONF_PROVIDER_API_KEYS,
    PROVIDER_GOOGLE,
)


class TestLlmIntentsIntegration:
    """Test the LLM Intents integration setup and teardown."""

    @pytest.fixture
    def config_entry(self) -> ConfigEntry:
        """Create a mock config entry."""
        return MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            data={
                "use_brave": True,
                "brave_api_key": "test_key",
                "use_wikipedia": True,
            },
            options={},
        )

    async def test_async_setup(self, hass: HomeAssistant) -> None:
        """Test the async_setup function."""
        result = await async_setup(hass, {})

        assert result is True
        assert DOMAIN in hass.data

    async def test_async_setup_entry(
        self, hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Test setting up a config entry."""
        config_entry.add_to_hass(hass)

        with patch("custom_components.llm_intents.setup_llm_functions") as mock_setup:
            result = await async_setup_entry(hass, config_entry)

            assert result is True
            mock_setup.assert_called_once_with(hass, config_entry)

    async def test_async_unload_entry(
        self, hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Test unloading a config entry."""
        # Set up runtime_data as it would be after setup
        config_entry.runtime_data = {
            "config": config_entry.data,
            "api": Mock(),
            "unregister_api": [],
        }
        config_entry.add_to_hass(hass)

        with patch(
            "custom_components.llm_intents.cleanup_llm_functions"
        ) as mock_cleanup:
            result = await async_unload_entry(hass, config_entry)

            assert result is True
            mock_cleanup.assert_called_once_with(config_entry)

    async def test_async_migrate_entry_v2_to_v3_migrates_places_key(
        self, hass: HomeAssistant
    ) -> None:
        """Test migrating from version 2 to 3 migrates google_places_api_key to provider_api_keys."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry",
            version=2,
            data={
                CONF_GOOGLE_PLACES_API_KEY: "test_google_api_key",
                "other_config": "value",
            },
            options={},
        )

        # Track what gets updated
        updated_calls: list[dict[str, Any]] = []

        def mock_update_entry(entry_obj: ConfigEntry, **kwargs: Any) -> None:
            updated_calls.append(kwargs)

        hass.config_entries.async_update_entry = Mock(side_effect=mock_update_entry)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        # Migration chains to the current version in a single call
        assert [call["version"] for call in updated_calls] == [3, 4]

        v3_update = updated_calls[0]
        assert CONF_PROVIDER_API_KEYS in v3_update["data"]
        assert (
            v3_update["data"][CONF_PROVIDER_API_KEYS][PROVIDER_GOOGLE]
            == "test_google_api_key"
        )
        assert CONF_GOOGLE_PLACES_API_KEY not in v3_update["data"]
        assert "other_config" in v3_update["data"]
        assert v3_update["data"]["other_config"] == "value"

        # Verify that the migrated key can be accessed the new way
        # (simulating how tools would access it)
        config_data = {**v3_update["data"], **v3_update["options"]}
        provider_keys = config_data.get(CONF_PROVIDER_API_KEYS) or {}
        api_key = provider_keys.get(PROVIDER_GOOGLE, "")
        assert api_key == "test_google_api_key"

    async def test_async_migrate_entry_v3_to_v4_default_prompt_disables_toggle(
        self, hass: HomeAssistant
    ) -> None:
        """Test that a stored prompt identical to the default disables the toggle."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry",
            version=3,
            data={
                CONF_HOME_CONTROL_ENABLED: True,
                CONF_HOME_CONTROL_PROMPT_TEMPLATE: (
                    CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE
                ),
            },
            options={},
        )

        updated_calls: list[dict[str, Any]] = []
        hass.config_entries.async_update_entry = Mock(
            side_effect=lambda _entry_obj, **kwargs: updated_calls.append(kwargs)
        )

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert len(updated_calls) == 1
        assert updated_calls[0]["version"] == 4
        assert (
            updated_calls[0]["data"][CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED] is False
        )

    async def test_async_migrate_entry_v3_to_v4_custom_prompt_enables_toggle(
        self, hass: HomeAssistant
    ) -> None:
        """Test that a customized prompt enables the toggle."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry",
            version=3,
            data={CONF_HOME_CONTROL_ENABLED: True},
            options={CONF_HOME_CONTROL_PROMPT_TEMPLATE: "My custom prompt"},
        )

        updated_calls: list[dict[str, Any]] = []
        hass.config_entries.async_update_entry = Mock(
            side_effect=lambda _entry_obj, **kwargs: updated_calls.append(kwargs)
        )

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert len(updated_calls) == 1
        assert updated_calls[0]["version"] == 4
        assert updated_calls[0]["data"][CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED] is True

    async def test_async_migrate_entry_v3_to_v4_disabled_home_control_forces_toggle_off(
        self, hass: HomeAssistant
    ) -> None:
        """Test that a customized prompt with Home Control disabled still sets the toggle to False."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry",
            version=3,
            data={CONF_HOME_CONTROL_ENABLED: False},
            options={CONF_HOME_CONTROL_PROMPT_TEMPLATE: "My custom prompt"},
        )

        updated_calls: list[dict[str, Any]] = []
        hass.config_entries.async_update_entry = Mock(
            side_effect=lambda _entry_obj, **kwargs: updated_calls.append(kwargs)
        )

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert len(updated_calls) == 1
        assert updated_calls[0]["version"] == 4
        assert (
            updated_calls[0]["data"][CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED] is False
        )

    async def test_async_migrate_entry_v3_to_v4_no_prompt_sets_toggle_off(
        self, hass: HomeAssistant
    ) -> None:
        """Test that a missing prompt sets the toggle to False."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry",
            version=3,
            data={CONF_HOME_CONTROL_ENABLED: True},
            options={},
        )

        updated_calls: list[dict[str, Any]] = []
        hass.config_entries.async_update_entry = Mock(
            side_effect=lambda _entry_obj, **kwargs: updated_calls.append(kwargs)
        )

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert len(updated_calls) == 1
        assert updated_calls[0]["version"] == 4
        assert (
            updated_calls[0]["data"][CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED] is False
        )
