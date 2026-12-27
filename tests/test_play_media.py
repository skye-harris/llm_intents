"""Tests for the PlayVideoTool."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.area_registry import AreaRegistry
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry
from homeassistant.helpers.llm import ToolResult

from custom_components.llm_intents.const import TOOL_DOMAIN_MEDIA
from custom_components.llm_intents.play_media import (
    MediaPlayerInfo,
    PlayVideoTool,
    get_video_capable_media_players,
    resolve_area_id,
)


def _tool_input(**args: Any) -> MagicMock:
    tool_input = MagicMock()
    tool_input.tool_args = args
    return tool_input


def _llm_context(assistant: str = "conversation") -> llm.LLMContext:
    return llm.LLMContext(
        platform="test",
        context=None,
        language="en",
        assistant=assistant,
        device_id=None,
    )


class _AreaEntry:
    """Plain area entry with real string attributes."""

    def __init__(self, aid: str, name: str) -> None:
        self.id = aid
        self.name = name


def _make_area_reg(areas: dict[str, str]) -> MagicMock:
    """Create a mock area registry. Mapping: id -> name."""
    area_reg = MagicMock(spec=AreaRegistry)
    entries = [_AreaEntry(aid, name) for aid, name in areas.items()]

    def get_area(x: str) -> _AreaEntry | None:
        for a in entries:
            if a.id == x or a.name == x:  # noqa: PLR1714
                return a
        return None

    area_reg.async_get_area = MagicMock(side_effect=get_area)
    area_reg.async_list_areas = MagicMock(return_value=entries)
    return area_reg


def _make_entity_reg(entities: dict[str, dict]) -> MagicMock:
    """Create a mock entity registry."""
    entity_reg = MagicMock(spec=EntityRegistry)
    entries: dict[str, MagicMock] = {}
    for eid, props in entities.items():
        entry = MagicMock()
        entry.entity_id = eid
        entry.device_id = props.get("device_id")
        entry.area_id = props.get("area_id")
        entries[eid] = entry
    entity_reg.entities = entries
    entity_reg.async_get = MagicMock(side_effect=entries.get)
    return entity_reg


def _make_device_reg(devices: dict[str, dict]) -> MagicMock:
    """Create a mock device registry."""
    device_reg = MagicMock(spec=DeviceRegistry)
    entries: dict[str, MagicMock] = {}
    for did, props in devices.items():
        dev = MagicMock()
        dev.area_id = props.get("area_id")
        entries[did] = dev

    def get_device(x: str) -> MagicMock | None:
        return entries.get(x)

    device_reg.async_get = MagicMock(side_effect=get_device)
    return device_reg


def _make_states(states: dict[str, dict]) -> MagicMock:
    """Create mocked state objects for the given attributes."""
    mock_state_entries = []
    for eid, attrs in states.items():
        entry = MagicMock()
        entry.entity_id = eid
        entry.attributes = attrs
        mock_state_entries.append(entry)

    mock_states = MagicMock()
    mock_states.async_all = MagicMock(return_value=mock_state_entries)
    return mock_states


# ---------------------------------------------------------------------------
# resolve_area_id
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("input_val", "areas", "expected"),
    [
        # Exact ID match
        ("area_1", {"area_1": "Living Room"}, "area_1"),
        # Exact name match
        ("Living Room", {"area_1": "Living Room"}, "area_1"),
        # Case-insensitive name match
        ("living room", {"area_1": "Living Room"}, "area_1"),
        # Fuzzy: input is substring of area name
        ("Living", {"area_1": "Living Room"}, "area_1"),
        # Fuzzy: area name is substring of input
        ("Living Room TV", {"area_1": "Living Room"}, "area_1"),
        # Not found
        ("Nonexistent", {"area_1": "Living Room"}, None),
    ],
)
def test_resolve_area_id(input_val: str, areas: dict, expected: str | None) -> None:
    """Test area resolution: exact, case-insensitive, fuzzy, and missing."""
    hass = MagicMock()
    with patch(
        "custom_components.llm_intents.play_media.ar.async_get",
        return_value=_make_area_reg(areas),
    ):
        result = resolve_area_id(hass, input_val)
    assert result == expected


# ---------------------------------------------------------------------------
# get_video_capable_media_players
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    (
        "entities",
        "states",
        "expected",
    ),
    [
        # TV -> included
        (
            {
                "media_player.tv": {
                    "device_id": "dev_1",
                    "area_id": "area_1",
                    "device_class": "tv",
                },
            },
            {"media_player.tv": {"device_class": "tv", "supported_features": 512}},
            ["media_player.tv"],
        ),
        # Receiver -> included
        (
            {
                "media_player.receiver": {
                    "device_id": "dev_2",
                    "area_id": "area_1",
                    "device_class": "receiver",
                },
            },
            {
                "media_player.receiver": {
                    "device_class": "receiver",
                    "supported_features": 512,
                }
            },
            ["media_player.receiver"],
        ),
        # Speaker -> skipped (audio-only)
        (
            {
                "media_player.speaker": {
                    "device_id": "dev_3",
                    "area_id": "area_1",
                    "device_class": "speaker",
                },
            },
            {
                "media_player.speaker": {
                    "device_class": "speaker",
                    "supported_features": 512,
                }
            },
            [],
        ),
        # Entity without PLAY_MEDIA feature -> skipped
        (
            {
                "media_player.tv": {
                    "device_id": "dev_1",
                    "area_id": "area_1",
                    "device_class": "tv",
                },
            },
            {"media_player.tv": {"device_class": "tv"}},
            [],
        ),
        # Entity without device_class -> skipped
        (
            {
                "media_player.tv": {
                    "device_id": "dev_1",
                    "area_id": "area_1",
                    "device_class": None,
                },
            },
            {"media_player.tv": {"supported_features": 512}},
            [],
        ),
        # Multiple capable players -> all returned
        (
            {
                "media_player.tv": {
                    "device_id": "dev_1",
                    "area_id": "area_1",
                    "device_class": "tv",
                },
                "media_player.receiver": {
                    "device_id": "dev_2",
                    "area_id": "area_2",
                    "device_class": "receiver",
                },
            },
            {
                "media_player.tv": {"device_class": "tv", "supported_features": 512},
                "media_player.receiver": {
                    "device_class": "receiver",
                    "supported_features": 512,
                },
            },
            ["media_player.tv", "media_player.receiver"],
        ),
        # Entity with no state -> skipped
        (
            {
                "media_player.tv": {
                    "device_id": "dev_1",
                    "area_id": "area_1",
                    "device_class": "tv",
                },
            },
            {},
            [],
        ),
    ],
)
def test_get_video_capable_media_players(
    hass: HomeAssistant,
    entities: dict,
    states: dict,
    expected: list[str],
) -> None:
    """Test video-capable player discovery with various configurations."""
    hass.states = _make_states(states)
    exposed_entities = {entity_id: {} for entity_id in states}

    with (
        patch(
            "custom_components.llm_intents.play_media.er.async_get",
            return_value=_make_entity_reg(entities),
        ),
        patch(
            "custom_components.llm_intents.play_media.dr.async_get",
            return_value=_make_device_reg({}),
        ),
        patch(
            "custom_components.llm_intents.play_media.async_get_exposed_entities",
            return_value=exposed_entities,
        ),
    ):
        result = get_video_capable_media_players(hass, "conversation")
    assert [player.entity_id for player in result] == expected


def test_get_video_capable_media_players_excludes_unexposed(
    hass: HomeAssistant,
) -> None:
    """Only players exposed to the assistant are returned."""
    states = {
        "media_player.tv": {"device_class": "tv", "supported_features": 512},
        "media_player.receiver": {
            "device_class": "receiver",
            "supported_features": 512,
        },
    }
    entities = {
        "media_player.tv": {"area_id": "area_1"},
        "media_player.receiver": {"area_id": "area_2"},
    }
    hass.states = _make_states(states)

    with (
        patch(
            "custom_components.llm_intents.play_media.er.async_get",
            return_value=_make_entity_reg(entities),
        ),
        patch(
            "custom_components.llm_intents.play_media.dr.async_get",
            return_value=_make_device_reg({}),
        ),
        patch(
            "custom_components.llm_intents.play_media.async_get_exposed_entities",
            return_value={"media_player.tv": {}},
        ),
    ):
        result = get_video_capable_media_players(hass, "conversation")

    assert [player.entity_id for player in result] == ["media_player.tv"]


def test_get_video_capable_media_players_uses_device_area(
    hass: HomeAssistant,
) -> None:
    """Fall back to the device area when the entity has no area."""
    hass.states = _make_states(
        {"media_player.tv": {"device_class": "tv", "supported_features": 512}}
    )
    entities = {
        "media_player.tv": {"device_id": "dev_1", "area_id": None},
    }

    with (
        patch(
            "custom_components.llm_intents.play_media.er.async_get",
            return_value=_make_entity_reg(entities),
        ),
        patch(
            "custom_components.llm_intents.play_media.dr.async_get",
            return_value=_make_device_reg({"dev_1": {"area_id": "area_2"}}),
        ),
        patch(
            "custom_components.llm_intents.play_media.dr.async_get_effective_area_id",
            side_effect=lambda _hass, device: device.area_id,
        ),
        patch(
            "custom_components.llm_intents.play_media.async_get_exposed_entities",
            return_value={"media_player.tv": {}},
        ),
    ):
        result = get_video_capable_media_players(hass, "conversation")

    assert result == [MediaPlayerInfo(entity_id="media_player.tv", area_id="area_2")]


# ---------------------------------------------------------------------------
# PlayVideoTool.async_call
# ---------------------------------------------------------------------------


def test_play_video_uses_llm_context_assistant(hass: HomeAssistant) -> None:
    """The tool discovers players using the active assistant's exposure."""
    with patch(
        "custom_components.llm_intents.play_media.get_video_capable_media_players",
        return_value=[],
    ) as get_players:
        PlayVideoTool({}, hass, TOOL_DOMAIN_MEDIA, _llm_context("custom_assistant"))

    get_players.assert_called_once_with(hass=hass, assistant="custom_assistant")


