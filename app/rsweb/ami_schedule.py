"""AMI helpers for the automation engine: which controller manages what, whether a controller is idle,
and periodic AMI schedules ("every N minutes, if idle: adopt idle drones, set this directive, launch").

The AMI controllers already do the tactical work (mining cycles, survey routes, hauling). The rules here
only *keep them busy*: re-issuing a directive when one finishes, handing new or idle drones to them.
"""
from __future__ import annotations

import re

import json
from datetime import datetime, timedelta, timezone

from .automations import step

# which drones each kind of controller looks after
DRONE_FOR_KIND = {"mining": "mining_drone", "survey": "survey_drone", "transport": "transport"}
# other device types a controller of that kind adopts (live 2026-10-24: a survey controller adopted a belt surveyor;
# mining rigs since 1.325.0: the Mining template moved from drones to rigs on 2026-11-01; unverified live)
ALSO_ADOPTS = {"survey": ("belt_surveyor",), "mining": ("mining_rig",)}
MINER_TYPES = ("mining_drone", "mining_rig")   # devices that mine belts (rigs also mine asteroids)


def runs(kind: str | None, device_type: str | None) -> bool:
    """A controller of this kind runs devices of this type."""
    t = device_type or ""
    return bool(kind) and kind in DRONE_FOR_KIND and (DRONE_FOR_KIND[kind] in t or t in ALSO_ADOPTS.get(kind, ()))
MANAGED_KV = "ami_managed"   # managed_by's fold of the ami.* events: {seq, out}
FINISHED = ("directive.completed", "directive.cleared", "directive.paused")


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def kind_of(dtype: str | None) -> str:
    t = dtype or ""
    for k in ("mining", "survey", "transport", "maintenance", "trade", "fleet"):
        if k in t:
            return k
    return "other"


def is_controller(d: dict) -> bool:
    return "ami" in (d.get("features") or []) or "set_directive" in (d.get("available_commands") or [])


async def managed_by(db) -> dict[str, str]:
    """device_code -> controller_code, from each controller's latest AMI digest (and adoption events)."""
    # the events part is kept per database and only new ami.* events are folded in: replaying every one of them (and
    # decoding each payload) on each call held the server seconds per engine pass (sampled live 2026-10-27). It starts
    # over only when a delete may have taken kept events (db.gen["kept"]: adoptions and releases are kept for ever).
    # Until 1.619.0 a COUNT(*) of every ami.* event on each call detected deletes, and each daily clean-up of week-old
    # digests (about 230,000 rows) then replayed all the rest.
    # The fold is also saved (kv MANAGED_KV) and picked up after a restart: replaying every ami.* event from the start
    # (a week of digests, adoptions for ever) held the first engine pass after each deploy ~25 min (live 2026-12-24,
    # one statement reading events since seq 0 for 6+ minutes before the decode). A reset (kept events deleted) starts
    # over from the events and drops the saved fold.
    gen = getattr(db, "gen", {}).get("kept", 0)
    memo = db.__dict__.get("_managed_memo")
    if memo is None:
        saved = await db.kv_get(MANAGED_KV, None)
        ok = isinstance(saved, dict) and isinstance(saved.get("out"), dict) and isinstance(saved.get("seq"), int)
        memo = db.__dict__["_managed_memo"] = {"seq": saved["seq"] if ok else 0, "gen": gen,
                                               "out": dict(saved["out"]) if ok else {}}
    if memo.get("gen") != gen:
        memo.update(seq=0, gen=gen, out={})
        await db.kv_set(MANAGED_KV, {"seq": 0, "out": {}})
    rows = await db.fetchall("SELECT seq, device_code, event, payload FROM events WHERE (event >= 'ami.' AND event < 'ami/') AND seq > ? "
                             "ORDER BY seq", (memo["seq"],))
    out: dict[str, str] = memo["out"]
    for r in rows:
        p = json.loads(r["payload"] or "{}")
        ctrl = r["device_code"]
        if r["event"].endswith(".digest"):
            for d in p.get("devices") or []:
                if isinstance(d, dict) and d.get("device_code"):
                    out[d["device_code"]] = ctrl
        elif r["event"] == "ami.adopted":
            for d in p.get("devices") or []:
                code = d.get("device_code") if isinstance(d, dict) else d
                if code:
                    out[code] = ctrl
        elif r["event"] == "ami.released":
            for d in p.get("devices") or []:
                code = d.get("device_code") if isinstance(d, dict) else d
                out.pop(code, None)
    if rows:
        memo["seq"] = rows[-1]["seq"]
        await db.kv_set(MANAGED_KV, {"seq": memo["seq"], "out": out})
    out = dict(out)
    # the device list's own `controller_device_code` is authoritative whenever the game sends it
    for d in await db.kv_get("devices", []) or []:
        if "controller_device_code" in d:
            code = d.get("device_code")
            if d.get("controller_device_code"):
                out[code] = d["controller_device_code"]
            else:
                out.pop(code, None)
    return out


