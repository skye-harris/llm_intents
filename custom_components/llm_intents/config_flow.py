"""Config flow for the Tools for Assist integration."""

from __future__ import annotations

import asyncio
import logging
import types
from typing import TYPE_CHECKING, Any

from . import CONFIG_VERSION_4

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.data_entry_flow import FlowResult

from zoneinfo import available_timezones

import voluptuous as vol
from homeassistant import config_entries, data_entry_flow
from homeassistant.components.intent import async_device_supports_timers
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import llm
from homeassistant.helpers.llm import LLMContext
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    ADDON_NAME,
    CONF_BASIC_UTILITIES_ENABLED,
    CONF_BRAVE_API_KEY,
    CONF_BRAVE_CONTEXT_THRESHOLD_MODE,
    CONF_BRAVE_CONTEXT_THRESHOLD_MODES,
    CONF_BRAVE_COUNTRY_CODE,
    CONF_BRAVE_COUNTRY_CODES,
    CONF_BRAVE_LATITUDE,
    CONF_BRAVE_LONGITUDE,
    CONF_BRAVE_MAX_SNIPPETS_PER_URL,
    CONF_BRAVE_MAX_TOKENS_PER_URL,
    CONF_BRAVE_NUM_RESULTS,
    CONF_BRAVE_POST_CODE,
    CONF_BRAVE_TIMEZONE,
    CONF_CALCULATOR_ENABLED,
    CONF_DAILY_WEATHER_ENTITY,
    CONF_DATE_INFO_ENABLED,
    CONF_ENTITY_HISTORY_ENABLED,
    CONF_GOOGLE_API_KEY,
    CONF_GOOGLE_PLACES_ENABLED,
    CONF_GOOGLE_PLACES_LATITUDE,
    CONF_GOOGLE_PLACES_LONGITUDE,
    CONF_GOOGLE_PLACES_NUM_RESULTS,
    CONF_GOOGLE_PLACES_RADIUS,
    CONF_GOOGLE_PLACES_RANKING,
    CONF_GOOGLE_ROUTES_DEFAULT_TRAVEL_MODE,
    CONF_GOOGLE_ROUTES_ENABLED,
    CONF_GOOGLE_ROUTES_HOME_ADDRESS,
    CONF_GOOGLE_ROUTES_TRAVEL_MODES,
    CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
    CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
    CONF_HOME_CONTROL_DISABLED_TOOLS,
    CONF_HOME_CONTROL_ENABLED,
    CONF_HOME_CONTROL_PROMPT_TEMPLATE,
    CONF_HOURLY_WEATHER_ENTITY,
    CONF_KEENABLE_API_KEY,
    CONF_KEENABLE_NUM_RESULTS,
    CONF_PROVIDER_API_KEYS,
    CONF_SEARCH_PROVIDER,
    CONF_SEARCH_PROVIDER_BRAVE,
    CONF_SEARCH_PROVIDER_BRAVE_LLM,
    CONF_SEARCH_PROVIDER_KEENABLE,
    CONF_SEARCH_PROVIDER_SEARCHAPI,
    CONF_SEARCH_PROVIDER_SEARXNG,
    CONF_SEARCH_PROVIDER_SPECSTREAM,
    CONF_SEARCH_PROVIDER_TAVILY,
    CONF_SEARCH_PROVIDERS,
    CONF_SEARCHAPI_API_KEY,
    CONF_SEARCHAPI_COUNTRY_CODE,
    CONF_SEARCHAPI_NUM_RESULTS,
    CONF_SEARXNG_NUM_RESULTS,
    CONF_SEARXNG_URL,
    CONF_SPECSTREAM_API_KEY,
    CONF_SPECSTREAM_MAX_HIGHLIGHTS,
    CONF_SPECSTREAM_NUM_RESULTS,
    CONF_TAVILY_API_KEY,
    CONF_TAVILY_CHUNKS_PER_SOURCE,
    CONF_TAVILY_COUNTRIES,
    CONF_TAVILY_COUNTRY,
    CONF_TAVILY_INCLUDE_ANSWER,
    CONF_TAVILY_INCLUDE_RAW_CONTENT,
    CONF_TAVILY_MAX_CHARS_PER_RESULT,
    CONF_TAVILY_NUM_RESULTS,
    CONF_TAVILY_SEARCH_DEPTH,
    CONF_TAVILY_SEARCH_DEPTHS,
    CONF_UNIT_CONVERTER_ENABLED,
    CONF_WEATHER_BOTH_UNITS,
    CONF_WEATHER_ENABLED,
    CONF_WEATHER_LOCAL_PLACE_RADIUS,
    CONF_WEATHER_TEMPERATURE_SENSOR,
    CONF_WIKIPEDIA_ENABLED,
    CONF_WIKIPEDIA_NUM_RESULTS,
    CONF_YOUTUBE_ENABLED,
    DOMAIN,
    PROVIDER_BRAVE,
    PROVIDER_GOOGLE,
    PROVIDER_KEENABLE,
    PROVIDER_SEARCHAPI,
    PROVIDER_SPECSTREAM,
    PROVIDER_TAVILY,
    SERVICE_DEFAULTS,
)

_LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:  # pragma: no cover
    from homeassistant.config_entries import ConfigEntry, OptionsFlow

