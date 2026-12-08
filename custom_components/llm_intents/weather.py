"""Weather forecast tool."""

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta, tzinfo
from http import HTTPStatus
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import voluptuous as vol
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.llm import ToolResult
from homeassistant.util import location as location_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .base_tool import BaseTool
from .const import (
    CONF_DAILY_WEATHER_ENTITY,
    CONF_HOURLY_WEATHER_ENTITY,
    CONF_WEATHER_BOTH_UNITS,
    CONF_WEATHER_LOCAL_PLACE_RADIUS,
    CONF_WEATHER_TEMPERATURE_SENSOR,
    SERVICE_DEFAULTS,
)

_LOGGER = logging.getLogger(__name__)

# Open-Meteo endpoints, used for locations that have no weather entity.
# Free for non-commercial use and requires no API key.
OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# Several geocoding candidates are fetched so that a nearby match can be
# preferred over a more populous namesake elsewhere in the world.
GEOCODING_RESULT_COUNT = 10

UNIT_CELSIUS = "celsius"
UNIT_FAHRENHEIT = "fahrenheit"

# The tool's `unit` argument values, mapped to Home Assistant's own constants.
# The unit constant doubles as the symbol used when reporting a temperature.
UNIT_ARG_TO_HA: dict[str, str] = {
    UNIT_CELSIUS: UnitOfTemperature.CELSIUS,
    UNIT_FAHRENHEIT: UnitOfTemperature.FAHRENHEIT,
}

# The same mapping inverted, for the Open-Meteo request parameter. Open-Meteo
# returns temperatures in whichever unit it is asked for, so asking it for the
# unit being reported in means its data never needs converting afterwards.
HA_TO_UNIT_ARG: dict[str, str] = {
    ha_unit: arg for arg, ha_unit in UNIT_ARG_TO_HA.items()
}

# WMO weather interpretation codes mapped to the same condition wording that
# weather entities report. https://open-meteo.com/en/docs#weathervariables
WMO_CONDITIONS: dict[int, str] = {
    0: "clear",
    1: "mainly clear",
    2: "partly cloudy",
    3: "cloudy",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snowfall",
    73: "moderate snowfall",
    75: "heavy snowfall",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}

# Precipitation chance thresholds for friendly categorization
PRECIPITATION_THRESHOLDS: dict[int, str] = {
    0: "none",
    5: "very unlikely",
    15: "unlikely",
    30: "possible",
    50: "moderate",
    70: "likely",
    85: "very likely",
    95: "extremely likely",
    100: "almost guaranteed",
}


class WeatherToolError(Exception):
    """Base exception for weather tool errors."""

    def __init__(self, message: str = "Weather tool encountered an error") -> None:
        """Init exception with default message."""
        super().__init__(message)


class WeatherEntityNotFoundError(WeatherToolError):
    """Raised when a weather entity is not found."""

    def __init__(self, message: str = "Weather entity not found") -> None:
        """Init exception with default message."""
        super().__init__(message)


class ForecastRetrievalError(WeatherToolError):
    """Raised when forecast data cannot be retrieved."""

    def __init__(self, message: str = "Failed to retrieve forecast") -> None:
        """Init exception with default message."""
        super().__init__(message)


def _friendly_precipitation_chance(precipitation_chance: int) -> str:
    """Format the precipitation chance into string categories for the LLM."""
    for threshold, value in PRECIPITATION_THRESHOLDS.items():
        if precipitation_chance <= threshold:
            return value
    return PRECIPITATION_THRESHOLDS[100]


class WeatherAttribute:
    """Represent a weather attribute."""

    def __init__(
        self,
        key: str,
        name: str,
        formatter: Callable[[Any], str] | None = None,
    ) -> None:
        """Init our WeatherAttribute."""
        super().__init__()
        self.formatter = formatter
        self.key: str = key
        self.name: str = name


