"""Tests for entity history tool."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.llm import ToolResult

from custom_components.llm_intents.const import TOOL_DOMAIN_HOME_CONTROL
from custom_components.llm_intents.entity_history import (
    HISTORY_ATTRIBUTES,
    MAX_HISTORY_RESULTS,
    EntityHistoryTool,
    _attribute_values,
    _change_key,
    _state_value,
)


def _make_states(
    entity_id: str,
    count: int,
    base_time: datetime,
    value_fn: Callable[[int], str],
    interval_seconds: int = 18,
) -> list[State]:
    return [
        State(
            entity_id,
            value_fn(i),
            last_changed=base_time + timedelta(seconds=i * interval_seconds),
            last_updated=base_time + timedelta(seconds=i * interval_seconds),
        )
        for i in range(count)
    ]


@pytest.fixture
def mock_recorder() -> tuple[MagicMock, MagicMock]:
    """Return mocked recorder components."""
    with (
        patch(
            "custom_components.llm_intents.entity_history.find_entity_by_name",
        ) as mock_find,
        patch(
            "custom_components.llm_intents.entity_history.recorder.util.session_scope",
        ) as mock_scope,
        patch(
            "custom_components.llm_intents.entity_history.recorder.get_instance",
        ) as mock_get_instance,
        patch(
            "custom_components.llm_intents.entity_history.async_get_exposed_entities",
            new=MagicMock(return_value={}),
        ),
    ):
        mock_session = MagicMock()
        mock_scope.return_value.__enter__.return_value = mock_session
        yield mock_find, mock_get_instance


# ---------------------------------------------------------------------------
# Integration tests — downsampling behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "value_fn", "expected_sampled", "expected_total", "expect_numeric_stats"),
    [
        # High-frequency sensor: 200 points downsampled to MAX_HISTORY_RESULTS
        (
            200,
            lambda i: str(22.0 + (i % 10) * 0.1),
            MAX_HISTORY_RESULTS,
            200,
            True,
        ),
        # Low-frequency entity: 6 points, no downsampling
        (
            6,
            lambda i: str(21.0 + i),
            5,
            6,
            True,
        ),
        # Non-numeric entity: skips numeric stats but caps results
        (
            50,
            lambda i: "on" if i % 2 == 0 else "off",
            MAX_HISTORY_RESULTS,
            50,
            False,
        ),
    ],
)
async def test_downsampling_behavior(
    mock_recorder: tuple[MagicMock, MagicMock],
    hass: HomeAssistant,
    count: int,
    value_fn: Callable[[int], str],
    expected_sampled: int,
    expected_total: int,
    expect_numeric_stats: bool,
) -> None:
    """Test downsampling with high-frequency, low-frequency, and non-numeric entities."""
    mock_find, mock_get_instance = mock_recorder
    entity_id = "sensor.temperature"
    mock_find.return_value = State(entity_id, "22.0")

    base_time = datetime(2024, 1, 15, 10, 0, 0, tzinfo=UTC)
    states = _make_states(entity_id, count, base_time, value_fn)

    mock_get_instance.return_value.async_add_executor_job = AsyncMock(
        return_value={entity_id: states},
    )

    tool = EntityHistoryTool({}, hass, TOOL_DOMAIN_HOME_CONTROL)
    result = await tool.async_call(
        hass,
        MagicMock(
            tool_args={
                "name": "Temperature",
                "area": "Kitchen",
                "domain": "sensor",
                "start_date_time": "2024-01-15 00:00",
                "end_date_time": "2024-01-15 23:59",
            }
        ),
        MagicMock(),
    )
    assert isinstance(result, ToolResult)

    assert len(result.data["sampled_states"]) == expected_sampled
    assert result.data["stats"]["total_data_points"] == expected_total
    if expect_numeric_stats:
        assert "min" in result.data["stats"]
        assert "max" in result.data["stats"]
        assert "avg" in result.data["stats"]
        assert "min_max_delta" in result.data["stats"]
        assert "start_end_delta" in result.data["stats"]
    else:
        assert "min" not in result.data["stats"]
        assert "max" not in result.data["stats"]
        assert "avg" not in result.data["stats"]
        assert "min_max_delta" not in result.data["stats"]
        assert "start_end_delta" not in result.data["stats"]


# ---------------------------------------------------------------------------
# Integration tests — early return / no sampled states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state_value", "remaining_states", "expect_empty_result"),
    [
        # All remaining states unavailable → empty result with start state
        (
            "unavailable",
            [State("sensor.test", "unavailable", last_changed=datetime.now(UTC))],
            False,
        ),
        # Single data point (start only) → empty result with start state
        (
            "25.0",
            [State("sensor.test", "25.0", last_changed=datetime.now(UTC))],
            False,
        ),
        # Empty history from recorder → empty dict
        (
            "0",
            [],
            True,
        ),
        # Start available, end unavailable → empty result with both states
        (
            "22.0",
            [
                State("sensor.test", "22.0", last_changed=datetime.now(UTC)),
                State(
                    "sensor.test",
                    "unavailable",
                    last_changed=datetime.now(UTC) + timedelta(seconds=18),
                ),
            ],
            False,
        ),
    ],
)
async def test_early_return_no_sampled_states(
    mock_recorder: tuple[MagicMock, MagicMock],
    hass: HomeAssistant,
    state_value: str,
    remaining_states: list,
    expect_empty_result: bool,
) -> None:
    """Test early return when no meaningful state changes exist."""
    mock_find, mock_get_instance = mock_recorder
    entity_id = "sensor.test"
    mock_find.return_value = State(entity_id, state_value)

    mock_get_instance.return_value.async_add_executor_job = AsyncMock(
        return_value={entity_id: remaining_states},
    )

    tool = EntityHistoryTool({}, hass, TOOL_DOMAIN_HOME_CONTROL)
    result = await tool.async_call(
        hass,
        MagicMock(
            tool_args={
                "name": "Test",
                "area": "Kitchen",
                "domain": "sensor",
                "start_date_time": "2024-01-15 00:00",
                "end_date_time": "2024-01-15 23:59",
            }
        ),
        MagicMock(),
    )
    assert isinstance(result, ToolResult)

    if expect_empty_result:
        assert result.data == {"name": "Test", "entity_id": entity_id}
    else:
        assert "stats" in result.data
        assert "sampled_states" not in result.data
        assert result.data["stats"]["state_at_search_start"] == state_value
        if state_value == "22.0":
            assert result.data["stats"]["state_at_end"] == "unavailable"


# ---------------------------------------------------------------------------
# Integration tests — type handling (dict vs State)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_data", "description"),
    [
        (
            "all_dicts",
            "Plain dicts returned by minimal_response=True",
        ),
        (
            "mixed",
            "Mix of State objects and plain dicts",
        ),
    ],
)
async def test_type_handling(
    mock_recorder: tuple[MagicMock, MagicMock],
    hass: HomeAssistant,
    raw_data: str,
    description: str,
) -> None:
    """Test handling of plain dicts and mixed State/dict results."""
    mock_find, mock_get_instance = mock_recorder
    entity_id = "sensor.temp"
    mock_find.return_value = State(entity_id, "22.0")

    base_time = datetime(2024, 1, 15, 10, 0, 0, tzinfo=UTC)

    if raw_data == "all_dicts":
        raw = _make_states(entity_id, 100, base_time, lambda i: str(22.0 + i))
        data = [{"state": s.state} if isinstance(s, State) else s for s in raw]
    else:
        state_obj = State(
            entity_id,
            "25.0",
            last_changed=base_time + timedelta(hours=1),
            last_updated=base_time + timedelta(hours=1),
        )
        data = [state_obj, {"state": "22.0"}, {"state": "23.0"}, {"state": "24.0"}]

    mock_get_instance.return_value.async_add_executor_job = AsyncMock(
        return_value={entity_id: data},
    )

    tool = EntityHistoryTool({}, hass, TOOL_DOMAIN_HOME_CONTROL)
    result = await tool.async_call(
        hass,
        MagicMock(
            tool_args={
                "name": "Temp",
                "area": "Kitchen",
                "domain": "sensor",
                "start_date_time": "2024-01-15 00:00",
                "end_date_time": "2024-01-15 23:59",
            }
        ),
        MagicMock(),
    )
    assert isinstance(result, ToolResult)

    assert "stats" in result.data
    assert "min" in result.data["stats"]
    assert "max" in result.data["stats"]
    assert "min_max_delta" in result.data["stats"]
    assert "start_end_delta" in result.data["stats"]
    assert "sampled_states" in result.data


# ---------------------------------------------------------------------------
# Unit tests — _state_value helper
# ---------------------------------------------------------------------------


def test_state_value_helper() -> None:
    """Test that _state_value works with both State objects and dicts."""
    state_obj = State("sensor.test", "42.5")
    assert _state_value(state_obj) == "42.5"

    state_dict: dict[str, str] = {"state": "on"}
    assert _state_value(state_dict) == "on"


# ---------------------------------------------------------------------------
# Unit tests — _filter_unavailable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("states", "expected_count", "expected_values"),
    [
        # Mixed: some unavailable/unknown, some valid
        (
            [
                State("sensor.test", "22.0", last_changed=datetime.now(UTC)),
                State("sensor.test", "unavailable", last_changed=datetime.now(UTC)),
                State("sensor.test", "unknown", last_changed=datetime.now(UTC)),
                State("sensor.test", "23.0", last_changed=datetime.now(UTC)),
            ],
            2,
            ["22.0", "23.0"],
        ),
        # All filtered
        (
            [
                State("sensor.test", "unavailable", last_changed=datetime.now(UTC)),
                State("sensor.test", "unknown", last_changed=datetime.now(UTC)),
            ],
            0,
            [],
        ),
        # With dicts
        (
            [{"state": "22.0"}, {"state": "unavailable"}, {"state": "23.0"}],
            2,
            ["22.0", "23.0"],
        ),
        # Empty list
        ([], 0, []),
    ],
)
def test_filter_unavailable(
    states: list,
    expected_count: int,
    expected_values: list[str],
) -> None:
    """Test _filter_unavailable strips unavailable/unknown records."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    result = tool._filter_unavailable(states)
    assert len(result) == expected_count
    for i, val in enumerate(expected_values):
        assert _state_value(result[i]) == val