# Individual steps
STEP_INIT = "init"
STEP_USER = "user"
STEP_BRAVE = "brave"
STEP_BRAVE_LLM = "brave_llm"
STEP_SEARXNG = "searxng"
STEP_TAVILY = "tavily"
STEP_KEENABLE = "keenable"
STEP_SPECSTREAM = "specstream"
STEP_SEARCHAPI = "searchapi"
STEP_GOOGLE_API_KEY = "google_api_key"
STEP_GOOGLE_PLACES = "google_places"
STEP_GOOGLE_ROUTES = "google_routes"
STEP_YOUTUBE = "youtube"
STEP_WIKIPEDIA = "wikipedia"
STEP_WEATHER = "weather"
STEP_BASIC_UTILITIES = "basic_utilities"
STEP_HOME_CONTROL = "home_control"
STEP_CONFIGURE_SEARCH = "configure"
STEP_CONFIGURE_WEATHER = "configure_weather"
STEP_CONFIGURE_BASIC_UTILITIES = "configure_basic_utilities"


class NullableNumberSelector(NumberSelector):
    """NumberSelector that allows for empty values."""

    def __call__(self, data: Any) -> float | None:
        """Perform our validation."""
        # Handle for empty values
        if data == "" or data is None:
            return None

        value: float = vol.Coerce(float)(data)

        if "min" in self.config and value < self.config["min"]:
            error_msg = f"Value {value} is too small"
            raise vol.Invalid(error_msg)

        if "max" in self.config and value > self.config["max"]:
            error_msg = f"Value {value} is too large"
            raise vol.Invalid(error_msg)

        return value


def get_step_user_data_schema(hass: HomeAssistant) -> vol.Schema:
    """Generate a static schema for the main menu to select services."""
    schema = {
        vol.Optional(
            CONF_SEARCH_PROVIDER,
        ): SelectSelector(
            SelectSelectorConfig(
                mode=SelectSelectorMode.DROPDOWN,
                options=options_to_selections_dict(CONF_SEARCH_PROVIDERS),
            ),
        ),
        vol.Optional(CONF_GOOGLE_PLACES_ENABLED, default=False): bool,
        vol.Optional(CONF_GOOGLE_ROUTES_ENABLED, default=False): bool,
        vol.Optional(CONF_YOUTUBE_ENABLED, default=False): bool,
        vol.Optional(CONF_WIKIPEDIA_ENABLED, default=False): bool,
        vol.Optional(CONF_WEATHER_ENABLED, default=False): bool,
        vol.Optional(CONF_BASIC_UTILITIES_ENABLED, default=False): bool,
        vol.Optional(CONF_HOME_CONTROL_ENABLED, default=False): bool,
    }
    return vol.Schema(schema)


def options_to_selections_dict(opts: dict) -> list[SelectOptionDict]:
    """Convert a dict to a list of select options."""
    return [SelectOptionDict(value=key, label=opts[key]) for key in opts]


def expand_config_for_schema(config: dict) -> dict:
    """Add form field values for provider API keys so schemas get correct defaults."""
    result = dict(config)
    provider_keys = config.get(CONF_PROVIDER_API_KEYS) or {}
    result[CONF_GOOGLE_API_KEY] = provider_keys.get(PROVIDER_GOOGLE, "")
    result[CONF_BRAVE_API_KEY] = provider_keys.get(PROVIDER_BRAVE, "")
    result[CONF_TAVILY_API_KEY] = provider_keys.get(PROVIDER_TAVILY, "")
    result[CONF_KEENABLE_API_KEY] = provider_keys.get(PROVIDER_KEENABLE, "")
    result[CONF_SPECSTREAM_API_KEY] = provider_keys.get(PROVIDER_SPECSTREAM, "")
    result[CONF_SEARCHAPI_API_KEY] = provider_keys.get(PROVIDER_SEARCHAPI, "")
    return result


def merge_provider_api_keys_from_input(config_data: dict, user_input: dict) -> None:
    """Merge provider API keys from form input into config_data in-place."""
    provider_keys = dict(config_data.get(CONF_PROVIDER_API_KEYS) or {})

    if CONF_BRAVE_API_KEY in user_input:
        provider_keys[PROVIDER_BRAVE] = user_input[CONF_BRAVE_API_KEY]
    if CONF_GOOGLE_API_KEY in user_input:
        provider_keys[PROVIDER_GOOGLE] = user_input[CONF_GOOGLE_API_KEY]
    if CONF_TAVILY_API_KEY in user_input:
        provider_keys[PROVIDER_TAVILY] = user_input[CONF_TAVILY_API_KEY]
    if CONF_KEENABLE_API_KEY in user_input:
        provider_keys[PROVIDER_KEENABLE] = user_input[CONF_KEENABLE_API_KEY]
    if CONF_SPECSTREAM_API_KEY in user_input:
        provider_keys[PROVIDER_SPECSTREAM] = user_input[CONF_SPECSTREAM_API_KEY]
    if CONF_SEARCHAPI_API_KEY in user_input:
        provider_keys[PROVIDER_SEARCHAPI] = user_input[CONF_SEARCHAPI_API_KEY]

    if PROVIDER_BRAVE not in provider_keys and config_data.get(CONF_BRAVE_API_KEY):
        provider_keys[PROVIDER_BRAVE] = config_data[CONF_BRAVE_API_KEY]

    config_data[CONF_PROVIDER_API_KEYS] = provider_keys
    # Remove form keys - store only in provider_api_keys
    config_data.pop(CONF_BRAVE_API_KEY, None)
    config_data.pop(CONF_GOOGLE_API_KEY, None)
    config_data.pop(CONF_TAVILY_API_KEY, None)
    config_data.pop(CONF_KEENABLE_API_KEY, None)
    config_data.pop(CONF_SPECSTREAM_API_KEY, None)
    config_data.pop(CONF_SEARCHAPI_API_KEY, None)


