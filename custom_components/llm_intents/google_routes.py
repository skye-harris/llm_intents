"""Google Routes tool."""

import logging
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.llm import ToolResult
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .base_tool import BaseTool
from .cache import InMemoryCache
from .const import (
    CONF_GOOGLE_ROUTES_DEFAULT_TRAVEL_MODE,
    CONF_GOOGLE_ROUTES_HOME_ADDRESS,
    CONF_GOOGLE_ROUTES_TRAVEL_MODES,
    CONF_PROVIDER_API_KEYS,
    PROVIDER_GOOGLE,
)

_LOGGER = logging.getLogger(__name__)

_TRAVEL_MODES = list(CONF_GOOGLE_ROUTES_TRAVEL_MODES.keys())

_PLACES_LOCATION_BIAS_RADIUS_M = 50_000
_SECONDS_PER_MINUTE = 60
_MINUTES_PER_HOUR = 60
_METERS_PER_KILOMETER = 1000
_METERS_PER_MILE = 1609.344
_FEET_PER_METER = 3.28084
_MILES_FEET_THRESHOLD = 0.1


class GetRouteTool(BaseTool):
    """Tool for computing routes from a user-specified origin or the home address."""

    name = "get_route"

    description = (
        "Estimate travel distance and duration from a starting point to a "
        "destination, or work out when to leave to arrive on time. If the "
        "user says where they are starting from (e.g. 'from work', 'from "
        "the zoo'), pass that as `origin`; if they don't specify a starting "
        "point, omit `origin` and the user's home address is used. Use it "
        "for questions about how far, how long, or when to leave."
    )

    prompt_description = (
        f"Use the `{name}` tool to compute travel routes. Pass the starting "
        "point as `origin` only when the user specifies one (e.g. 'from the "
        "airport'); otherwise omit it so the user's home address is used. "
        "It returns distance and travel duration. To answer 'when should I "
        "leave to arrive at <time>', call this tool to get the duration and "
        "subtract it from the requested arrival time."
    )

    parameters: vol.Schemable

    annotations = llm.ToolAnnotations(
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=True,
    )

    def __init__(
        self,
        config: dict,
        hass: HomeAssistant,
        tool_domain: str,
        llm_context: llm.LLMContext | None = None,
    ) -> None:
        """Initialize the tool."""
        # Inject the default travel mode into the description
        super().__init__(
            config=config, hass=hass, tool_domain=tool_domain, llm_context=llm_context
        )
        default_mode = self._get_default_travel_mode()
        self.parameters = vol.Schema(
            {
                vol.Required(
                    "destination",
                    description=(
                        "Destination address, place name, or business name as the "
                        "user described it. Pass the user's wording verbatim - do "
                        "not invent a specific address."
                    ),
                ): str,
                vol.Optional(
                    "origin",
                    description=(
                        "Starting point of the trip as the user described "
                        "it - an address, place name, or business name "
                        "(e.g. 'work', 'the zoo', '123 Oak St'). Pass the "
                        "user's wording verbatim. OMIT this parameter when "
                        "the user did not specify where they are starting "
                        "from; the user's home address is used automatically."
                    ),
                ): str,
                vol.Optional(
                    "departure_time",
                    description=(
                        "Departure time in ISO 8601 format. Omit for an immediate "
                        "departure."
                    ),
                ): str,
                vol.Optional(
                    "mode",
                    description=(
                        "Travel mode. One of: DRIVE, WALK, BICYCLE, TRANSIT, "
                        f"TWO_WHEELER. Defaults to {default_mode}"
                    ),
                ): vol.In(_TRAVEL_MODES),
            },
        )

    def _get_default_travel_mode(self) -> str:
        """Return the default travel mode."""
        return self.config.get(CONF_GOOGLE_ROUTES_DEFAULT_TRAVEL_MODE, "DRIVE")

    def _resolve_departure_time(self, value: str | None) -> str | None:
        """Convert an LLM-supplied departure time into an RFC3339 UTC string."""
        if not value:
            return None

        parsed = dt_util.parse_datetime(value)
        if parsed is None:
            _LOGGER.warning("Could not parse departure_time '%s', using now", value)
            return None

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)

        utc = parsed.astimezone(UTC)
        # Routes API requires departureTime to be in the future
        now_utc = datetime.now(UTC)
        if utc <= now_utc:
            utc = now_utc + timedelta(seconds=10)

        return utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    async def _resolve_destination_via_places(
        self,
        hass: HomeAssistant,
        api_key: str,
        query: str,
    ) -> dict | None:
        """Resolve a freeform destination or origin to a precise address."""
        body: dict = {
            "textQuery": query,
            "pageSize": 1,
            "rankPreference": "RELEVANCE",
            "languageCode": hass.config.language,
        }

        if hass.config.latitude and hass.config.longitude:
            body["locationBias"] = {
                "circle": {
                    "center": {
                        "latitude": hass.config.latitude,
                        "longitude": hass.config.longitude,
                    },
                    "radius": _PLACES_LOCATION_BIAS_RADIUS_M,
                },
            }

        cache = InMemoryCache()
        cache_key_params = {k: v for k, v in body.items() if k != "languageCode"}
        cached = cache.get(__name__ + ":places", cache_key_params)
        if cached is not None:
            return cached or None

        field_mask = (
            "places.displayName,places.shortFormattedAddress,places.formattedAddress"
        )
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": field_mask,
        }

        try:
            session = async_get_clientsession(hass)
            async with session.post(
                "https://places.googleapis.com/v1/places:searchText",
                json=body,
                headers=headers,
            ) as resp:
                if resp.status != HTTPStatus.OK:
                    _LOGGER.warning(
                        "Places resolution HTTP %s for '%s'",
                        resp.status,
                        query,
                    )
                    return None
                data = await resp.json()
        except Exception:
            _LOGGER.exception("Places resolution failed for '%s'", query)
            return None

        places = data.get("places") or []
        if not places:
            cache.set(__name__ + ":places", cache_key_params, {})
            return None

        place = places[0]
        address = place.get("shortFormattedAddress") or place.get("formattedAddress")
        if not address:
            return None

        resolved = {
            "address": address,
            "name": (place.get("displayName") or {}).get("text"),
        }
        cache.set(__name__ + ":places", cache_key_params, resolved)
        return resolved

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> ToolResult:
        """Call the tool."""
        config_data = self.config

        provider_keys = config_data.get(CONF_PROVIDER_API_KEYS) or {}
        api_key = provider_keys.get(PROVIDER_GOOGLE, "")
        home_address = config_data.get(CONF_GOOGLE_ROUTES_HOME_ADDRESS, "").strip()
        default_mode = self._get_default_travel_mode()

        if not api_key:
            return ToolResult(
                data={"error": "Google API key not configured"}, error=True
            )

        destination_query = tool_input.tool_args["destination"]
        origin_query = (tool_input.tool_args.get("origin") or "").strip()
        mode = tool_input.tool_args.get("mode", default_mode).upper()
        departure_time = self._resolve_departure_time(
            tool_input.tool_args.get("departure_time"),
        )

        if not origin_query and not home_address:
            return ToolResult(
                data={"error": "Home address for Routes is not configured"},
                error=True,
            )

        resolved = await self._resolve_destination_via_places(
            hass,
            api_key,
            destination_query,
        )
        destination_address = resolved["address"] if resolved else destination_query

        if origin_query:
            origin_resolved = await self._resolve_destination_via_places(
                hass,
                api_key,
                origin_query,
            )
            origin_address = (
                origin_resolved["address"] if origin_resolved else origin_query
            )
        else:
            origin_resolved = None
            origin_address = home_address

        imperial = hass.config.units is US_CUSTOMARY_SYSTEM
        units = "IMPERIAL" if imperial else "METRIC"

        body: dict = {
            "origin": {"address": origin_address},
            "destination": {"address": destination_address},
            "travelMode": mode,
            "units": units,
            "languageCode": hass.config.language,
        }

        if mode in {"DRIVE", "TWO_WHEELER"}:
            body["routingPreference"] = "TRAFFIC_AWARE"

        if departure_time:
            body["departureTime"] = departure_time

        field_mask = (
            "routes.duration,"
            "routes.staticDuration,"
            "routes.distanceMeters,"
            "routes.description,"
            "routes.legs.startLocation,"
            "routes.legs.endLocation"
        )

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": field_mask,
        }

        try:
            session = async_get_clientsession(hass)
            async with session.post(
                "https://routes.googleapis.com/directions/v2:computeRoutes",
                json=body,
                headers=headers,
            ) as resp:
                if resp.status != HTTPStatus.OK:
                    error_text = await resp.text()
                    _LOGGER.error("Routes API HTTP %s: %s", resp.status, error_text)
                    return ToolResult(
                        data={"error": f"Routes API error: {resp.status}"},
                        error=True,
                    )

                data = await resp.json()

            routes = data.get("routes") or []
            if not routes:
                return ToolResult(data={"result": "No route found"})

            route = routes[0]
            distance_meters = int(route.get("distanceMeters", 0))
            duration_str = route.get("duration", "0s")
            static_duration_str = route.get("staticDuration", duration_str)

            # Routes API returns durations as e.g. "1234s"
            duration_seconds = int(duration_str.rstrip("s")) if duration_str else 0
            static_seconds = (
                int(static_duration_str.rstrip("s")) if static_duration_str else 0
            )

            result: dict = {
                "origin": origin_address,
                "destination": destination_address,
                "travel_mode": mode,
                "distance": _format_distance(distance_meters, imperial=imperial),
                "duration": _format_duration(duration_seconds),
            }

            if resolved and resolved.get("name"):
                result["destination_name"] = resolved["name"]
            if destination_query != destination_address:
                result["destination_query"] = destination_query
            if origin_resolved and origin_resolved.get("name"):
                result["origin_name"] = origin_resolved["name"]
            if origin_query and origin_query != origin_address:
                result["origin_query"] = origin_query

            if mode in ("DRIVE", "TWO_WHEELER") and static_seconds != duration_seconds:
                result["duration_without_traffic"] = _format_duration(static_seconds)

            if departure_time:
                result["departure_time"] = departure_time
                arrival = datetime.strptime(
                    departure_time,
                    "%Y-%m-%dT%H:%M:%SZ",
                ).replace(tzinfo=UTC) + timedelta(seconds=duration_seconds)
                result["estimated_arrival"] = dt_util.as_local(arrival).strftime(
                    "%Y-%m-%d %H:%M",
                )

            return ToolResult(data={"result": result})

        except Exception:
            _LOGGER.exception("Routes API error")
            return ToolResult(data={"error": "Error computing route"}, error=True)


def _format_duration(seconds: int) -> str:
    """Format a duration in seconds as a human-readable string."""
    if seconds < _SECONDS_PER_MINUTE:
        return f"{seconds} seconds"
    minutes, secs = divmod(seconds, _SECONDS_PER_MINUTE)
    if minutes < _MINUTES_PER_HOUR:
        return f"{minutes} min" + (f" {secs} sec" if secs else "")
    hours, minutes = divmod(minutes, _MINUTES_PER_HOUR)
    return f"{hours} hr" + (f" {minutes} min" if minutes else "")


def _format_distance(meters: int, *, imperial: bool) -> str:
    """Format a distance in meters using metric or US units."""
    if imperial:
        miles = meters / _METERS_PER_MILE
        if miles < _MILES_FEET_THRESHOLD:
            feet = round(meters * _FEET_PER_METER)
            return f"{feet} ft"
        return f"{miles:.1f} mi"
    if meters < _METERS_PER_KILOMETER:
        return f"{meters} m"
    return f"{meters / _METERS_PER_KILOMETER:.1f} km"