# ---------------------------------------------------------------------------
# Unit tests — _build_empty_result
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start_state", "start_value", "last_state", "last_value"),
    [
        (State("sensor.test", "22.5"), "22.5", State("sensor.test", "23.0"), "23.0"),
        ({"state": "available"}, "available", {"state": "unavailable"}, "unavailable"),
    ],
)
def test_build_empty_result(
    start_state: State | dict[str, str],
    start_value: str,
    last_state: State | dict[str, str],
    last_value: str,
) -> None:
    """Test _build_empty_result returns minimal result with start and end state."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    results = {}
    result = tool._build_empty_result(start_state, last_state, results)
    assert "stats" in result
    assert "sampled_states" not in result
    assert result["stats"]["state_at_search_start"] == start_value
    assert result["stats"]["state_at_end"] == last_value
    assert result["stats"]["total_data_points"] == 1


# ---------------------------------------------------------------------------
# Unit tests — _build_result_with_stats
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    (
        "start_state",
        "filtered_count",
        "numeric",
        "expected_min",
        "expected_max",
        "expected_avg",
        "last_state_value",
    ),
    [
        # Numeric entity
        (
            State("sensor.test", "20.0"),
            10,
            True,
            20.0,
            29.0,
            24.5,
            "unavailable",
        ),
        # Non-numeric entity
        (
            State("switch.test", "off"),
            5,
            False,
            None,
            None,
            None,
            "unavailable",
        ),
    ],
)
def test_build_result_with_stats(
    start_state: State,
    filtered_count: int,
    numeric: bool,
    expected_min: float | None,
    expected_max: float | None,
    expected_avg: float | None,
    last_state_value: str,
) -> None:
    """Test _build_result_with_stats computes stats and downsamples."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    base_time = datetime(2024, 1, 15, 10, 0, 0, tzinfo=UTC)
    if numeric:
        filtered = [
            State(
                "sensor.test",
                str(20.0 + i),
                last_changed=base_time + timedelta(minutes=i),
                last_updated=base_time + timedelta(minutes=i),
            )
            for i in range(filtered_count)
        ]
    else:
        filtered = [
            State(
                "switch.test",
                "on" if i % 2 == 0 else "off",
                last_changed=base_time + timedelta(minutes=i),
                last_updated=base_time + timedelta(minutes=i),
            )
            for i in range(filtered_count)
        ]
    last_state = State(filtered[-1].entity_id, last_state_value)
    results = {}
    result = tool._build_result_with_stats(start_state, filtered, last_state, results)

    assert "stats" in result
    assert "sampled_states" in result
    assert result["stats"]["state_at_search_start"] == _state_value(start_state)
    assert result["stats"]["total_data_points"] == filtered_count + 1
    assert result["stats"]["state_at_end"] == last_state_value

    if numeric:
        assert result["stats"]["min"] == expected_min
        assert result["stats"]["max"] == expected_max
        assert result["stats"]["avg"] == expected_avg
        assert result["stats"]["min_max_delta"] == round(expected_max - expected_min, 2)
        assert result["stats"]["start_end_delta"] == round(
            expected_max - expected_min, 2
        )
    else:
        assert "min" not in result["stats"]
        assert "max" not in result["stats"]
        assert "avg" not in result["stats"]
        assert "min_max_delta" not in result["stats"]
        assert "start_end_delta" not in result["stats"]