async def get_brave_schema(
    hass: HomeAssistant,
    is_llm_context_search: bool,
) -> vol.Schema:
    """Return the static schema for Brave service configuration."""
    iana_timezones = await asyncio.to_thread(available_timezones)
    iana_timezones = sorted(iana_timezones)

    schema = {
        vol.Required(
            CONF_BRAVE_API_KEY,
        ): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD,
            ),
        ),
        vol.Required(
            CONF_BRAVE_NUM_RESULTS,
            default=SERVICE_DEFAULTS.get(CONF_BRAVE_NUM_RESULTS),
        ): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=20,
                step=1,
                mode=NumberSelectorMode.SLIDER,
                unit_of_measurement="Results",
            ),
        ),
        vol.Required(
            CONF_BRAVE_MAX_SNIPPETS_PER_URL,
            default=SERVICE_DEFAULTS.get(CONF_BRAVE_MAX_SNIPPETS_PER_URL),
        ): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=5,
                step=1,
                mode=NumberSelectorMode.SLIDER,
                unit_of_measurement="Snippets",
            ),
        ),
    }

    if is_llm_context_search:
        schema = {
            **schema,
            vol.Required(
                CONF_BRAVE_MAX_TOKENS_PER_URL,
                default=SERVICE_DEFAULTS.get(CONF_BRAVE_MAX_TOKENS_PER_URL),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1024,
                    max=32768,
                    step=256,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Tokens",
                ),
            ),
            vol.Required(
                CONF_BRAVE_CONTEXT_THRESHOLD_MODE,
                default=SERVICE_DEFAULTS.get(CONF_BRAVE_CONTEXT_THRESHOLD_MODE),
            ): SelectSelector(
                SelectSelectorConfig(
                    mode=SelectSelectorMode.DROPDOWN,
                    options=options_to_selections_dict(
                        CONF_BRAVE_CONTEXT_THRESHOLD_MODES,
                    ),
                ),
            ),
        }

    schema = {
        **schema,
        vol.Optional(
            CONF_BRAVE_COUNTRY_CODE,
        ): SelectSelector(
            SelectSelectorConfig(
                mode=SelectSelectorMode.DROPDOWN,
                options=options_to_selections_dict(CONF_BRAVE_COUNTRY_CODES),
            ),
        ),
        vol.Optional(
            CONF_BRAVE_LATITUDE,
            default=SERVICE_DEFAULTS.get(CONF_BRAVE_LATITUDE),
        ): NullableNumberSelector(
            NumberSelectorConfig(
                min=-90,
                max=90,
                step=0.001,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="Degrees",
            ),
        ),
        vol.Optional(
            CONF_BRAVE_LONGITUDE,
            default=SERVICE_DEFAULTS.get(CONF_BRAVE_LONGITUDE),
        ): NullableNumberSelector(
            NumberSelectorConfig(
                min=-180,
                max=180,
                step=0.001,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="Degrees",
            ),
        ),
        vol.Optional(CONF_BRAVE_TIMEZONE): SelectSelector(
            SelectSelectorConfig(
                mode=SelectSelectorMode.DROPDOWN,
                options=iana_timezones,
            ),
        ),
        vol.Optional(
            CONF_BRAVE_POST_CODE,
            default=SERVICE_DEFAULTS.get(CONF_BRAVE_POST_CODE),
        ): str,
    }
    return vol.Schema(schema)


async def get_searxng_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for the SearXNG service configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_SEARXNG_URL,
                default=SERVICE_DEFAULTS.get(CONF_SEARXNG_URL),
            ): str,
            vol.Required(
                CONF_SEARXNG_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_SEARXNG_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=20,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
        },
    )


async def get_keenable_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the schema for optional Keenable web search configuration."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_KEENABLE_API_KEY,
                default="",
            ): str,
            vol.Required(
                CONF_KEENABLE_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_KEENABLE_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=10,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
        },
    )


async def get_specstream_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the schema for the SpecStream web search configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_SPECSTREAM_API_KEY,
            ): TextSelector(
                TextSelectorConfig(
                    type=TextSelectorType.PASSWORD,
                ),
            ),
            vol.Required(
                CONF_SPECSTREAM_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_SPECSTREAM_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=10,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
            vol.Required(
                CONF_SPECSTREAM_MAX_HIGHLIGHTS,
                default=SERVICE_DEFAULTS.get(CONF_SPECSTREAM_MAX_HIGHLIGHTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=4,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Highlights",
                ),
            ),
        },
    )


async def get_searchapi_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the schema for the SearchApi web search configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_SEARCHAPI_API_KEY,
            ): TextSelector(
                TextSelectorConfig(
                    type=TextSelectorType.PASSWORD,
                ),
            ),
            vol.Required(
                CONF_SEARCHAPI_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_SEARCHAPI_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=10,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
            vol.Optional(
                CONF_SEARCHAPI_COUNTRY_CODE,
            ): SelectSelector(
                SelectSelectorConfig(
                    mode=SelectSelectorMode.DROPDOWN,
                    options=options_to_selections_dict(CONF_BRAVE_COUNTRY_CODES),
                ),
            ),
        },
    )