def _build_attributes(
    attribute_list: list[WeatherAttribute],
    weather_data: dict,
) -> list[str]:
    """Build our attributes in a friendly manner for the LLM."""
    output = []
    for attribute in attribute_list:
        if attribute.key in weather_data:
            attr_data = weather_data.get(attribute.key)
            if attr_data is None:
                continue
            output.append(
                f"  {attribute.name}: {attribute.formatter(attr_data) if attribute.formatter else attr_data}",
            )
    return output


def _at_index(values: list, index: int) -> Any:
    """Return the value at an index, or None when the list does not reach it."""
    return values[index] if index < len(values) else None


def _report_units(
    source_unit: str | None,
    requested_unit: str | None,
    both_units: bool,
) -> list[str]:
    """
    Return the units a temperature is reported in, or none when unknown.

    Single-unit output uses the requested unit, falling back to the unit the
    source data is already in. Reporting both units leads with the one asked
    for, else the source unit. Without a known unit to start from there is
    nothing to label or convert, so the value is reported as-is.
    """
    primary = requested_unit or source_unit
    if primary is None:
        return []
    if not both_units:
        return [primary]
    if primary == UnitOfTemperature.FAHRENHEIT:
        return [UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS]
    return [UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT]


def _convert_temperature(
    temperature: float,
    source_unit: str | None,
    target_unit: str,
) -> float:
    """Convert a temperature into a unit, when its own unit is known."""
    if source_unit is None or source_unit == target_unit:
        return temperature
    return TemperatureConverter.convert(temperature, source_unit, target_unit)


def _format_temperature(
    *,
    value: float | str | None,
    source_unit: str | None,
    requested_unit: str | None,
    both_units: bool = False,
) -> str | int | None:
    """
    Render a temperature for the LLM.

    Values are labelled with their unit symbol whenever the unit is known,
    converting into the requested unit (or both units when configured) as
    needed.
    """
    if value is None:
        return None

    temperature = float(value)
    units = _report_units(source_unit, requested_unit, both_units)
    if not units:
        return round(temperature)

    return " / ".join(
        f"{round(_convert_temperature(temperature, source_unit, unit))}{unit}"
        for unit in units
    )


def _format_temperature_range(
    *,
    high: float | str | None,
    low: float | str | None,
    source_unit: str | None,
    requested_unit: str | None,
    both_units: bool = False,
) -> str | int | None:
    """
    Render a high and low temperature pair, as the daily forecast does.

    When both units are reported, each unit gets its own complete range so a
    low is never read against a high in the other unit.
    """
    units = _report_units(source_unit, requested_unit, both_units)
    if high is None or len(units) <= 1:
        high_text = _format_temperature(
            value=high,
            source_unit=source_unit,
            requested_unit=requested_unit,
        )
        low_text = _format_temperature(
            value=low,
            source_unit=source_unit,
            requested_unit=requested_unit,
        )
        if low_text is None:
            return high_text
        return f"{low_text} - {high_text}"

    return " / ".join(
        str(
            _format_temperature_range(
                high=high,
                low=low,
                source_unit=source_unit,
                requested_unit=unit,
            ),
        )
        for unit in units
    )


def _forecast_attributes() -> list[WeatherAttribute]:
    """Build the attribute list shared by the forecast output formats."""
    return [
        WeatherAttribute(key="condition", name="General Condition", formatter=None),
        WeatherAttribute(
            key="precipitation_probability",
            name="Chance of Precipitation",
            formatter=_friendly_precipitation_chance,
        ),
    ]