# ---------------------------------------------------------------------------
# Unit tests — _process_entity_states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sublist", "expect_sampled", "expect_total"),
    [
        # Has data → full result with sampled states
        (
            [
                State("sensor.test", "20.0", last_changed=datetime.now(UTC)),
                State(
                    "sensor.test",
                    "21.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=1),
                ),
                State(
                    "sensor.test",
                    "22.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=2),
                ),
            ],
            True,
            3,
        ),
        # All filtered → empty result with start state
        (
            [
                State("sensor.test", "20.0", last_changed=datetime.now(UTC)),
                State(
                    "sensor.test",
                    "unavailable",
                    last_changed=datetime.now(UTC) + timedelta(minutes=1),
                ),
                State(
                    "sensor.test",
                    "unknown",
                    last_changed=datetime.now(UTC) + timedelta(minutes=2),
                ),
            ],
            False,
            1,
        ),
        # Start only → empty result with start state
        (
            [State("sensor.test", "25.0", last_changed=datetime.now(UTC))],
            False,
            1,
        ),
    ],
)
def test_process_entity_states(
    sublist: list,
    expect_sampled: bool,
    expect_total: int,
) -> None:
    """Test _process_entity_states builds correct result."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    results = {}
    result = tool._process_entity_states(sublist, results)
    assert "stats" in result
    if expect_sampled:
        assert "sampled_states" in result
    else:
        assert "sampled_states" not in result
    assert result["stats"]["total_data_points"] == expect_total
    assert result["stats"]["state_at_search_start"] == _state_value(sublist[0])


# ---------------------------------------------------------------------------
# Unit tests — _downsample
# ---------------------------------------------------------------------------


def test_downsample_empty() -> None:
    """Test _downsample returns empty list for empty input."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    assert tool._downsample([], 10) == []