async def controller_idle(db, ctrl: dict) -> tuple[bool, str]:
    """(idle?, why). Idle = not coordinating, or its last directive event says it finished/stopped."""
    status = str(ctrl.get("status") or "")
    if "ami_directive" in ctrl or "ami_directive_status" in ctrl:  # the game's own view, when the device list has it
        dirv = ctrl.get("ami_directive") or {}
        state = str(dirv.get("_eval_state") or "")
        if not dirv or str(ctrl.get("ami_directive_status") or "") not in ("active", ""):
            return True, f"directive {ctrl.get('ami_directive_status') or 'none'}"
        if state.startswith(("exhausted", "idle", "done", "complete", "no_targets", "no_sources")):
            return True, f"{dirv.get('name')}: {state.split(':')[0]}"
        return False, f"{dirv.get('name')}: {state.split(':')[0] or 'running'}"
    row = await db.fetchone("SELECT event, created_at FROM events WHERE device_code=? AND event LIKE 'directive.%' "
                            "ORDER BY seq DESC LIMIT 1", (ctrl.get("device_code"),))
    if row and row["event"] in FINISHED:
        return True, f"last directive {row['event'].split('.')[1]}"
    if status.startswith(("idle", "inactive")) or not status:
        return True, f"status {status or 'unknown'}"
    return False, f"status {status}"


def _home_key(star: str) -> str:
    """What a `home:` tag for this star holds (loadouts.home_tag: sanitised, lower-case, 27 characters)."""
    return re.sub(r"[^a-z0-9\-_:.]", "", (star or "").lower())[:27]


def fleet_of(d: dict) -> str | None:
    return next((t for t in d.get("tags") or [] if t.startswith("fleet:")), None)


def in_transit(d: dict) -> bool:
    """Tagged `to:<star>` for a system other than the one it's in: it's leaving, so nothing should put it to work here."""
    here = re.sub(r"[^a-z0-9\-_:.]", "", star_of(d.get("location")).lower())
    return any(t.startswith("to:") and t[3:] and t[3:] != here[:29] for t in d.get("tags") or [])


# Fleets at their station (tag -> home system), set by the engine whenever it loads the fleets. A stationed fleet's
# devices in its home system are that system's own devices, so the in-system rules work them as before.
STATIONED: dict[str, str] = {}


def set_stationed(homes: dict[str, str]) -> None:
    STATIONED.clear()
    STATIONED.update(homes)


def on_mission(d: dict) -> bool:
    """A fleet member the in-system rules must leave alone: its fleet is on a mission (or isn't stationed), or it's
    outside its stationed fleet's home system."""
    f = fleet_of(d)
    if not f:
        return False
    home = STATIONED.get(f)
    return not home or star_of(d.get("location")) != home


