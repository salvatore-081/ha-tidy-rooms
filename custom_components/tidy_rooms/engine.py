"""Runtime engine: feeds the planner with live state and drives the robot."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Any

import voluptuous as vol
from homeassistant.components.vacuum import (
    ATTR_FAN_SPEED,
    SERVICE_CLEAN_AREA,
    SERVICE_RETURN_TO_BASE,
    SERVICE_SET_FAN_SPEED,
    VacuumActivity,
)
from homeassistant.components.vacuum import (
    DOMAIN as VACUUM_DOMAIN,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.script import Script, async_validate_actions_config
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AREA,
    CONF_BATTERY_ENTITY,
    CONF_CLEAN_ACTION,
    CONF_EMPTY_MINUTES,
    CONF_FINISHED_EVENT,
    CONF_JOB_DONE_DELAY,
    CONF_JOB_ENTITY,
    CONF_MIN_BATTERY,
    CONF_NORMAL_FAN_SPEED,
    CONF_OCCUPANCY_SENSORS,
    CONF_PASSES,
    CONF_PROXY_SENSORS,
    CONF_QUIET_END,
    CONF_QUIET_FAN_SPEED,
    CONF_QUIET_START,
    CONF_RESTORE_SETTINGS,
    CONF_ROOM_ORDER,
    CONF_START_TIMEOUT,
    CONF_STOP_PAUSE,
    CONF_VACUUM,
    CONF_WAKE_DAYS,
    CONF_WAKE_MINUTES,
    CONF_WAKE_SENSORS,
    CONF_WATER_ENTITY,
    CONF_WORK_MODE_ENTITY,
    DEFAULT_JOB_DONE_DELAY,
    DEFAULT_START_TIMEOUT,
    DEFAULT_STOP_PAUSE,
    DOMAIN,
    FAILED_COOLDOWN_MINUTES,
    FINISHED_OK_EVENTS,
    MAX_JOB_DURATION,
    MAX_START_ATTEMPTS,
    STORAGE_VERSION,
    SUBENTRY_ROOM,
    WEEKDAYS,
)
from .history import JobHistory, JobRecord
from .legacy import legacy_done, legacy_kind
from .modes import ModeKinds
from .planner import (
    Decision,
    GlobalConfig,
    PassDone,
    PassStatus,
    Plan,
    RobotState,
    RoomConfig,
    RoomOutlook,
    RoomState,
    candidate,
    manual_target,
    next_room,
    outlook,
    pass_from_data,
    pass_states,
    plan,
)
from .schema import work_modes

_LOGGER = logging.getLogger(__name__)

TICK = timedelta(minutes=1)
RESTORE_ATTEMPTS = 3
RESTORE_RETRY = timedelta(minutes=2)
SAVE_DELAY = 10  # seconds
_BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN)


class JobPhase(StrEnum):
    """Phase of the running job."""

    STARTING = "starting"  # command sent, robot not moving yet
    RUNNING = "running"  # robot cleaning, or back at the dock mid-job
    FINISHING = "finishing"  # docked, waiting to be sure the job is over


@dataclass(slots=True)
class Job:
    """The job the robot is doing for us."""

    decision: Decision
    phase: JobPhase
    started: datetime  # last start attempt
    created: datetime  # first start attempt
    attempts: int = 1
    docked_since: datetime | None = None
    quiet_applied: bool = False
    manual: bool = False  # started from a button or the panel
    day: str = ""  # local date of the first start: a pass counts on that day

    def serialize(self) -> dict[str, Any]:
        """For the store: a reload must not forget a running job."""
        d = self.decision
        return {
            "room_id": d.room_id,
            "pass_id": d.pass_id,
            "work_mode": d.work_mode,
            "fan_speed": d.fan_speed,
            "water": d.water,
            "forced": d.forced,
            "quiet": d.quiet,
            "phase": self.phase.value,
            "started": self.started.isoformat(),
            "created": self.created.isoformat(),
            "attempts": self.attempts,
            "docked_since": _iso(self.docked_since),
            "quiet_applied": self.quiet_applied,
            "manual": self.manual,
            "day": self.day,
        }

    @classmethod
    def restore(cls, data: dict[str, Any]) -> Job | None:
        """Inverse of serialize; None if the data is unusable."""
        try:
            started = _dt(data["started"])
            created = _dt(data["created"])
            if started is None or created is None:
                return None
            return cls(
                decision=Decision(
                    data["room_id"],
                    data.get("pass_id"),
                    data.get("work_mode"),
                    data.get("fan_speed"),
                    forced=bool(data["forced"]),
                    quiet=bool(data["quiet"]),
                    water=data.get("water"),
                ),
                phase=JobPhase(data["phase"]),
                started=started,
                created=created,
                attempts=int(data["attempts"]),
                docked_since=_dt(data.get("docked_since")),
                quiet_applied=bool(data.get("quiet_applied")),
                manual=bool(data.get("manual")),
                day=data.get("day") or dt_util.as_local(created).date().isoformat(),
            )
        except KeyError, TypeError, ValueError:
            return None


@dataclass(slots=True)
class Room:
    """Configuration and live state of one room."""

    subentry_id: str
    area_id: str
    config: RoomConfig
    state: RoomState
    clean_action: list[dict[str, Any]] | None = None
    script: Script | None = None
    action_error: bool = False
    last_result: str | None = None  # done / interrupted / failed / stopped


@dataclass(slots=True)
class RobotRestore:
    """The robot's settings before a series of jobs, to put back at the end.

    `mode`/`fan`/`water` are the values to put back (None: nothing to
    restore); `set_*` the last ones Tidy Rooms sent. A value that is neither
    was changed by someone else: it is left alone.
    """

    mode: str | None
    fan: str | None
    set_mode: str | None = None
    set_fan: str | None = None
    water: float | str | None = None
    set_water: float | str | None = None
    pending: bool = False  # the series is over: restore when possible
    attempts: int = 0
    next_try: datetime | None = None

    def serialize(self) -> dict[str, Any]:
        """For the store."""
        return {
            "mode": self.mode,
            "fan": self.fan,
            "set_mode": self.set_mode,
            "set_fan": self.set_fan,
            "water": self.water,
            "set_water": self.set_water,
            "pending": self.pending,
            "attempts": self.attempts,
            "next_try": _iso(self.next_try),
        }

    @classmethod
    def restore(cls, data: dict[str, Any]) -> RobotRestore | None:
        """Inverse of serialize."""
        try:
            return cls(
                mode=data.get("mode"),
                fan=data.get("fan"),
                set_mode=data.get("set_mode"),
                set_fan=data.get("set_fan"),
                water=data.get("water"),
                set_water=data.get("set_water"),
                pending=bool(data.get("pending")),
                attempts=int(data.get("attempts", 0)),
                next_try=_dt(data.get("next_try")),
            )
        except TypeError, ValueError:
            return None


def update_signal(entry_id: str) -> str:
    """Dispatcher signal sent when anything of an entry changes."""
    return f"{DOMAIN}_{entry_id}_update"


def _time(value: str | None) -> time | None:
    return dt_util.parse_time(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return dt_util.as_local(value).isoformat() if value else None


def _dt(value: str | None) -> datetime | None:
    return dt_util.parse_datetime(value) if value else None


def _hm(value: time | None) -> str | None:
    return value.isoformat() if value else None


def _done_from_store(raw: list[Any]) -> list[PassDone]:
    done: list[PassDone] = []
    for item in raw:
        try:
            done.append(
                PassDone(
                    str(item["pass_id"]),
                    _dt(item.get("at")),
                    item.get("work_mode"),
                    bool(item.get("manual")),
                )
            )
        except KeyError, TypeError:
            continue
    return done


@dataclass(slots=True)
class _Persisted:
    day: str = ""
    awake_day: str = ""
    enabled: bool = True
    rooms: dict[str, dict[str, Any]] = field(default_factory=dict)


class TidyRoomsEngine:
    """Owns the live state of one Tidy Rooms entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Read the configuration."""
        self.hass = hass
        self.entry = entry
        opts = entry.options
        self.vacuum_entity: str = entry.data[CONF_VACUUM]
        self.gcfg = GlobalConfig(
            quiet_start=_time(opts.get(CONF_QUIET_START)),
            quiet_end=_time(opts.get(CONF_QUIET_END)),
            min_battery=int(opts.get(CONF_MIN_BATTERY, 0)),
        )
        self.wake_sensors: list[str] = list(opts.get(CONF_WAKE_SENSORS) or [])
        self.wake_minutes = int(opts.get(CONF_WAKE_MINUTES, 0))
        self.wake_days: list[str] = list(opts.get(CONF_WAKE_DAYS) or [])
        self.work_mode_entity: str | None = opts.get(CONF_WORK_MODE_ENTITY)
        # Put the robot's work mode and fan speed back after our jobs.
        self.restore_settings = bool(opts.get(CONF_RESTORE_SETTINGS, False))
        self.normal_fan: str | None = opts.get(CONF_NORMAL_FAN_SPEED)
        self.quiet_fan: str | None = opts.get(CONF_QUIET_FAN_SPEED)
        # The robot's water amount (number or select), set per pass.
        self.water_entity: str | None = opts.get(CONF_WATER_ENTITY)
        # A room stopped from the panel is left alone for this long.
        self.stop_pause = timedelta(
            minutes=int(opts.get(CONF_STOP_PAUSE, DEFAULT_STOP_PAUSE))
        )
        self.battery_entity: str | None = opts.get(CONF_BATTERY_ENTITY)
        self.finished_event: str | None = opts.get(CONF_FINISHED_EVENT)
        # Binary sensor that is on for the whole job (preferred end signal).
        self.job_entity: str | None = opts.get(CONF_JOB_ENTITY)
        self.start_timeout = timedelta(
            minutes=int(opts.get(CONF_START_TIMEOUT, DEFAULT_START_TIMEOUT))
        )
        self.done_delay = timedelta(
            minutes=int(opts.get(CONF_JOB_DONE_DELAY, DEFAULT_JOB_DONE_DELAY))
        )

        self.rooms: dict[str, Room] = {}
        for sub in entry.subentries.values():
            if sub.subentry_type != SUBENTRY_ROOM:
                continue
            d = sub.data
            raw_passes = d.get(CONF_PASSES) or []
            self.rooms[sub.subentry_id] = Room(
                subentry_id=sub.subentry_id,
                area_id=d[CONF_AREA],
                config=RoomConfig(
                    room_id=sub.subentry_id,
                    name=sub.title,
                    occupancy_sensors=tuple(d.get(CONF_OCCUPANCY_SENSORS) or ()),
                    proxy_sensors=tuple(d.get(CONF_PROXY_SENSORS) or ()),
                    empty_minutes=int(d.get(CONF_EMPTY_MINUTES, 0)),
                    passes=tuple(pass_from_data(p) for p in raw_passes),
                ),
                state=RoomState(),
                clean_action=d.get(CONF_CLEAN_ACTION) or None,
            )
        # Priority order (last tie-breaker of the plan): set from the panel.
        self.rooms = self._ordered(self.rooms, opts.get(CONF_ROOM_ORDER) or [])

        self.enabled = True
        self.job: Job | None = None
        self.robot_restore: RobotRestore | None = None
        # Robot commands of a job, of a restore and of a return home must not
        # interleave.
        self._robot_lock = asyncio.Lock()
        self.last_plan: Plan = Plan(decision=None)
        self.awake_today = False
        self._awake_day = ""
        self._day = ""
        self._failed_until: datetime | None = None
        self._wake_on_since: dict[str, datetime] = {}
        self._unsubs: list[Callable[[], None]] = []
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._context = Context()
        self.history = JobHistory(hass, entry.entry_id)
        self.device_id: str | None = None  # set by async_setup_entry
        self.loaded_config = self.config_key(entry)

    @staticmethod
    def _ordered(rooms: dict[str, Room], order: list[str]) -> dict[str, Room]:
        """Rooms in `order`; rooms missing from it keep their order, at the end."""
        rank = {room_id: i for i, room_id in enumerate(order)}
        ids = sorted(rooms, key=lambda r: rank.get(r, len(rank)))
        return {room_id: rooms[room_id] for room_id in ids}

    @staticmethod
    def config_key(entry: ConfigEntry) -> tuple:
        """What needs a reload when it changes (the room order does not)."""
        options = {k: v for k, v in entry.options.items() if k != CONF_ROOM_ORDER}
        rooms = {
            sid: (sub.title, dict(sub.data)) for sid, sub in entry.subentries.items()
        }
        return (repr(sorted(options.items())), repr(sorted(rooms.items())), entry.title)

    def apply_order(self, order: list[str]) -> None:
        """Change the priority order without a reload."""
        self.rooms = self._ordered(self.rooms, order)
        self._evaluate()

    # ------------------------------------------------------------------ setup

    @property
    def signal(self) -> str:
        """Dispatcher signal sent when anything changes."""
        return update_signal(self.entry.entry_id)

    async def async_start(self) -> None:
        """Restore state and start listening."""
        await self._async_restore()
        await self.history.async_load()
        await self._async_build_scripts()
        now = dt_util.now()
        self._roll_day(now)
        for room in self.rooms.values():
            self._refresh_room(room, now, initial=True)
        for sensor in self.wake_sensors:
            state = self.hass.states.get(sensor)
            if state and state.state == STATE_ON:
                self._wake_on_since[sensor] = state.last_changed
        if self.job is not None:
            # Restored job: catch up with what the robot did meanwhile.
            if self.job_entity and (js := self.hass.states.get(self.job_entity)):
                self._on_job_entity(js.state, now)
            elif vs := self.hass.states.get(self.vacuum_entity):
                self._on_vacuum(vs.state, now)

        watched = {self.vacuum_entity, *self.wake_sensors}
        for room in self.rooms.values():
            watched.update(room.config.occupancy_sensors, room.config.proxy_sensors)
        if self.finished_event:
            watched.add(self.finished_event)
        if self.job_entity:
            watched.add(self.job_entity)
        self._unsubs.append(
            async_track_state_change_event(self.hass, sorted(watched), self._on_state)
        )
        self._unsubs.append(async_track_time_interval(self.hass, self._on_tick, TICK))
        self._unsubs.append(
            async_track_time_change(self.hass, self._on_midnight, 0, 0, 0)
        )
        self._evaluate()

    async def async_stop(self) -> None:
        """Stop listening and save."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self._store.async_save(self._serialize())
        await self.history.async_save()

    async def _async_build_scripts(self) -> None:
        """Validate the custom clean actions (the selector does not)."""
        for room in self.rooms.values():
            if not room.clean_action:
                continue
            try:
                actions = await async_validate_actions_config(
                    self.hass, cv.SCRIPT_SCHEMA(room.clean_action)
                )
            except (vol.Invalid, HomeAssistantError) as err:
                _LOGGER.error(
                    "Invalid clean action for %s, the room will not be cleaned: %s",
                    room.config.name,
                    err,
                )
                room.action_error = True
                continue
            room.script = Script(
                self.hass,
                actions,
                f"Tidy Rooms {room.config.name}",
                DOMAIN,
                logger=_LOGGER,
            )

    async def _async_restore(self) -> None:
        data = await self._store.async_load() or {}
        self.enabled = data.get("enabled", True)
        self._day = data.get("day", "")
        self._awake_day = data.get("awake_day", "")
        stored = data.get("rooms", {})
        for room_id, room in self.rooms.items():
            saved = stored.get(room_id, {})
            st = room.state
            st.enabled = saved.get("enabled", True)
            if "done_today" in saved:
                st.done_today = _done_from_store(saved["done_today"])
                st.last_clean = _dt(saved.get("last_clean"))
                st.hold_until = _dt(saved.get("hold_until"))
            else:  # saved by 0.3.0: counts per kind
                st.last_clean = _dt(saved.get("last_vacuum"))
                st.done_today = legacy_done(
                    [p.pass_id for p in room.config.passes],
                    int(saved.get("full_today", 0)),
                    int(saved.get("vacuum_today", 0)),
                    st.last_clean,
                )
            room.last_result = saved.get("last_result")
        if self.restore_settings and (raw := data.get("robot_restore")):
            self.robot_restore = RobotRestore.restore(raw)
        raw = data.get("job")
        job = self._restore_job(raw) if raw else None
        if (
            job is not None
            and job.decision.room_id in self.rooms
            and dt_util.now() - job.created < MAX_JOB_DURATION
        ):
            self.job = job

    def _restore_job(self, raw: dict[str, Any]) -> Job | None:
        """A saved job; one saved by 0.3.0 goes on the matching converted pass."""
        if "kind" in raw and "pass_id" not in raw:
            room = self.rooms.get(raw.get("room_id", ""))
            if room is None:
                return None
            done = {d.pass_id for d in room.state.done_today}
            match = next(
                (
                    p
                    for p in room.config.passes
                    if legacy_kind(p.pass_id) == raw["kind"] and p.pass_id not in done
                ),
                None,
            )
            raw = {
                **raw,
                "pass_id": match.pass_id if match else None,
                "work_mode": match.work_mode if match else None,
                "fan_speed": match.fan_speed if match else None,
            }
        return Job.restore(raw)

    def _serialize(self) -> dict[str, Any]:
        return {
            "day": self._day,
            "awake_day": self._awake_day,
            "enabled": self.enabled,
            "job": self.job.serialize() if self.job else None,
            "robot_restore": self.robot_restore.serialize()
            if self.robot_restore
            else None,
            "rooms": {
                room_id: {
                    "enabled": r.state.enabled,
                    "done_today": [
                        {
                            "pass_id": d.pass_id,
                            "at": _iso(d.at),
                            "work_mode": d.work_mode,
                            "manual": d.manual,
                        }
                        for d in r.state.done_today
                    ],
                    "last_clean": _iso(r.state.last_clean),
                    "hold_until": _iso(r.state.hold_until),
                    "last_result": r.last_result,
                }
                for room_id, r in self.rooms.items()
            },
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._serialize, SAVE_DELAY)

    # ------------------------------------------------------------- live state

    def _roll_day(self, now: datetime) -> None:
        today = now.date().isoformat()
        if self._day != today:
            self._day = today
            for room in self.rooms.values():
                room.state.done_today = []
            self._save()
        self.awake_today = self._awake_day == today

    def _refresh_room(self, room: Room, now: datetime, initial: bool = False) -> None:
        st, cfg = room.state, room.config
        if cfg.occupancy_sensors:
            states = [self.hass.states.get(e) for e in cfg.occupancy_sensors]
            valid = [s for s in states if s is not None and s.state not in _BAD]
            if not valid:
                st.occupied, st.empty_since = None, None
            elif any(s.state == STATE_ON for s in valid):
                st.occupied, st.empty_since = True, None
            else:
                was_empty = st.occupied is False and st.empty_since is not None
                st.occupied = False
                if initial:
                    st.empty_since = max(s.last_changed for s in valid)
                elif not was_empty:
                    st.empty_since = now
        st.proxy_active = any(
            (s := self.hass.states.get(e)) is not None and s.state == STATE_ON
            for e in cfg.proxy_sensors
        )

    def _update_awake(self, now: datetime) -> None:
        if self.awake_today:
            return
        if not self.wake_sensors or WEEKDAYS[now.weekday()] not in self.wake_days:
            return
        if self.gcfg.quiet_end is not None and now.time() < self.gcfg.quiet_end:
            return
        need = timedelta(minutes=self.wake_minutes)
        for since in self._wake_on_since.values():
            # Presence that started during quiet hours counts from their end.
            if self.gcfg.quiet_end is not None:
                since = max(
                    since, datetime.combine(now.date(), self.gcfg.quiet_end, now.tzinfo)
                )
            if now - since >= need:
                self.awake_today = True
                self._awake_day = now.date().isoformat()
                self._save()
                return

    @property
    def awake(self) -> bool:
        """False while waiting for the household to wake up."""
        now = dt_util.now()
        if not self.wake_sensors or WEEKDAYS[now.weekday()] not in self.wake_days:
            return True
        return self.awake_today

    def _robot(self) -> RobotState:
        state = self.hass.states.get(self.vacuum_entity)
        if state is None or state.state in _BAD:
            return RobotState(available=False, idle=False)
        battery: int | None = None
        if self.battery_entity:
            bat = self.hass.states.get(self.battery_entity)
            if bat is not None and bat.state not in _BAD:
                try:
                    battery = int(float(bat.state))
                except ValueError:
                    battery = None
        elif (level := state.attributes.get("battery_level")) is not None:
            battery = int(level)
        idle = state.state in (VacuumActivity.DOCKED, VacuumActivity.IDLE)
        if self.job_entity:
            job_state = self.hass.states.get(self.job_entity)
            # A job started elsewhere (app, schedule) keeps the robot busy.
            if job_state is not None and job_state.state == STATE_ON:
                idle = False
        return RobotState(available=True, idle=idle, battery=battery)

    # ---------------------------------------------------------------- events

    @callback
    def _on_state(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new = event.data["new_state"]
        now = dt_util.now()
        if entity_id in self.wake_sensors:
            if new is not None and new.state == STATE_ON:
                self._wake_on_since.setdefault(entity_id, now)
            else:
                self._wake_on_since.pop(entity_id, None)
        if entity_id == self.finished_event and new is not None and self.job:
            self._on_finished_event(new.attributes.get("event_type"), now)
        if entity_id == self.job_entity and new is not None:
            self._on_job_entity(new.state, now)
        if entity_id == self.vacuum_entity:
            self._on_vacuum(new.state if new else None, now)
        for room in self.rooms.values():
            cfg = room.config
            if entity_id in cfg.occupancy_sensors or entity_id in cfg.proxy_sensors:
                # Presence only decides when a job starts: a running job is
                # never stopped or slowed down, since radars can detect the robot.
                self._refresh_room(room, now)
        self._evaluate()

    @callback
    def _on_tick(self, now: datetime) -> None:
        now = dt_util.now()
        self._roll_day(now)
        self._check_job_timers(now)
        self._evaluate()
        self._check_restore(now)

    @callback
    def _on_midnight(self, now: datetime) -> None:
        self._roll_day(dt_util.now())
        self._evaluate()

    # ------------------------------------------------------------------ jobs

    def _on_vacuum(self, state: str | None, now: datetime) -> None:
        job = self.job
        if job is None or state is None or state in _BAD:
            return  # unavailable/unknown say nothing about the job
        if state in (VacuumActivity.CLEANING, VacuumActivity.RETURNING):
            job.phase = JobPhase.RUNNING
            job.docked_since = None
        elif state in (VacuumActivity.DOCKED, VacuumActivity.IDLE):
            if self.job_entity:
                return  # the job entity decides when the job is over
            if job.phase is not JobPhase.STARTING and job.docked_since is None:
                job.phase = JobPhase.FINISHING
                job.docked_since = now
        elif state == VacuumActivity.ERROR:
            self._fail_job(now)

    def _on_job_entity(self, state: str, now: datetime) -> None:
        job = self.job
        if job is None or state in _BAD:
            return
        if state == STATE_ON:
            job.phase = JobPhase.RUNNING
            job.docked_since = None
        elif job.phase is not JobPhase.STARTING:
            # On, then off: the robot reports the job as finished.
            self._complete_job(now)

    def _on_finished_event(self, event_type: str | None, now: datetime) -> None:
        job = self.job
        if job is None or job.phase is JobPhase.STARTING:
            return
        if event_type in FINISHED_OK_EVENTS:
            self._complete_job(now)
        elif event_type is not None:
            self._end_job("stopped")

    def _check_job_timers(self, now: datetime) -> None:
        job = self.job
        if job is None:
            return
        if now - job.created >= MAX_JOB_DURATION:
            _LOGGER.warning(
                "Job in %s did not end within %s: giving up",
                self.rooms[job.decision.room_id].config.name,
                MAX_JOB_DURATION,
            )
            self._fail_job(now)
            return
        if job.phase is JobPhase.STARTING and now - job.started >= self.start_timeout:
            if job.attempts >= MAX_START_ATTEMPTS:
                _LOGGER.warning(
                    "Robot did not start cleaning %s after %s attempts",
                    self.rooms[job.decision.room_id].config.name,
                    job.attempts,
                )
                self._fail_job(now)
                return
            job.attempts += 1
            job.started = now
            self.hass.async_create_task(self._async_send_job(job.decision))
        elif (
            job.phase is JobPhase.FINISHING
            and job.docked_since is not None
            and now - job.docked_since >= self.done_delay
        ):
            self._complete_job(now)

    def _fail_job(self, now: datetime) -> None:
        """The job failed: pause for a while, so a broken robot is not hammered."""
        self._failed_until = now + timedelta(minutes=FAILED_COOLDOWN_MINUTES)
        self._end_job("failed")

    def _complete_job(self, now: datetime) -> None:
        job = self.job
        if job is None:
            return
        room = self.rooms[job.decision.room_id]
        st = room.state
        p = room.config.get_pass(job.decision.pass_id)
        if p is not None:
            # A manual cleaning that matches no pass does not count, and does
            # not restart the gap either.
            st.last_clean = now
            if job.day == now.date().isoformat():
                st.done_today.append(
                    PassDone(p.pass_id, now, job.decision.work_mode, job.manual)
                )
        self._end_job("done")

    def _end_job(self, result: str) -> None:
        job = self.job
        if job is None:
            return
        room = self.rooms[job.decision.room_id]
        room.last_result = result
        self.history.add(
            JobRecord(
                room_id=room.subentry_id,
                room=room.config.name,
                work_mode=job.decision.work_mode,
                pass_id=job.decision.pass_id,
                forced=job.decision.forced,
                quiet=job.decision.quiet or job.quiet_applied,
                manual=job.manual,
                attempts=job.attempts,
                started=job.created.isoformat(),
                ended=dt_util.now().isoformat(),
                result=result,
            )
        )
        self.job = None
        if self.robot_restore is not None:
            self.robot_restore.pending = True
            self.robot_restore.next_try = None
        self._save()
        self._notify()

    # -------------------------------------------------------------- planning

    @callback
    def _evaluate(self) -> None:
        now = dt_util.now()
        self._update_awake(now)
        robot = self._robot()
        active = self.job.decision.room_id if self.job else None
        if self._failed_until and now < self._failed_until:
            robot = RobotState(available=False, idle=False)
        result = plan(
            now,
            self.gcfg,
            [
                (
                    r.config,
                    replace(r.state, enabled=False) if r.action_error else r.state,
                )
                for r in self.rooms.values()
            ],
            robot,
            awake=self.awake,
            active_room=active,
        )
        self.last_plan = result
        if self.enabled and self.job is None and result.decision is not None:
            self._start_job(result.decision, now)
        if self.job is None:
            # No job right after the last one: the series is over.
            self._check_restore(now)
        self._notify()

    def _start_job(
        self, decision: Decision, now: datetime, manual: bool = False
    ) -> None:
        self.job = Job(
            decision=decision,
            phase=JobPhase.STARTING,
            started=now,
            created=now,
            manual=manual,
            day=now.date().isoformat(),
        )
        self._capture_restore()
        self._save()
        self.job.quiet_applied = decision.quiet
        _LOGGER.info(
            "Cleaning %s (%s%s)",
            self.rooms[decision.room_id].config.name,
            decision.work_mode or "robot's work mode",
            ", forced" if decision.forced else "",
        )
        self.hass.async_create_task(self._async_send_job(decision))

    def default_work_mode(self, room_id: str) -> str | None:
        """Work mode of "clean now" without a choice: the next pass's, or the last one's."""
        room = self.rooms[room_id]
        now = dt_util.now()
        passes = room.config.passes
        i = candidate(room.config, pass_states(room.config, room.state, now), now)
        if i is not None:
            return passes[i].work_mode
        return passes[-1].work_mode if passes else None

    async def async_clean_now(
        self, room_id: str, work_mode: str | None = None, *, use_default: bool = True
    ) -> None:
        """Clean a room right away, ignoring occupancy and targets.

        The cleaning counts as the first pass of today (pending or skipped)
        with the same work mode; otherwise it is logged but does not count.
        Without `work_mode` (and `use_default`), the next pass's work mode.
        """
        if self.job is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="robot_busy"
            )
        room = self.rooms[room_id]
        now = dt_util.now()
        if not self.work_mode_entity:
            work_mode = None  # nothing to choose: counts as the next pass
        elif work_mode is None and use_default:
            work_mode = self.default_work_mode(room_id)
        target = manual_target(
            room.config,
            room.state,
            now,
            work_mode,
            any_mode=not self.work_mode_entity,
        )
        # Forced: someone asked for it, even with the room occupied.
        decision = Decision(
            room_id,
            target.pass_id if target else None,
            work_mode,
            target.fan_speed if target else None,
            forced=True,
            quiet=False,
            water=target.water if target else None,
        )
        self._start_job(decision, now, manual=True)
        self._notify()

    async def async_stop_job(self) -> None:
        """Stop the current job and send the robot back to the dock.

        The room is then left alone for a while: whoever stopped the robot
        does not want it back right away, even if the room reads empty.
        """
        if self.job is None:
            return
        room = self.rooms.get(self.job.decision.room_id)
        if room is not None and self.stop_pause > timedelta(0):
            room.state.hold_until = dt_util.now() + self.stop_pause
        self._end_job("stopped")
        await self._async_return_home()

    async def async_set_enabled(self, enabled: bool) -> None:
        """Pause or resume automatic cleaning."""
        self.enabled = enabled
        self._save()
        self._evaluate()

    async def async_set_room_enabled(self, room_id: str, enabled: bool) -> None:
        """Pause or resume a room."""
        self.rooms[room_id].state.enabled = enabled
        self._save()
        self._evaluate()

    # ---------------------------------------------------------- robot calls

    async def _async_call(
        self, domain: str, service: str, data: dict[str, Any]
    ) -> None:
        try:
            await self.hass.services.async_call(
                domain, service, data, blocking=True, context=self._context
            )
        except HomeAssistantError as err:
            _LOGGER.warning("%s.%s failed: %s", domain, service, err)

    async def _async_fan(self, speed: str) -> None:
        await self._async_call(
            VACUUM_DOMAIN,
            SERVICE_SET_FAN_SPEED,
            {ATTR_ENTITY_ID: self.vacuum_entity, ATTR_FAN_SPEED: speed},
        )

    def mode_kinds(self) -> ModeKinds:
        """Which of the robot's work modes mop and which vacuum."""
        return ModeKinds(
            work_modes(self.hass, self.work_mode_entity), self.entry.options
        )

    async def _async_water(self, value: float | str) -> None:
        if self.water_entity is None:
            return
        if self.water_entity.startswith("number."):
            await self._async_call(
                "number",
                "set_value",
                {ATTR_ENTITY_ID: self.water_entity, "value": value},
            )
        else:
            await self._async_call(
                "select",
                "select_option",
                {ATTR_ENTITY_ID: self.water_entity, "option": str(value)},
            )

    async def _async_mode(self, option: str) -> None:
        await self._async_call(
            "select",
            "select_option",
            {ATTR_ENTITY_ID: self.work_mode_entity, "option": option},
        )

    async def _async_return_home(self) -> None:
        async with self._robot_lock:
            await self._async_call(
                VACUUM_DOMAIN,
                SERVICE_RETURN_TO_BASE,
                {ATTR_ENTITY_ID: self.vacuum_entity},
            )

    async def _async_send_job(self, decision: Decision) -> None:
        async with self._robot_lock:
            await self._async_send_job_locked(decision)

    async def _async_send_job_locked(self, decision: Decision) -> None:
        room = self.rooms[decision.room_id]
        restore = self.robot_restore
        if self.work_mode_entity and decision.work_mode:
            if restore is not None:
                restore.set_mode = decision.work_mode
            await self._async_mode(decision.work_mode)
        kinds = self.mode_kinds()
        mode = decision.work_mode if self.work_mode_entity else None
        if self.water_entity and decision.water is not None and kinds.mops(mode):
            if restore is not None:
                restore.set_water = decision.water
            await self._async_water(decision.water)
        # Quiet (forced while someone is there) wins over the pass's own speed;
        # a work mode that only mops has no fan speed.
        speed = (
            None
            if not kinds.vacuums(mode)
            else self.quiet_fan
            if decision.quiet
            else (decision.fan_speed or self.normal_fan)
        )
        if speed:
            if restore is not None:
                restore.set_fan = speed
            await self._async_fan(speed)
        if room.script is not None:
            try:
                await room.script.async_run(
                    run_variables={
                        "room": room.config.name,
                        "area_id": room.area_id,
                        "work_mode": decision.work_mode,
                        "pass_id": decision.pass_id,
                        "quiet": decision.quiet,
                        "water": decision.water,
                        "vacuum_entity": self.vacuum_entity,
                    },
                    context=self._context,
                )
            except HomeAssistantError as err:
                _LOGGER.warning("Clean action for %s failed: %s", room.config.name, err)
            return
        await self._async_call(
            VACUUM_DOMAIN,
            SERVICE_CLEAN_AREA,
            {ATTR_ENTITY_ID: self.vacuum_entity, "cleaning_area_id": [room.area_id]},
        )

    # --------------------------------------------------------------- restore

    def _current_water(self) -> float | str | None:
        """The robot's water amount now (None if unknown or not configured)."""
        if not self.water_entity:
            return None
        state = self.hass.states.get(self.water_entity)
        if state is None or state.state in _BAD:
            return None
        if self.water_entity.startswith("number."):
            try:
                return float(state.state)
            except ValueError:
                return None
        return (
            state.state
            if state.state in (state.attributes.get("options") or [])
            else None
        )

    def _current_settings(self) -> tuple[str | None, str | None]:
        """The robot's work mode and fan speed now (None if unknown or invalid)."""
        mode = None
        if self.work_mode_entity:
            state = self.hass.states.get(self.work_mode_entity)
            if (
                state is not None
                and state.state not in _BAD
                and state.state in work_modes(self.hass, self.work_mode_entity)
            ):
                mode = state.state
        fan = None
        vac = self.hass.states.get(self.vacuum_entity)
        if vac is not None and vac.state not in _BAD:
            speed = vac.attributes.get(ATTR_FAN_SPEED)
            if speed and speed in (vac.attributes.get("fan_speed_list") or []):
                fan = speed
        return mode, fan

    def _capture_restore(self) -> None:
        """Remember the robot's settings at the start of a series of jobs."""
        if not self.restore_settings:
            return
        if self.robot_restore is not None:
            # A job right after another (or before the restore went through):
            # the settings to put back are still those before the first one.
            self.robot_restore.pending = False
            self.robot_restore.attempts = 0
            self.robot_restore.next_try = None
            return
        mode, fan = self._current_settings()
        water = self._current_water()
        if mode is not None or fan is not None or water is not None:
            self.robot_restore = RobotRestore(mode, fan, water=water)

    def _check_restore(self, now: datetime) -> None:
        """Put the settings back, check that they took, retry a few times."""
        restore = self.robot_restore
        if restore is None or not restore.pending or self.job is not None:
            return
        vac = self.hass.states.get(self.vacuum_entity)
        if vac is None or vac.state not in (VacuumActivity.DOCKED, VacuumActivity.IDLE):
            return  # still on its way, or unavailable: wait
        if self.job_entity and (
            (js := self.hass.states.get(self.job_entity)) and js.state == STATE_ON
        ):
            return  # a job started elsewhere: wait for it to end
        if restore.next_try is not None and now < restore.next_try:
            return
        mode, fan = self._current_settings()
        todo_mode = (
            restore.mode
            if restore.mode is not None
            and mode != restore.mode
            and mode == restore.set_mode  # otherwise changed by someone else
            else None
        )
        todo_fan = (
            restore.fan
            if restore.fan is not None and fan != restore.fan and fan == restore.set_fan
            else None
        )
        water = self._current_water()
        todo_water = (
            restore.water
            if restore.water is not None
            and water != restore.water
            and water == restore.set_water
            else None
        )
        if todo_mode is None and todo_fan is None and todo_water is None:
            self.robot_restore = None  # done, or nothing left that is ours
            self._save()
            return
        if restore.attempts >= RESTORE_ATTEMPTS:
            _LOGGER.warning(
                "Could not put the robot's settings back (%s): giving up",
                ", ".join(
                    str(x) for x in (todo_mode, todo_fan, todo_water) if x is not None
                ),
            )
            self.robot_restore = None
            self._save()
            return
        restore.attempts += 1
        restore.next_try = now + RESTORE_RETRY
        self._save()
        self.hass.async_create_task(
            self._async_send_restore(todo_mode, todo_fan, todo_water)
        )

    async def _async_send_restore(
        self, mode: str | None, fan: str | None, water: float | str | None = None
    ) -> None:
        async with self._robot_lock:
            if self.job is not None:
                return  # a job started meanwhile: it will restore at its end
            if mode is not None:
                await self._async_mode(mode)
            if water is not None:
                await self._async_water(water)
            if fan is not None:
                await self._async_fan(fan)

    # ---------------------------------------------------------------- output

    def _notify(self) -> None:
        async_dispatcher_send(self.hass, self.signal)

    # ----------------------------------------------------------------- panel

    def outlooks(self, now: datetime) -> dict[str, RoomOutlook]:
        """When each room's next pass can start (an estimate)."""
        awake = self.awake
        return {
            room_id: outlook(
                now,
                self.gcfg,
                r.config,
                replace(r.state, enabled=False) if r.action_error else r.state,
                awake=awake,
            )
            for room_id, r in self.rooms.items()
        }

    def snapshot(self) -> dict[str, Any]:
        """Everything the panel shows, JSON-ready."""
        now = dt_util.now()
        outlooks = self.outlooks(now)
        vac = self.hass.states.get(self.vacuum_entity)
        robot = self._robot()
        job = self.job
        wake_today = (
            bool(self.wake_sensors) and WEEKDAYS[now.weekday()] in self.wake_days
        )
        quiet = self.gcfg
        return {
            "entry_id": self.entry.entry_id,
            "title": self.entry.title,
            "enabled": self.enabled,
            "now": now.isoformat(),
            "awake": self.awake,
            "wake_check_today": wake_today,
            "quiet_start": quiet.quiet_start.isoformat() if quiet.quiet_start else None,
            "quiet_end": quiet.quiet_end.isoformat() if quiet.quiet_end else None,
            "min_battery": quiet.min_battery,
            "work_mode_entity": self.work_mode_entity,
            "work_modes": work_modes(self.hass, self.work_mode_entity),
            "restore_settings": self.restore_settings,
            "restore_pending": self.robot_restore is not None
            and self.robot_restore.pending,
            "normal_fan_speed": self.normal_fan,
            "quiet_fan_speed": self.quiet_fan,
            "paused_until": _iso(self._failed_until)
            if self._failed_until and now < self._failed_until
            else None,
            "robot": {
                "entity_id": self.vacuum_entity,
                "name": vac.name if vac else self.vacuum_entity,
                "state": vac.state if vac else None,
                "available": robot.available,
                "idle": robot.idle,
                "battery": robot.battery,
                "fan_speed": vac.attributes.get("fan_speed") if vac else None,
                "features": int(vac.attributes.get("supported_features", 0))
                if vac
                else 0,
                "buttons": self.robot_buttons(),
            },
            "job": {
                "room_id": job.decision.room_id,
                "room": self.rooms[job.decision.room_id].config.name,
                "pass_id": job.decision.pass_id,
                "work_mode": job.decision.work_mode,
                "forced": job.decision.forced,
                "quiet": job.decision.quiet or job.quiet_applied,
                "manual": job.manual,
                "phase": job.phase.value,
                "created": job.created.isoformat(),
                "attempts": job.attempts,
            }
            if job
            else None,
            "next_room": next_room(outlooks, list(self.rooms)),
            "rooms": [
                self._room_snapshot(r, outlooks[room_id], now)
                for room_id, r in self.rooms.items()
            ],
        }

    def robot_buttons(self) -> list[str]:
        """Button entities of the robot's own device (empty the dustbin, wash the mop…).

        Disabled and hidden ones are left out, and so are Tidy Rooms' own.
        """
        registry = er.async_get(self.hass)
        vacuum = registry.async_get(self.vacuum_entity)
        if vacuum is None or vacuum.device_id is None:
            return []
        return sorted(
            e.entity_id
            for e in er.async_entries_for_device(registry, vacuum.device_id)
            if e.domain == "button"
            and e.platform != DOMAIN
            and e.disabled_by is None
            and e.hidden_by is None
        )

    def pass_states(self, room: Room, now: datetime) -> list[PassStatus]:
        """Today's status of each pass of a room (the running job included)."""
        job = self.job
        active = (
            job
            if job is not None and job.decision.room_id == room.subentry_id
            else None
        )
        return pass_states(
            room.config,
            room.state,
            now,
            active_pass_id=active.decision.pass_id if active else None,
            active_manual=active.manual if active else False,
        )

    def _room_snapshot(
        self, room: Room, ol: RoomOutlook, now: datetime
    ) -> dict[str, Any]:
        cfg, st = room.config, room.state
        status = self.last_plan.statuses.get(room.subentry_id)
        done = {d.pass_id: d for d in st.done_today}
        passes = []
        position = 0
        for p, pass_status in zip(cfg.passes, self.pass_states(room, now), strict=True):
            today = pass_status is not PassStatus.NOT_TODAY
            position += today
            d = done.get(p.pass_id)
            passes.append(
                {
                    "id": p.pass_id,
                    "position": position if today else None,
                    "work_mode": p.work_mode,
                    "fan_speed": p.fan_speed,
                    "start": _hm(p.start),
                    "end": _hm(p.end),
                    "forced": p.is_forced,
                    "quiet_when_occupied": p.quiet,
                    "water": p.water,
                    "gap_hours": p.gap.total_seconds() / 3600 if p.gap else None,
                    "days": [WEEKDAYS[i] for i in sorted(p.days)] if p.days else None,
                    "status": pass_status.value,
                    "done_at": _iso(d.at) if d else None,
                    "manual": d.manual if d else False,
                }
            )
        return {
            "id": room.subentry_id,
            "name": cfg.name,
            "area_id": room.area_id,
            "enabled": st.enabled,
            "status": status.value if status else None,
            "action_error": room.action_error,
            "occupancy_sensors": list(cfg.occupancy_sensors),
            "proxy_sensors": list(cfg.proxy_sensors),
            "occupied": st.occupied,
            "empty_since": _iso(st.empty_since),
            "proxy_active": st.proxy_active,
            "empty_minutes": cfg.empty_minutes,
            "hold_until": _iso(st.hold_until),
            "passes": passes,
            "last_clean": _iso(st.last_clean),
            "last_result": room.last_result,
            "custom_action": room.clean_action is not None,
            "outlook": {
                "pass_id": ol.pass_id,
                "position": ol.position,
                "total": ol.total,
                "done": ol.done,
                "skipped": ol.skipped,
                "work_mode": ol.work_mode,
                "earliest": _iso(ol.earliest),
                "reason": ol.reason.value if ol.reason else None,
                "free_at": _iso(ol.free_at),
                "deadline": _iso(ol.deadline),
                "forced": ol.forced,
                "not_before": _iso(ol.not_before),
            },
        }
