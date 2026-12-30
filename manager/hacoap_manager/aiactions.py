"""What an AI may do in the app, besides looking things up: for Claude Desktop and Claude Code
(mcpserver.py, where the client asks the user before each one) and for the Ask page (assistant.py,
where the page asks: see 'confirm').

Each action: its tool definition (name, title, description, parameters), 'run' (does it, returns
what happened for the model), and for Ask, 'confirm': whether the user clicks Do it first (anything
that changes something), with 'preview' saying what it would do, in words, after checking that it
can (the board, the value, the alert): the model hears at once what's wrong, the page shows the rest.
A beep or a board read again changes nothing and runs at once.

Each one goes in the activity log under whoever did it (db.current_actor)."""

import time

from . import assistant
from .db import current_actor
from .inventory import InventoryError

WATER_AGAIN_S = 10 * 60  # a plant watered this recently isn't watered again by an AI
MAX_SNOOZE_H = 7 * 24
TEXT_MAX = 80            # a plant's name or room

BOARD = {"board": {"type": "string", "description": "The plant's name, the board's node name (ha-coap-…) or its ID."}}
ALERT_ID = {"alert_id": {"type": "integer", "description": "The alert's id, from the alerts tool (an open one)."}}


def _device(services, board):
    """The board, as the app shows it (inventory), for one named by the model."""
    found = assistant.find_board(services, board)
    for device in services.inventory.devices():
        if device["device_id"] == found["device_id"]:
            return device
    return found


def _name(device):
    return assistant.display_name(device)


def _page(device):
    return f"#device/{device['device_id']}"


# ------------------------------------------------------------------ watering

def _check_water(services, device):
    since = time.time() - services.inventory._pump_started.get(device["device_id"], float("-inf"))
    if since < WATER_AGAIN_S:
        raise assistant.ToolError(f"{_name(device)} was watered {round(since / 60)} min ago: wait for its soil to show "
                                  "it (an AI doesn't water it again so soon)")


def preview_water(services, args):
    device = _device(services, args["board"])
    _check_water(services, device)
    soil, target = device.get("soil_moisture"), device.get("water_target")
    now = f" (soil {soil} %" + (f", target {target} %)" if target else ")") if soil is not None else ""
    return f"Water {_name(device)} now, for its usual run{now}"


async def water_plant(services, args):
    device = _device(services, args["board"])
    _check_water(services, device)
    try:
        result = await services.inventory.pump(device["device_id"], on=True)
    except InventoryError as exc:
        raise assistant.ToolError(f"{_name(device)}'s board didn't take it: {exc}") from None
    by = "Ask" if current_actor.get().startswith("Ask") else "an AI client"
    services.db.add_activity(device["device_id"], "pump", f"Pump started by {by} ({result['duration']} s)")
    return {"watering": _name(device), "seconds": result["duration"], "soil_moisture_pct": device.get("soil_moisture"),
            "watering_target_pct": device.get("water_target"), "page": _page(device),
            "note": "A sleepy board starts at its next poll (up to a few seconds); the soil reading follows later."}


def _target(args):
    value = args.get("percent")
    if value is None or value == "":
        return None
    try:
        value = int(round(float(value)))
    except (TypeError, ValueError):
        raise assistant.ToolError("percent is a number from 0 to 100, or null for the default") from None
    if not 0 <= value <= 100:
        raise assistant.ToolError("percent is from 0 to 100 (0: don't watch this plant)")
    return value


def preview_target(services, args):
    device = _device(services, args["board"])
    value = _target(args)
    default = services.settings.water_below_default
    own = device.get("water_below")
    if value == own:
        raise assistant.ToolError(f"{_name(device)}'s watering target is already {value} %" if value is not None
                                  else f"{_name(device)} already uses the default target")
    now = device.get("water_target")
    was = f"now {now} %" if now else "now not watched"
    if own is None:
        was += ", the default"
    if value is None:
        to = f"the default ({default} %)" if default else "the default (not watched)"
    else:
        to = "0 % (not watched)" if value == 0 else f"{value} %"
    return f"Set {_name(device)}'s watering target to {to} ({was})"