def same_side(a: dict, b: dict) -> bool:
    """May controller and drone work together: the same fleet, or one fleetless and the other a stationed fleet's
    (home-system devices, whether or not the template counts their type)."""
    fa, fb = fleet_of(a), fleet_of(b)
    return fa == fb or (fa is None and fb in STATIONED) or (fb is None and fa in STATIONED)


def standing(d: dict) -> bool:
    """Idle, or `recall_waiting`: a drone whose controller let it go mid-recall stands there for good (live 2026-10-28:
    Miner_2's 8 drones at XERLARNIS-5-L4 since 10-09, Miner_1's at BELNULEON-10-L4 since 10-26, none adopted)."""
    st = str(d.get("status") or "")
    return st.startswith("idle") or st == "recall_waiting"


def reserved(d: dict) -> bool:
    """Not available to the in-system work rules: a fleet member away from its station, a device on its way to another
    system, a spare (the loadout let it go so it can be sent where it's needed — re-adopting it here would undo that), or
    a component kept for a print (snapshot 2026-11-13 14:54: the maintenance drone and service bot printed for SOLARES's
    fleet tender were put on patrol and wandered off to SOLARES-4-L4, so the tender waited for them for good)."""
    tags = d.get("tags") or []
    return on_mission(d) or in_transit(d) or "spare" in tags or "component" in tags


def can_adopt(ctrl: dict, d: dict) -> bool:
    """Could this controller adopt this device: not a controller (a fleet controller also takes other fleet
    controllers), not under another controller already, a type this kind of controller runs (survey: survey drones and
    belt surveyors; mining: mining drones; transport: haulers, transport drones, freighters; fleet: surge-capable
    devices), in the controller's system (commands reach only the system they're relayed to; a fleet controller needs
    only reachability). Other kinds (maintenance, trade) have no known type rule, so only the first two checks apply."""
    from .loadouts import can_surge
    kind, t = kind_of(ctrl.get("device_type")), d.get("device_type") or ""
    if d.get("device_code") == ctrl.get("device_code") or d.get("controller_device_code"):
        return False
    if kind == "fleet":
        return can_surge(d) and (not is_controller(d) or kind_of(t) == "fleet")
    if is_controller(d):
        return False
    if kind in DRONE_FOR_KIND and not runs(kind, t) and not (kind == "transport" and "freighter" in t):
        return False
    return kind not in DRONE_FOR_KIND or star_of(d.get("location")) == star_of(ctrl.get("location"))


def adoptable(devices: list[dict], ctrl: dict, managed: dict[str, str]) -> list[str]:
    """Idle drones of the right kind at the controller's location that no controller manages
    (and that belong to the same fleet as the controller, or to none)."""
    kind = kind_of(ctrl.get("device_type"))
    if kind not in DRONE_FOR_KIND or "ferry" in (ctrl.get("tags") or []):
        return []  # the ferry controller takes freighters (loadouts handles that), not in-system drones
    # belt surveyors first (about 4x faster at belt searches, owner 2026-10-24)
    return [d["device_code"] for d in sorted(devices, key=lambda d: (d.get("device_type") != "belt_surveyor", d["device_code"]))
            if runs(kind, d.get("device_type")) and d.get("location") == ctrl.get("location")
            and standing(d) and d.get("device_code") not in managed
            and d.get("device_code") != ctrl.get("device_code") and not is_controller(d)
            and same_side(d, ctrl) and not in_transit(d) and "spare" not in (d.get("tags") or [])
            and not d.get("attached_to_device_code") and not d.get("stowed_in_device_code")]


def schedule_steps(ctrl: dict, sched: dict, adopt: list[str]) -> list[dict]:
    code = ctrl["device_code"]
    steps = []
    if adopt:
        steps.append(step(f"{code}: adopt {len(adopt)} idle drone(s)", f"/devices/{code}", {"command": "adopt", "devices": adopt}))
    body = {"command": "set_directive", "directive": sched["directive"]}
    if sched.get("configuration"):
        body["configuration"] = sched["configuration"]
    steps.append(step(f"{code}: directive {sched['directive']}", f"/devices/{code}", body, critical=True))
    if sched.get("launch", True):
        steps.append(step(f"{code}: launch", f"/devices/{code}", {"command": "launch"}))
    return steps