def test_downsample_under_limit() -> None:
    """Test _downsample returns all states when under the limit."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    base_time = datetime(2024, 1, 15, 10, 0, 0, tzinfo=UTC)
    states = _make_states("sensor.test", 5, base_time, str)
    result = tool._downsample(states, 10)
    assert len(result) == 5


def test_downsample_preserves_extremes() -> None:
    """Test _downsample keeps first, last, min, and max indices."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    base_time = datetime(2024, 1, 15, 10, 0, 0, tzinfo=UTC)
    values = [20.0] * 50 + [10.0] + [30.0] + [21.0] * 48
    states = _make_states(
        "sensor.test",
        100,
        base_time,
        lambda i: str(values[i]),
    )
    result = tool._downsample(states, 30)
    result_values = [float(_state_value(s)) for s in result]
    assert min(result_values) == 10.0
    assert max(result_values) == 30.0
    assert len(result) <= 30


# ---------------------------------------------------------------------------
# Integration tests — area/domain filtering
# ---------------------------------------------------------------------------


async def test_async_call_ignores_non_exposed_entity(
    hass: HomeAssistant,
) -> None:
    """Test that non-exposed entities return an error ToolResult."""
    hass.states.async_set("sensor.temperature", "22.0")
    hass.states.async_set("light.living_room", "on")

    exposed_entities = {
        "light.living_room": {
            "names": "Living Room Light",
            "domain": "light",
            "areas": "Living Room",
        },
    }

    tool = EntityHistoryTool({}, hass, TOOL_DOMAIN_HOME_CONTROL)
    with patch(
        "custom_components.llm_intents.entity_history.async_get_exposed_entities",
        return_value=exposed_entities,
    ):
        result = await tool.async_call(
            hass,
            MagicMock(
                tool_args={
                    "name": "Temperature",
                    "area": "Kitchen",
                    "domain": "sensor",
                    "start_date_time": "2024-01-15 00:00",
                    "end_date_time": "2024-01-15 23:59",
                }
            ),
            MagicMock(assistant="test_assistant"),
        )
        assert isinstance(result, ToolResult)

    assert "error" in result.data