async def get_tavily_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for the Tavily service configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_TAVILY_API_KEY,
            ): TextSelector(
                TextSelectorConfig(
                    type=TextSelectorType.PASSWORD,
                ),
            ),
            vol.Optional(
                CONF_TAVILY_SEARCH_DEPTH,
                default=SERVICE_DEFAULTS.get(CONF_TAVILY_SEARCH_DEPTH),
            ): SelectSelector(
                SelectSelectorConfig(
                    mode=SelectSelectorMode.DROPDOWN,
                    options=options_to_selections_dict(CONF_TAVILY_SEARCH_DEPTHS),
                ),
            ),
            vol.Required(
                CONF_TAVILY_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_TAVILY_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=20,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
            vol.Required(
                CONF_TAVILY_CHUNKS_PER_SOURCE,
                default=SERVICE_DEFAULTS.get(CONF_TAVILY_CHUNKS_PER_SOURCE),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=3,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Chunks",
                ),
            ),
            vol.Optional(
                CONF_TAVILY_INCLUDE_ANSWER,
                default=SERVICE_DEFAULTS.get(CONF_TAVILY_INCLUDE_ANSWER),
            ): bool,
            vol.Optional(
                CONF_TAVILY_INCLUDE_RAW_CONTENT,
                default=SERVICE_DEFAULTS.get(CONF_TAVILY_INCLUDE_RAW_CONTENT),
            ): bool,
            vol.Optional(
                CONF_TAVILY_MAX_CHARS_PER_RESULT,
                default=SERVICE_DEFAULTS.get(CONF_TAVILY_MAX_CHARS_PER_RESULT),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=10000,
                    step=100,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="Characters",
                ),
            ),
            vol.Optional(
                CONF_TAVILY_COUNTRY,
            ): SelectSelector(
                SelectSelectorConfig(
                    mode=SelectSelectorMode.DROPDOWN,
                    options=CONF_TAVILY_COUNTRIES,
                ),
            ),
        },
    )


async def get_google_api_key_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Google API key configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_GOOGLE_API_KEY,
            ): TextSelector(
                TextSelectorConfig(
                    type=TextSelectorType.PASSWORD,
                ),
            ),
        },
    )


async def get_google_places_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Google Places service configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_GOOGLE_PLACES_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_GOOGLE_PLACES_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=20,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
            vol.Optional(
                CONF_GOOGLE_PLACES_LATITUDE,
                default=SERVICE_DEFAULTS.get(CONF_GOOGLE_PLACES_LATITUDE),
            ): NullableNumberSelector(
                NumberSelectorConfig(
                    min=-90,
                    max=90,
                    step=0.001,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="Degrees",
                ),
            ),
            vol.Optional(
                CONF_GOOGLE_PLACES_LONGITUDE,
                default=SERVICE_DEFAULTS.get(CONF_GOOGLE_PLACES_LONGITUDE),
            ): NullableNumberSelector(
                NumberSelectorConfig(
                    min=-180,
                    max=180,
                    step=0.001,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="Degrees",
                ),
            ),
            vol.Required(
                CONF_GOOGLE_PLACES_RADIUS,
                default=SERVICE_DEFAULTS.get(CONF_GOOGLE_PLACES_RADIUS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=50,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="km",
                ),
            ),
            vol.Required(
                CONF_GOOGLE_PLACES_RANKING,
                default=SERVICE_DEFAULTS.get(CONF_GOOGLE_PLACES_RANKING),
            ): SelectSelector(
                SelectSelectorConfig(
                    mode=SelectSelectorMode.DROPDOWN,
                    options=["None", "Distance", "Relevance"],
                ),
            ),
        },
    )


async def get_google_routes_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Google Routes service configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_GOOGLE_ROUTES_HOME_ADDRESS,
                default=SERVICE_DEFAULTS.get(CONF_GOOGLE_ROUTES_HOME_ADDRESS, ""),
            ): str,
            vol.Required(
                CONF_GOOGLE_ROUTES_DEFAULT_TRAVEL_MODE,
                default=SERVICE_DEFAULTS.get(
                    CONF_GOOGLE_ROUTES_DEFAULT_TRAVEL_MODE,
                    "DRIVE",
                ),
            ): SelectSelector(
                SelectSelectorConfig(
                    mode=SelectSelectorMode.DROPDOWN,
                    options=options_to_selections_dict(
                        CONF_GOOGLE_ROUTES_TRAVEL_MODES,
                    ),
                ),
            ),
        },
    )