class WeatherForecastTool(BaseTool):
    """Tool for weather forecast data."""

    name = "get_weather_forecast"
    description = (
        "Use this tool to retrieve weather forecasts from now up until a week in advance.\n"
        "If the user requests data for `tonight`, use the `today` argument.\n"
        "Cannot be used to retrieve past or historic weather data: local sensor history can be queried via the device history tool."
    )
    prompt_description = None

    parameters = vol.Schema(
        {
            vol.Required(
                "range",
                description="Specify whether to receive data for the week ahead, or for a particular upcoming day",
            ): vol.In(
                [
                    "week",
                    "today",
                    "tomorrow",
                    "monday",
                    "tuesday",
                    "wednesday",
                    "thursday",
                    "friday",
                    "saturday",
                    "sunday",
                ],
            ),
            vol.Optional(
                "location",
                description=(
                    "Optional place name, such as a city or town, to retrieve the "
                    "weather for. Omit this to use the local weather entities "
                    "configured in Home Assistant."
                ),
            ): str,
            vol.Optional(
                "unit",
                description=(
                    "Optional temperature unit to report in, when the user asks "
                    "for one specifically. Omit this to use the configured "
                    "weather entity's unit."
                ),
            ): vol.In([UNIT_CELSIUS, UNIT_FAHRENHEIT]),
        },
    )

    annotations = llm.ToolAnnotations(
        read_only=True,
        destructive=False,
        idempotent=False,
        open_world=False,
    )

    @staticmethod
    def _find_target_date(
        date_range: str,
        now: datetime | None = None,
    ) -> date | None:
        """Find our target date based on the input."""
        if now is None:
            now = datetime.now().astimezone()

        # Determine target date
        if date_range.lower() == "today":
            target_date = now.date()
        elif date_range.lower() == "tomorrow":
            target_date = (now + timedelta(days=1)).date()
        else:
            # Map weekday names to numbers
            weekdays = {
                "monday": 0,
                "tuesday": 1,
                "wednesday": 2,
                "thursday": 3,
                "friday": 4,
                "saturday": 5,
                "sunday": 6,
            }
            target_weekday = weekdays.get(date_range.lower())
            if target_weekday is None:
                return None

            # Find next matching weekday (not necessarily next calendar week)
            days_ahead = (target_weekday - now.weekday() + 7) % 7
            if days_ahead == 0:
                target_date = now.date()
            else:
                target_date = (now + timedelta(days=days_ahead)).date()
        return target_date

    @staticmethod
    def _filter_forecast_by_day(forecast: list[dict], target_date: date) -> list[dict]:
        """Filter forecast entries for the target date."""
        result = []
        for entry in forecast:
            dt = datetime.fromisoformat(entry["datetime"]).astimezone()
            if dt.date() == target_date:
                result.append(entry)

        return result

    @staticmethod
    def _format_time(iso_str: str) -> str:
        """Format our time nicely for the LLM."""
        dt = datetime.fromisoformat(iso_str).astimezone()
        next_hour = dt + timedelta(hours=1)
        return next_hour.strftime("%-I%p").lower()

    @staticmethod
    def _format_date(iso_str: str) -> str:
        """Format our date nicely for the LLM."""
        dt = datetime.fromisoformat(iso_str).astimezone()
        now = datetime.now().astimezone()
        date = dt.strftime("%A")

        if now.date() == dt.date():
            return f"Today ({date})"

        return date

    def has_twice_daily_data(self, entity_id: str) -> bool:
        """Check if our daily entity data provides twice-daily data."""
        entity = self.hass.states.get(entity_id)
        if entity is None:
            message = f"Weather entity {entity_id} not found."
            raise WeatherEntityNotFoundError(message)
        features = entity.attributes.get("supported_features", 0)
        return bool(features & WeatherEntityFeature.FORECAST_TWICE_DAILY)

    def _entity_temperature_unit(self, entity_id: str) -> str | None:
        """
        Return the unit a weather entity reports its temperatures in.

        The forecast service converts entity data into this same unit, so it
        is the unit the forecast values themselves are already in.
        """
        entity = self.hass.states.get(entity_id)
        if entity is None:
            return None
        unit = entity.attributes.get("temperature_unit")
        return unit if isinstance(unit, str) else None

    @property
    def _both_units(self) -> bool:
        """Whether every temperature is reported in both celsius and fahrenheit."""
        return bool(
            self.config.get(
                CONF_WEATHER_BOTH_UNITS,
                SERVICE_DEFAULTS[CONF_WEATHER_BOTH_UNITS],
            ),
        )

    def _configured_temperature_unit(self) -> str | None:
        """Return the unit configured on the weather entities, if available."""
        for key in (CONF_DAILY_WEATHER_ENTITY, CONF_HOURLY_WEATHER_ENTITY):
            entity_id = self.config.get(key)
            if entity_id:
                unit = self._entity_temperature_unit(entity_id)
                if unit in HA_TO_UNIT_ARG:
                    return unit
        sensor_id = self.config.get(CONF_WEATHER_TEMPERATURE_SENSOR)
        if sensor_id:
            sensor_state = self.hass.states.get(sensor_id)
            if sensor_state is not None:
                unit = sensor_state.attributes.get("unit_of_measurement")
                if unit in HA_TO_UNIT_ARG:
                    return unit
        return None

    def _open_meteo_unit(self, requested_unit: str | None) -> str:
        """
        Return the unit Open-Meteo is asked for, and so returns its data in.

        Asking for the unit being reported in means single-unit data arrives
        ready to report and never needs converting.
        """
        unit = (
            requested_unit
            or self._configured_temperature_unit()
            or self.hass.config.units.temperature_unit
        )
        return unit if unit in HA_TO_UNIT_ARG else UnitOfTemperature.CELSIUS

    async def _get_daily_forecast(
        self,
        hass: HomeAssistant,
        entity_id: str,
        target_date: date | None,
        requested_unit: str | None = None,
    ) -> str:
        """Build the daily forecast data."""
        forecast = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "daily"},
            blocking=True,
            return_response=True,
        )
        forecast = forecast.get(entity_id, {}).get("forecast")
        if not forecast:
            raise ForecastRetrievalError

        if target_date:
            forecast = self._filter_forecast_by_day(forecast, target_date)

        source_unit = self._entity_temperature_unit(entity_id)
        daily_attributes = [
            WeatherAttribute(key="condition", name="General Condition", formatter=None),
            WeatherAttribute(
                key="precipitation_probability",
                name="Chance of Precipitation",
                formatter=_friendly_precipitation_chance,
            ),
        ]

        output = []
        for day in forecast:
            temperature = _format_temperature_range(
                high=day["temperature"],
                low=day.get("templow"),
                source_unit=source_unit,
                requested_unit=requested_unit,
                both_units=self._both_units,
            )
            output.append(
                "\n".join(
                    [
                        f"- Date: {self._format_date(day['datetime'])}",
                        f"  Temperature: {temperature}",
                        *_build_attributes(daily_attributes, day),
                    ],
                ),
            )

        return "\n".join(output)

    async def _get_twice_daily_forecast(
        self,
        hass: HomeAssistant,
        entity_id: str,
        target_date: date | None,
        requested_unit: str | None = None,
    ) -> str:
        """Build the twice daily forecast data."""
        forecast = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "twice_daily"},
            blocking=True,
            return_response=True,
        )
        forecast = forecast.get(entity_id, {}).get("forecast")
        if not forecast:
            raise ForecastRetrievalError

        if target_date:
            forecast = self._filter_forecast_by_day(forecast, target_date)

        source_unit = self._entity_temperature_unit(entity_id)
        daily_attributes = [
            WeatherAttribute(key="condition", name="General Condition", formatter=None),
            WeatherAttribute(
                key="precipitation_probability",
                name="Chance of Precipitation",
                formatter=_friendly_precipitation_chance,
            ),
        ]

        output = []
        for day in forecast:
            temperature = _format_temperature_range(
                high=day["temperature"],
                low=day.get("templow"),
                source_unit=source_unit,
                requested_unit=requested_unit,
                both_units=self._both_units,
            )
            output.append(
                "\n".join(
                    [
                        f"- Date: {self._format_date(day['datetime'])} {'daytime' if day['is_daytime'] else 'nighttime'}",
                        f"  Temperature: {temperature}",
                        *_build_attributes(daily_attributes, day),
                    ],
                ),
            )
        return "\n".join(output)

    async def _get_hourly_forecast(
        self,
        hass: HomeAssistant,
        entity_id: str,
        target_date: date,
        requested_unit: str | None = None,
    ) -> str:
        """Build the hourly forecast data."""
        forecast = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "hourly"},
            blocking=True,
            return_response=True,
        )
        forecast = forecast.get(entity_id, {}).get("forecast")
        if not forecast:
            raise ForecastRetrievalError

        forecast = self._filter_forecast_by_day(forecast, target_date)

        source_unit = self._entity_temperature_unit(entity_id)
        hourly_attributes = [
            WeatherAttribute(name="General Condition", key="condition", formatter=None),
            WeatherAttribute(
                name="Chance of Precipitation",
                key="precipitation_probability",
                formatter=_friendly_precipitation_chance,
            ),
        ]

        output = []
        for hour in forecast:
            temperature = _format_temperature(
                value=hour["temperature"],
                source_unit=source_unit,
                requested_unit=requested_unit,
                both_units=self._both_units,
            )
            output.append(
                "\n".join(
                    [
                        f"- Time: {self._format_time(hour['datetime'])}",
                        f"  Temperature: {temperature}",
                        *_build_attributes(hourly_attributes, hour),
                    ],
                ),
            )

        return "\n".join(output)

    @staticmethod
    def _get_current_temperature_sensor_data(
        hass: HomeAssistant,
        temperature_entity_id: str,
        requested_unit: str | None = None,
        *,
        both_units: bool = False,
    ) -> str | None:
        output = []
        # Add current temperature from sensor if provided and this is today's forecast
        sensor_state = hass.states.get(temperature_entity_id)
        if sensor_state and sensor_state.state not in ("unknown", "unavailable"):
            try:
                raw_unit = sensor_state.attributes.get("unit_of_measurement")
                source_unit = raw_unit if isinstance(raw_unit, str) else None
                current_temp = _format_temperature(
                    value=sensor_state.state,
                    source_unit=source_unit,
                    requested_unit=requested_unit,
                    both_units=both_units,
                )
                output.append(
                    "\n".join(
                        [
                            "- Time: current",
                            f"  Temperature: {current_temp}",
                        ],
                    ),
                )
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "Could not parse temperature sensor value: %s",
                    sensor_state.state,
                )
                return None
        return "\n".join(output)

    @staticmethod
    def _condition_from_code(code: Any) -> str | None:
        """Translate a WMO weather interpretation code into condition wording."""
        if code is None:
            return None
        try:
            return WMO_CONDITIONS.get(int(code))
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _format_location_label(place: dict) -> str:
        """Build a human-readable label for a geocoded place."""
        name = place.get("name")
        region = place.get("admin1")
        country = place.get("country")

        parts = [name]
        if region and region != name:
            parts.append(region)
        if country:
            parts.append(country)

        return ", ".join(part for part in parts if part)

    @staticmethod
    def _place_timezone(place: dict) -> tzinfo | None:
        """Return the timezone a geocoded place reports, when it is usable."""
        timezone_str = place.get("timezone")
        if not timezone_str:
            return None

        try:
            return ZoneInfo(timezone_str)
        except (ZoneInfoNotFoundError, ValueError):
            _LOGGER.debug(
                "Open-Meteo returned an unusable timezone: %s",
                timezone_str,
            )
            return None

    @staticmethod
    def _format_remote_date(day_date: date, place_tz: tzinfo | None) -> str:
        """Format a date at the requested location nicely for the LLM."""
        day_name = day_date.strftime("%A")

        if day_date == datetime.now(place_tz).date():
            return f"Today ({day_name})"

        return day_name

    def _nearby_place(self, places: list[dict]) -> dict | None:
        """
        Return the closest of these places to home, if any is nearby at all.

        Place names repeat across the world, and Open-Meteo ranks its matches
        largely by population, so a local suburb loses to a distant city of
        the same name. A match close to this instance is therefore preferred,
        on the basis that somewhere nearby sharing the name is what was meant.
        Nothing nearby means the request is for somewhere genuinely distant,
        where Open-Meteo's own ranking is the better answer. How near counts
        as nearby is configurable, and leaving it unset turns this off.
        """
        radius_km = self.config.get(
            CONF_WEATHER_LOCAL_PLACE_RADIUS,
            SERVICE_DEFAULTS[CONF_WEATHER_LOCAL_PLACE_RADIUS],
        )
        if not radius_km or float(radius_km) <= 0:
            return None
        radius_metres = float(radius_km) * 1000

        home_latitude = self.hass.config.latitude
        home_longitude = self.hass.config.longitude

        nearby: list[tuple[float, dict]] = []
        for place in places:
            latitude = place.get("latitude")
            longitude = place.get("longitude")
            if latitude is None or longitude is None:
                continue
            metres = location_util.distance(
                home_latitude,
                home_longitude,
                latitude,
                longitude,
            )
            if metres is not None and metres <= radius_metres:
                nearby.append((metres, place))

        if not nearby:
            return None
        return min(nearby, key=lambda candidate: candidate[0])[1]

    async def _geocode_location(self, location: str) -> dict | None:
        """Resolve a place name to coordinates via Open-Meteo geocoding."""
        session = async_get_clientsession(self.hass)
        params = {
            "name": location,
            "count": GEOCODING_RESULT_COUNT,
            "language": "en",
            "format": "json",
        }

        async with session.get(OPEN_METEO_GEOCODING_URL, params=params) as resp:
            if resp.status != HTTPStatus.OK:
                _LOGGER.warning(
                    "Open-Meteo geocoding returned a HTTP %s error for '%s'",
                    resp.status,
                    location,
                )
                return None
            data = await resp.json()

        results = data.get("results") or []
        if not results:
            return None
        return self._nearby_place(results) or results[0]

    def _format_remote_daily_forecast(
        self,
        data: dict,
        target_date: date | None,
        place_tz: tzinfo | None,
        requested_unit: str | None = None,
    ) -> str:
        """Build the daily forecast data for a requested location."""
        daily = data.get("daily") or {}
        times = daily.get("time") or []
        highs = daily.get("temperature_2m_max") or []
        lows = daily.get("temperature_2m_min") or []
        codes = daily.get("weather_code") or []
        chances = daily.get("precipitation_probability_max") or []

        source_unit = self._open_meteo_unit(requested_unit)
        daily_attributes = _forecast_attributes()

        output = []
        for index, day_str in enumerate(times):
            day_date = date.fromisoformat(day_str)
            if target_date and day_date != target_date:
                continue

            high = _at_index(highs, index)
            if high is None:
                continue
            temperature = _format_temperature_range(
                high=high,
                low=_at_index(lows, index),
                source_unit=source_unit,
                requested_unit=requested_unit,
                both_units=self._both_units,
            )

            output.append(
                "\n".join(
                    [
                        f"- Date: {self._format_remote_date(day_date, place_tz)}",
                        f"  Temperature: {temperature}",
                        *_build_attributes(
                            daily_attributes,
                            {
                                "condition": self._condition_from_code(
                                    _at_index(codes, index),
                                ),
                                "precipitation_probability": _at_index(chances, index),
                            },
                        ),
                    ],
                ),
            )

        return "\n".join(output)

    def _format_remote_hourly_forecast(
        self,
        data: dict,
        target_date: date | None,
        place_tz: tzinfo | None = None,
        requested_unit: str | None = None,
    ) -> str:
        """Build the hourly forecast data for a requested location."""
        hourly = data.get("hourly") or {}
        times = hourly.get("time") or []
        temperatures = hourly.get("temperature_2m") or []
        codes = hourly.get("weather_code") or []
        chances = hourly.get("precipitation_probability") or []

        # Open-Meteo returns a whole day including the hours already gone,
        # whereas a weather entity only ever forecasts forwards. Elapsed
        # hours are dropped so that asking about "tonight" cannot be answered
        # with this morning's data. The hour in progress is kept, being the
        # period we are currently in. Times are naive and local to the place,
        # so the comparison is made against its wall clock.
        now_at_place = datetime.now(place_tz).replace(
            tzinfo=None,
            minute=0,
            second=0,
            microsecond=0,
        )

        source_unit = self._open_meteo_unit(requested_unit)
        hourly_attributes = _forecast_attributes()

        output = []
        for index, time_str in enumerate(times):
            # Requested with `timezone=auto`, so these are local to the place
            # being asked about rather than to this Home Assistant instance.
            entry_dt = datetime.fromisoformat(time_str)
            if target_date and entry_dt.date() != target_date:
                continue
            if entry_dt < now_at_place:
                continue

            value = _at_index(temperatures, index)
            if value is None:
                continue
            temperature = _format_temperature(
                value=value,
                source_unit=source_unit,
                requested_unit=requested_unit,
                both_units=self._both_units,
            )

            output.append(
                "\n".join(
                    [
                        f"- Time: {entry_dt.strftime('%-I%p').lower()}",
                        f"  Temperature: {temperature}",
                        *_build_attributes(
                            hourly_attributes,
                            {
                                "condition": self._condition_from_code(
                                    _at_index(codes, index),
                                ),
                                "precipitation_probability": _at_index(chances, index),
                            },
                        ),
                    ],
                ),
            )

        return "\n".join(output)

    def _format_remote_current_weather(
        self,
        data: dict,
        requested_unit: str | None = None,
    ) -> str | None:
        """Build the current weather entry for a requested location."""
        current = data.get("current") or {}
        value = current.get("temperature_2m")
        if value is None:
            return None

        source_unit = self._open_meteo_unit(requested_unit)
        temperature = _format_temperature(
            value=value,
            source_unit=source_unit,
            requested_unit=requested_unit,
            both_units=self._both_units,
        )
        return "\n".join(
            [
                "- Time: current",
                f"  Temperature: {temperature}",
                *_build_attributes(
                    _forecast_attributes(),
                    {
                        "condition": self._condition_from_code(
                            current.get("weather_code"),
                        ),
                    },
                ),
            ],
        )

    async def _get_remote_forecast(
        self,
        location: str,
        date_range: str,
        target_date: date | None,
        requested_unit: str | None = None,
    ) -> str | None:
        """Build the forecast data for a location that has no weather entity."""
        place = await self._geocode_location(location)
        if place is None:
            return None

        latitude = place.get("latitude")
        longitude = place.get("longitude")
        if latitude is None or longitude is None:
            return None

        # The requested day is resolved against the destination's own clock,
        # where "today" can be a different calendar date than it is here.
        place_tz = self._place_timezone(place)
        local_now = datetime.now(place_tz)
        if place_tz is not None and target_date is not None:
            target_date = self._find_target_date(date_range, local_now)

        params = {
            "latitude": latitude,
            "longitude": longitude,
            "timezone": "auto",
            "temperature_unit": HA_TO_UNIT_ARG[self._open_meteo_unit(requested_unit)],
        }

        # Matches the weather entity behaviour: a specific day is reported
        # hourly, while the week ahead is reported as daily summaries. Daily
        # data is always requested so that a day whose hours have all elapsed
        # can still fall back to its summary, as the entity path does.
        wants_hourly = date_range != "week" and target_date is not None
        is_today_at_place = target_date is not None and target_date == local_now.date()
        if is_today_at_place:
            params["current"] = "temperature_2m,weather_code"
        if wants_hourly:
            params["hourly"] = "temperature_2m,weather_code,precipitation_probability"
        params["daily"] = (
            "temperature_2m_max,temperature_2m_min,"
            "weather_code,precipitation_probability_max"
        )

        session = async_get_clientsession(self.hass)
        async with session.get(OPEN_METEO_FORECAST_URL, params=params) as resp:
            if resp.status != HTTPStatus.OK:
                _LOGGER.error(
                    "Open-Meteo forecast returned a HTTP %s error for '%s'",
                    resp.status,
                    location,
                )
                raise ForecastRetrievalError
            data = await resp.json()

        forecast = ""
        if wants_hourly:
            forecast = self._format_remote_hourly_forecast(
                data,
                target_date,
                place_tz,
                requested_unit,
            )
        if not forecast:
            forecast = self._format_remote_daily_forecast(
                data,
                target_date,
                place_tz,
                requested_unit,
            )
        if is_today_at_place:
            current_weather = self._format_remote_current_weather(
                data,
                requested_unit,
            )
            if current_weather:
                forecast = (
                    f"{current_weather}\n{forecast}" if forecast else current_weather
                )
        if not forecast:
            return None

        header = f"Weather for {self._format_location_label(place)}"
        if place_tz is not None:
            local_time_label = (
                f"{local_now.strftime('%A')}, {local_now.strftime('%-I:%M%p').lower()}"
            )
            header = f"{header} (local time: {local_time_label})"

        return f"{header}:\n{forecast}"

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> ToolResult:
        """Call the tool."""
        config_data = self.config

        date_range = tool_input.tool_args.get("range", "week").lower()
        location = tool_input.tool_args.get("location")
        unit_arg = tool_input.tool_args.get("unit")
        # Left as None unless the LLM asked for a unit, in which case the
        # forecast is converted into it and reported with its symbol.
        requested_unit = UNIT_ARG_TO_HA.get(unit_arg.lower()) if unit_arg else None
        _LOGGER.info(
            "Weather forecast for the period: %s (location: %s, unit: %s)",
            date_range,
            location or "local",
            requested_unit or "as configured",
        )

        try:
            # A weather entity cannot exist for every arbitrary place a user
            # might ask about, so a named location is served by Open-Meteo.
            if location:
                remote_forecast = await self._get_remote_forecast(
                    location,
                    date_range,
                    self._find_target_date(date_range),
                    requested_unit,
                )
                if not remote_forecast:
                    return ToolResult(
                        data={
                            "error": f"Could not find weather data for '{location}'",
                        },
                        error=True,
                    )
                return ToolResult(data={"result": remote_forecast})

            hourly_entity_id = config_data.get(CONF_HOURLY_WEATHER_ENTITY)
            daily_entity_id = config_data.get(CONF_DAILY_WEATHER_ENTITY)
            current_temperature_entity_id = config_data.get(
                CONF_WEATHER_TEMPERATURE_SENSOR,
            )

            forecast = None
            target_date = self._find_target_date(date_range)

            if date_range != "week" and hourly_entity_id and target_date:
                forecast = await self._get_hourly_forecast(
                    hass,
                    hourly_entity_id,
                    target_date,
                    requested_unit,
                )

            if not forecast and daily_entity_id:
                is_twice_daily = self.has_twice_daily_data(daily_entity_id)

                if is_twice_daily:
                    forecast = await self._get_twice_daily_forecast(
                        hass,
                        daily_entity_id,
                        target_date,
                        requested_unit,
                    )
                else:
                    forecast = await self._get_daily_forecast(
                        hass,
                        daily_entity_id,
                        target_date,
                        requested_unit,
                    )

            if (
                forecast
                and current_temperature_entity_id
                and target_date == datetime.now().astimezone().date()
            ):
                current_temperature_data = self._get_current_temperature_sensor_data(
                    hass,
                    current_temperature_entity_id,
                    requested_unit,
                    both_units=self._both_units,
                )
                if current_temperature_data:
                    forecast = current_temperature_data + "\n" + forecast

            if not forecast:
                forecast = "No weather forecast available for the selected range"

            return ToolResult(data={"result": forecast})
        except Exception as e:
            _LOGGER.exception(msg="Weather forecast encountered an error")
            return ToolResult(
                data={"error": f"Error retrieving weather forecast: {e!s}"},
                error=True,
            )
