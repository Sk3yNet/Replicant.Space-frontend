"""Hub stand-down (to-do 7, Joe 2026-12-02: no automated deactivations, but a way to do it by hand).

*Stand down* on a hub fleet's card takes the fleet off station (`station` False, `stand_down` True). While it stands
down, the engine switches its system hub(s) off and compacts them (`plan`), and no automated job may switch them on or
unfurl them again (`blocks`). *Return to station* puts the fleet back on station (`hub_restore`): its hub unfurls and
switches on, then the flag clears. Hubs help arrivals and cost upkeep only while active (game v3.6.2).
"""
from __future__ import annotations

ON_CMDS = ("activate", "unfurl")
OFF = ("inactive", "idle", "compact", "stowed")
BUSY = ("travel", "cruis", "surg", "stowed", "attached", "decommission")


def hub_fleet(f: dict) -> bool:
    """A fleet whose loadout holds a system hub (the printing hubs and bootstrap hubs)."""
    try:
        return int((f.get("wants") or {}).get("system_hub") or 0) > 0
    except (TypeError, ValueError):
        return False


def hubs_of(f: dict, devices: list[dict]) -> list[dict]:
    tag = "fleet:" + str(f.get("id"))
    return [d for d in devices if d.get("device_type") == "system_hub" and tag in (d.get("tags") or [])]


def stood_down_codes(fleets: list[dict], devices: list[dict]) -> set[str]:
    return {d["device_code"] for f in fleets if f.get("stand_down") for d in hubs_of(f, devices) if d.get("device_code")}


def blocks(codes: set[str], steps: list[dict]) -> str | None:
    """The code of a stood-down hub that one of the steps would switch on or unfurl."""
    for st in steps or []:
        p = str(st.get("path") or "")
        cmd = (st.get("body") or {}).get("command")
        if cmd in ON_CMDS and p.startswith("/devices/"):
            code = p.split("/")[2] if p.count("/") >= 2 else ""
            if code in codes:
                return code
    return None


def state(d: dict, folded: bool, compacting: bool) -> str:
    """'busy' (moving or packed away), 'folded', 'compacting', 'off' (unfolded, switched off), 'on'."""
    st = str(d.get("status") or "").lower()
    if st.startswith(BUSY):
        return "busy"
    if folded:
        return "folded"
    if compacting or st.startswith(("compacting", "unfurl")):
        return "compacting"
    if st.startswith(OFF):
        return "off"
    return "on"