async def get_wikipedia_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Wikipedia service configuration."""
    return vol.Schema(
        {
            vol.Required(
                CONF_WIKIPEDIA_NUM_RESULTS,
                default=SERVICE_DEFAULTS.get(CONF_WIKIPEDIA_NUM_RESULTS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=20,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="Results",
                ),
            ),
        },
    )


async def get_basic_utilities_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Basic Utilities tool configuration."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_CALCULATOR_ENABLED,
                default=SERVICE_DEFAULTS.get(CONF_CALCULATOR_ENABLED, True),
            ): bool,
            vol.Optional(
                CONF_UNIT_CONVERTER_ENABLED,
                default=SERVICE_DEFAULTS.get(CONF_UNIT_CONVERTER_ENABLED, True),
            ): bool,
            vol.Optional(
                CONF_DATE_INFO_ENABLED,
                default=SERVICE_DEFAULTS.get(CONF_DATE_INFO_ENABLED, True),
            ): bool,
        },
    )


async def get_weather_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Weather configuration."""
    daily_entities = []
    hourly_entities = []
    temperature_sensors = []

    for state in hass.states.async_all("weather"):
        entity_id = state.entity_id
        features = state.attributes.get("supported_features", 0)

        if (
            features & WeatherEntityFeature.FORECAST_DAILY
            or features & WeatherEntityFeature.FORECAST_TWICE_DAILY
        ):
            daily_entities.append(entity_id)

        if features & WeatherEntityFeature.FORECAST_HOURLY:
            hourly_entities.append(entity_id)

    # Get all sensor entities with temperature device class
    for state in hass.states.async_all("sensor"):
        device_class = state.attributes.get("device_class")
        if device_class == "temperature":
            temperature_sensors.append(state.entity_id)

    return vol.Schema(
        {
            vol.Required(CONF_DAILY_WEATHER_ENTITY): EntitySelector(
                EntitySelectorConfig(
                    domain="weather",
                    include_entities=daily_entities,
                ),
            ),
            vol.Optional(CONF_HOURLY_WEATHER_ENTITY): EntitySelector(
                EntitySelectorConfig(
                    domain="weather",
                    include_entities=hourly_entities,
                ),
            ),
            vol.Optional(CONF_WEATHER_TEMPERATURE_SENSOR): EntitySelector(
                EntitySelectorConfig(
                    domain="sensor",
                    include_entities=temperature_sensors,
                ),
            ),
            vol.Optional(
                CONF_WEATHER_LOCAL_PLACE_RADIUS,
                description={
                    "suggested_value": SERVICE_DEFAULTS.get(
                        CONF_WEATHER_LOCAL_PLACE_RADIUS,
                    ),
                },
            ): NullableNumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=20000,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="km",
                ),
            ),
            vol.Optional(
                CONF_WEATHER_BOTH_UNITS,
                default=SERVICE_DEFAULTS.get(CONF_WEATHER_BOTH_UNITS),
            ): bool,
        },
    )


async def get_brave_search_schema(
    hass: HomeAssistant,
) -> vol.Schema:
    """Return the static schema for Brave Search configuration."""
    return await get_brave_schema(hass, is_llm_context_search=False)


async def get_brave_llm_schema(
    hass: HomeAssistant,
) -> vol.Schema:
    """Return the static schema for Brave Search configuration."""
    return await get_brave_schema(hass, is_llm_context_search=True)


def get_timer_device_id(hass: HomeAssistant) -> str | None:
    """Return a timer-capable device id, if one is available."""
    device_reg = dr.async_get(hass)
    for device in device_reg.devices.values():
        if async_device_supports_timers(hass, device.id):
            return device.id

    return None


async def enumerate_tools(hass: HomeAssistant) -> list[llm.Tool]:
    """Enumerate available tools for the Assist API."""
    tools: dict[str, llm.Tool] = {}
    llm_contexts = [LLMContext(DOMAIN, None, None, "conversation", None)]
    if timer_device_id := get_timer_device_id(hass):
        llm_contexts.append(
            LLMContext(DOMAIN, None, None, "conversation", timer_device_id)
        )

    apis = llm.async_get_apis(hass)
    for api in apis:
        # For simplicity lets just enumerate directly from assist, as otherwise our own internal filtering may get in the way of this
        if api.id != llm.LLM_API_ASSIST:
            continue

        for llm_context in llm_contexts:
            api_instance = await api.async_get_api_instance(
                llm_context,
            )
            for tool in api_instance.tools:
                tools.setdefault(tool.name, tool)

    return sorted(tools.values(), key=lambda tool: tool.name)


async def get_home_control_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the static schema for Home Control configuration."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_ENTITY_HISTORY_ENABLED,
                default=SERVICE_DEFAULTS.get(CONF_ENTITY_HISTORY_ENABLED, True),
            ): bool,
            vol.Optional(
                CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
                default=SERVICE_DEFAULTS.get(
                    CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED, False
                ),
            ): bool,
            data_entry_flow.Optional(
                CONF_HOME_CONTROL_PROMPT_TEMPLATE,
                default=CONF_HOME_CONTROL_DEFAULT_PROMPT_TEMPLATE,
                visible={
                    "field": CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED,
                    "value": True,
                },
            ): TemplateSelector(),
            vol.Required(CONF_HOME_CONTROL_DISABLED_TOOLS, default=[]): SelectSelector(
                SelectSelectorConfig(
                    options=[tool.name for tool in await enumerate_tools(hass)],
                    multiple=True,
                    mode=SelectSelectorMode.DROPDOWN,
                ),
            ),
        },
    )


SEARCH_STEP_ORDER = {
    STEP_USER: [None, get_step_user_data_schema],
    STEP_BRAVE: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_BRAVE,
        get_brave_search_schema,
    ],
    STEP_BRAVE_LLM: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_BRAVE_LLM,
        get_brave_llm_schema,
    ],
    STEP_SEARXNG: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_SEARXNG,
        get_searxng_schema,
    ],
    STEP_TAVILY: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_TAVILY,
        get_tavily_schema,
    ],
    STEP_KEENABLE: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_KEENABLE,
        get_keenable_schema,
    ],
    STEP_SPECSTREAM: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_SPECSTREAM,
        get_specstream_schema,
    ],
    STEP_SEARCHAPI: [
        lambda data: data.get(CONF_SEARCH_PROVIDER) == CONF_SEARCH_PROVIDER_SEARCHAPI,
        get_searchapi_schema,
    ],
    STEP_GOOGLE_API_KEY: [
        lambda data: (
            data.get(CONF_GOOGLE_PLACES_ENABLED)
            or data.get(CONF_GOOGLE_ROUTES_ENABLED)
            or data.get(CONF_YOUTUBE_ENABLED)
        ),
        get_google_api_key_schema,
    ],
    STEP_GOOGLE_PLACES: [CONF_GOOGLE_PLACES_ENABLED, get_google_places_schema],
    STEP_GOOGLE_ROUTES: [CONF_GOOGLE_ROUTES_ENABLED, get_google_routes_schema],
    STEP_WIKIPEDIA: [CONF_WIKIPEDIA_ENABLED, get_wikipedia_schema],
}

