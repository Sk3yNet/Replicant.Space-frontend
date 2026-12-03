"""Wasted commands (idea 1 of the second list, Joe 2026-12-03).

Live 2026-12-02 the automations sent ~30 stows a pass for survey drones the AMI recall had already put aboard ("Device is
already stowed": no event, so the device list lagged), and asked the game every 15 minutes to hand an occupied replicant
matrix (24FDD5CC) to another owner. Each refusal costs a command from the game's per-minute budget. Now:

- before a job's first stow into a carrier, the carrier is read once (a GET, from the larger read budget) and stows
  for devices already in its hold are done without sending (`aboard`);
- a refusal that comes back the same for the same device and command REPEAT times within a day holds that command for
  HOLD_S (doubling, at most a day): automated jobs skip it quietly instead of sending it again (kv `refusals`). Jobs you
  start by hand still send it. Refusals that can change by themselves (busy, comms, server trouble) never count.
"""
from __future__ import annotations

import re
from datetime import datetime

KV = "refusals"            # {key: {err, n, first, last, until, hold}}
REPEAT = 3
WINDOW_S = 86400
HOLD_S, HOLD_MAX_S = 6 * 3600, 86400
# refusals that may clear on their own: never held
TRANSIENT_RE = re.compile(r"internal server error|unavailable|timeout|timed out|rate.?limit|too many|travel|cruis|surg|"
                          r"in motion|in transit|out of (comms|control) range|not at the same location|non-operational|"
                          r"requires repair|busy|unfurling|folding|compacting|not found|waiting|try again|cooldown|"
                          r"insufficient|not enough|already", re.I)


def key(st: dict) -> str | None:
    """device|command|target for a command step (/devices/X POST with a command), else None."""
    path, body = str(st.get("path") or ""), st.get("body") or {}
    if st.get("method") != "POST" or not path.startswith("/devices/") or path.count("/") != 2 or not body.get("command"):
        return None
    tgt = body.get("target") or body.get("device") or body.get("destination") or ""
    return f"{path.split('/')[2]}|{body['command']}|{tgt}"


def note(old: dict, st: dict, err: str, now: datetime) -> tuple[dict, dict | None]:
    """Count a refusal; returns (new store, the entry when it has just become held)."""
    k = key(st)
    if not k or not err or TRANSIENT_RE.search(err):
        return old, None
    t = now.timestamp()
    e = dict(old.get(k) or {})
    if e.get("err") != err or t - float(e.get("first") or 0) > WINDOW_S:
        e = {"err": err, "n": 0, "first": t, "hold": e.get("hold") or 0}
    e["n"] = int(e.get("n") or 0) + 1
    e["last"] = t
    fresh = None
    if e["n"] >= REPEAT and float(e.get("until") or 0) <= t:
        e["hold"] = min(HOLD_MAX_S, max(HOLD_S, int(e.get("hold") or 0) * 2))
        e["until"] = t + e["hold"]
        e["n"] = 0
        fresh = e
    return {**old, k: e}, fresh


def held(store: dict, st: dict, now: datetime) -> dict | None:
    k = key(st)
    e = (store or {}).get(k) if k else None
    return e if e and float(e.get("until") or 0) > now.timestamp() else None


def prune(store: dict, now: datetime) -> dict:
    t = now.timestamp()
    return {k: e for k, e in (store or {}).items()
            if float(e.get("until") or 0) > t or t - float(e.get("last") or 0) < WINDOW_S}


def aboard(carrier: dict | None) -> set[str]:
    """Codes in a carrier's hold, from its device record (stowed_devices as codes or {device_code})."""
    out = set()
    for x in (carrier or {}).get("stowed_devices") or []:
        c = x.get("device_code") if isinstance(x, dict) else x
        if c:
            out.add(str(c))
    return out