# ---------------------------------------------------------------------------
# Unit tests — _deduplicate_consecutive
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("states", "expected_count", "expected_values"),
    [
        # All identical states → single entry
        (
            [
                State("sensor.test", "25.0", last_changed=datetime.now(UTC)),
                State(
                    "sensor.test",
                    "25.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=1),
                ),
                State(
                    "sensor.test",
                    "25.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=2),
                ),
            ],
            1,
            ["25.0"],
        ),
        # Alternating states → all kept
        (
            [
                State("sensor.test", "25.0", last_changed=datetime.now(UTC)),
                State(
                    "sensor.test",
                    "26.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=1),
                ),
                State(
                    "sensor.test",
                    "25.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=2),
                ),
                State(
                    "sensor.test",
                    "26.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=3),
                ),
            ],
            4,
            ["25.0", "26.0", "25.0", "26.0"],
        ),
        # Mixed: consecutive duplicates + unique values
        (
            [
                State("sensor.test", "25.0", last_changed=datetime.now(UTC)),
                State(
                    "sensor.test",
                    "25.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=1),
                ),
                State(
                    "sensor.test",
                    "26.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=2),
                ),
                State(
                    "sensor.test",
                    "26.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=3),
                ),
                State(
                    "sensor.test",
                    "26.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=4),
                ),
                State(
                    "sensor.test",
                    "27.0",
                    last_changed=datetime.now(UTC) + timedelta(minutes=5),
                ),
            ],
            3,
            ["25.0", "26.0", "27.0"],
        ),
        # Empty input
        ([], 0, []),
        # Single state → unchanged
        (
            [State("sensor.test", "42.0", last_changed=datetime.now(UTC))],
            1,
            ["42.0"],
        ),
        # With dicts
        (
            [
                {"state": "25.0"},
                {"state": "25.0"},
                {"state": "26.0"},
                {"state": "26.0"},
            ],
            2,
            ["25.0", "26.0"],
        ),
    ],
)
def test_deduplicate_consecutive(
    states: list,
    expected_count: int,
    expected_values: list[str],
) -> None:
    """Test _deduplicate_consecutive removes consecutive duplicate states."""
    tool = EntityHistoryTool({}, MagicMock(), TOOL_DOMAIN_HOME_CONTROL)
    result = tool._deduplicate_consecutive(states)
    assert len(result) == expected_count
    for i, val in enumerate(expected_values):
        assert _state_value(result[i]) == val


