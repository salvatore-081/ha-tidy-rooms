"""Water amount per pass, and the fields each work mode uses."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from pytest_homeassistant_custom_component.common import async_mock_service
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.tidy_rooms.const import (
    CONF_MOP_MODES,
    CONF_RESTORE_SETTINGS,
    CONF_VACUUM_MODES,
    CONF_WATER_ENTITY,
)
from custom_components.tidy_rooms.modes import ModeKinds

from .test_init import MODE, VACUUM, advance, make

WATER = "number.robot_water_amount"
MODES = ["vacuum", "mop_after_vacuum", "mop", "vacuum_and_mop"]
SPEEDS = ["quiet", "normal", "max"]


def test_mode_kinds_from_names_and_settings() -> None:
    kinds = ModeKinds(MODES, {})
    assert kinds.mop == {"mop_after_vacuum", "mop", "vacuum_and_mop"}
    assert kinds.vacuum == {"vacuum", "mop_after_vacuum", "vacuum_and_mop"}
    assert kinds.mops(None) and kinds.vacuums(None)  # the robot's own mode
    assert not kinds.vacuums("mop") and not kinds.mops("vacuum")
    # The settings win over the names.
    kinds = ModeKinds(MODES, {CONF_MOP_MODES: ["mop"], CONF_VACUUM_MODES: ["vacuum"]})
    assert kinds.mops("mop") and not kinds.mops("vacuum_and_mop")
    assert kinds.vacuums("vacuum") and not kinds.vacuums("vacuum_and_mop")
    # An empty list is the same as none: guessed again.
    assert ModeKinds(MODES, {CONF_MOP_MODES: []}).mop == ModeKinds(MODES, {}).mop


def _robot(hass: HomeAssistant, water: str = "20") -> None:
    hass.states.async_set(
        VACUUM, "docked", {"fan_speed_list": SPEEDS, "fan_speed": "normal"}
    )
    hass.states.async_set(MODE, "vacuum", {"options": MODES})
    hass.states.async_set(WATER, water, {"min": 0, "max": 50, "step": 1})


async def _hall(hass: HomeAssistant, freezer: FrozenDateTimeFactory, passes, **opts):
    """The kitchen of make(), plus a hall without sensors cleaned right away."""
    _robot(hass)
    entry, _, calls = await make(
        hass, freezer, options={CONF_WATER_ENTITY: WATER, **opts}
    )
    calls["water"] = async_mock_service(hass, "number", "set_value")
    await entry.runtime_data.async_set_enabled(False)
    hall = ar.async_get(hass).async_create("Hall")
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={"area": hall.id, "empty_minutes": 0, "passes": passes},  # type: ignore[arg-type]
            subentry_type="room",
            title="Hall",
            unique_id=hall.id,
        ),
    )
    await hass.async_block_till_done()  # reloaded
    _robot(hass)
    await entry.runtime_data.async_set_enabled(True)
    await hass.async_block_till_done()
    return entry, calls


async def test_mopping_sets_the_water_and_no_fan_speed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    pass_ = {"id": "h1", "work_mode": "mop", "water": 35, "fan_speed": "max"}
    _, calls = await _hall(hass, freezer, [pass_])
    assert calls["mode"][-1].data["option"] == "mop"
    assert [c.data for c in calls["water"]] == [{"entity_id": WATER, "value": 35}]
    assert calls["fan"] == []


async def test_vacuuming_sets_the_fan_speed_and_no_water(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    pass_ = {"id": "h1", "work_mode": "vacuum", "water": 35, "fan_speed": "max"}
    _, calls = await _hall(hass, freezer, [pass_])
    assert calls["mode"][-1].data["option"] == "vacuum"
    assert calls["water"] == []
    assert calls["fan"][-1].data["fan_speed"] == "max"


async def test_the_water_is_put_back(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    pass_ = {"id": "h1", "work_mode": "vacuum_and_mop", "water": 35}
    entry, calls = await _hall(hass, freezer, [pass_], **{CONF_RESTORE_SETTINGS: True})
    assert calls["water"][-1].data["value"] == 35
    await entry.runtime_data.async_set_enabled(False)  # only the hall
    hass.states.async_set(WATER, "35", {"min": 0, "max": 50, "step": 1})
    hass.states.async_set(MODE, "vacuum_and_mop", {"options": MODES})
    hass.states.async_set(
        VACUUM, "cleaning", {"fan_speed_list": SPEEDS, "fan_speed": "normal"}
    )
    await advance(hass, freezer, 5)
    hass.states.async_set(
        VACUUM, "docked", {"fan_speed_list": SPEEDS, "fan_speed": "normal"}
    )
    await advance(hass, freezer, 8)
    assert calls["water"][-1].data["value"] == 20.0
    assert calls["mode"][-1].data["option"] == "vacuum"


async def test_pass_form_and_save(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """The water field comes from the entity; saving drops what does not apply."""
    client = await hass_ws_client(hass)
    _robot(hass)
    entry, kitchen, _ = await make(hass, freezer, options={CONF_WATER_ENTITY: WATER})
    _robot(hass)
    room_id = next(iter(entry.subentries))
    await client.send_json_auto_id(
        {
            "type": "tidy_rooms/schema",
            "entry_id": entry.entry_id,
            "form": "room",
            "room_id": room_id,
        }
    )
    result = (await client.receive_json())["result"]
    water = next(f for f in result["pass_schema"] if f["name"] == "water")
    assert water["selector"]["number"]["min"] == 0
    assert water["selector"]["number"]["max"] == 50
    assert "mop" in result["mop_modes"] and "mop" not in result["vacuum_modes"]

    passes = [
        {"work_mode": "mop", "fan_speed": "max", "water": 30, "forced": True},
        {"work_mode": "vacuum", "fan_speed": "max", "water": 30, "forced": True},
        {
            "work_mode": "vacuum_and_mop",
            "fan_speed": "max",
            "water": 30,
            "forced": True,
        },
    ]
    await client.send_json_auto_id(
        {
            "type": "tidy_rooms/room/save",
            "entry_id": entry.entry_id,
            "room_id": room_id,
            "data": {"area": kitchen.id, "empty_minutes": 10, "passes": passes},
        }
    )
    assert (await client.receive_json())["result"] == {"room_id": room_id}
    await hass.async_block_till_done()
    saved = entry.subentries[room_id].data["passes"]
    assert ("fan_speed" in saved[0], "water" in saved[0]) == (False, True)
    assert ("fan_speed" in saved[1], "water" in saved[1]) == (True, False)
    assert ("fan_speed" in saved[2], "water" in saved[2]) == (True, True)
