# Tidy Rooms

A Home Assistant integration that cleans each room **when nobody is in it**, while making sure every room still gets its daily cleaning.

Instead of fixed schedules, each room has a **cleaning program**: the passes of a day, in order, each with its own work mode and window (for example *vacuum then mop by 12:00; vacuum from 17:00, at least 6 hours later, by 20:30; mop at the weekend*). Tidy Rooms watches your presence sensors and sends the robot to a room as soon as it has been empty for a while, planning the whole house together. If a room never empties, it is cleaned anyway at the deadline you choose, with the quiet fan speed.

> **Status: early development.** The rules and the integration are covered by automated tests, but they have not yet driven a robot in a real home. Feedback and issues are welcome.

## How it works

- **One room at a time.** The robot gets a single room per job, so the plan can change between rooms.
- **A program per room**: up to 6 passes, each with its work mode, fan speed, water amount, window ("not before" and deadline), days of the week, minimum gap since the last cleaning of the room, whether it is forced at the deadline and whether it then uses the quiet fan speed when someone is in the room.
- **Passes in order**: a pass waits for the earlier ones while their window is open or still to come. A pass whose window closes without a cleaning is skipped and does not block the next ones; when a later pass starts, the earlier ones still pending are skipped. If the minimum gap ends after the deadline, the pass is skipped.
- **Empty rooms only**: a room is cleaned after its presence sensors have reported nobody for the configured minutes. Rooms without a sensor can use the sensors of other rooms instead ("free while someone is detected elsewhere"), or have no condition at all.
- **A started room is finished**: presence is checked only before a job starts. While the robot cleans, the room's sensors are ignored, because mmWave radars can detect the robot itself: a job never stops and never changes fan speed because of presence. To stop it, use **Back to the dock** in the panel: the room is then left alone for a while (60 minutes by default, in the settings), even if it reads empty.
- **Deadlines**: at the deadline a forced pass is cleaned even if the room is occupied, with the quiet fan speed unless the pass turns it off; a pass that is not forced is skipped.
- **Do not disturb**: the robot never starts in these hours, not even for a forced pass; a job already running goes on. Passes without a "not before" time start at their end. A forced pass cannot fall due inside these hours (it would be skipped, not cleaned): the panel warns, and saving a room or the settings refuses it.
- **Wake-up check** (optional): on the days you choose (weekends, by default), cleaning starts only after someone has been detected for a while by the wake-up sensors, for example in the kitchen at breakfast.
- **Robots that do not answer**: if the robot does not start within a few minutes, the command is sent again; after three attempts Tidy Rooms waits 15 minutes.
- **Only what the work mode uses**: a pass that only mops has no fan speed, one that only vacuums has no water amount; the panel shows only those fields and the robot gets only those values. Which work modes mop and which vacuum is guessed from their names (`mop`, `vac`…) and can be set in the settings.
- **Robot settings put back** (optional): at the end of its jobs Tidy Rooms gives the robot back the work mode, fan speed and water amount it had before, so a cleaning started from the robot's app does not inherit them. A setting changed by someone else meanwhile is left alone.
- **When a job is over**: best with a *cleaning job sensor*, a binary sensor of the robot that stays on for the whole job, also while the robot is back at the dock to empty the dustbin, wash the mop or recharge (for example the *Cleaning job* sensor of the patched Ecovacs integration for the T90 PRO OMNI). Without it, a job counts as done when the robot stays docked for a configurable time, which also treats a return to recharge as the end; a "job finished" event entity, if the robot has one, ends it right away.

Priority when several rooms are due: forced passes (past the deadline) first, then the nearest deadline, then the room that has waited longest, then the room order.

## Requirements

- Home Assistant 2026.10 or later.
- A robot vacuum entity that supports **area cleaning** (`vacuum.clean_area`), with the robot's rooms mapped to Home Assistant areas: open the vacuum entity settings and map each room to an area. If your robot's integration does not support area cleaning, you can use a custom clean action per room (see below).
- Presence sensors (mmWave sensors work best: they see people sitting still).

## Panel

Tidy Rooms adds a **Tidy Rooms** panel to the sidebar (administrators only), in English, Italian, German, Spanish and French:

- **Overview**: the robot (state, battery, automatic cleaning on or off, the job in progress, the next room), then a tile per room with its status, why it is waiting (for example *empty for 4 of 10 min*, *next pass from 15:20*), a dot per pass of today (done, skipped, to do), the day's timeline (pass windows, cleanings done, do not disturb, now), the last cleaning and an estimate of the next pass (*Vacuum (2/3) from 16:20*). **Clean now** starts a room right away, with a choice of the robot's work modes: the cleaning counts as today's first pass with that work mode, otherwise it is logged and does not count.
- **Rooms**: the rooms in priority order (the order breaks ties when several rooms could be cleaned), to reorder, skip, add, edit or delete. A room page shows its live status and its recent jobs next to the form and the editor of its cleaning program (add, reorder, remove passes). The window of each pass is set on a 24-hour bar, dragging "not before" (▶) and the deadline (an alarm when the pass is forced, a skip when it is not) by quarters of an hour (or with the arrow keys), with their times over the handles, with do not disturb and the other passes drawn on it; the browser's time fields below it take a time to the minute.
- **History**: the jobs of the last 7 or 30 days, with their work mode and result (done, interrupted, failed, stopped) and a summary per room.
- **Settings**: do not disturb, wake-up check, how to drive the robot and how to tell that a job is over.

Times in the panel are estimates: a room that is empty now may be occupied in ten minutes.

## Card