@pytest.mark.parametrize(
    (
        "tool_args",
        "video_players",
        "area_id",
        "expected_success",
        "expected_error",
        "expected_target",
    ),
    [
        # Success via entity_id
        (
            {"video_url": "https://youtu.be/abc", "entity_id": "media_player.tv"},
            ["media_player.tv"],
            None,
            True,
            None,
            {"entity_id": ["media_player.tv"]},
        ),
        # Success via area
        (
            {"video_url": "https://youtu.be/abc", "area": "Living Room"},
            ["media_player.tv"],
            "area_1",
            True,
            None,
            {"entity_id": ["media_player.tv"]},
        ),
        # device_id is no longer supported and is ignored
        (
            {"video_url": "https://youtu.be/abc", "device_id": "dev_1"},
            ["media_player.tv"],
            None,
            True,
            None,
            {"entity_id": ["media_player.tv"]},
        ),
        # No target, single player -> auto-selected
        (
            {"video_url": "https://youtu.be/abc"},
            ["media_player.tv"],
            None,
            True,
            None,
            {"entity_id": ["media_player.tv"]},
        ),
        # No target, no players -> error
        (
            {"video_url": "https://youtu.be/abc"},
            [],
            None,
            False,
            "No video-capable media players exposed to this assistant.",
            None,
        ),
        # No target, multiple players -> error
        (
            {"video_url": "https://youtu.be/abc"},
            ["media_player.tv", "media_player.receiver"],
            None,
            False,
            "Must specify at least one of: entity_id or area",
            None,
        ),
        # Unresolved area -> error
        (
            {"video_url": "https://youtu.be/abc", "area": "Nowhere"},
            [],
            None,
            False,
            "Could not find area 'Nowhere'. Please check the area name and try again.",
            None,
        ),
        # Area with no video players -> error
        (
            {"video_url": "https://youtu.be/abc", "area": "Kitchen"},
            [],
            "area_kitchen",
            False,
            "No video-capable media players found in area 'Kitchen'.",
            None,
        ),
        # entity_id + area -> combined
        (
            {
                "video_url": "https://youtu.be/abc",
                "entity_id": "media_player.tv",
                "area": "Living Room",
            },
            ["media_player.tv", "media_player.receiver"],
            "area_1",
            True,
            None,
            {"entity_id": ["media_player.tv", "media_player.receiver"]},
        ),
        # Unexposed entity -> error
        (
            {
                "video_url": "https://youtu.be/abc",
                "entity_id": "media_player.unexposed",
            },
            ["media_player.tv"],
            None,
            False,
            "Media player(s) not exposed to this assistant: media_player.unexposed",
            None,
        ),
        # Service call raises exception -> error
        (
            {"video_url": "https://youtu.be/abc", "entity_id": "media_player.tv"},
            ["media_player.tv"],
            None,
            False,
            "Failed to play video on media_player.tv:",
            None,
        ),
    ],
)
async def test_async_call(
    hass: HomeAssistant,
    tool_args: dict,
    video_players: list[str],
    area_id: str | None,
    expected_success: bool,
    expected_error: str | None,
    expected_target: dict | None,
) -> None:
    """Test PlayVideoTool.async_call with various input combinations."""
    mp_info_players = [
        MediaPlayerInfo(entity_id=eid, area_id=area_id) for eid in video_players
    ]

    # Mock area registry
    area_reg = MagicMock(spec=AreaRegistry)
    area_input = tool_args.get("area")
    if area_input and area_input != "Nowhere":
        area = MagicMock(id=area_id or "area_1", name=area_input)
        area_reg.async_get_area = MagicMock(return_value=area)
        area_reg.async_list_areas = MagicMock(return_value=[area])
    else:
        area_reg.async_get_area = MagicMock(return_value=None)
        area_reg.async_list_areas = MagicMock(return_value=[])

    service_error = (
        RuntimeError("service error")
        if expected_error and "Failed" in expected_error
        else None
    )

    mock_services = MagicMock()
    mock_services.async_call = AsyncMock(side_effect=service_error)
    hass.services = mock_services

    with (
        patch(
            "custom_components.llm_intents.play_media.ar.async_get",
            return_value=area_reg,
        ),
        patch(
            "custom_components.llm_intents.play_media.get_video_capable_media_players",
            return_value=mp_info_players,
        ),
    ):
        tool = PlayVideoTool({}, hass, TOOL_DOMAIN_MEDIA, _llm_context())
        result = await tool.async_call(hass, _tool_input(**tool_args), _llm_context())
        assert isinstance(result, ToolResult)

    if expected_success:
        assert result.data["success"] is True
        assert result.data["video_url"] == tool_args["video_url"]
        if expected_target:
            mock_services.async_call.assert_awaited_once()
            call_target = mock_services.async_call.call_args[1]["target"]
            assert call_target == expected_target
    else:
        assert result.error is True
        assert expected_error in result.data["error"]