def targets_of(sched: dict, devices: list[dict]) -> list[dict]:
    """Controllers a schedule applies to: one device, or every controller of a kind (optionally in one system)."""
    tgt = sched.get("target") or ""
    if tgt.startswith("kind:"):
        kind = tgt[5:]
        star = sched.get("star") or ""
        return [d for d in devices if is_controller(d) and kind_of(d.get("device_type")) == kind
                and (not star or star_of(d.get("location")) == star) and not reserved(d)
                and not (kind == "transport" and "ferry" in (d.get("tags") or []))]
    return [d for d in devices if d.get("device_code") == tgt]


def due(sched: dict, now: datetime | None = None) -> bool:
    if not sched.get("enabled", True):
        return False
    now = now or datetime.now(timezone.utc)
    last = sched.get("last_run")
    if not last:
        return True
    try:
        t = datetime.fromisoformat(last)
    except ValueError:
        return True
    return now - t >= timedelta(minutes=max(1, int(sched.get("every_minutes") or 30)))


def drone_kind(d: dict) -> str | None:
    """Which kind of controller runs this device type (mining / survey / transport), or None."""
    t = d.get("device_type") or ""
    if is_controller(d):
        return None
    for kind in DRONE_FOR_KIND:
        if runs(kind, t):
            return kind
    return None


def handoffs(devices: list[dict], managed: dict[str, str], busy: set[str], skip: set[str] | None = None,
             ignore: set[str] | None = None, limit: int = 10) -> list[dict]:
    """Idle drones in the system they belong to that no controller runs, matched to that system's controller of the
    right kind. A drone delivered to a system lands at its entry point, not where the controller works, so it
    flies to the controller first. Returns [{"drone", "controller", "from", "to"}]."""
    skip, ignore = skip or set(), ignore or set()
    run_by = dict(managed)
    for d in devices:
        if d.get("controller_device_code"):
            run_by[d["device_code"]] = d["controller_device_code"]
    load: dict[str, int] = {}
    for c in run_by.values():
        load[c] = load.get(c, 0) + 1

    def usable_ctrl(c: dict) -> bool:
        return (is_controller(c) and not reserved(c) and "ferry" not in (c.get("tags") or []) and c.get("location")
                and c.get("in_control_range") is not False and not c.get("location_stale")
                and not (ignore & set(c.get("tags") or [])) and not c.get("stowed_in_device_code")
                and not c.get("attached_to_device_code"))

    ctrls = [c for c in devices if usable_ctrl(c)]
    out = []
    for d in sorted(devices, key=lambda x: x.get("device_code") or ""):
        code, kind = d.get("device_code"), drone_kind(d)
        tags = set(d.get("tags") or [])
        here = star_of(d.get("location"))
        homes = {t[5:] for t in tags if t.startswith("home:")}   # an old home: tag, until the loadout pass converts it
        if (not kind or not here or code in run_by or code in busy or code in skip or reserved(d) or "spare" in tags
                or ignore & tags or not standing(d) or d.get("location_stale")
                or d.get("in_control_range") is False or d.get("stowed_in_device_code") or d.get("attached_to_device_code")
                or (homes and _home_key(here) not in homes)):
            continue
        cands = [c for c in ctrls if kind_of(c.get("device_type")) == kind and star_of(c.get("location")) == here
                 and same_side(c, d)]
        pin = next((t[3:].upper() for t in tags if t.startswith("at:") and len(t) > 3), None)
        if pin:  # pinned to a spot: only a controller already there may adopt it (it isn't flown away)
            cands = [c for c in cands if c.get("location") == d.get("location") == pin]
        if not cands:
            continue
        c = min(cands, key=lambda c: (c.get("location") != d.get("location"), load.get(c["device_code"], 0), c["device_code"]))
        load[c["device_code"]] = load.get(c["device_code"], 0) + 1
        out.append({"drone": code, "controller": c["device_code"], "from": d.get("location"), "to": c.get("location"),
                    "launch": bool((c.get("ami_directive") or {}).get("name"))})
        if len(out) >= limit:
            break
    return out


