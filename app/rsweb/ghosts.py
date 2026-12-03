"""Ghost attachments (idea 4 of the second list, Joe 2026-12-03).

Live 2026-12-02: relay station BB89F788 listed itself at FALQUORYX-1-L4 while attached to surge plate 25876BE0, which
was stowed in cargo vessel 939E7168 on its way to NENQ. The loadout planner took the station for a loose device: since
12-01 it was told to travel every hour ("Cannot travel while attached to a carrier") and a carrier flew in to attach it
("Target device is not at the same location"). Such impossible states are found here every couple of minutes:

- `nested`: the device names its own location, but the carrier it hangs on (or sits in) has none, being itself stowed
  or attached somewhere: the device rides with the outer carrier, wherever its own record says it is;
- `unlisted`: the carrier lists what it holds, and this device isn't in that list.

A state seen for GRACE_S (two device lists) counts. Automated jobs that command or name such a device aren't started,
one notice names new ones, and Diagnostics › Ghost attachments lists them with *Detach* and *Read again*.
"""
from __future__ import annotations

from datetime import datetime

KV = "ghosts"          # {code: {host, outer, why, at, since}}
GRACE_S = 600


def _host(d: dict) -> str | None:
    return d.get("attached_to_device_code") or d.get("stowed_in_device_code")


def _held(h: dict) -> set[str] | None:
    """Codes a carrier says it holds, or None when its record carries no such list."""
    lists = [h.get(k) for k in ("attached_devices", "stowed_devices") if k in h]
    if not lists:
        return None
    out = set()
    for li in lists:
        for x in li or []:
            c = x.get("device_code") if isinstance(x, dict) else x
            if c:
                out.add(str(c))
    return out


def find(devices: list[dict]) -> dict[str, dict]:
    by = {d.get("device_code"): d for d in devices or []}
    out: dict[str, dict] = {}
    for d in devices or []:
        code, host = d.get("device_code"), _host(d)
        if not code or not host or d.get("foreign") or d.get("unlisted"):
            continue
        h = by.get(host)
        if not h or h.get("unlisted"):
            continue
        outer = _host(h)
        mode = "attached to" if d.get("attached_to_device_code") else "stowed in"
        if d.get("location") and not h.get("location") and outer:
            out[code] = {"host": host, "outer": outer, "type": d.get("device_type") or "", "at": d["location"],
                         "why": f"lists itself at {d['location']} but is {mode} {host}, which is itself inside {outer}"
                                f"{' (' + str(by.get(outer, {}).get('location') or 'on the move') + ')' if outer in by else ''}"}
            continue
        held = _held(h)
        if held is not None and held and code not in held:
            out[code] = {"host": host, "outer": outer, "type": d.get("device_type") or "", "at": d.get("location") or "",
                         "why": f"says it is {mode} {host}, but {host} doesn't list it"}
    return out


def merge(old: dict, new: dict, now: datetime) -> dict:
    stamp = now.timestamp()
    return {c: {**v, "since": (old.get(c) or {}).get("since") or stamp} for c, v in new.items()}


def confirmed(store: dict, now: datetime) -> dict:
    """Ghosts seen for GRACE_S or longer."""
    t = now.timestamp()
    return {c: v for c, v in (store or {}).items() if t - float(v.get("since") or t) >= GRACE_S}


def names(device: str | None, steps: list[dict]) -> set[str]:
    """Every device code a job commands or names (paths, and body device / target / devices)."""
    codes = {device} if device else set()
    for st in steps or []:
        p = str(st.get("path") or "")
        if p.startswith("/devices/") and len(p.split("/")) > 2:
            codes.add(p.split("/")[2])
        b = st.get("body") or {}
        for k in ("device", "target"):
            if b.get(k):
                codes.add(str(b[k]))
        for c in b.get("devices") or []:
            codes.add(str(c))
    return codes


def notice(new: dict) -> str:
    parts = [f"{c} ({v['type'].replace('_', ' ')}) {v['why']}" for c, v in sorted(new.items())]
    return ("Ghost attachment: " + "; ".join(parts[:6]) + (f" (and {len(parts) - 6} more)" if len(parts) > 6 else "")
            + ". No automated job takes it until the game lists it sensibly; Diagnostics › Ghost attachments has Detach.")