# ---------------------------------------------------------------------------
# Attribute history — thermostats, covers, media players and similar domains
# ---------------------------------------------------------------------------

CLIMATE_ATTRIBUTES = HISTORY_ATTRIBUTES["climate"]


def _climate_state(
    when: datetime,
    hvac_action: str,
    target: float,
    current: float,
    *,
    state: str = "heat",
    state_since: datetime | None = None,
) -> State:
    return State(
        "climate.bedroom",
        state,
        {
            "hvac_action": hvac_action,
            "temperature": target,
            "current_temperature": current,
            "friendly_name": "Bedroom",
            "hvac_modes": ["off", "heat"],
        },
        last_changed=state_since or when,
        last_updated=when,
    )


def _format_time(when: datetime) -> str:
    return when.astimezone().strftime("%a %e %b %Y, %I:%M %p")


@pytest.mark.parametrize(
    ("entity_id", "domain", "state_only"),
    [
        ("sensor.temperature", "sensor", True),
        ("binary_sensor.window", "binary_sensor", True),
        ("climate.bedroom", "climate", False),
        # Home Assistant does not record light brightness: state only.
        ("light.desk", "light", True),
        ("media_player.radio", "media_player", False),
        ("cover.blinds", "cover", False),
    ],
)
async def test_async_call_reads_attributes_for_attribute_domains(
    mock_recorder: tuple[MagicMock, MagicMock],
    hass: HomeAssistant,
    entity_id: str,
    domain: str,
    state_only: bool,
) -> None:
    """Test that attribute domains are read with every update and attributes."""
    mock_find, mock_get_instance = mock_recorder
    mock_find.return_value = State(entity_id, "on")
    mock_get_instance.return_value.async_add_executor_job = AsyncMock(
        side_effect=lambda job: job()
    )

    tool = EntityHistoryTool({}, hass)
    with patch(
        "custom_components.llm_intents.entity_history.history.get_significant_states_with_session",
        return_value={entity_id: []},
    ) as mock_history:
        result = await tool.async_call(
            hass,
            MagicMock(
                tool_args={
                    "name": "Test",
                    "domain": domain,
                    "start_date_time": "2024-01-15 00:00",
                    "end_date_time": "2024-01-15 23:59",
                }
            ),
            MagicMock(),
        )

    assert result.data == {"name": "Test", "entity_id": entity_id}
    kwargs = mock_history.call_args.kwargs
    assert kwargs["include_start_time_state"] is True
    assert kwargs["significant_changes_only"] is state_only
    assert kwargs["minimal_response"] is state_only
    assert kwargs["no_attributes"] is state_only