def _edit(services, device_id, fields):
    """As the board's page saves it: the change described in the activity log, the pages told."""
    from .app import described_changes  # (app.py imports this module)
    changes = described_changes(services.db.device(device_id), fields)
    device = services.db.upsert_device(device_id, **fields)
    if changes:
        services.db.add_activity(device_id, "edit", "Changed: " + ", ".join(changes))
    services.events.publish("device", device=services.inventory.describe(device))
    services.alerts.scan()
    return services.inventory.describe(device)


async def set_watering_target(services, args):
    device = _device(services, args["board"])
    value = _target(args)
    fresh = _edit(services, device["device_id"], {"water_below": value})
    return {"plant": _name(fresh), "watering_target_pct": fresh.get("water_target"),
            "own_target": value is not None, "soil_moisture_pct": fresh.get("soil_moisture"),
            "needs_water": fresh.get("needs_water"), "page": _page(fresh)}


# ------------------------------------------------------------------ the plant's name and room

def _plant_fields(args):
    fields = {}
    for arg, field in (("plant", "plant"), ("room", "location")):
        if args.get(arg) is not None:
            value = " ".join(str(args[arg]).split())[:TEXT_MAX]
            fields[field] = value
    if not fields:
        raise assistant.ToolError("Give the plant's name, its room, or both")
    return fields


def preview_plant(services, args):
    device = _device(services, args["board"])
    fields = _plant_fields(args)
    parts = []
    for field, what in (("plant", "plant name"), ("location", "room")):
        if field in fields:
            old = device.get(field) or ""
            new = fields[field]
            parts.append(f"{what} to “{new}” (now “{old}”)" if old and new else f"{what} to “{new}”" if new
                         else f"no {what} (now “{old}”)")
    return f"Set {_name(device)}'s " + " and ".join(parts)


async def set_plant_details(services, args):
    device = _device(services, args["board"])
    fresh = _edit(services, device["device_id"], _plant_fields(args))
    return {"name": _name(fresh), "plant": fresh.get("plant"), "room": fresh.get("location"), "page": _page(fresh)}


# ------------------------------------------------------------------ finding and reading a board

async def beep_board(services, args):
    device = _device(services, args["board"])
    try:
        await services.inventory.ping(device["device_id"])
    except InventoryError as exc:
        raise assistant.ToolError(f"{_name(device)}'s board didn't answer: {exc}") from None
    services.db.add_activity(device["device_id"], "ping", "Beeped, to be found")
    return {"beeped": _name(device), "page": _page(device)}


async def refresh_board(services, args):
    device = _device(services, args["board"])
    try:
        fresh = services.inventory.describe(await services.inventory.refresh(device["device_id"]))
    except InventoryError as exc:
        raise assistant.ToolError(f"{_name(device)}'s board didn't answer: {exc}") from None
    services.alerts.scan()
    clock = assistant.Clock()
    return assistant.compact({"read": _name(fresh), "page": _page(fresh),
                              "soil_moisture_pct": fresh.get("soil_moisture"), "battery_pct": fresh.get("battery"),
                              "temperature_c": fresh.get("temperature"), "humidity_pct": fresh.get("humidity"),
                              "firmware": fresh.get("version"), "last_heard": fresh.get("last_seen")}, clock)


# ------------------------------------------------------------------ alerts

def _open_alert(services, alert_id):
    alert = next((a for a in services.db.open_alerts() if a["id"] == alert_id), None)
    if alert is None:
        raise assistant.ToolError(f"No open alert {alert_id}: look at the alerts again")
    return services.alerts._named(alert)


def _hours(args):
    return max(1, min(MAX_SNOOZE_H, int(args.get("hours") or 24)))


def preview_snooze(services, args):
    named = _open_alert(services, args["alert_id"])
    return f"Snooze “{named['title']}” for {_hours(args)} h (it comes back then if it still applies)"


async def snooze_alert(services, args):
    named = _open_alert(services, args["alert_id"])
    hours = _hours(args)
    if not services.alerts.snooze(args["alert_id"], hours * 3600):
        raise assistant.ToolError("It doesn't need attention any more")
    return {"snoozed": named["title"], "hours": hours, "note": "It comes back then if it still applies."}


def preview_dismiss(services, args):
    return f"Dismiss “{_open_alert(services, args['alert_id'])['title']}”"


async def dismiss_alert(services, args):
    named = _open_alert(services, args["alert_id"])
    if not services.alerts.dismiss(args["alert_id"]):
        raise assistant.ToolError("It doesn't need attention any more")
    return {"dismissed": named["title"]}


