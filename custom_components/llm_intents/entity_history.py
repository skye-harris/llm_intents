"""Entity history tool."""

import logging
import re
from datetime import datetime
from typing import Any

import voluptuous as vol
from homeassistant.components import recorder
from homeassistant.components.homeassistant.llm import async_get_exposed_entities
from homeassistant.components.recorder import history
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.llm import ToolResult

from .base_tool import BaseTool
from .utils import find_entity_by_name

_LOGGER = logging.getLogger(__name__)


class InvalidDateTimeError(HomeAssistantError):
    """Exception raised for invalid date/time strings."""

    def __init__(self, dt: str, original_error: Exception) -> None:
        """Initialize the exception."""
        super().__init__(f"Failed to parse date {dt}: {original_error}")


# Maximum individual state records returned to the LLM.
# High-frequency sensors (e.g. temperature) can produce thousands of data
# points in a short window — this caps context usage while preserving
# the overall shape via summary stats + even downsampling.
MAX_HISTORY_RESULTS = 30


def _to_datetime(dt: str) -> datetime:
    try:
        res = re.search(r"(\d{4}-\d{2}-\d{2})\W?(\d{1,2}:\d{2})?", dt)
        result = res[0].strip()
        format_str = "%Y-%m-%d" if len(result) == 8 else "%Y-%m-%d %H:%M"  # noqa: PLR2004
        return datetime.strptime(result, format_str).astimezone()
    except Exception as ex:
        raise InvalidDateTimeError(dt, ex) from ex


# HA's get_significant_states_with_session returns plain dicts when called
# with minimal_response=True. This helper safely extracts the state value
# regardless of which type we receive.
def _state_value(item: State | dict[str, Any]) -> str:
    return item.state if isinstance(item, State) else item["state"]


# For these domains the state alone does not say what happened: a thermostat
# stays `heat` while it switches between heating and idle and while its target
# changes, a light stays `on` while it is dimmed. Their history is read with
# attributes, and each record reports the attributes listed here.
HISTORY_ATTRIBUTES: dict[str, tuple[str, ...]] = {
    "climate": (
        "hvac_action",
        "temperature",
        "target_temp_low",
        "target_temp_high",
        "preset_mode",
        "current_temperature",
    ),
    "water_heater": ("operation_mode", "temperature", "current_temperature"),
    "humidifier": ("action", "mode", "humidity", "current_humidity"),
    "cover": ("current_position", "current_tilt_position"),
    "valve": ("current_position",),
    "light": ("brightness",),
    "fan": ("percentage", "preset_mode"),
    "media_player": ("media_title", "media_artist", "source"),
}

# Measured values change on almost every update, and a moving cover reports
# its position as it goes. They are reported with each record for context, but
# a change in them alone does not make a new record.
MEASUREMENT_ATTRIBUTES = frozenset(
    {
        "current_temperature",
        "current_humidity",
        "current_position",
        "current_tilt_position",
    }
)


def _attribute_values(
    item: State | dict[str, Any],
    attributes: tuple[str, ...],
) -> dict[str, Any]:
    """Return the listed attributes of a record that have a value."""
    source = (
        item.attributes if isinstance(item, State) else item.get("attributes") or {}
    )
    values = {name: source[name] for name in attributes if source.get(name) is not None}
    # Lights report brightness as 0-255; the Assist tools use a percentage.
    if isinstance(brightness := values.pop("brightness", None), int | float):
        values["brightness_pct"] = round(brightness / 255 * 100)
    return values


def _change_key(
    item: State | dict[str, Any],
    attributes: tuple[str, ...] | None,
) -> tuple[Any, ...]:
    """Return what has to differ between two records for the second to count."""
    if not attributes:
        return (_state_value(item),)
    values = _attribute_values(item, attributes)
    return (
        _state_value(item),
        *(
            (name, values[name])
            for name in sorted(values)
            if name not in MEASUREMENT_ATTRIBUTES
        ),
    )