async def test_async_call_reports_when_heating_started(
    mock_recorder: tuple[MagicMock, MagicMock],
    hass: HomeAssistant,
) -> None:
    """Test that a thermostat's history shows when it started heating."""
    mock_find, mock_get_instance = mock_recorder
    mock_find.return_value = State("climate.bedroom", "heat")

    midnight = datetime(2024, 1, 15, 0, 0, tzinfo=UTC)
    heat_on = datetime(2024, 1, 14, 22, 0, tzinfo=UTC)
    target_up = datetime(2024, 1, 15, 7, 30, tzinfo=UTC)
    reached = datetime(2024, 1, 15, 9, 0, tzinfo=UTC)
    states = [
        # State at the start of the period: in heat mode since the evening.
        _climate_state(midnight, "idle", 19.0, 21.0, state_since=heat_on),
        # Only the room temperature changes: no new record.
        _climate_state(
            midnight + timedelta(hours=2), "idle", 19.0, 20.6, state_since=heat_on
        ),
        # The target goes up, then the valve opens: the state stays `heat`.
        _climate_state(target_up, "idle", 23.0, 20.4, state_since=heat_on),
        _climate_state(target_up, "heating", 23.0, 20.4, state_since=heat_on),
        _climate_state(
            target_up + timedelta(minutes=30),
            "heating",
            23.0,
            21.9,
            state_since=heat_on,
        ),
        _climate_state(reached, "idle", 23.0, 23.0, state_since=heat_on),
    ]
    mock_get_instance.return_value.async_add_executor_job = AsyncMock(
        return_value={"climate.bedroom": states},
    )

    tool = EntityHistoryTool({}, hass)
    result = await tool.async_call(
        hass,
        MagicMock(
            tool_args={
                "name": "Bedroom",
                "domain": "climate",
                "start_date_time": "2024-01-15 00:00",
                "end_date_time": "2024-01-15 23:59",
            }
        ),
        MagicMock(),
    )

    assert result.data["name"] == "Bedroom"
    assert result.data["entity_id"] == "climate.bedroom"
    records = result.data["sampled_states"]
    assert all("entity_id" not in r for r in records)
    assert [r["attributes"] for r in records] == [
        {"hvac_action": "idle", "temperature": 23.0, "current_temperature": 20.4},
        {"hvac_action": "heating", "temperature": 23.0, "current_temperature": 20.4},
        {"hvac_action": "idle", "temperature": 23.0, "current_temperature": 23.0},
    ]
    # Each record is timed by its own update, not by the last state change.
    assert [r["last_updated"] for r in records] == [
        _format_time(target_up),
        _format_time(target_up),
        _format_time(reached),
    ]
    assert all("last_changed" not in r for r in records)

    stats = result.data["stats"]
    assert stats["state_at_search_start"] == "heat"
    assert stats["state_at_end"] == "heat"
    assert stats["total_data_points"] == 4
    assert stats["attributes_at_search_start"] == {
        "hvac_action": "idle",
        "temperature": 19.0,
        "current_temperature": 21.0,
    }
    assert stats["attributes_at_end"] == {
        "hvac_action": "idle",
        "temperature": 23.0,
        "current_temperature": 23.0,
    }


def test_process_entity_states_attributes_without_change() -> None:
    """Test that measured values alone give no records, only start and end."""
    start = datetime(2024, 1, 15, 0, 0, tzinfo=UTC)
    states = [
        _climate_state(start + timedelta(minutes=i), "idle", 20.0, 20.0 + i / 10)
        for i in range(5)
    ]

    tool = EntityHistoryTool({}, MagicMock())
    result = tool._process_entity_states(states, {}, CLIMATE_ATTRIBUTES)

    assert "sampled_states" not in result
    assert "note" in result
    assert result["stats"]["total_data_points"] == 1
    assert result["stats"]["attributes_at_search_start"]["current_temperature"] == 20.0
    assert result["stats"]["attributes_at_end"]["current_temperature"] == 20.4


def test_process_entity_states_without_attributes_unchanged() -> None:
    """Test that the state-only path keeps its output format."""
    start = datetime(2024, 1, 15, 0, 0, tzinfo=UTC)
    states = _make_states(
        "binary_sensor.window", 3, start, lambda i: "on" if i % 2 else "off"
    )

    tool = EntityHistoryTool({}, MagicMock())
    result = tool._process_entity_states(states, {})

    assert "attributes_at_search_start" not in result["stats"]
    assert [r["state"] for r in result["sampled_states"]] == ["on", "off"]
    assert all("last_changed" in r for r in result["sampled_states"])