The **Tidy Rooms card** (`custom:tidy-rooms-card`) shows the robot and the rooms in compact form on any dashboard, with a visual editor. It needs no resource to be added by hand.

```yaml
type: custom:tidy-rooms-card
entry_id: 01J...      # optional: the robot, when Tidy Rooms manages more than one
title: Cleaning       # optional
rooms: [01J..., 01J...]  # optional: which rooms, in the panel order (all by default)
show_robot: true
show_outlook: true
```

## Installation

### Marketplace (HACS)

1. Open the Marketplace, menu (⋮) → **Custom repositories**.
2. Add `https://github.com/salvatore-081/ha-tidy-rooms` as an **Integration**.
3. Install **Tidy Rooms** and restart Home Assistant.

Install a release: the panel and the card are built when a release is published and ship only in its zip (`tidy_rooms.zip`). Installed from a commit, the integration works without them. The panel and the card stay registered while a robot's configuration reloads (a room, a program or the settings saved) and go away when the last robot is removed or disabled; after an upgrade, restart Home Assistant to load the new card.

### Manual

Download `tidy_rooms.zip` from the latest release, unpack it into `config/custom_components/tidy_rooms` and restart Home Assistant.

## Configuration

1. **Settings → Devices & services → Add integration → Tidy Rooms**, then choose the robot vacuum.
2. **Settings** in the panel for do not disturb, wake-up check and how to drive the robot: minimum battery, the work mode select entity (its options are offered to each pass), the water amount entity (a number or select of the robot, offered to each pass that mops), which work modes vacuum and which mop, the fan speed of the passes without their own and the one used while someone is in the room. Each menu offers all the robot's options.
3. In the **Tidy Rooms** panel, **Rooms → Add room** for each room: area, presence sensors and its cleaning program. A pass without a work mode leaves the robot's mode as it is; one without a fan speed uses the one of the settings. The quiet speed still wins when a pass is cleaned after its deadline while someone is there.

Rooms and settings can also be managed from the integration page (**Add room**, **Configure**): both edit the same configuration, except the cleaning programs, which are edited in the panel (a room added there starts with an empty program).

Updating from 0.3.0: each room gets the program equivalent to its daily targets and deadlines on the first start.

## Entities

For the whole robot:

| Entity | Description |
|---|---|
| `sensor.…_job` | `idle`, `starting`, `running`, `finishing`; attributes: room, work mode, whether it counts as a pass, forced, quiet |
| `switch.…_automatic_cleaning` | Pauses automatic cleaning (a running job is not stopped) |

For each room (one device per room, in the room's area):

| Entity | Description |
|---|---|
| `sensor.…_status` | `done`, `ready`, `cleaning`, `waiting_occupied`, `waiting_window`, `waiting_gap`, `waiting_stopped` (stopped from the panel), `waiting_quiet_hours` (do not disturb), `waiting_awake`, `waiting_robot`, `disabled`; attributes: passes done and planned today, next pass and when it can start, last result |
| `sensor.…_passes_today` | Passes of today's program done; attributes: `total`, `skipped` |
| `sensor.…_last_cleaning` | When the room last got a pass of its program |
| `switch.…_automatic_cleaning` | Skips the room |
| `button.…_clean_now_‹work mode›` | One per work mode of the robot (one `…_clean_now` without a work mode select): cleans the room now, even if occupied; counts as today's first pass with that work mode |

## Custom clean action

Some robot integrations expose area cleaning but the robot rejects the command. For these, each room can have a **custom clean action** that replaces `vacuum.clean_area`. Work mode, water amount and fan speed are still set by Tidy Rooms before the action runs. Available variables: `room`, `area_id`, `work_mode` (empty when the pass leaves the robot's mode as it is), `water` (empty when not set), `pass_id` (empty for a manual cleaning that does not count), `quiet`, `vacuum_entity`.

Example for Ecovacs robots that need `clean_V2` (room id `2` in the Ecovacs app map):

```yaml
- action: vacuum.send_command
  target:
    entity_id: "{{ vacuum_entity }}"
  data:
    command: clean_V2
    params:
      act: start
      content:
        type: freeClean
        value: "1,2"
```

Write values like `"1,2"` literally. A template that renders to `1,2` is turned into a list by Home Assistant's native types, and the robot rejects it.

## Development

Backend:

```bash
uv venv --python 3.14
uv pip install "pytest-homeassistant-custom-component==0.13.375"
.venv/bin/python -m pytest
```

The planning rules live in `planner.py` as pure functions, without Home Assistant, and are tested on their own.

Frontend (Lit and TypeScript, built with Vite into `custom_components/tidy_rooms/frontend/`):

```bash
cd frontend
npm ci --ignore-scripts
npm run lint && npm run typecheck && npm test
npm run build
```

The panel talks to the integration through its WebSocket API (`websocket_api.py`, commands `tidy_rooms/*`); the forms are the integration's own schemas, shown with Home Assistant's `ha-form`.

## Acknowledgements

The panel and its release follow the model of [RoomMind](https://github.com/snazzybean/roommind) (MIT, Copyright (c) 2026 SnazzyBean): a sidebar panel and a dashboard card registered by the integration itself, a Lit frontend bundled with Vite and shipped in the release zip built by CI. Two small pieces are adapted from its code: loading Home Assistant's `ha-form` in a panel opened directly (`frontend/src/load-ha-elements.ts`; RoomMind credits the technique to alarmo and scheduler-card) and the filter that keeps only the card's strings in its bundle (`frontend/vite.card.config.ts`).

## License

MIT
