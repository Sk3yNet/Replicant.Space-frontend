"""Wedged trips: devices still on their way long after the game's ETA (to-do 1, Joe 2026-12-02).

On 2026-12-01/02 the game left ~140 trips hanging in 29 systems ("travelling", stage entering_orbit, hours past the
ETA; Chaser_2/3 at KELMONENT-OBJ-27) and answered 500 to every command for them. The engine now finds such devices
each tick (`find`), keeps them in kv `wedged`, starts no automated job that commands them, and raises one Needs-you
notice listing them so they can be reported to the game's developers. Nothing here sends a command.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

KV = "wedged"                # {code: {eta, since, at, to, type, status}}
WEDGE_S = 3600               # this long past the ETA (the job runner's own grace is 30 min) counts as wedged
CHECK_S = 120                # how often the engine looks
MOVING = ("travel", "cruis", "surg", "entering", "departing")


def _ts(v) -> datetime | None:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def eta(d: dict) -> datetime | None:
    """The later of the trip's ETA and the current leg's (the route can underprice a leg)."""
    tr = d.get("travel") or {}
    ts = [t for t in (_ts(tr.get("final_arrives_at")), _ts(tr.get("arrives_at"))) if t]
    return max(ts) if ts else None


def moving(d: dict) -> bool:
    st = str(d.get("status") or "").lower()
    stage = str((d.get("travel") or {}).get("stage") or d.get("travel_stage") or "").lower()
    return st.startswith(MOVING) or stage.startswith(MOVING)


def find(devices: list[dict], now: datetime, wedge_s: int = WEDGE_S) -> dict[str, dict]:
    """{code: info} for devices of the account still moving more than `wedge_s` past their trip's ETA."""
    out: dict[str, dict] = {}
    for d in devices or []:
        code = d.get("device_code")
        if not code or d.get("foreign") or not moving(d):
            continue
        t = eta(d)
        if not t or (now - t).total_seconds() <= wedge_s:
            continue
        tr = d.get("travel") or {}
        out[code] = {"eta": t.isoformat(timespec="minutes"), "type": d.get("device_type") or "",
                     "status": " / ".join(x for x in (d.get("status"), tr.get("stage")) if x),
                     "at": str(d.get("location") or tr.get("origin") or ""),
                     "to": str(tr.get("final_destination") or tr.get("destination") or "")}
    return out


def merge(old: dict, new: dict, now: datetime) -> dict:
    """Keep each device's first-seen time across passes."""
    stamp = now.isoformat(timespec="minutes")
    return {c: {**v, "since": (old.get(c) or {}).get("since") or stamp} for c, v in new.items()}


def by_system(w: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c, v in sorted(w.items()):
        star = (v.get("to") or v.get("at") or "?").split("-")[0].upper()
        out.setdefault(star, []).append(c)
    return out


def notice(w: dict) -> str:
    parts = [f"{star} ({len(cs)}: {', '.join(cs[:8])}{' …' if len(cs) > 8 else ''})" for star, cs in by_system(w).items()]
    first = min((v.get("eta") or "" for v in w.values()), default="")
    return (f"{len(w)} device{'s' if len(w) != 1 else ''} still on the way more than {WEDGE_S // 60} min past the game's "
            f"arrival time (earliest due {first} UTC), likely a game fault: {'; '.join(parts)}. No automated job "
            f"commands them until they land. Report it to the game's developers if it lasts.")


def touched(device: str | None, steps: list[dict]) -> set[str]:
    """Device codes a job commands: its device and every /devices/<code> step path."""
    codes = {device} if device else set()
    for st in steps or []:
        p = str(st.get("path") or "")
        if p.startswith("/devices/"):
            parts = p.split("/")
            if len(parts) > 2 and parts[2]:
                codes.add(parts[2])
    return codes


def due(last: datetime | None, now: datetime) -> bool:
    return last is None or (now - last) >= timedelta(seconds=CHECK_S)