class EntityHistoryTool(BaseTool):
    """Tool for getting the significant change history of a device or entity."""

    name = "get_device_history_context"
    description = (
        "Where the `GetLiveContext` tool provides live device states, the `get_device_history_context` tool is used to retrieve the past (historic, previous) states of a device.\n"
        "This tool must be used any time the user requests information on when a device changed state, or what a devices state was at an earlier day or time.\n"
        "You must make use of the `start_date_time` and `end_date_time` arguments to specify the search period, but ensure this is not too small that it does not cover the time period intended by the user.\n"
        "- If the user does not specify, search FROM yesterdays date UNTIL today's date.\n"
        "- If the user wants to know the device state at an exact time, limit the start and end date/time arguments to exactly that date and time.\n"
        "- If the user wants information for a particular time period, such as the morning, evening, or overnight, ensure that the start and end times encapsulate the entire duration.\n"
        "- If the user wants to know the last time something changed, ensure to use the current date and time as the search end time.\n"
        "- If the user wants to know when a person left or arrived home.\n"
        "For thermostats, covers, lights, fans, humidifiers, water heaters and media players, each record also lists key attributes, "
        "such as `hvac_action` (whether a thermostat was actually heating or cooling) and the target temperature, and a change in them is a new record: use them to answer when heating started or stopped.\n"
        "A cover is `open` at any position above 0: `current_position` says how far (0 = closed, 100 = fully open), so `open` at 15 means mostly closed.\n"
        "Example queries: `What time did the kitchen reach 25 degrees?` `When was the bedroom light turned off?` `What was the temperature outside at 8am this morning?` `Since when has the heating been on?`"
    )
    prompt_description = None

    parameters = vol.Schema(
        {
            vol.Required(
                "name",
                description="The name of the entity or device to retrieve the history for, exactly as it appears in the static device context (case-insensitive).",
            ): str,
            vol.Optional(
                "area",
                description="Filter entity by area name or alias (case-insensitive).",
            ): str,
            vol.Required(
                "domain",
                description="Filter entity by the domain (case-insensitive).",
            ): str,
            vol.Required(
                "end_date_time",
                description="The end date/time of the period to retrieve information from, in the format: `YYYY-MM-DD HH:MM`.",
            ): str,
            vol.Required(
                "start_date_time",
                description="The start date/time of the period to retrieve information from, in the format: ``YYYY-MM-DD HH:MM`.",
            ): str,
        }
    )

    annotations = llm.ToolAnnotations(
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=False,
    )

    @staticmethod
    def format_result(
        state: State | dict[str, Any],
        attributes: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Format a state record into an LLM-friendly dict with human-readable timestamps."""
        # as_dict() returns a ReadOnlyDict — copy to a mutable dict first.
        result = dict(state.as_dict() if isinstance(state, State) else state)
        # The result names the entity once, at the top.
        result.pop("entity_id", None)

        # Report only the attributes that matter for this domain.
        if attributes:
            result["attributes"] = _attribute_values(state, attributes)
            # Such a record may be an attribute change while the state stayed
            # the same: it happened at last_updated, and last_changed would
            # give the time of an earlier state change instead.
            if "last_updated" in result:
                result.pop("last_changed", None)

        # Convert ISO timestamps to human-readable format for the LLM.
        for key in ["last_changed", "last_updated"]:
            if key in result:
                dt = datetime.fromisoformat(result[key]).astimezone()
                result[key] = dt.strftime("%a %e %b %Y, %I:%M %p")

        return result

    @staticmethod
    def _compute_stats(
        raw_states: list[State | dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Compute summary statistics from raw state records.

        For numeric entities this returns min/max/avg, a range delta (min to
        max) and a trend delta (first to last value) so the LLM can understand
        the overall pattern without seeing every data point.
        Non-numeric entities (switches, sensors with string states) get
        only positional metadata — min/max/avg/delta are omitted.
        """
        if not raw_states:
            return {}

        stats: dict[str, Any] = {
            "state_at_search_start": _state_value(raw_states[0]),
            "total_data_points": len(raw_states),
        }

        # Try to parse as numeric. If any value fails, the entity is
        # non-numeric (e.g. on/off) and we skip min/max/avg entirely.
        numeric_values = []
        for s in raw_states:
            try:
                numeric_values.append(float(_state_value(s)))
            except (ValueError, TypeError):
                return stats

        stats["min"] = min(numeric_values)
        stats["max"] = max(numeric_values)
        stats["avg"] = round(sum(numeric_values) / len(numeric_values), 2)
        stats["min_max_delta"] = round(stats["max"] - stats["min"], 2)
        stats["start_end_delta"] = round(numeric_values[-1] - numeric_values[0], 2)

        return stats

    @staticmethod
    def _downsample(
        raw_states: list[State | dict[str, Any]], max_count: int
    ) -> list[State | dict[str, Any]]:
        """
        Select at most max_count states, preserving the shape of the data.

        Always keeps:
        - First and last data points
        - For numeric entities: the min and max values
        Remaining slots are filled by evenly distributing across the
        sorted time range so the LLM sees a representative sample.
        """
        if len(raw_states) <= max_count:
            return list(raw_states)

        n = len(raw_states)
        selected: set[int] = {0, n - 1}

        # Detect whether this entity is numeric; if so, preserve the
        # extreme values so the LLM can identify spikes and dips.
        numeric_values: dict[int, float] = {}
        is_numeric = True
        for i, s in enumerate(raw_states):
            try:
                numeric_values[i] = float(_state_value(s))
            except (ValueError, TypeError):
                is_numeric = False
                break

        if is_numeric:
            min_idx = min(numeric_values, key=numeric_values.get)
            max_idx = max(numeric_values, key=numeric_values.get)
            selected.add(min_idx)
            selected.add(max_idx)

        # Evenly distribute the remaining slot budget across the gap.
        remaining = max_count - len(selected)
        if remaining > 0:
            available = sorted(set(range(n)) - selected)
            avail_count = len(available)
            for j in range(remaining):
                idx = (j * avail_count) // remaining
                if idx < avail_count:
                    selected.add(available[idx])

        # Sort by index (== chronological order) before returning.
        sorted_indices = sorted(selected)
        return [raw_states[i] for i in sorted_indices]

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> ToolResult:
        """Return state change history of the device entity."""
        entity_name = tool_input.tool_args.get("name")
        area = tool_input.tool_args.get("area")
        domain = tool_input.tool_args.get("domain")
        start_time = tool_input.tool_args.get("start_date_time")
        end_time = tool_input.tool_args.get("end_date_time")

        if not llm_context.assistant:
            err_msg = "No assistant context available for entity history"
            return ToolResult(data={"error": err_msg}, error=True)

        try:
            exposed_entities = async_get_exposed_entities(
                hass, llm_context.assistant, include_state=False
            )

            entity = find_entity_by_name(
                hass,
                entity_name,
                exposed_entities=exposed_entities,
                area=area,
                domain=domain,
            )
            entity_id = entity.entity_id

            start_time = _to_datetime(start_time)
            end_time = _to_datetime(end_time)

            # Domains whose meaning lives in attributes need every update with
            # its attributes: an attribute-only change is not a significant
            # change for most of them, and minimal responses drop attributes.
            attributes = HISTORY_ATTRIBUTES.get(entity.domain)
            state_only = attributes is None

            with recorder.util.session_scope(hass=hass, read_only=True) as session:
                result = await recorder.get_instance(hass).async_add_executor_job(
                    lambda: history.get_significant_states_with_session(
                        hass,
                        session,
                        start_time,
                        end_time,
                        [entity_id],
                        None,
                        include_start_time_state=True,
                        significant_changes_only=state_only,
                        minimal_response=state_only,
                        no_attributes=state_only,
                    )
                )

            # Name the entity, so the model can tell the results of several
            # calls apart.
            results: dict[str, Any] = {"name": entity_name, "entity_id": entity_id}
            for sublist in result.values():
                if not sublist:
                    continue
                results = self._process_entity_states(sublist, results, attributes)

            return ToolResult(data=results)
        except Exception as e:
            _LOGGER.exception("Entity history encountered an error")
            return ToolResult(
                data={"error": f"Error retrieving entity history: {e!s}"}, error=True
            )

    def _process_entity_states(
        self,
        sublist: list,
        results: dict[str, Any],
        attributes: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Process a single entity's state list into LLM-friendly format."""
        start_state = sublist[0]
        remaining = sublist[1:]
        last_state = remaining[-1] if remaining else start_state

        filtered = self._filter_unavailable(remaining)
        # Compare the first record with the start of the period too: it can
        # repeat it after a filtered unavailable gap (e.g. a restart), and
        # with attributes every update is read.
        deduplicated = self._deduplicate_consecutive(
            filtered, attributes, previous=start_state
        )

        if not deduplicated:
            return self._build_empty_result(
                start_state, last_state, results, attributes
            )

        return self._build_result_with_stats(
            start_state, deduplicated, last_state, results, attributes
        )

    def _filter_unavailable(self, states: list) -> list[State | dict[str, Any]]:
        """Remove unavailable/unknown records that add no useful context."""
        return [s for s in states if _state_value(s) not in ("unavailable", "unknown")]

    def _deduplicate_consecutive(
        self,
        states: list[State | dict[str, Any]],
        attributes: tuple[str, ...] | None = None,
        previous: State | dict[str, Any] | None = None,
    ) -> list[State | dict[str, Any]]:
        """
        Remove consecutive duplicates — keep only the first of each run.

        A record is a duplicate when its state, and with `attributes` also
        those attributes other than measured values, equal the record before
        it. `previous` is the record before the first one, if there is one.
        """
        deduplicated: list[State | dict[str, Any]] = []
        last_key = None if previous is None else _change_key(previous, attributes)
        for s in states:
            key = _change_key(s, attributes)
            if key != last_key:
                deduplicated.append(s)
                last_key = key
        return deduplicated

    def _build_empty_result(
        self,
        start_state: State | dict[str, Any],
        last_state: State | dict[str, Any],
        results: dict[str, Any],
        attributes: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Return minimal result when no meaningful state changes exist."""
        results["stats"] = {
            "state_at_search_start": _state_value(start_state),
            "state_at_end": _state_value(last_state),
            "total_data_points": 1,
        }
        self._add_attribute_stats(results["stats"], start_state, last_state, attributes)
        # Say it in words: without records, models tend to invent a time.
        if _change_key(start_state, attributes) == _change_key(last_state, attributes):
            results["note"] = (
                "No change in this period: it was already in this state when "
                "the period started and stayed so until its end."
            )
        return results

    def _build_result_with_stats(
        self,
        start_state: State | dict[str, Any],
        filtered: list[State | dict[str, Any]],
        last_state: State | dict[str, Any],
        results: dict[str, Any],
        attributes: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Build result with summary stats and downsampled states."""
        stats = self._compute_stats(filtered)
        stats["state_at_search_start"] = _state_value(start_state)
        stats["state_at_end"] = _state_value(last_state)
        stats["total_data_points"] = len(filtered) + 1
        self._add_attribute_stats(stats, start_state, last_state, attributes)

        sampled = self._downsample(filtered, MAX_HISTORY_RESULTS)
        results["stats"] = stats
        results["sampled_states"] = [self.format_result(s, attributes) for s in sampled]
        return results

    @staticmethod
    def _add_attribute_stats(
        stats: dict[str, Any],
        start_state: State | dict[str, Any],
        last_state: State | dict[str, Any],
        attributes: tuple[str, ...] | None,
    ) -> None:
        """Add the attributes at the start and the end of the period."""
        if not attributes:
            return
        stats["attributes_at_search_start"] = _attribute_values(start_state, attributes)
        stats["attributes_at_end"] = _attribute_values(last_state, attributes)