def handoff_steps(h: dict) -> list[dict]:
    steps = []
    if h["from"] != h["to"]:
        st = step(f"{h['drone']} → {h['to']} (to join {h['controller']})", f"/devices/{h['drone']}",
                  {"command": "travel", "destination": h["to"]}, wait=["travel.arrived"], match={"destination": h["to"]},
                  critical=True)
        st["wait_device"] = h["drone"]
        steps.append(st)
    steps.append(step(f"{h['controller']}: adopt {h['drone']}", f"/devices/{h['controller']}",
                      {"command": "adopt", "devices": [h["drone"]]}, critical=True))
    if h.get("launch"):  # the controller is already running a directive: launch so the new drone is put to work
        steps.append(step(f"{h['controller']}: launch", f"/devices/{h['controller']}", {"command": "launch"}))
    return steps


WAKE_TYPES = ("maintenance", "ami_", "ftl_relay")


def _needs_patrol(d: dict) -> bool:
    if "maintenance" not in (d.get("device_type") or ""):
        return False
    st = str(d.get("status") or "")
    dirv = (d.get("ami_directive") or {}).get("name") if isinstance(d.get("ami_directive"), dict) else d.get("ami_directive")
    return dirv != "patrol" and not st.startswith("patrolling")


def wakeups(devices: list[dict], busy: set[str], done: dict[str, str], skip: set[str] | None = None) -> list[dict]:
    """Devices to switch on now that they're in their home system: maintenance drones get the `patrol` directive
    (that's all they need); inactive AMI controllers get `activate`.
    In the system they belong to and not on their way elsewhere. `done` (code -> star) makes it once per arrival,
    so a device you deactivate or re-task yourself is left alone. Returns [{"code", "activate", "patrol"}]."""
    out = []
    for d in sorted(devices, key=lambda x: x.get("device_code") or ""):
        code, t = d.get("device_code"), d.get("device_type") or ""
        here = star_of(d.get("location"))
        homes = {x[5:] for x in d.get("tags") or [] if x.startswith("home:")}
        if (not any(k in t for k in WAKE_TYPES) or not here or code in busy or code in (skip or set()) or reserved(d)
                or d.get("stowed_in_device_code") or d.get("attached_to_device_code") or d.get("in_control_range") is False
                or (homes and _home_key(here) not in homes) or done.get(code) == here):
            continue
        st = str(d.get("status") or "")
        maint = "maintenance" in t
        # maintenance drones only need the patrol directive (confirmed in game) — no activate
        activate = not maint and st.startswith("inactive") and "activate" in (d.get("available_commands") or ["activate"])
        if "relay" in t:   # a relay can only be activated at a Lagrange point (confirmed by Joe); idle or inactive there → on
            from .placement import is_lagrange
            activate = (is_lagrange(d.get("location")) and st.startswith(("idle", "inactive"))
                        and "activate" in (d.get("available_commands") or ["activate"]))
        patrol = maint and _needs_patrol(d) and st.startswith(("idle", "inactive", "stationary"))
        if activate or patrol:
            out.append({"code": code, "activate": activate, "patrol": patrol})
    return out


def wakeup_steps(w: dict) -> list[dict]:
    steps = []
    if w["activate"]:
        steps.append(step(f"activate {w['code']}", f"/devices/{w['code']}", {"command": "activate"}))
    if w["patrol"]:
        steps.append(step(f"{w['code']}: directive patrol", f"/devices/{w['code']}",
                          {"command": "set_directive", "directive": "patrol"}))
    return steps