WEATHER_STEP_ORDER = {
    STEP_CONFIGURE_WEATHER: [None, None],
    STEP_WEATHER: [CONF_WEATHER_ENABLED, get_weather_schema],
}

BASIC_UTILITIES_STEP_ORDER = {
    STEP_CONFIGURE_BASIC_UTILITIES: [None, None],
    STEP_BASIC_UTILITIES: [CONF_BASIC_UTILITIES_ENABLED, get_basic_utilities_schema],
}

INITIAL_CONFIG_STEP_ORDER = {
    **SEARCH_STEP_ORDER,
    STEP_WEATHER: [CONF_WEATHER_ENABLED, get_weather_schema],
    STEP_BASIC_UTILITIES: [CONF_BASIC_UTILITIES_ENABLED, get_basic_utilities_schema],
    STEP_HOME_CONTROL: [CONF_HOME_CONTROL_ENABLED, get_home_control_schema],
}


def get_next_step(
    current_step: str,
    config_data: dict,
    step_order: dict,
) -> tuple[str, Callable] | None:
    """Determine the next configuration step."""
    keys = list(step_order.keys())
    try:
        start = keys.index(current_step) + 1
    except ValueError:
        return None

    for key in keys[start:]:
        config_key, schema_func = step_order[key]

        if (
            config_key is None
            or (isinstance(config_key, str) and config_data.get(config_key))
            or (isinstance(config_key, types.FunctionType) and config_key(config_data))
        ):
            return key, schema_func

    return None


class LlmIntentsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for the Tools for Assist integration."""

    VERSION = CONFIG_VERSION_4

    def __init__(self) -> None:
        """Initialize the config flow."""
        self.user_selections: dict[str, Any] = {}
        self.config_data: dict[str, Any] = {}

    async def handle_step(
        self,
        current_step: str,
        user_input: dict[str, Any] | None,
    ) -> FlowResult:
        """Handle a configuration step."""
        if user_input is None:
            return self.async_show_form(step_id=current_step)

        self.config_data.update(user_input)
        merge_provider_api_keys_from_input(self.config_data, user_input)

        # Check if we need to configure other services
        next_step = get_next_step(
            current_step,
            self.user_selections,
            INITIAL_CONFIG_STEP_ORDER,
        )
        if next_step:
            step_id, schema_func = next_step
            schema = await schema_func(self.hass)
            return self.async_show_form(
                step_id=step_id,
                data_schema=schema,
            )

        # All done, create the entry
        return self.async_create_entry(title=ADDON_NAME, data=self.config_data)

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle the initial configuration step for the user."""
        # Check if entry already exists
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is None:
            # Display the main menu with checkboxes for Brave, Google Places, and Wikipedia

            schema = get_step_user_data_schema(self.hass)
            return self.async_show_form(
                step_id=STEP_USER,
                data_schema=schema,
            )
        # Store user selections
        self.user_selections = user_input.copy()
        self.config_data.update(user_input)

        # Set a unique ID for this integration instance
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        # Handle each service configuration based on user selection

        next_step = get_next_step(STEP_USER, user_input, INITIAL_CONFIG_STEP_ORDER)
        if next_step:
            step_id, schema_func = next_step
            schema = await schema_func(self.hass)
            return self.async_show_form(
                step_id=step_id,
                data_schema=schema,
            )

        # If no service is selected, create the entry with the selected data
        return self.async_create_entry(
            title=ADDON_NAME,
            data=self.config_data,
            options={},
        )

    async def async_step_brave(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Brave configuration step."""
        return await self.handle_step(STEP_BRAVE, user_input)

    async def async_step_brave_llm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Brave LLM Context Search configuration step."""
        return await self.handle_step(STEP_BRAVE_LLM, user_input)

    async def async_step_searxng(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle SearXNG configuration step."""
        return await self.handle_step(STEP_SEARXNG, user_input)

    async def async_step_tavily(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Tavily configuration step."""
        return await self.handle_step(STEP_TAVILY, user_input)

    async def async_step_keenable(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Keenable configuration step."""
        return await self.handle_step(STEP_KEENABLE, user_input)

    async def async_step_specstream(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle SpecStream configuration step."""
        return await self.handle_step(STEP_SPECSTREAM, user_input)

    async def async_step_searchapi(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle SearchApi configuration step."""
        return await self.handle_step(STEP_SEARCHAPI, user_input)

    async def async_step_google_api_key(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Google API key configuration step."""
        return await self.handle_step(STEP_GOOGLE_API_KEY, user_input)

    async def async_step_google_places(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Google Places configuration step."""
        return await self.handle_step(STEP_GOOGLE_PLACES, user_input)

    async def async_step_google_routes(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle Google Routes configuration step."""
        return await self.handle_step(STEP_GOOGLE_ROUTES, user_input)

    async def async_step_wikipedia(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Wikipedia configuration step."""
        return await self.handle_step(STEP_WIKIPEDIA, user_input)

    async def async_step_weather(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Weather configuration step."""
        if user_input is not None:
            self.config_data[CONF_WEATHER_LOCAL_PLACE_RADIUS] = None
        return await self.handle_step(STEP_WEATHER, user_input)

    async def async_step_basic_utilities(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Basic Utilities configuration step."""
        return await self.handle_step(STEP_BASIC_UTILITIES, user_input)

    async def async_step_home_control(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle Home Control (override Assist) configuration step in initial config flow."""
        return await self.handle_step(STEP_HOME_CONTROL, user_input)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Provide an options flow for existing entries."""
        return LlmIntentsOptionsFlow(config_entry)


class LlmIntentsOptionsFlow(config_entries.OptionsFlowWithReload):
    """Handle an options flow for an existing Tools for Assist config entry."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize the options flow with the existing entry."""
        super().__init__()
        self._config_entry = config_entry
        self.user_selections: dict[str, Any] = {}
        self.config_data = {
            **self.config_entry.data,
            **(self.config_entry.options or {}),
        }

    @property
    def config_entry(self) -> ConfigEntry:
        """Return the config entry."""
        return self._config_entry

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Present a menu to configure services the integration."""
        if user_input is None:
            return self.async_show_menu(
                step_id=STEP_INIT,
                menu_options=[
                    STEP_CONFIGURE_BASIC_UTILITIES,
                    STEP_HOME_CONTROL,
                    STEP_CONFIGURE_SEARCH,
                    STEP_CONFIGURE_WEATHER,
                ],
            )
        return None

    async def async_step_configure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle the configure menu option."""
        if user_input is not None:
            self.config_data[CONF_SEARCH_PROVIDER] = None

        if user_input is None:
            schema_dict = {
                vol.Optional(
                    CONF_SEARCH_PROVIDER,
                ): SelectSelector(
                    SelectSelectorConfig(
                        mode=SelectSelectorMode.DROPDOWN,
                        options=options_to_selections_dict(CONF_SEARCH_PROVIDERS),
                    ),
                ),
                vol.Optional(
                    CONF_GOOGLE_PLACES_ENABLED,
                    default=False,
                ): bool,
                vol.Optional(
                    CONF_GOOGLE_ROUTES_ENABLED,
                    default=False,
                ): bool,
                vol.Optional(
                    CONF_YOUTUBE_ENABLED,
                    default=False,
                ): bool,
                vol.Optional(
                    CONF_WIKIPEDIA_ENABLED,
                    default=False,
                ): bool,
            }
            schema = vol.Schema(schema_dict)

            schema = self.add_suggested_values_to_schema(schema, self.config_data)
            return self.async_show_form(
                step_id=STEP_CONFIGURE_SEARCH,
                data_schema=schema,
            )

        # Store user selections and existing data
        self.user_selections = user_input.copy()
        self.config_data.update(user_input)
        merge_provider_api_keys_from_input(self.config_data, user_input)

        next_step = get_next_step(STEP_USER, user_input, SEARCH_STEP_ORDER)
        if next_step:
            step_id, schema_func = next_step
            schema = await schema_func(self.hass)
            schema = self.add_suggested_values_to_schema(
                schema,
                expand_config_for_schema(self.config_data),
            )
            return self.async_show_form(
                step_id=step_id,
                data_schema=schema,
            )

        # No services selected, just update with current selections
        return self.async_create_entry(data=self.config_data)

    async def async_step_configure_weather(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle the configure menu option."""
        data = self.config_entry.data
        opts = self.config_entry.options or {}
        defaults = {**data, **opts}

        if user_input is None:
            schema_dict = {
                vol.Optional(
                    CONF_WEATHER_ENABLED,
                    default=defaults.get(CONF_WEATHER_ENABLED, False),
                ): bool,
            }
            schema = vol.Schema(schema_dict)
            return self.async_show_form(
                step_id=STEP_CONFIGURE_WEATHER,
                data_schema=schema,
            )

        # Store user selections and existing data
        self.user_selections = user_input.copy()
        self.config_data.update(user_input)

        next_step = get_next_step(
            STEP_CONFIGURE_WEATHER,
            user_input,
            WEATHER_STEP_ORDER,
        )
        if next_step:
            step_id, schema_func = next_step
            schema = await schema_func(self.hass)
            schema = self.add_suggested_values_to_schema(schema, defaults)
            return self.async_show_form(
                step_id=step_id,
                data_schema=schema,
            )

        # No services selected, just update with current selections
        return self.async_create_entry(data=self.config_data)

    async def handle_step(
        self,
        current_step: str,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle the current configuration step."""
        if user_input is None:
            opts = {**self.config_entry.data, **(self.config_entry.options or {})}
            _, schema_func = SEARCH_STEP_ORDER[current_step]
            schema = await schema_func(self.hass)
            schema = self.add_suggested_values_to_schema(
                schema,
                expand_config_for_schema(opts),
            )
            return self.async_show_form(
                step_id=current_step,
                data_schema=schema,
            )

        self.config_data.update(user_input)
        merge_provider_api_keys_from_input(self.config_data, user_input)

        next_step = get_next_step(current_step, self.user_selections, SEARCH_STEP_ORDER)
        opts = {**self.config_entry.data, **(self.config_entry.options or {})}
        if next_step:
            step_id, schema_func = next_step
            schema = await schema_func(self.hass)
            schema = self.add_suggested_values_to_schema(
                schema,
                expand_config_for_schema(opts),
            )
            return self.async_show_form(
                step_id=step_id,
                data_schema=schema,
            )

        return self.async_create_entry(data=self.config_data)

    async def async_step_brave(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Brave configuration step in options flow."""
        if user_input is not None:
            self.config_data[CONF_BRAVE_COUNTRY_CODE] = None
            self.config_data[CONF_BRAVE_TIMEZONE] = None

        return await self.handle_step(STEP_BRAVE, user_input)

    async def async_step_brave_llm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Brave LLM Context Search configuration step in options flow."""
        if user_input is not None:
            self.config_data[CONF_BRAVE_COUNTRY_CODE] = None
            self.config_data[CONF_BRAVE_TIMEZONE] = None

        return await self.handle_step(STEP_BRAVE_LLM, user_input)

    async def async_step_searxng(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle SearXNG configuration step in options flow."""
        return await self.handle_step(STEP_SEARXNG, user_input)

    async def async_step_tavily(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Tavily configuration step in options flow."""
        if user_input is not None:
            # A cleared select arrives as a missing key and the flow merges the
            # submission over what is stored, so the country has to be seeded
            # here to be clearable at all. The Brave steps do the same.
            self.config_data[CONF_TAVILY_COUNTRY] = None

        return await self.handle_step(STEP_TAVILY, user_input)

    async def async_step_keenable(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Keenable configuration step in options flow."""
        return await self.handle_step(STEP_KEENABLE, user_input)

    async def async_step_specstream(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle SpecStream configuration step in options flow."""
        return await self.handle_step(STEP_SPECSTREAM, user_input)

    async def async_step_searchapi(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle SearchApi configuration step in options flow."""
        if user_input is not None:
            self.config_data[CONF_SEARCHAPI_COUNTRY_CODE] = None

        return await self.handle_step(STEP_SEARCHAPI, user_input)

    async def async_step_google_api_key(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Google API key configuration step in options flow."""
        return await self.handle_step(STEP_GOOGLE_API_KEY, user_input)

    async def async_step_google_places(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Google Places configuration step in options flow."""
        return await self.handle_step(STEP_GOOGLE_PLACES, user_input)

    async def async_step_google_routes(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle Google Routes configuration step in options flow."""
        return await self.handle_step(STEP_GOOGLE_ROUTES, user_input)

    async def async_step_wikipedia(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Wikipedia configuration step in options flow."""
        return await self.handle_step(STEP_WIKIPEDIA, user_input)

    async def async_step_configure_basic_utilities(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle the configure basic utilities menu option."""
        data = self.config_entry.data
        opts = self.config_entry.options or {}
        defaults = {**data, **opts}

        if user_input is None:
            schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_BASIC_UTILITIES_ENABLED,
                        default=defaults.get(CONF_BASIC_UTILITIES_ENABLED, False),
                    ): bool,
                },
            )
            return self.async_show_form(
                step_id=STEP_CONFIGURE_BASIC_UTILITIES,
                data_schema=schema,
            )

        self.user_selections = user_input.copy()
        self.config_data.update(user_input)

        next_step = get_next_step(
            STEP_CONFIGURE_BASIC_UTILITIES,
            user_input,
            BASIC_UTILITIES_STEP_ORDER,
        )
        if next_step:
            step_id, schema_func = next_step
            schema = await schema_func(self.hass)
            schema = self.add_suggested_values_to_schema(schema, defaults)
            return self.async_show_form(
                step_id=step_id,
                data_schema=schema,
            )

        return self.async_create_entry(data=self.config_data)

    async def async_step_basic_utilities(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Basic Utilities tool toggles step in options flow."""
        if user_input is None:
            opts = {**self.config_entry.data, **(self.config_entry.options or {})}
            schema = await get_basic_utilities_schema(self.hass)
            schema = self.add_suggested_values_to_schema(schema, opts)
            return self.async_show_form(
                step_id=STEP_BASIC_UTILITIES,
                data_schema=schema,
            )

        self.config_data.update(user_input)
        return self.async_create_entry(data=self.config_data)

    async def async_step_weather(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> FlowResult:
        """Handle Weather configuration step in options flow."""
        if user_input:
            # The config dict .update wont remove values where they arent present in the update data
            # Without a selection our dict will not contain a value for this, so lets just clear it here and itll be updated in .handle_step by existing logic if a value exists
            self.config_data[CONF_HOURLY_WEATHER_ENTITY] = None
            self.config_data[CONF_WEATHER_TEMPERATURE_SENSOR] = None
            self.config_data[CONF_WEATHER_LOCAL_PLACE_RADIUS] = None
        return await self.handle_step(STEP_WEATHER, user_input)

    async def async_step_home_control(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.FlowResult:
        """Handle Home Control (override Assist) configuration step in options flow."""
        if user_input is None:
            opts = {**self.config_entry.data, **(self.config_entry.options or {})}
            base_schema = await get_home_control_schema(self.hass)
            schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_HOME_CONTROL_ENABLED,
                        default=opts.get(CONF_HOME_CONTROL_ENABLED, False),
                    ): bool,
                    **base_schema.schema,
                },
            )

            current_tools = {tool.name for tool in await enumerate_tools(self.hass)}
            disabled_tools = opts.get(CONF_HOME_CONTROL_DISABLED_TOOLS, [])
            opts[CONF_HOME_CONTROL_DISABLED_TOOLS] = [
                tool for tool in disabled_tools if tool in current_tools
            ]

            schema = self.add_suggested_values_to_schema(schema, opts)
            return self.async_show_form(
                step_id=STEP_HOME_CONTROL,
                data_schema=schema,
            )

        if not user_input.get(CONF_HOME_CONTROL_CUSTOM_PROMPT_ENABLED, False):
            # A hidden field is omitted from user_input, so clear any stale
            # prompt value that would otherwise linger in the options.
            self.config_data.pop(CONF_HOME_CONTROL_PROMPT_TEMPLATE, None)

        self.config_data.update(user_input)
        return self.async_create_entry(data=self.config_data)
