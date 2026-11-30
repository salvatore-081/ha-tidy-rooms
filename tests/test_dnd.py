"""Do not disturb: forced deadlines inside it are refused; running jobs go on."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.tidy_rooms.schema import deadline_in_dnd

from .test_init import VACUUM, advance, make


def test_deadline_in_dnd() -> None:
    q = ("22:30:00", "08:00:00")
    assert deadline_in_dnd({"end": "22:30:00", "forced": True}, *q)  # its start
    assert deadline_in_dnd({"end": "07:00:00"}, *q)  # forced by default
    assert not deadline_in_dnd({"end": "22:00:00", "forced": True}, *q)
    assert not deadline_in_dnd({"end": "08:00:00", "forced": True}, *q)  # its end
    assert not deadline_in_dnd({"end": "22:30:00", "forced": False}, *q)
    assert not deadline_in_dnd({"forced": True}, *q)  # no deadline
    assert not deadline_in_dnd({"end": "22:30:00"}, None, None)


async def _call(client, **msg):
    await client.send_json_auto_id(msg)
    return (await client.receive_json())["result"]


async def test_room_and_settings_refuse_a_forced_deadline_in_dnd(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
) -> None:
    client = await hass_ws_client(hass)
    entry, kitchen, _ = await make(hass, freezer)  # do not disturb 22:30-08:00
    room_id = next(iter(entry.subentries))

    def save(passes):
        return _call(
            client,
            type="tidy_rooms/room/save",
            entry_id=entry.entry_id,
            room_id=room_id,
            data={"area": kitchen.id, "empty_minutes": 10, "passes": passes},
        )

    late = {"start": "20:30:00", "end": "22:30:00", "forced": True}
    assert await save([late]) == {"errors": {"passes.0.end": "deadline_in_dnd"}}
    assert await save([{**late, "forced": False}]) == {"room_id": room_id}
    await hass.async_block_till_done()
    assert await save([{**late, "end": "22:00:00"}]) == {"room_id": room_id}
    await hass.async_block_till_done()

    # Now the room is due at 22:00: do not disturb cannot start before it.
    options = {**entry.options, "wake_minutes": 15}
    res = await _call(
        client,
        type="tidy_rooms/settings/save",
        entry_id=entry.entry_id,
        data={**options, "quiet_start": "21:30:00"},
    )
    assert res == {"errors": {"quiet_start": "deadline_in_dnd_rooms"}}
    res = await _call(
        client,
        type="tidy_rooms/settings/save",
        entry_id=entry.entry_id,
        data={**options, "quiet_start": "22:15:00"},
    )
    assert res == {}

    # The same check in the integration's options.
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {
            "quiet_start": "21:30:00",
            "quiet_end": "08:00:00",
            "wake_minutes": 15,
            "start_timeout": 3,
            "job_done_delay": 5,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"quiet_start": "deadline_in_dnd_rooms"}


async def test_a_running_job_goes_on_into_dnd(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Do not disturb only stops jobs from starting, not the one running."""
    entry, _, calls = await make(hass, freezer)
    freezer.move_to("2026-01-12 22:20:00+01:00")
    room_id = next(iter(entry.runtime_data.rooms))
    await entry.runtime_data.async_clean_now(room_id)
    await hass.async_block_till_done()
    hass.states.async_set(VACUUM, "cleaning")
    await advance(hass, freezer, 20)  # past 22:30
    assert calls["home"] == []
    assert entry.runtime_data.job is not None