# ------------------------------------------------------------------ the list

def _params(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


ACTIONS = [
    {"name": "water_plant", "title": "Water a plant", "label": lambda a: f"Watering {a.get('board', '')}",
     "description": "Runs a plant's pump for its usual time (set on its page). Not again within 10 minutes. "
                    "Check first that it needs water, unless the user asked for it outright.",
     "parameters": _params(BOARD, ["board"]), "run": water_plant, "confirm": True, "preview": preview_water},
    {"name": "set_watering_target", "title": "Set a plant's watering target",
     "label": lambda a: f"Watering target of {a.get('board', '')}",
     "description": "Sets the soil moisture % under which a plant needs water (its watering target: alerts, "
                    "forecasts and automatic watering use it). null goes back to the default (Settings); 0 stops "
                    "watching the plant.",
     "parameters": _params({**BOARD, "percent": {"type": ["integer", "null"], "description":
                            "The target, from 0 to 100; null for the default."}}, ["board", "percent"]),
     "run": set_watering_target, "confirm": True, "preview": preview_target, "idempotent": True},
    {"name": "set_plant_details", "title": "Name a plant, or set its room",
     "label": lambda a: f"Details of {a.get('board', '')}",
     "description": "Sets a board's plant name (what's in its pot, such as \"spider plant\": the name shown first "
                    "everywhere) and/or its room (such as \"kitchen\"). Leave out what doesn't change; an empty "
                    "string clears it. The board's node name (ha-coap-…) stays, shown next to the plant's.",
     "parameters": _params({**BOARD, "plant": {"type": "string", "description": "The plant's name."},
                            "room": {"type": "string", "description": "The room it's in."}}, ["board"]),
     "run": set_plant_details, "confirm": True, "preview": preview_plant, "idempotent": True},
    {"name": "beep_board", "title": "Beep a board", "label": lambda a: f"Beeping {a.get('board', '')}",
     "description": "Makes a board beep, to find it among the pots.",
     "parameters": _params(BOARD, ["board"]), "run": beep_board, "confirm": False, "idempotent": True},
    {"name": "refresh_board", "title": "Read a board again", "label": lambda a: f"Reading {a.get('board', '')} again",
     "description": "Asks a board for its readings now (soil, battery, temperature, firmware) instead of waiting "
                    "for its next report. A sleepy board answers at its next poll.",
     "parameters": _params(BOARD, ["board"]), "run": refresh_board, "confirm": False, "idempotent": True},
    {"name": "snooze_alert", "title": "Snooze an alert", "label": lambda a: "Snoozing an alert",
     "description": "Hides an open alert for some hours (24 by default, at most a week); it comes back then if it "
                    "still applies.",
     "parameters": _params({**ALERT_ID, "hours": {"type": "integer", "description":
                            "How long, in hours (1 to 168). Default 24."}}, ["alert_id"]),
     "run": snooze_alert, "confirm": True, "preview": preview_snooze, "idempotent": True},
    {"name": "dismiss_alert", "title": "Dismiss an alert", "label": lambda a: "Dismissing an alert",
     "description": "Dismisses an open alert (one about something that happened, such as a restart or a failed "
                    "update). One about something that lasts is raised again while it lasts: snooze it instead.",
     "parameters": _params(ALERT_ID, ["alert_id"]), "run": dismiss_alert, "confirm": True,
     "preview": preview_dismiss, "idempotent": True},
]
ACTION = {a["name"]: a for a in ACTIONS}


def checked(action, arguments):
    """The model's arguments as the action takes them (assistant's checks: types, required), with a
    null kept where the schema allows one (percent: null for the default)."""
    arguments = arguments or {}
    properties, nulls = {}, set()
    for name, spec in action["parameters"]["properties"].items():
        kind = spec.get("type")
        if isinstance(kind, list):  # ["integer", "null"]
            properties[name] = {**spec, "type": next(t for t in kind if t != "null")}
            if name in arguments and arguments[name] is None:
                nulls.add(name)
        else:
            properties[name] = spec
    required = [r for r in action["parameters"].get("required", []) if r not in nulls]
    values = assistant._checked({"parameters": {"properties": properties, "required": required}},
                                {k: v for k, v in arguments.items() if k not in nulls})
    return {**values, **dict.fromkeys(nulls)}