@pytest.mark.parametrize(
    ("attributes", "item", "expected"),
    [
        # Only the listed attributes are reported.
        (
            HISTORY_ATTRIBUTES["media_player"],
            State(
                "media_player.radio",
                "playing",
                {"media_title": "Avalon", "media_position": 12, "volume_level": 0.4},
            ),
            {"media_title": "Avalon"},
        ),
        # Unset attributes are left out.
        (
            HISTORY_ATTRIBUTES["fan"],
            State("fan.purifier", "off", {"percentage": None, "preset_mode": None}),
            {},
        ),
        # Records may be plain dicts.
        (
            HISTORY_ATTRIBUTES["cover"],
            {
                "state": "open",
                "attributes": {"current_position": 40, "device_class": "blind"},
            },
            {"current_position": 40},
        ),
        (
            HISTORY_ATTRIBUTES["cover"],
            {"state": "open", "last_changed": "2024-01-15T00:00:00+00:00"},
            {},
        ),
    ],
)
def test_attribute_values(
    attributes: tuple[str, ...],
    item: State | dict,
    expected: dict,
) -> None:
    """Test that only the listed attributes with a value are reported."""
    assert _attribute_values(item, attributes) == expected


def test_change_key() -> None:
    """Test which differences between two records make a new record."""
    now = datetime(2024, 1, 15, 0, 0, tzinfo=UTC)
    base = _climate_state(now, "idle", 20.0, 20.0)

    def key(item: State) -> tuple:
        return _change_key(item, CLIMATE_ATTRIBUTES)

    # Measured values and unlisted attributes do not count.
    assert key(_climate_state(now, "idle", 20.0, 21.5)) == key(base)
    # The state, hvac_action and the target do.
    assert key(_climate_state(now, "idle", 20.0, 20.0, state="off")) != key(base)
    assert key(_climate_state(now, "heating", 20.0, 20.0)) != key(base)
    assert key(_climate_state(now, "idle", 21.0, 20.0)) != key(base)
    # Without attributes only the state counts.
    assert _change_key(base, None) == ("heat",)


def test_deduplicate_consecutive_against_previous() -> None:
    """Test that a record equal to the one before the period is dropped."""
    now = datetime(2024, 1, 15, 0, 0, tzinfo=UTC)
    previous = _climate_state(now, "idle", 20.0, 20.0)
    states = [
        _climate_state(now + timedelta(minutes=1), "idle", 20.0, 20.3),
        _climate_state(now + timedelta(minutes=2), "heating", 20.0, 20.3),
    ]

    tool = EntityHistoryTool({}, MagicMock())
    result = tool._deduplicate_consecutive(states, CLIMATE_ATTRIBUTES, previous)

    assert result == [states[1]]


def test_process_entity_states_ignores_unavailable_gap() -> None:
    """Test that a restart gap does not look like a change."""
    start = datetime(2024, 1, 15, 0, 0, tzinfo=UTC)
    states = [
        State("binary_sensor.window", "off", last_changed=start),
        State(
            "binary_sensor.window",
            "unavailable",
            last_changed=start + timedelta(hours=13),
        ),
        State(
            "binary_sensor.window",
            "off",
            last_changed=start + timedelta(hours=13, minutes=2),
        ),
    ]

    tool = EntityHistoryTool({}, MagicMock())
    result = tool._process_entity_states(states, {})

    assert "sampled_states" not in result
    assert result["stats"] == {
        "state_at_search_start": "off",
        "state_at_end": "off",
        "total_data_points": 1,
    }
    assert result["note"].startswith("No change in this period")


@pytest.mark.parametrize(
    ("start_state", "last_state", "expect_note"),
    [
        # Same state from start to end: say there was no change.
        (State("sensor.test", "off"), State("sensor.test", "off"), True),
        # Became unavailable at the end: that is not "no change".
        (State("sensor.test", "off"), State("sensor.test", "unavailable"), False),
        (State("sensor.test", "22.5"), State("sensor.test", "23.0"), False),
    ],
)
def test_build_empty_result_note(
    start_state: State,
    last_state: State,
    expect_note: bool,
) -> None:
    """Test that a period without changes is described in words."""
    tool = EntityHistoryTool({}, MagicMock())
    result = tool._build_empty_result(start_state, last_state, {})
    assert ("note" in result) is expect_note
