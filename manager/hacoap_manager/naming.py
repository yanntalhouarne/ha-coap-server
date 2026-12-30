"""What a device is called on the page, in alerts, the activity feed and the summary.

Two names: its plant name (the plant field, such as "spider plant", set from the simple view or
its page) and its node name (the name field: the board's own, ha-coap-<ID> at first, renamed
such as "ha-coap-7"). The plant name comes first; else the node name, else its ID. The node name
goes next to it where there's room (board_name), so both can be found.
"""


def display_name(device):
    """Its plant name, else its node name, else its ID."""
    if not device:
        return ""
    return (device.get("plant") or "").strip() or device.get("name") or device.get("device_id") or ""


def board_name(device):
    """Its node name (ha-coap-<ID> unless renamed, or its ID)."""
    if not device:
        return ""
    return device.get("name") or device.get("device_id") or ""


def names(device):
    """{"name": what it's called, "board": the board's own name}, for the page's lists."""
    return {"name": display_name(device), "board": board_name(device)}
