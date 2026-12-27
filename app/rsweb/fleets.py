"""Fleets: a named group of devices with a home system. Stationed at home, it's that system's own devices, kept at its
loadout; on a mission, it travels, works a system, and comes back together.

Membership is a tag, `fleet:<id>`. A *stationed* fleet (`station`) that isn't on a mission is kept at its loadout in its
home system by the loadout pass (loadouts.plan), and its devices there work that system: the in-system rules (idle
miners, salvage, re-open sites, AMI schedules …) use them like any of the system's devices. A fleet's devices anywhere
else, or while it's on a mission, are left to the fleet: the rules don't recruit them. A fleet has
  • a loadout (`wants`: device type → count, or a `template` it follows) and a home system
  • `materials`: "" | "self" (takes materials in) | another fleet's id (its home's stockpile is ferried there)
  • a role: mining | explore | trade
  • carriers: any surge-capable members that carry others (mobile fleet 36, surge carrier 9, platform 4,
    plate 1 — devices attach to them); surge-capable cargo (freighters) flies itself
A mission is a list of phases; each phase becomes one job, and the next phase starts when it finishes:

  mining   assemble → travel → deploy → work → watch (until the mining controller reports exhausted and the
           survey drones stop finding sites, for N minutes) → recall → return → unload
           work: everyone flies to the target belt; the survey controller runs belt_search, the mining controller
           gather_evenly, and (deliver mode) the transport controller ferries to the nearest destination system.
           Haul mode: freighters fill up at the belt on recall and bring it home.
  explore  for each target: assemble → travel → deploy → survey_system → watch (no_targets) → recall; then home
  trade    contracts (civilization events) and trades: load (freighters collect what the site is still short of, from
           the nearest stockpiles) → assemble → travel → deliver (deposit at the site; a vessel hosting a replicant goes
           too) → wait (for a replicant at the site) → trade (fulfill the event / execute the trade) → collect (the
           rewards) → recall → return (to the nearest system whose fleet takes materials in) → unload → home
Unload, back home: cargo is deposited at the home stockpile. A stationed fleet's devices also come off the carriers
(they work the home system); any other fleet stays aboard, ready for its next mission.
"""
from __future__ import annotations

import re
from typing import Any

from .automations import SHORT_TIMEOUT, STEP_TIMEOUT, step
from .shapes import as_amounts
from .devkinds import is_survey_drone

ROLES = ("mining", "explore", "logistics", "prospector", "rock_chaser", "trade_post", "terraformer")   # terraformer: one planet until it is habitable (terraformer.py)   # trade_post: a shop listing devices for sale (tradepost.py)
#   # rock_chaser: asteroid mining (rockchase.py)   # prospector: an observatory touring nearby stars (prospector_pass)   # logistics: no missions — it runs the logistics service (logistics.py). Trade fleets are retired
                                       # (2026-10-12): they become logistics fleets once their last run ends (auto_deals_pass)
ROLE_CHOICES = ROLES + ("bootstrap",)   # a fleet's role select: picking bootstrap converts it (web_fleets._to_bootstrap)
PHASES = {
    "mining": ["assemble", "gather", "travel", "deploy", "work", "watch", "recall", "return", "unload"],
    "explore": ["assemble", "gather", "travel", "deploy", "work", "watch", "recall"],   # travel…recall per target, then return/unload
    "logistics": [],
    "prospector": [],
    "rock_chaser": [],
    "trade_post": [],
    "terraformer": [],
    "bootstrap": ["home", "survey", "hub_choice", "move", "hub_compound", "hub", "outposts", "operate"],   # bootstrap.STAGES
    "trade": ["load", "assemble", "gather", "travel", "deliver", "wait", "trade", "collect", "recall", "return", "unload",
              "home"],
}
ATTACH_TYPES = ("surge_plate", "surge_platform", "surge_carrier", "mobile_fleet")
CAPACITY = {"surge_plate": 1, "surge_platform": 4, "surge_carrier": 9, "mobile_fleet": 36, "cargo_vessel": 3}
HOLD = {"cargo_vessel": 50, "heaven_vessel": 10, "racing_vessel": 5}   # stow capacity (devices in the hold)
# device types whose stow_capacity is a cradle (a replicant's matrix only, never cargo): cargo handed to one rides on
# whatever it is attached to (owner 2026-10-23: matrix container 10D7491E on surge platform D947853D)
CRADLE_TYPES = ("matrix_container",)


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def fleet_tag(fid: str) -> str:
    return "fleet:" + re.sub(r"[^a-z0-9\-_.]", "", fid.lower())[:26]


RENAMES_KV = "fleet_renames"   # {old fleet id: new id} while devices still carry the old fleet: tag in the game


def fleet_id_for(name: str, items: list[dict], keep: str | None = None) -> str:
    """The id (and so the fleet: tag) a fleet called `name` gets: its name slugged, unique among `items` (the fleet
    `keep` itself doesn't count)."""
    fid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:20] or "fleet"
    while any(f["id"] == fid and f["id"] != keep for f in items):
        fid += "-2"
    return fid


def apply_renames(devices: list[dict], renames: dict[str, str]) -> int:
    """Show devices still tagged with a renamed fleet's old tag under the new one (marked `_retag`: old tag), so the
    whole app sees the new fleet at once; the engine's rename pass fixes the tags in the game. Returns how many."""
    if not renames:
        return 0
    old_tags = {fleet_tag(o): fleet_tag(n) for o, n in renames.items()}
    n = 0
    for d in devices:
        tags = d.get("tags") or []
        hit = [t for t in tags if t in old_tags]
        if hit:
            d["tags"] = list(dict.fromkeys(old_tags.get(t, t) for t in tags))
            d["_retag"] = hit[0]
            n += 1
    return n


def with_renamed_tags(method: str, path: str, body: Any, renames: dict[str, str]) -> Any:
    """A PATCH that removes a renamed fleet's new tag from a device also removes the old one: until the rename pass
    has retagged it, the device carries the old tag in the game (the app shows the new one), and leaving the old tag
    would put the device back in the fleet at the next sync."""
    if method != "PATCH" or not renames or not path.startswith("/devices/") or not isinstance(body, dict):
        return body
    cfg = body.get("configuration")
    if not isinstance(cfg, dict) or not cfg.get("remove_tags"):
        return body
    back = {fleet_tag(n): fleet_tag(o) for o, n in renames.items()}
    extra = [back[t] for t in cfg["remove_tags"] if t in back and back[t] not in cfg["remove_tags"]]
    if not extra:
        return body
    return {**body, "configuration": {**cfg, "remove_tags": list(cfg["remove_tags"]) + extra}}


def fleet_of(d: dict) -> str | None:
    return next((t[6:] for t in d.get("tags") or [] if t.startswith("fleet:")), None)


def members(fleet: dict, devices: list[dict]) -> list[dict]:
    tag = fleet_tag(fleet["id"])
    return [d for d in devices if tag in (d.get("tags") or [])]


def _int(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def capacity(d: dict) -> int:
    """Attach points (devices ride on the outside: plates, platforms, carriers, mobile fleets, cargo vessel 3)."""
    return _int(d.get("attach_capacity")) or CAPACITY.get(d.get("device_type") or "", 0)


def hold(d: dict) -> int:
    """Hold slots (devices stowed inside: cargo vessel 50, heaven vessel 10, racing vessel 5)."""
    if (d.get("device_type") or "") in CRADLE_TYPES:
        return 0
    return _int(d.get("stow_capacity")) or HOLD.get(d.get("device_type") or "", 0)


def is_carrier(d: dict) -> bool:
    t = d.get("device_type") or ""
    if "surge" not in (d.get("features") or []):
        return False
    return (capacity(d) > 0 and (any(k in t for k in ATTACH_TYPES) or hold(d) > 0 or _int(d.get("attach_capacity")) > 0)) \
        or hold(d) > 0


def carry_info(bp: dict) -> dict:
    """How a device type gets between systems, and what it carries (Blueprints page). `ways`: its own surge; stowed in
    a hold (the `stow` feature); attached (towed: every device but a large one, e.g. a cargo freighter, "Cannot attach a
    large device", live 2026-10-12); a modular device is compacted first. `hold` / `attach`: device slots it offers,
    `cargo`: materials it holds."""
    from .modular import modular_type
    t, f = bp.get("device_type") or "", bp.get("features") or []
    ways = []
    if "surge" in f:
        ways.append("flies itself")
    if modular_type(t, {t: bp}):
        ways.append("compacted, then attached")
    else:
        if stowable({"features": f}):
            ways.append("stowed")
        if attachable({"device_type": t}):
            ways.append("attached")
    return {"ways": ways, "hold": hold(bp), "attach": capacity(bp), "cargo": _int(bp.get("cargo_capacity"))}


def flies_itself(d: dict) -> bool:
    return "surge" in (d.get("features") or []) and not is_carrier(d)


# types whose blueprint lists the `stow` feature (owner 2026-10-29: a device's own features may not, e.g. vector charges,
# which can't be attached either); kept up to date by learn_stowable from the cached blueprints
STOWABLE_TYPES = {"vector_charge"}


def learn_stowable(bps: list[dict]) -> None:
    STOWABLE_TYPES.update(b["device_type"] for b in bps or [] if b.get("device_type") and "stow" in (b.get("features") or []))


def stowable(d: dict) -> bool:
    """Can ride in a hold: the device itself has the `stow` feature (or stow/deploy commands). In live data
    (2026-10-02) drones, AMI controllers, maintenance drones, beacons, relays, wards and surge plates do;
    transport drones and haulers don't, so those need attach points."""
    if "stow" in (d.get("features") or []) or (d.get("device_type") or "") in STOWABLE_TYPES:
        return True
    cmds = d.get("available_commands") or []
    if "stow" in cmds or "deploy" in cmds:
        return True
    if d.get("features") or cmds:
        return False
    t = d.get("device_type") or ""        # nothing known about it: only the transport types are known not to stow
    return not ("transport_drone" in t or "transport_hauler" in t)


def _device_index(devices: list[dict]) -> dict:
    from collections import Counter
    return {"by": {x.get("device_code"): x for x in devices},
            "stowed": Counter(x.get("stowed_in_device_code") for x in devices if x.get("stowed_in_device_code")),
            "attached": Counter(x.get("attached_to_device_code") for x in devices if x.get("attached_to_device_code"))}


def device_index(devices: list[dict]) -> dict:
    """{"by": devices by code, "stowed" / "attached": {carrier: count aboard}}: built once per shared device list
    (frozen.derived), so seats / tug / cargo_carrier no longer scan every device each time they are asked (2.2.5)."""
    from .frozen import derived
    return derived(devices, "fleet_index", _device_index)


def _aboard(devices: list[dict], code, field: str) -> int:
    """How many devices are stowed in (field "stowed") or attached to ("attached") `code`."""
    from .frozen import FrozenList
    if isinstance(devices, FrozenList):
        return device_index(devices)[field].get(code, 0)
    key = "stowed_in_device_code" if field == "stowed" else "attached_to_device_code"
    return sum(1 for d in devices if d.get(key) == code)


def seats(c: dict, devices: list[dict] | None = None) -> dict:
    """Free hold slots and attach points on a carrier right now."""
    inside = len(c.get("stowed_devices") or []) or _int(c.get("stow_used"))
    # v3.5.1: the game reports attach_used (counts devices our list may miss, e.g. one surging along)
    outside = max(len(c.get("attached_devices") or []), _int(c.get("attach_used")))
    if devices is not None:
        inside = max(inside, _aboard(devices, c.get("device_code"), "stowed"))
        outside = max(outside, _aboard(devices, c.get("device_code"), "attached"))
    return {"hold": max(0, hold(c) - inside), "attach": max(0, capacity(c) - outside)}


def tug(d: dict, devices: list[dict]) -> dict:
    """The device that actually flies when `d` moves: `d` itself, or what it is attached to / stowed in, up the chain."""
    by = device_index(devices)["by"]
    seen = {d.get("device_code")}
    while True:
        up = d.get("attached_to_device_code") or d.get("stowed_in_device_code")
        if not up or up in seen or up not in by:
            return d
        seen.add(up)
        d = by[up]


def is_matrix(d: dict) -> bool:
    """A replicant matrix, filled (replicant_matrix) or empty (empty_replicant_matrix, live 2026-11-11 208A0CC4)."""
    return (d.get("device_type") or "").endswith("replicant_matrix") or "matrix" in (d.get("features") or [])


def cradle_free(c: dict, devices: list[dict] | None = None) -> int:
    """Free cradle slots on a matrix container (its stow_capacity, 1 when unreported): room for a replicant matrix."""
    if (c.get("device_type") or "") not in CRADLE_TYPES:
        return 0
    inside = len(c.get("stowed_devices") or []) or _int(c.get("stow_used"))
    if c.get("hosting_replicant"):
        inside = max(inside, 1)
    if devices is not None:
        inside = max(inside, _aboard(devices, c.get("device_code"), "stowed"))
    return max(0, (_int(c.get("stow_capacity")) or 1) - inside)


def cargo_carrier(d: dict, devices: list[dict], stowable_: bool = True, attachable_: bool = True,
                  matrix: bool = False) -> dict | None:
    """Where cargo handed to `d` really rides: its own free hold slots (when the cargo stows), else its own free attach
    points, else, for a device riding on another (a matrix container whose only slot is its cradle, attached to a surge
    platform), that one's, up the chain. {"carrier": device that takes the cargo, "mode": "stow" | "attach", "free": n,
    "flies": device that travels (tug)} or None when nothing in the chain has room. A replicant matrix (`matrix`) goes
    into a matrix container's empty cradle: that is all a container is for."""
    by = device_index(devices)["by"]
    if matrix and cradle_free(d, devices):
        return {"carrier": d, "mode": "stow", "free": cradle_free(d, devices), "flies": tug(d, devices)}
    c, seen = d, set()
    while c and c.get("device_code") not in seen:
        seen.add(c.get("device_code"))
        free = seats(c, devices)
        if stowable_ and free["hold"] > 0:
            return {"carrier": c, "mode": "stow", "free": free["hold"], "flies": tug(c, devices)}
        if attachable_ and free["attach"] > 0:
            return {"carrier": c, "mode": "attach", "free": free["attach"], "flies": tug(c, devices)}
        c = by.get(c.get("attached_to_device_code") or c.get("stowed_in_device_code"))
    return None


# device types the game won't attach ("Cannot attach a large device"): cargo freighters (live 2026-10-12), and every type
# a refused attach taught us since (kv no_attach_types, learned by the job runner; vector charge 42B4755C, live 2026-10-29)
# Game answer (owner 2026-10-30): anything with the stow feature can stow, and anything that can stow can attach; the
# upper size limit for attaching is unknown. A refused attach is live evidence and still wins over that rule here.
NO_ATTACH_TYPES: set[str] = {"cargo_freighter"}


def attachable(d: dict) -> bool:
    return (d.get("device_type") or "") not in NO_ATTACH_TYPES


def take_seat(free: dict, d: dict) -> str | None:
    """Pick 'stow' (hold first, keeps attach points for devices that can't stow) or 'attach'; mutates free."""
    if stowable(d) and free["hold"] > 0:
        free["hold"] -= 1
        return "stow"
    if free["attach"] > 0 and attachable(d):
        free["attach"] -= 1
        return "attach"
    return None


def foreign_riders(carrier: str, dest: str, devices: list[dict], fleets: list[dict], job: dict | None = None) -> list[dict]:
    """Members of another fleet riding `carrier` that a trip to `dest` would carry away from their fleet (owner
    2026-10-21): not a replicant or its matrix, not the carrier's own fleet or the job's fleet, not named anywhere in the
    job (it boarded them on purpose), not bound for `dest` (their fleet's home, or a to: / at: tag there).
    [{"code", "mode": "attach" | "stow"}]: let them off before the carrier leaves."""
    import json
    from .logistics import holds_replicant
    by = {d.get("device_code"): d for d in devices}
    car = by.get(carrier) or {}
    homes = {fleet_tag(f["id"]): f.get("home") for f in fleets or [] if f.get("id")}
    by_id = {fleet_tag(f["id"]): f.get("id") for f in fleets or [] if f.get("id")}
    star = star_of(dest)
    said = json.dumps({"steps": (job or {}).get("steps"), "meta": (job or {}).get("meta")}, default=str)
    meta_fleet = ((job or {}).get("meta") or {}).get("fleet")
    out = []
    for d in devices:
        code = d.get("device_code")
        how = "attach" if d.get("attached_to_device_code") == carrier else "stow" if d.get("stowed_in_device_code") == carrier else None
        own = fleet_of(d)
        if not how or not own or ("fleet:" + own) not in homes or own == fleet_of(car) or by_id["fleet:" + own] == meta_fleet \
                or code in said or holds_replicant(d, devices) or star_of(homes["fleet:" + own]) == star:
            continue
        if any(str(t)[3:].split("-")[0] == star.lower() for t in d.get("tags") or [] if str(t).startswith(("to:", "at:"))):
            continue
        out.append({"code": code, "mode": how})
    return out


def let_off_steps(carrier: str, riders: list[dict]) -> list[dict]:
    """Let riders off where the carrier is: an attached one is detached by the carrier, a stowed one deploys itself."""
    out = []
    for x in riders:
        if x["mode"] == "attach":
            out.append(step(f"{carrier}: detach {x['code']} (not its fleet's)", f"/devices/{carrier}",
                            {"command": "detach", "device": x["code"]}))
        else:
            st = step(f"deploy {x['code']} from {carrier} (not its fleet's)", f"/devices/{x['code']}", {"command": "deploy"},
                      wait=["device.deployed"], timeout=SHORT_TIMEOUT)
            st["wait_device"] = x["code"]
            out.append(st)
    return out


def board_step(carrier: str, code: str, mode: str) -> dict:
    if mode == "stow":   # the cargo stows itself into the carrier
        st = step(f"stow {code} in {carrier}", f"/devices/{code}", {"command": "stow", "target": carrier},
                  wait=["device.stowed"], timeout=SHORT_TIMEOUT, critical=True)
        st["wait_device"] = code
        return st
    st = step(f"{carrier}: attach {code}", f"/devices/{carrier}", {"command": "attach", "device": code},
              wait=["device.attached"], timeout=SHORT_TIMEOUT, critical=True)
    st["wait_device"] = carrier
    return st


def unhosted(d: dict, carriers: set[str], by: dict[str, dict]) -> dict:
    """A passenger riding in a vessel that isn't one of the fleet's carriers (seen live 2026-10-08: the Surveyors' survey
    controller and drones stowed in Trader_1's heaven vessel in another system — the mission left without them) is
    planned as if it stood where that vessel is, marked `_from_host`: it's deployed out of it first, then boards."""
    host = d.get("stowed_in_device_code") or d.get("attached_to_device_code")
    if host and host not in carriers and (in_flight(by.get(host) or {}) or str((by.get(host) or {}).get("status") or "")
                                          .lower().startswith(("travel", "cruis", "surg"))):
        # that vessel is on its way somewhere (seen live 2026-10-11: a Surveyors drone aboard Surveyor 2's heaven vessel
        # bound for NOSOXA — every assemble and recall failed "Cannot deploy while container is in transit")
        return {**d, "_away_in": host}
    if not host or host in carriers or not (by.get(host) or {}).get("location"):
        return d
    return {**d, "location": by[host]["location"], "stowed_in_device_code": None, "attached_to_device_code": None,
            "_from_host": host}


def deploy_out_step(d: dict) -> dict:
    st = step(f"{d['device_code']}: deploy out of {d['_from_host']}", f"/devices/{d['device_code']}", {"command": "deploy"},
              wait=["device.deployed"], timeout=SHORT_TIMEOUT, critical=True)
    st["wait_device"] = d["device_code"]
    return st


def aboard(d: dict, carriers: set[str]) -> str | None:
    c = d.get("attached_to_device_code") or d.get("stowed_in_device_code")
    return c if c in carriers else None


def type_profile(t: str, bps: dict[str, dict], devices: list[dict]) -> dict:
    """How a device type fits a fleet: {"carrier": attach points it brings, "hold": hold slots it brings,
    "flies": surges itself, "stowable": can ride in a hold}. From a device of that type, else its blueprint,
    else the known sizes."""
    sample = next((d for d in devices if d.get("device_type") == t), None) or {}
    bp = bps.get(t) or {}
    probe = {"device_type": t, "features": sample.get("features") or bp.get("features") or [],
             "attach_capacity": sample.get("attach_capacity") or bp.get("attach_capacity"),
             "stow_capacity": sample.get("stow_capacity") or bp.get("stow_capacity"),
             "available_commands": sample.get("available_commands")}
    if t in CAPACITY or t in HOLD or any(k in t for k in ATTACH_TYPES):
        probe["features"] = list(set(probe["features"]) | {"surge"})   # known carriers surge even if the blueprint says less
    carrier = is_carrier(probe)
    return {"carrier": capacity(probe) if carrier else 0, "hold": hold(probe) if carrier else 0,
            "flies": bool(not carrier and "surge" in probe["features"]), "stowable": stowable(probe)}


def _budget(hold_av: int, att_av: int, stow_need: int, att_only: int) -> dict:
    in_hold = min(hold_av, stow_need)
    att_need = att_only + (stow_need - in_hold)          # what doesn't fit in the holds rides outside
    gap = max(0, att_need - att_av)
    return {"available": hold_av + att_av, "needed": stow_need + att_only, "short": gap,
            "hold": {"available": hold_av, "needed": stow_need, "used": in_hold},
            "attach": {"available": att_av, "needed": att_need},
            "fix": (f"{-(-gap // 9)} surge carrier(s), {-(-gap // 4)} surge platform(s) or {-(-gap // 3)} cargo vessel(s)"
                    if gap else "")}


def attach_points(fleet: dict, devices: list[dict], bps: dict[str, dict], rows: list[dict] | None = None) -> dict:
    """Carrying budget — hold slots and attach points the fleet's carriers offer vs what its riders need, now (members)
    and at full loadout (each type at max(want, have)). Riders are members that aren't carriers and can't surge.
    Stowable riders go in holds first; the rest (and hold overflow) need attach points."""
    rows = rows if rows is not None else roster(fleet, devices)["rows"]
    ms = members(fleet, devices)
    cars = [d for d in ms if is_carrier(d)]
    riders = [d for d in ms if not is_carrier(d) and not flies_itself(d)]
    codes = {c["device_code"] for c in cars}
    now = _budget(sum(hold(c) for c in cars), sum(capacity(c) for c in cars),
                  sum(1 for d in riders if stowable(d)), sum(1 for d in riders if not stowable(d)))
    now["attached"] = sum(1 for d in ms if d.get("attached_to_device_code") in codes)
    now["stowed"] = sum(1 for d in ms if d.get("stowed_in_device_code") in codes)
    h = a = sn = an = 0
    for r in rows:
        prof = type_profile(r["type"], bps, devices)
        n = max(int(r.get("want") or 0), int(r.get("have") or 0))
        r["profile"] = prof
        if prof["carrier"] or prof["hold"]:
            h += prof["hold"] * n
            a += prof["carrier"] * n
        elif not prof["flies"]:
            if prof["stowable"]:
                sn += n
            else:
                an += n
    # carriers: the loadout or the members bring seats at all; without any, the card shows no seat counts
    return {"now": now, "plan": _budget(h, a, sn, an), "carriers": bool(cars or h or a)}


def kind(d: dict) -> str:
    t = d.get("device_type") or ""
    if "controller" in t:
        for k in ("mining", "survey", "transport", "trade"):
            if k in t:
                return f"{k}_controller"
    return t


def roster(fleet: dict, devices: list[dict]) -> dict:
    """What the fleet has vs its loadout, where everything is, and what's riding where."""
    ms = members(fleet, devices)
    by_type: dict[str, list[dict]] = {}
    for d in ms:
        by_type.setdefault(d.get("device_type") or "device", []).append(d)
    rows = []
    for t in sorted(set(by_type) | set(fleet.get("wants") or {})):
        want = int((fleet.get("wants") or {}).get(t) or 0)
        have = by_type.get(t, [])
        rows.append({"type": t, "want": want, "have": len(have), "short": max(0, want - len(have)),
                     "codes": [d["device_code"] for d in have]})
    carriers = [d for d in ms if is_carrier(d)]
    riding = {d["device_code"]: d.get("attached_to_device_code") or d.get("stowed_in_device_code") for d in ms
              if d.get("attached_to_device_code") or d.get("stowed_in_device_code")}
    stars = sorted({star_of(d.get("location")) for d in ms if d.get("location")} |
                   {star_of(next((c.get("location") for c in ms if c["device_code"] == v), "")) for v in riding.values()} - {""})
    return {"members": ms, "rows": rows, "carriers": carriers, "riding": riding, "stars": stars,
            "capacity": sum(capacity(c) for c in carriers), "hold": sum(hold(c) for c in carriers),
            "passengers": [d for d in ms if not is_carrier(d) and not flies_itself(d)],
            "unlisted": {d["device_code"] for d in ms if d.get("unlisted")},
            "missing": {d["device_code"] for d in ms if d.get("unlisted")
                        and not str(d.get("status") or "").lower().startswith(("travel", "cruis", "surg", "moving"))},
            "loose": [d for d in ms if not is_carrier(d) and not flies_itself(d)
                      and not aboard(d, {c["device_code"] for c in carriers})]}


def left_behind(fleet: dict, devices: list[dict], star: str) -> list[dict]:
    """The fleet's carriers with members aboard that stand outside `star` (not on their way anywhere): the trip there
    didn't take them (live 2026-10-21: Surveyor 2's vessel sat in XANTETHUS with the whole crew aboard for two days
    while the mission, bound for HYRDALEL, stalled in its work phase)."""
    r = roster(fleet, devices)
    loaded = set(r["riding"].values())
    return [c for c in r["carriers"] if c["device_code"] in loaded and c.get("location") and star
            and star_of(c["location"]) != star_of(star) and not str(c.get("status") or "").lower().startswith(MOVING)]


RELOCATE_PHASES = ["assemble", "gather", "travel", "deploy"]
# a recall (Recall now / Recall after task, any role): bring everyone aboard, fly to the station (else the nearest
# receiving point) and unload there (owner 2026-11-01)
HOMING_PHASES = ["recall", "return", "unload"]
# roles run by their own pass (logistics service, prospecting, rock chasing, trade posts, terraforming): no missions
NO_MISSION_ROLES = frozenset(r for r, seq in PHASES.items() if not seq)
# roles with no missions of their own: a recall holds them (their pass gives them no new work) until Resume
HOLD_ROLES = ("logistics", "prospector", "rock_chaser", "bootstrap", "trade_post", "terraformer")


RETRY_FIRST_MIN = 15   # a stalled mission retries by itself after this, doubling each time (owner 2026-10-22)
RETRY_MAX_MIN = 360    # at most this long between tries
RETRY_TRIES = 8        # then it waits for Retry (15 min … 6 h: about a day of tries)


def rewind(fleet: dict, m: dict) -> None:
    """Back to running, set up to re-run the phase that stalled (Retry, the comms-range resume, the auto retry)."""
    m["status"] = "running"
    m.pop("job", None)   # the stalled job: left in place, the next pass saw it failed and stalled again at once
    if m.get("end_here"):
        m.pop("end_started", None)   # re-run the recall & board
        return
    ph = HOMING_PHASES if m.get("homing") else PHASES[fleet["role"]]
    cur = m.get("phase")
    m["phase"] = ph[ph.index(cur) - 1] if cur in ph and ph.index(cur) > 0 else None
    if m["phase"] == "watch":
        m["recall_now"] = True   # re-run the recall itself, not the wait before it (seen live 2026-10-11: Surveyors)


def plan_retry(m: dict, now) -> str | None:
    """A mission just stalled: when it tries again by itself (ISO time), or None once its tries are used up.
    The same stall (phase and target) backs off; a stall somewhere else starts over."""
    from datetime import timedelta
    spot = [m.get("idx", 0), m.get("phase")]
    r = m.get("auto_retry") or {}
    n = int(r.get("n") or 0) if r.get("spot") == spot else 0
    if n >= RETRY_TRIES:
        m["auto_retry"] = {"spot": spot, "n": n, "at": None}
        return None
    at = (now + timedelta(minutes=min(RETRY_MAX_MIN, RETRY_FIRST_MIN * 2 ** n))).isoformat(timespec="seconds")
    m["auto_retry"] = {"spot": spot, "n": n, "at": at}
    return at


def next_phase(role: str, m: dict) -> str | None:
    """The phase after m["phase"] (mutates m["idx"] when an explore fleet moves on to its next target)."""
    cur = m.get("phase")
    if cur == "board":   # stragglers boarded before a later leg (automations.run_fleets): that leg comes next
        return m.pop("board_next", None) or "travel"
    if m.get("homing"):   # a recall: board, fly to the station / receiving point, unload — then done
        seq = HOMING_PHASES
        i = seq.index(cur) if cur in seq else -1
        return seq[i + 1] if i + 1 < len(seq) else None
    if m.get("relocate"):   # a stationed fleet moving home together: pack up, gather, travel, unload — then done
        seq = RELOCATE_PHASES
        i = seq.index(cur) if cur in seq else -1
        return seq[i + 1] if i + 1 < len(seq) else None
    if role == "explore":
        seq = PHASES["explore"]
        if cur is None:
            return seq[0]
        if cur in seq[:-1]:
            return seq[seq.index(cur) + 1]
        if cur == "recall":
            if m.get("idx", 0) + 1 < len(m.get("targets") or []):
                m["idx"] = m.get("idx", 0) + 1
                return "travel"   # anyone the recall didn't get aboard boards first (run_fleets)
            return "return"
        return {"return": "unload"}.get(cur)
    seq = PHASES.get(role) or []
    if not seq:   # a role that takes no missions (one started before the form refused them, e.g. Chaser_1): it ends
        return None
    if cur is None:
        return seq[0]
    i = seq.index(cur) if cur in seq else len(seq)
    return seq[i + 1] if i + 1 < len(seq) else None


def receiving_points(fleets: list[dict], skip: str | None = None) -> set[str]:
    """Systems that receive a fleet home: the hub fleets' homes (materials 'self', set by designate_hubs). Never a
    mining fleet's home (Joe 2026-11-17: a recall picked Miner_1's ASELOLUSP)."""
    return {f["home"] for f in fleets if f.get("home") and f.get("id") != skip and f.get("role") not in ("logistics", "trade_post")
            and f.get("materials") == "self"}


NOT_HUB_ROLES = ("logistics", "trade_post", "explore", "prospector", "rock_chaser", "terraformer")


def is_hub(fleet: dict, fleets: list[dict]) -> bool:
    """A hub fleet: stationed at a home with a system hub in its loadout (the printing hubs), or a bootstrap's hub."""
    if not fleet.get("station") or not fleet.get("home") or fleet.get("role") in NOT_HUB_ROLES:
        return False
    if (fleet.get("wants") or {}).get("system_hub", 0) and int(fleet["wants"]["system_hub"] or 0) > 0:
        return True
    return any(((g.get("boot") or {}).get("children") or {}).get("hub") == fleet.get("id") for g in fleets)


def designate_hubs(fleets: list[dict]) -> list[str]:
    """Receiving is automatic (Joe 2026-11-17): hub fleets take materials in ('self'), no other fleet does. A fleet
    set to send to one or supply keeps that. Changes the records in place; returns what changed."""
    out = []
    for f in fleets:
        hub, m = is_hub(f, fleets), f.get("materials") or ""
        if hub and m != "self":
            f["materials"] = "self"
            out.append(f"{f.get('name') or f.get('id')}: a hub fleet, now receiving")
        elif not hub and m == "self":
            f["materials"] = ""
            out.append(f"{f.get('name') or f.get('id')}: not a hub fleet, no longer receiving")
    return out


def where(fleet: dict, devices: list[dict]) -> str | None:
    """The system most of the fleet is in (riders count where their carrier is)."""
    by = {d["device_code"]: d for d in devices}
    n: dict[str, int] = {}
    for d in members(fleet, devices):
        loc = d.get("location") or (by.get(d.get("attached_to_device_code") or d.get("stowed_in_device_code") or "")
                                    or {}).get("location")
        if star_of(loc):
            n[star_of(loc)] = n.get(star_of(loc), 0) + 1
    return max(sorted(n), key=lambda s: n[s]) if n else None


def recall_target(fleet: dict, fleets: list[dict], devices: list[dict], dist) -> tuple[str | None, str]:
    """Where a recall sends the fleet: (star, why). Its station (a stationed fleet's home), else the nearest receiving
    point from where it is, else its home. A fleet that stays within a radius of a star (stay_near, 1.571.0) has that
    star as its station (Joe 2026-11-28: Miner_9 and Miner_10 stay near NIO and are recalled there)."""
    anchor = str((fleet.get("stay_near") or {}).get("star") or "").upper()
    if anchor and (fleet.get("stay_near") or {}).get("ly"):
        return anchor, "its station"
    if fleet.get("station") and fleet.get("home"):
        return fleet["home"], "its station"
    if fleet.get("role") == "terraformer" and fleet.get("home"):
        # its home, where its spares and prints are (Joe 2026-11-17: Terraformer 1's recall picked ASELOLUSP, Delta
        # Miner 2's station and the nearest receiving point to ADHARA, where it has nothing)
        return fleet["home"], "its home"
    here = where(fleet, devices) or fleet.get("home")
    pts = receiving_points(fleets, fleet.get("id"))
    if here and pts:
        best = min(sorted(pts), key=lambda s: dist(here, s))
        if dist(here, best) < 1e9:
            return best, "the nearest receiving point"
    return fleet.get("home"), "its home (no receiving point in reach)"


def held(fleet: dict) -> bool:
    """A recalled fleet of a role without missions: its own pass gives it no work (waiting for its task, flying back, or
    parked until Resume)."""
    return bool(fleet.get("recall_hold"))


def destination(star: str, stars: dict) -> str:
    return (stars.get(star) or {}).get("entry_point") or star


def _wait_arrive(code: str, dest: str, match: str | None = None, timeout: int | None = None) -> dict:
    st = step(f"wait for {code} at {dest}", "", None, method="WAIT", wait=["travel.arrived"],
              match={"destination": match or dest}, timeout=max(STEP_TIMEOUT, timeout or 0))
    st["wait_device"] = code
    return st


MOVING = ("moving", "travel", "cruis", "surg", "recalling", "returning")


def in_flight(d: dict) -> dict | None:
    """The trip a device is on right now ({"destination", "seconds_left"}), or None. The game refuses any new order
    while a device is in motion ("Device is already in motion") — seen live 2026-10-06: a survey controller's
    `survey_system` with recall on had already sent its drones back to the vessel when the fleet's recall ordered
    them there too, and the mission stalled."""
    st = str(d.get("status") or "").lower()
    tr = d.get("travel") or {}
    if not st.startswith(MOVING) or not (tr.get("final_destination") or tr.get("destination")):
        return None
    from datetime import datetime, timedelta, timezone
    left = int(tr.get("eta_seconds") or 0)
    try:
        at = datetime.fromisoformat(str(tr.get("final_arrives_at") or tr.get("arrives_at")))
        left = max(left, int((at - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError):
        pass
    ends = (datetime.now(timezone.utc) + timedelta(seconds=max(0, left))).isoformat(timespec="seconds")
    return {"destination": tr.get("final_destination") or tr.get("destination"), "seconds_left": max(0, left), "ends": ends}


# --- in-system distances: a cruise-only device never makes a long trip just to board -----------------------------
# Cruising across a system is slow (seen live 2026-10-06: survey drones took 2 h 20 min to cruise 1395 AU out to the Oort
# cloud to board their vessel). A surge-capable carrier fetches them instead.
MAX_CRUISE_AU = 30.0
GUESS_AU = {"OORT": 2000.0, "KUIPER": 40.0, "BELT": 3.0}   # when the system hasn't been scanned
INNER_AU = 5.0                                              # a body we know nothing about: somewhere in the inner system


def system_radii(scan: dict | None) -> dict[str, float]:
    """Distance from the star (AU) of each place a system scan names: planets, belts (mid-radius), Kuiper, Oort, and
    system objects (STAR-OBJ-n: stations, megastructures) that carry an orbital distance."""
    out: dict[str, float] = {}
    if not isinstance(scan, dict):
        return out
    for p in scan.get("planets") or []:
        if p.get("designation") and p.get("orbital_distance_au") is not None:
            out[p["designation"]] = float(p["orbital_distance_au"])
    for b in (scan.get("asteroid_belt") or {}).get("belts") or []:
        lo_, hi = b.get("inner_radius_au"), b.get("outer_radius_au")
        if b.get("designation") and lo_ is not None and hi is not None:
            out[b["designation"]] = (float(lo_) + float(hi)) / 2
    for k in ("kuiper", "oort"):
        o = (scan.get("outer_system") or {}).get(k) or {}
        if o.get("designation") and o.get("distance_au") is not None:
            out[o["designation"]] = float(o["distance_au"])
    for o in scan.get("system_objects") or []:
        r = place_radius(o)
        if isinstance(o, dict) and o.get("location") and r is not None:
            out[str(o["location"]).upper()] = r
    return out


def place_radius(detail: dict | None) -> float | None:
    """A location's (or system object's) distance from its star, from its own detail: `orbital_distance_au`, at the top
    or under `megastructure` (live 2026-11-26: LAOWAOI-OBJ-2, a frontier assembly at 3781.59 AU)."""
    if not isinstance(detail, dict):
        return None
    for d in (detail, detail.get("megastructure")):
        if isinstance(d, dict) and isinstance(d.get("orbital_distance_au"), (int, float)):
            return float(d["orbital_distance_au"])
    return None


def radius_au(loc: str | None, radii: dict[str, float] | None = None) -> float | None:
    """How far from its star a location is: from the scan, else its body's (moons, L-points, salvage), else a guess
    from the code (…-OORT, …-KUIPER, …-BELT-n), else None."""
    if not loc:
        return None
    radii = radii or {}
    if loc in radii:
        return radii[loc]
    parts = loc.split("-")
    if len(parts) == 1:
        return 0.0
    for n in range(len(parts) - 1, 1, -1):
        if "-".join(parts[:n]) in radii:
            return radii["-".join(parts[:n])]
    return GUESS_AU.get(parts[1])


def cruise_au(a: str | None, b: str | None, radii: dict[str, float] | None = None) -> float:
    """Roughly how far a cruise from a to b is (the radial gap; positions on the orbits aren't known)."""
    if not a or not b or a == b:
        return 0.0
    if star_of(a) != star_of(b):
        return float("inf")
    ra, rb = radius_au(a, radii), radius_au(b, radii)
    if ra is None and rb is None:
        return 0.0
    return abs((INNER_AU if ra is None else ra) - (INNER_AU if rb is None else rb))


def far_apart(a: str | None, b: str | None, radii: dict[str, float] | None = None, limit: float | None = None) -> bool:
    return cruise_au(a, b, radii) > (MAX_CRUISE_AU if limit is None else limit)


def pickup_tour(carrier: str, start: str | None, stops: dict[str, list[tuple[str, str]]],
                radii: dict[str, float] | None = None) -> tuple[list[dict], str | None]:
    """The carrier flies to each pick-up spot (nearest first) and takes its devices aboard there.
    stops: location -> [(device, "stow" | "attach")]. Returns (steps, where the carrier ends up)."""
    steps, cur, stops = [], start, dict(stops)
    while stops:
        loc = min(stops, key=lambda x: (cruise_au(cur, x, radii), x))
        group = stops.pop(loc)
        if loc != cur:
            st = step(f"{carrier} → {loc} (pick up {', '.join(c for c, _ in group)})", f"/devices/{carrier}",
                      {"command": "travel", "destination": loc}, wait=["travel.arrived"], match={"destination": loc},
                      critical=True)
            st["wait_device"] = carrier
            steps.append(st)
            cur = loc
        for code, mode in group:
            steps.append(board_step(carrier, code, mode))
    return steps, cur


def assemble_steps(fleet: dict, devices: list[dict], radii: dict[str, float] | None = None,
                   limit: float | None = None) -> tuple[list[dict], list[str]]:
    """Get every passenger aboard a fleet carrier — stowed in a hold when it can be, else attached. Returns (steps, problems).
    A passenger close to its carrier flies over and boards; one far from it (more than `limit` AU of cruising, e.g. out
    at the Oort cloud while the carrier is inside the system) waits, and the carrier fetches it after the others are aboard."""
    r = roster(fleet, devices)
    carriers = sorted(r["carriers"], key=lambda c: (-(hold(c) + capacity(c)), c["device_code"]))
    if not carriers:
        return [], ["the fleet has no surge carrier (mobile fleet / surge carrier / platform / plate / cargo vessel)"]
    codes = {c["device_code"] for c in carriers}
    free = {c["device_code"]: seats(c, devices) for c in carriers}
    loc = {c["device_code"]: c.get("location") for c in carriers}
    steps, problems, moves, board = [], [], [], []
    arriving: list[tuple[str, dict]] = []   # passengers already flying to their carrier
    landing: list[tuple[str, dict]] = []    # passengers flying somewhere else: they land, then board
    fetch: dict[str, dict[str, list[tuple[str, str]]]] = {}   # carrier -> pick-up spot -> [(device, mode)]
    by = {x.get("device_code"): x for x in devices}
    out_of_host: list[dict] = []            # riding in another fleet's vessel here: deployed out of it first
    # devices that can't stow first, so they get the attach points before stowable ones overflow onto them
    for d in sorted((unhosted(x, codes, by) for x in r["passengers"]), key=lambda d: (stowable(d), d["device_code"])):
        code = d["device_code"]
        if aboard(d, codes):
            continue
        if d.get("_away_in"):
            problems.append(f"{code} is aboard {d['_away_in']} (not this fleet's), which is on its way somewhere — it's left "
                            "out until that vessel lands; bring it back or take it out of the fleet")
            continue
        trip = in_flight(d)
        here = star_of(d.get("location") or (trip or {}).get("destination"))
        mode, c = None, None
        for cand in carriers:
            if star_of(loc[cand["device_code"]]) != here:
                continue
            mode = take_seat(free[cand["device_code"]], d)
            if mode:
                c = cand
                break
        if not c:
            if here and not any(star_of(loc[x]) == here for x in loc):
                continue  # in a system with no fleet carrier: the gather phase picks it up
            # name what fills the holds besides the fleet (live 2026-10-25: Surveyor 2's vessel at FALQUORYX held a
            # fleetless FTL slingshot, so its 8th survey drone never fit and the fleet waited 41 h)
            mine = {x["device_code"] for x in r["members"]}
            extra = [f"{s.get('device_code')} {s.get('device_type')}" for cand in carriers
                     if star_of(loc[cand["device_code"]]) == here for s in cand.get("stowed_devices") or []
                     if s.get("device_code") not in mine and s.get("device_type") not in ("replicant_matrix", *CRADLE_TYPES)]
            problems.append(f"{code} ({d.get('device_type')}) is in {here or 'transit'} with no "
                            + ("hold or attach" if stowable(d) else "attach") + " room on a fleet carrier there"
                            + (f" (the hold also carries {', '.join(extra)}, not in the fleet: unload it)" if extra else ""))
            continue
        spot = (trip or {}).get("destination") or d.get("location")
        if trip and trip["destination"] == loc[c["device_code"]]:
            arriving.append((code, trip))   # already on its way to the carrier: just wait for it
        elif spot and far_apart(spot, loc[c["device_code"]], radii, limit):
            if trip:
                landing.append((code, trip))
            fetch.setdefault(c["device_code"], {}).setdefault(spot, []).append((code, mode))
            continue                        # the carrier comes for it
        elif d.get("location") != loc[c["device_code"]] or trip:
            if "travel" not in (d.get("available_commands") or ["travel"]):
                problems.append(f"{code} can't travel to {loc[c['device_code']]} to board")
                continue
            if trip:   # in flight somewhere else: it can't be redirected, so it lands first
                landing.append((code, trip))
            moves.append((code, loc[c["device_code"]]))
        board.append((c["device_code"], code, mode))
        if d.get("_from_host"):
            out_of_host.append(d)
    for code in {x for spots in fetch.values() for ds in spots.values() for x, _ in ds}:
        d = next((x for x in (unhosted(y, codes, by) for y in r["passengers"]) if x["device_code"] == code), {})
        if d.get("_from_host") and d not in out_of_host:
            out_of_host.append(d)
    steps += [deploy_out_step(d) for d in sorted(out_of_host, key=lambda d: d["device_code"])]
    # a relay that was switched on where it waited (its home's L4/L5 point) is switched off before it moves or boards
    boarding = {code for _, code, _ in board} | {x for spots in fetch.values() for ds in spots.values() for x, _ in ds}
    for code in sorted(boarding):
        if str((by.get(code) or {}).get("status") or "").startswith("relaying"):
            steps.append(step(f"{code}: deactivate relay (to board)", f"/devices/{code}", {"command": "deactivate"}))
    for code, trip in landing:
        w = _wait_arrive(code, trip["destination"], timeout=trip["seconds_left"] + 1800)
        w["seq0_from"] = 0   # it may land while earlier steps run: count from the start of the job
        steps.append(w)
    first = len(steps)
    for code, dest in moves:
        steps.append(step(f"{code} → {dest} (board)", f"/devices/{code}", {"command": "travel", "destination": dest}, critical=True))
    for i, (code, dest) in enumerate(moves):
        w = _wait_arrive(code, dest)
        w["seq0_from"] = first + i
        steps.append(w)
    for code, trip in arriving:
        w = _wait_arrive(code, trip["destination"], timeout=trip["seconds_left"] + 1800)
        w["seq0_from"] = 0
        steps.append(w)
    for carrier, code, mode in board:
        steps.append(board_step(carrier, code, mode))
    for carrier in sorted(fetch):   # then each carrier fetches the far ones
        tour, _ = pickup_tour(carrier, loc[carrier], fetch[carrier], radii)
        steps += tour
    if steps:   # nobody boards while a controller still directs them
        stop, _ = stop_controllers(r["members"], release=True)
        for st in steps:
            if isinstance(st.get("seq0_from"), int):
                st["seq0_from"] += len(stop)
        steps = stop + steps
    return steps, problems


def sector_reach(reach: float | None) -> float:
    """The supply range for fills and gathers: the Fleets setting, never more than the sector range (owner 2026-11-02:
    Fill from spares took spares from beyond it; 0, "any", means the sector range too)."""
    from .logistics import SECTOR_RANGE_LY
    try:
        r = float(reach or 0)
    except (TypeError, ValueError):
        r = 0.0
    return min(r, SECTOR_RANGE_LY) if r > 0 else SECTOR_RANGE_LY


def beyond_reach(a: str, b: str, pos: dict, reach: float) -> bool:
    """`b` is too far from `a` to fetch from. Two charted stars: by distance. A charted star and an uncharted one (the
    catalog lacks the Delta sector, ~28,900 ly out) are taken as far apart; two uncharted ones can't be told, so not."""
    if not a or not b or a == b:
        return False
    pa, pb = pos.get(a) or {}, pos.get(b) or {}
    if pa and pb:
        return _dist(a, b, pos) > reach
    return bool(pa) != bool(pb)


def _dist(a: str, b: str, pos: dict) -> float:
    from .wormhole import route_ly   # through a wormhole gate when shorter (2026-12-03)
    return route_ly(a, b, pos)


def gather_plan(fleet: dict, devices: list[dict], stars: dict, busy: set[str], reach: float = 0.0) -> dict:
    """Who the fleet picks up on its way out: its own members stranded in other systems (where it has no
    carrier), plus spare devices that fill gaps in its loadout (nearest first). One carrier — the one with
    the most room — tours those systems, collecting as it goes; the travel phase then flies everyone on.
    Nothing farther than `reach` ly (the loadout supply range) is fetched (seen live 2026-10-11: Surveyors' cargo vessel
    sent from SOLARES across the ~500 ly gap to FALQUORYX for one spare survey drone)."""
    pos = {k: (v or {}).get("position") or {} for k, v in stars.items()}
    r = roster(fleet, devices)
    carriers = r["carriers"]
    if fleet.get("role") == "logistics":
        # a logistics fleet's carriers are always at work: only one out of every job and standing still may tour
        # (live 2026-12-03: DB39148C, mid-run to XANDUNYR, was given a recruiting tour too, then sent off from Delta)
        carriers = [c for c in carriers if c.get("device_code") not in busy and not c.get("location_stale")
                    and not str(c.get("status") or "").startswith(("travel", "surg", "cruis"))]
    if not carriers:
        return {"carrier": None, "recruit": [], "tour": [], "problems": []}
    carrier_stars = {star_of(c.get("location")) for c in carriers}
    load = {c["device_code"]: sum(1 for d in r["passengers"] if d.get("attached_to_device_code") == c["device_code"]
                                  or (star_of(d.get("location")) == star_of(c.get("location")) and not d.get("attached_to_device_code")))
            for c in carriers}
    tourer = max(carriers, key=lambda c: (hold(c) + capacity(c) - load[c["device_code"]], c["device_code"]))
    free = seats(tourer, devices)
    # passengers already in the tourer's system will take seats first (assemble boards them)
    for d in sorted((d for d in r["passengers"] if not d.get("attached_to_device_code") and not d.get("stowed_in_device_code")
                     and star_of(d.get("location")) == star_of(tourer.get("location"))), key=lambda d: (stowable(d), d["device_code"])):
        take_seat(free, d)
    base = star_of(tourer.get("location"))
    picks: list[dict] = []
    problems: list[str] = []
    # 1. stranded members (a self-surging member just flies to the target later) — including any riding in a vessel
    #    that isn't one of the fleet's carriers, counted where that vessel is
    by = {x.get("device_code"): x for x in devices}
    ccodes = {c["device_code"] for c in carriers}
    reach = sector_reach(reach)

    def too_far(star: str) -> bool:
        return beyond_reach(base or fleet.get("home") or "", star, pos, reach)   # a carrier in flight: judged from home

    for d in (unhosted(x, ccodes, by) for x in r["passengers"]):
        here = star_of(d.get("location"))
        if fleet.get("role") == "logistics" and "repair" in (d.get("features") or []):
            # Joe 2026-12-18: repair devices are delivered to where they're needed; the gather had fetched patrolling
            # service bots home to NIO (C08B08C6 took 0876A36E, 3750A26D, 39308F55 off patrol on 12-18)
            continue
        if here and here not in carrier_stars and not d.get("attached_to_device_code"):
            if too_far(here):
                problems.append(f"{d['device_code']} is in {here}, beyond the {reach:g} ly supply range — not fetched")
                continue
            picks.append(d)
    # 2. spares that fill gaps in the loadout
    recruit = []
    short = {row["type"]: row["short"] for row in r["rows"] if row["short"]}
    if short:
        cands = [d for d in devices if "spare" in (d.get("tags") or []) and "component" not in (d.get("tags") or [])
                 and not fleet_of(d) and d["device_code"] not in busy and not d.get("controller_device_code") and d.get("location")
                 and str(d.get("status") or "").startswith(("idle", "stowed")) and short.get(d.get("device_type"), 0) > 0
                 and not too_far(star_of(d.get("location")))]
        cands.sort(key=lambda d: (_dist(base, star_of(d.get("location")), pos), d["device_code"]))
        for d in cands:
            t = d.get("device_type")
            if short.get(t, 0) <= 0:
                continue
            short[t] -= 1
            recruit.append(d)
            if not flies_itself(d):
                picks.append(d)   # boards the touring carrier (also when it's in a system the fleet already has a carrier in)
    seated, dropped = [], set()
    for d in sorted(picks, key=lambda d: (stowable(d), d["device_code"])):   # attach-only devices claim attach points first
        mode = take_seat(free, d)
        if mode:
            seated.append({**d, "_board": mode})
        else:
            dropped.add(d["device_code"])
            problems.append(f"no room on {tourer['device_code']} for {d['device_code']} in {star_of(d.get('location'))}")
    recruit = [d for d in recruit if d["device_code"] not in dropped]
    picks = sorted(seated, key=lambda d: d["device_code"])
    # visit the systems nearest-first from the tourer's system
    by_star: dict[str, list[dict]] = {}
    for d in picks:
        by_star.setdefault(star_of(d.get("location")), []).append(d)
    tour, cur = [], base
    while by_star:
        nxt = min(by_star, key=lambda s: (_dist(cur, s, pos), s))
        tour.append((nxt, by_star.pop(nxt)))
        cur = nxt
    return {"carrier": tourer["device_code"], "carrier_loc": tourer.get("location"), "recruit": recruit, "tour": tour,
            "problems": problems}


def gather_steps(fleet: dict, plan: dict, stars: dict, radii: dict[str, float] | None = None,
                 limit: float | None = None) -> list[dict]:
    tag = fleet_tag(fleet["id"])
    steps = []
    for d in plan["recruit"]:  # spares join the fleet: fleet tag in, spare/home/to out
        rem = [t for t in d.get("tags") or [] if (t in ("spare", "component") or t.startswith(("home:", "to:", "prio:")))
               and t != tag]
        steps.append(step(f"{d['device_code']} ({d.get('device_type')}) joins {fleet['name']}", f"/devices/{d['device_code']}",
                          {"configuration": {"add_tags": [tag], **({"remove_tags": rem} if rem else {})}}, method="PATCH"))
    carrier, here_loc = plan["carrier"], plan.get("carrier_loc")
    for star, ds in plan["tour"]:
        if here_loc and star == star_of(here_loc):
            dest = here_loc  # already here: just board
        else:
            dest = destination(star, stars)
            st = step(f"{carrier} → {dest} (pick up {len(ds)})", f"/devices/{carrier}", {"command": "travel", "destination": dest},
                      wait=["travel.arrived"], match={"destination": star}, critical=True)
            st["wait_device"] = carrier
            steps.append(st)
            here_loc = dest
        steps += [deploy_out_step(d) for d in ds if d.get("_from_host")]   # out of the vessel they ride in, first
        first = len(steps)
        far = [d for d in ds if far_apart(d.get("location"), dest, radii, limit)]   # the carrier fetches these
        near = [d for d in ds if d not in far]
        movers = [d for d in near if d.get("location") != dest]
        for d in movers:
            steps.append(step(f"{d['device_code']} → {dest} (board {carrier})", f"/devices/{d['device_code']}",
                              {"command": "travel", "destination": dest}, critical=True))
        for i, d in enumerate(movers):
            w = _wait_arrive(d["device_code"], dest)
            w["seq0_from"] = first + i
            steps.append(w)
        for d in near:
            steps.append(board_step(carrier, d["device_code"], d.get("_board") or "attach"))
        if far:
            stops: dict[str, list[tuple[str, str]]] = {}
            for d in far:
                stops.setdefault(d["location"], []).append((d["device_code"], d.get("_board") or "attach"))
            tour, here_loc = pickup_tour(carrier, dest, stops, radii)
            steps += tour
    return steps


def fill_plan(fleet: dict, devices: list[dict], stars: dict, busy: set[str], radii: dict[str, float] | None = None,
              limit: float | None = None, reach: float = 0.0) -> tuple[list[dict], list[dict], list[str]]:
    """Between missions: fill the fleet's gaps from spares. (steps, recruits, notes)
    With a carrier, it's the mission's gather tour (nearest spares first), then the carrier flies back to where it
    started. Without one, only spares that can fly themselves, or are already where the fleet is, can join."""
    r = roster(fleet, devices)
    plan = gather_plan(fleet, devices, stars, busy, reach)
    if plan["carrier"]:
        recruits = plan["recruit"]
        steps = gather_steps(fleet, plan, stars, radii, limit) if recruits else []
        if recruits and plan["tour"] and star_of(plan["tour"][-1][0]) != star_of(plan["carrier_loc"]):
            back = plan["carrier_loc"]
            st = step(f"{plan['carrier']} → {back} (back with the recruits)", f"/devices/{plan['carrier']}",
                      {"command": "travel", "destination": back}, wait=["travel.arrived"], match={"destination": star_of(back)})
            st["wait_device"] = plan["carrier"]
            steps.append(st)
        base = plan["carrier_loc"]
        notes = plan["problems"]
    else:
        here = r["stars"][0] if r["stars"] else fleet.get("home") or ""
        base = destination(here, stars)
        short = {row["type"]: row["short"] for row in r["rows"] if row["short"]}
        recruits = []
        reach = sector_reach(reach)
        pos = {k: (v or {}).get("position") or {} for k, v in stars.items()}
        far = 0
        for d in sorted(devices, key=lambda d: (_dist(here, star_of(d.get("location")), pos), d["device_code"])):
            t = d.get("device_type")
            if (short.get(t, 0) > 0 and "spare" in (d.get("tags") or []) and "component" not in (d.get("tags") or [])
                    and not fleet_of(d) and d["device_code"] not in busy
                    and not d.get("controller_device_code") and str(d.get("status") or "").startswith(("idle", "stowed"))
                    and (star_of(d.get("location")) == here or flies_itself(d))):
                if beyond_reach(here, star_of(d.get("location")), pos, reach):
                    far += 1
                    continue
                short[t] -= 1
                recruits.append(d)
        steps = gather_steps(fleet, {"recruit": recruits, "carrier": None, "tour": []}, stars) if recruits else []
        notes = ["no carrier in the fleet: only spares that surge themselves or are already here can join"] if short and any(short.values()) else []
        if far and any(short.values()):
            notes.append(f"{far} spare(s) beyond the {reach:g} ly supply range left where they are")
    # recruits that fly themselves come to where the fleet is
    for d in recruits:
        if flies_itself(d) and star_of(d.get("location")) != star_of(base):
            st = step(f"{d['device_code']} → {base} (joins {fleet['name']})", f"/devices/{d['device_code']}",
                      {"command": "travel", "destination": base}, wait=["travel.arrived"], match={"destination": star_of(base)})
            st["wait_device"] = d["device_code"]
            steps.append(st)
    return steps, recruits, notes


def travel_steps(fleet: dict, devices: list[dict], star: str, stars: dict) -> list[dict]:
    """Carriers (with whatever is attached) and self-surging members fly to `star`."""
    r = roster(fleet, devices)
    dest = destination(star, stars)
    movers = [d for d in r["members"] if (is_carrier(d) or flies_itself(d))
              and not d.get("attached_to_device_code") and not d.get("stowed_in_device_code")]
    # the vessel carrying a replicant goes last: without a relay, the others are only in control range while the
    # replicant is still there to command them
    movers.sort(key=lambda d: bool(d.get("hosting_replicant")))
    steps = [step(f"{d['device_code']} → {dest}", f"/devices/{d['device_code']}", {"command": "travel", "destination": dest}, critical=True)
             for d in movers if star_of(d.get("location")) != star]
    n = len(steps)
    for i, d in enumerate([d for d in movers if star_of(d.get("location")) != star]):
        w = _wait_arrive(d["device_code"], dest, star)
        w["seq0_from"] = i
        steps.append(w)
    return steps if n else []


OUTER = ("KUIPER", "OORT")


def deploy_spot(geo: dict) -> str | None:
    """Where a carrier unloads in a system: a Lagrange point, else a planet — never the Kuiper belt or Oort cloud.
    Seen live (2026-10-06): the Surveyors' carrier arrived at LORQELYR-KUIPER (the entry point) and unloaded there."""
    lp = [x for x in geo.get("lagrange") or [] if not any(o in x for o in OUTER)]
    return (lp or geo.get("inner") or [None])[0]


def loaded_outer(fleet: dict, devices: list[dict]) -> bool:
    """A fleet carrier at the Kuiper belt or Oort cloud with fleet members still aboard."""
    r = roster(fleet, devices)
    out = {c["device_code"] for c in r["carriers"] if any(o in (c.get("location") or "") for o in OUTER)}
    return any(aboard(d, out) for d in r["members"] if d.get("device_type") not in ("ftl_relay", "ftl_beacon"))


def unload_steps(fleet: dict, devices: list[dict], spot: str | None = None,
                 no_ward: set[str] | frozenset = frozenset()) -> list[dict]:
    """Deploy / detach every passenger. `spot`: carriers in the outer system fly there first. `no_ward`: systems where
    a ward can't be switched on (a hub or space station there, wards.no_ward): a ward is only set down there."""
    r = roster(fleet, devices)
    carriers = {c["device_code"] for c in r["carriers"]}
    out = []
    if spot:
        loaded = {d.get("attached_to_device_code") or d.get("stowed_in_device_code") for d in r["members"]} & carriers
        movers = [c for c in r["carriers"] if c["device_code"] in loaded and c.get("location") != spot
                  and any(o in (c.get("location") or "") for o in OUTER)]
        for c in movers:
            out.append(step(f"{c['device_code']} → {spot} (to unload inside the system)", f"/devices/{c['device_code']}",
                            {"command": "travel", "destination": spot}, critical=True))
        for i, c in enumerate(movers):
            w = _wait_arrive(c["device_code"], spot)
            w["seq0_from"] = i
            out.append(w)
    for d in r["members"]:
        if d.get("device_type") in ("ftl_relay", "ftl_beacon"):
            continue   # relays and beacons stay aboard: ask for one on the Systems page (ward_orders.py)
        c = d.get("attached_to_device_code")
        if c in carriers:
            out.append(step(f"{c}: detach {d['device_code']}", f"/devices/{c}", {"command": "detach", "device": d["device_code"]}))
        elif d.get("stowed_in_device_code") in carriers:
            st = step(f"deploy {d['device_code']} from {d['stowed_in_device_code']}", f"/devices/{d['device_code']}",
                      {"command": "deploy"}, wait=["device.deployed"], timeout=SHORT_TIMEOUT)
            st["wait_device"] = d["device_code"]
            out.append(st)
        else:
            continue
        if d.get("device_type") == "system_ward" and star_of(spot or d.get("location") or fleet.get("home")) not in no_ward:
            # the fleet's ward guards the system it's working: other players can't mine here while it's active
            out.append(step(f"{d['device_code']}: activate ward", f"/devices/{d['device_code']}", {"command": "activate"}))
    return out


def belts_in(scan: dict | None) -> list[dict]:
    return [b for b in ((scan or {}).get("asteroid_belt") or {}).get("belts") or [] if isinstance(b, dict) and b.get("designation")]


def richest_belt(star: str, scan: dict | None) -> str | None:
    """The system's richest belt, or None when it has none (KELMONENT, seen live 2026-10-06: the code we used to make up,
    KELMONENT-1-BELT-1, was refused with "Invalid destination format")."""
    belts = belts_in(scan)
    score = {"rich": 4, "abundant": 3.5, "high": 3, "moderate": 2, "low": 1, "scarce": 0}
    if not belts:
        return None
    best = max(belts, key=lambda b: sum(score.get(v, 0) for v in (b.get("resources") or {}).values()))
    return best["designation"]


def salvage_body(code: str) -> str:
    """KELMONENT-2-SAL-1 → KELMONENT-2: the game wants the body a salvage belongs to."""
    import re
    return re.sub(r"-SAL-\d+$", "", code or "")


def mining_work_steps(fleet: dict, devices: list[dict], belt: str | None, deliver_to: str | None,
                      salvage: dict | None = None) -> tuple[list[dict], list[str]]:
    """Put the fleet to work on `belt` — or, with `salvage` (a system with no belt), on that salvage: the drones fly to
    its body and the mining controller gets `gather_salvage` there (no belt search: there's no belt to search)."""
    r = roster(fleet, devices)
    ms = [d for d in r["members"] if not is_carrier(d)]
    ctrl = {k: next((d for d in ms if kind(d) == k), None) for k in ("mining_controller", "survey_controller", "transport_controller")}
    problems = [] if ctrl["mining_controller"] else ["no AMI mining controller in the fleet"]
    place = salvage_body(salvage["code"]) if salvage else belt
    workers = [d for d in ms if not flies_itself(d)]
    steps = []
    for d in workers:
        if d.get("location") != place:
            steps.append(step(f"{d['device_code']} → {place}", f"/devices/{d['device_code']}", {"command": "travel", "destination": place},
                              critical=True))
    for i, d in enumerate([d for d in workers if d.get("location") != place]):
        w = _wait_arrive(d["device_code"], place)
        w["seq0_from"] = i
        steps.append(w)

    def put_to_work(c: dict | None, drones: list[str], directive: str, config: dict) -> None:
        if not c:
            return
        code = c["device_code"]
        if drones:
            steps.extend(release_from_others(ms, drones, code))
            steps.append(step(f"{code}: adopt {len(drones)}", f"/devices/{code}", {"command": "adopt", "devices": drones}))
        steps.append(step(f"{code}: {directive}" + (f" at {place} ({salvage['code']})" if directive == "gather_salvage" else ""),
                          f"/devices/{code}", {"command": "set_directive", "directive": directive, "configuration": config},
                          critical=True))
        steps.append(step(f"{code}: launch", f"/devices/{code}", {"command": "launch"}))

    def free(t: str, c: dict | None) -> list[str]:
        return [d["device_code"] for d in ms if t in (d.get("device_type") or "") and "controller" not in (d.get("device_type") or "")
                and d.get("controller_device_code") != (c or {}).get("device_code")]
    if salvage:
        put_to_work(ctrl["mining_controller"], free("mining_drone", ctrl["mining_controller"]), "gather_salvage",
                    {"location": place, "recall": False})
    else:
        # belt surveyors go first (about 4x faster, owner 2026-10-24): the survey controller adopts them with its
        # drones (live 2026-10-24); with no controller they search on their own
        from .sites import BELT_SURVEYOR, WORKING
        looms = {d["device_code"] for d in ms if is_survey_drone(d)}
        sc = ctrl["survey_controller"]
        if sc:
            put_to_work(sc, free(BELT_SURVEYOR, sc) + [c for c in free("", sc) if c in looms], "belt_search", {})
        else:
            for d in ms:
                if d.get("device_type") == BELT_SURVEYOR and not str(d.get("status") or "").startswith(WORKING):
                    steps.append(step(f"{d['device_code']}: search {place}", f"/devices/{d['device_code']}", {"command": "search"}))
        put_to_work(ctrl["mining_controller"], free("mining_drone", ctrl["mining_controller"])
                    + free("mining_rig", ctrl["mining_controller"]), "gather_evenly", {})
    if deliver_to and ctrl["transport_controller"]:
        haulers = [d["device_code"] for d in ms if d.get("device_type") in ("cargo_freighter", "transport_drone", "transport_hauler")
                   and d.get("controller_device_code") != ctrl["transport_controller"]["device_code"]]
        put_to_work(ctrl["transport_controller"], haulers, "ferry", {"collect": place, "deliver": deliver_to})
    return steps, problems


def ferry_steps(fleet: dict, devices: list[dict], codes: list[str], spot: str) -> tuple[list[dict], list[str]]:
    """The fleet's own carrier takes `codes` to `spot` (a cruise too long for them, owner 2026-10-21: BELZHORII-KUIPER →
    BELZHORII-1 is ≈190 AU): it picks them up where they are, flies there and lets them off. Returns (steps, left over)."""
    r = roster(fleet, devices)
    carriers = sorted(r["carriers"], key=lambda c: (-(hold(c) + capacity(c)), c["device_code"]))
    by = {d.get("device_code"): d for d in devices}
    free = {c["device_code"]: seats(c, devices) for c in carriers}
    rides: dict[str, list[tuple[str, str]]] = {}                     # carrier -> [(device, mode)]
    stops: dict[str, dict[str, list[tuple[str, str]]]] = {}          # carrier -> pick-up spot -> [(device, mode)]
    left = []
    for code in codes:
        d = by.get(code) or {}
        here = [c for c in carriers if c.get("location") and star_of(c["location"]) == star_of(d.get("location"))]
        here.sort(key=lambda c: (c.get("location") != d.get("location"), -(hold(c) + capacity(c)), c["device_code"]))
        c, mode = None, None
        for cand in here:
            mode = take_seat(free[cand["device_code"]], d)
            if mode:
                c = cand
                break
        if not c:
            left.append(code)
            continue
        rides.setdefault(c["device_code"], []).append((code, mode))
        stops.setdefault(c["device_code"], {}).setdefault(d["location"], []).append((code, mode))
    steps: list[dict] = []
    for car in sorted(stops):
        tour, cur = pickup_tour(car, by[car].get("location"), stops[car])
        steps += tour
        if cur != spot:
            st = step(f"{car} → {spot} (ferry {', '.join(c for c, _ in rides[car])})", f"/devices/{car}",
                      {"command": "travel", "destination": spot}, wait=["travel.arrived"], match={"destination": spot},
                      critical=True)
            st["wait_device"] = car
            steps.append(st)
        steps += let_off_steps(car, [{"code": c, "mode": m} for c, m in rides[car]])
    for st in steps:   # these are the fleet's own devices
        st["desc"] = st["desc"].replace(" (not its fleet's)", "")
    return steps, left


def explore_work_steps(fleet: dict, devices: list[dict], spot: str | None = None, radii: dict[str, float] | None = None,
                       limit: float | None = None) -> tuple[list[dict], list[str]]:
    """`spot`: where the survey controller should work (the belt, or the inner system without one — placement.py);
    the controller and its drones go there first. One that's too far to cruise there (more than `limit` AU) rides
    the fleet's carrier instead."""
    r = roster(fleet, devices)
    ms = [d for d in r["members"] if not is_carrier(d)]
    ctrl = next((d for d in ms if kind(d) == "survey_controller"), None)
    # the controller's own drones are its business; with no controller every drone is the fleet's (an unset controller
    # code once matched the missing controller's and left none: Delta Force, 2026-10-22)
    # belt surveyors first; a survey controller adopts them too (live 2026-10-24)
    drones = [d["device_code"] for d in ms if d.get("device_type") == "belt_surveyor"
              and (not ctrl or d.get("controller_device_code") != ctrl["device_code"])] + \
             [d["device_code"] for d in ms if is_survey_drone(d)
              and (not ctrl or d.get("controller_device_code") != ctrl["device_code"])]
    if not ctrl:
        # no controller: each drone just scans where it is (the system scan already maps the bodies) — from a body or
        # belt: at a Lagrange point the game says "Survey scans require orbiting a planet, moon, belt, or object"
        # (Delta Force, 2026-10-22), so a drone there goes to `spot` first
        from . import placement as pl
        by = {d["device_code"]: d for d in ms}
        go = [c for c in drones if spot and by[c].get("location") != spot
              and (pl.is_lagrange(by[c].get("location") or "") or not pl.ok("ami_survey_controller", by[c].get("location"), {}))]
        steps = [step(f"{c} → {spot}", f"/devices/{c}", {"command": "travel", "destination": spot}) for c in go]
        for i, c in enumerate(go):
            w = _wait_arrive(c, spot)
            w["seq0_from"] = i
            steps.append(w)
        return steps + [step(f"{c}: scan", f"/devices/{c}", {"command": "scan"}) for c in drones], \
            [] if drones else ["no survey controller or drones in the fleet"]
    code = ctrl["device_code"]
    steps = []
    if spot:
        go = [d for d in [ctrl] + [x for x in ms if x["device_code"] in drones] if d.get("location") != spot]
        far = [d["device_code"] for d in go if d.get("location") and not flies_itself(d)
               and far_apart(d["location"], spot, radii, limit)]
        if far:
            ferry, left = ferry_steps(fleet, devices, far, spot)
            if left:
                return [], [f"{', '.join(left)} would cruise too far to {spot} and no fleet carrier there has room "
                            "to take them: bring a carrier, or raise the cruise limit in Fleets › settings"]
            steps += ferry
            go = [d for d in go if d["device_code"] not in far]
        first = len(steps)
        for d in go:
            steps.append(step(f"{d['device_code']} → {spot}", f"/devices/{d['device_code']}",
                              {"command": "travel", "destination": spot}, critical=d is ctrl))
        for i, d in enumerate(go):
            w = _wait_arrive(d["device_code"], spot)
            w["seq0_from"] = first + i
            steps.append(w)
    if drones:
        steps.extend(release_from_others(ms, drones, code))
        steps.append(step(f"{code}: adopt {len(drones)}", f"/devices/{code}", {"command": "adopt", "devices": drones}))
    steps.append(step(f"{code}: survey_system", f"/devices/{code}",
                      {"command": "set_directive", "directive": "survey_system",
                       "configuration": {"planets": "all", "moons": "all", "recall": True}}, critical=True))
    steps.append(step(f"{code}: launch", f"/devices/{code}", {"command": "launch"}))
    return steps, []


def rescan_steps(fleet: dict, devices: list[dict], bodies: list[str], radii: dict[str, float] | None = None,
                 far_au: float | None = None) -> tuple[list[dict], list[str]]:
    """A survey fleet's work in a system with planets to survey again (liferescan.py): its deployed survey drones,
    let go by any controller first, fly to each planet in turn and `scan` it. An AMI survey_system would skip them:
    the game counts them as scanned. No deployed drone: no steps (the ordinary survey runs).
    A planet over `far_au` of cruise from the drones (Fleets › settings, the limit _too_far keeps to) is reached on the
    fleet's own carrier instead (Joe 2026-12-27: Surveyor 9 stalled 20 h at WEAOWEA, the drones' trips to WEAOWEA-1..3
    refused and the scans then sent from WEAOWEA-10-L4): one drone boards, the carrier flies it to each far planet,
    sets it down to scan, takes it back aboard, and flies back. With no carrier there, a far planet is left out."""
    from . import loadouts as lo
    ms = [d for d in members(fleet, devices) if not is_carrier(d)]
    deployed = [d for d in ms if is_survey_drone(d) and kind(d) != "survey_controller"
                and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")
                and not str(d.get("status") or "").startswith("stowed")]
    drones = [d["device_code"] for d in deployed]
    if not drones or not bodies:
        return [], []
    steps = release_from_others(ms, drones, "")
    lifted = {b.upper() for b in bodies}
    for d in deployed:   # a refused trip to a planet left it pinned there for a carrier: this plan goes there itself
        stale = [t for t in d.get("tags") or [] if t == lo.LIFT or (t.startswith("at:") and lo.pinned_at({"tags": [t]}) in lifted)]
        if lo.LIFT in stale:
            steps.append(lo.tag_step(d["device_code"], remove=stale))
    here = {d["device_code"]: d.get("location") for d in deployed}
    near = [b for b in bodies if far_au is None or not any(cruise_au(here[c], b, radii) > far_au for c in drones[:1])]
    far = [b for b in bodies if b not in near]
    for i, b in enumerate(near):
        c = drones[i % len(drones)]
        steps.append(step(f"{c} → {b} (rescan)", f"/devices/{c}", {"command": "travel", "destination": b},
                          wait=["travel.arrived"], match={"destination": b}))
        steps.append(step(f"{c}: scan {b}", f"/devices/{c}", {"command": "scan"},
                          wait=["scan.completed"], match={"scan_target": b}))
    if not far:
        return steps, []
    c = drones[0]
    start = here[c]
    car, mode = None, None
    for k in sorted((d for d in members(fleet, devices) if is_carrier(d) and d.get("location")
                     and star_of(d.get("location")) == star_of(start)), key=lambda d: (d.get("location") != start, d["device_code"])):
        mode = take_seat(dict(seats(k, devices)), next(d for d in deployed if d["device_code"] == c))
        if mode:
            car = k
            break
    if not car:
        return steps, [f"no fleet carrier in {star_of(start)} with a free seat to take a drone to {', '.join(far)} "
                       f"(over {far_au:g} AU of cruise): left out"]
    k = car["device_code"]
    if car.get("location") != start:
        steps.append(step(f"{k} → {start} (to take {c} aboard)", f"/devices/{k}", {"command": "travel", "destination": start},
                          critical=True))
        steps.append(_wait_arrive(k, start))
    steps.append(board_step(k, c, mode))
    for b in far:
        steps.append(step(f"{k} → {b} with {c} (rescan)", f"/devices/{k}", {"command": "travel", "destination": b},
                          critical=True))
        steps.append(_wait_arrive(k, b))
        if mode == "attach":
            steps.append(step(f"{k}: detach {c}", f"/devices/{k}", {"command": "detach", "device": c}))
        else:
            dep = step(f"deploy {c} from {k}", f"/devices/{c}", {"command": "deploy"}, wait=["device.deployed"],
                       timeout=SHORT_TIMEOUT, critical=True)
            dep["wait_device"] = c
            steps.append(dep)
        steps.append(step(f"{c}: scan {b}", f"/devices/{c}", {"command": "scan"},
                          wait=["scan.completed"], match={"scan_target": b}))
        steps.append(board_step(k, c, mode))
    steps.append(step(f"{k} → {start} (back on station)", f"/devices/{k}", {"command": "travel", "destination": start},
                      critical=True))
    steps.append(_wait_arrive(k, start))
    return steps, []


def release_from_others(ms: list[dict], drones: list[str], own: str) -> list[dict]:
    """Steps that let go of `drones` still run by a controller other than `own`, so `own` can adopt them: the game
    won't adopt a device another controller runs (live 2026-11-12: Surveyor 6's 8 survey drones stayed under the old
    survey controller E085567D, made spare at SOLARES, while the fleet's new one coordinated at AELTHORION alone)."""
    by = {d["device_code"]: d for d in ms}
    held: dict[str, list[str]] = {}
    for c in drones:
        cc = (by.get(c) or {}).get("controller_device_code")
        if cc and cc != own:
            held.setdefault(cc, []).append(c)
    return [step(f"{cc}: release {len(cs)} for {own}", f"/devices/{cc}", {"command": "release", "devices": sorted(cs)})
            for cc, cs in sorted(held.items())]


def held_elsewhere(fleet: dict, devices: list[dict], busy: set[str] | frozenset = frozenset()) -> list[dict]:
    """Repair steps for a fleet on station whose drones are run by a controller outside the fleet (a spare, another
    fleet's, or none of ours) while the fleet's own controller of that kind stands in the same system: that
    controller releases them and the fleet's adopts them. Ferries keep theirs."""
    from . import ami_schedule as ams
    ms = members(fleet, devices)
    mine = {d["device_code"] for d in ms}
    by_all = {d.get("device_code"): d for d in devices}
    steps = []
    for c in ms:
        k = ams.kind_of(c.get("device_type"))
        if "controller" not in (c.get("device_type") or "") or k not in ("mining", "survey") or "ferry" in (c.get("tags") or []) or c["device_code"] in busy:
            continue
        codes = [d["device_code"] for d in ms
                 if d.get("controller_device_code") and d["controller_device_code"] not in mine
                 and "ferry" not in ((by_all.get(d["controller_device_code"]) or {}).get("tags") or [])
                 and ams.runs(k, d.get("device_type")) and "controller" not in (d.get("device_type") or "")
                 and star_of(d.get("location")) == star_of(c.get("location")) and ams.standing(d)
                 and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")
                 and d["device_code"] not in busy and d["controller_device_code"] not in busy]
        if codes:
            code = c["device_code"]
            steps += release_from_others(ms, codes, code)
            steps.append(step(f"{code}: adopt {len(codes)} of {fleet.get('name') or fleet['id']}'s own",
                              f"/devices/{code}", {"command": "adopt", "devices": codes}))
    return steps


def stop_controllers(ms: list[dict], release: bool = False) -> tuple[list[dict], set[str]]:
    """Steps that stop the fleet's AMI controllers from directing its drones: clear a directive, withdraw a launched
    controller; with `release`, also let go of the drones each one has adopted (they go idle where they are, so they
    can board — the work phase adopts them again where the fleet goes). Returns (steps, withdrawn controllers)."""
    steps, withdrawn = [], set()
    for d in ms:
        if "controller" not in (d.get("device_type") or ""):
            continue
        code = d["device_code"]
        launched = str(d.get("status") or "").startswith("launched")
        if (d.get("ami_directive") or {}).get("name") and not launched:
            # a launched one is withdrawn below instead: docs (AMI) — withdraw recalls the fleet and pauses the
            # directive, keeping its configuration (activate resumes it)
            steps.append(step(f"{code}: clear directive", f"/devices/{code}", {"command": "clear_directive"}))
        if launched:
            # a launched controller isn't deployed and can't travel ("Device is not deployed", seen live 2026-10-11:
            # Surveyors recall after its survey_system launch): withdraw first, which calls its drones back
            st = step(f"{code}: withdraw (call its drones back)", f"/devices/{code}",
                      {"command": "withdraw"}, wait=["ami.withdrawn"], timeout=1800)
            st["wait_device"] = code
            steps.append(st)
            withdrawn.add(code)
        elif release:
            # live 2026-10-16: Miner 0.5's transport controller kept its drones collecting at the belt after they were
            # sent to board ("Target device is not at the same location"); Miner_3 / Miner_4's survey controller
            # started new scans ("Cannot cruise while scanning")
            drones = sorted(x["device_code"] for x in ms if x.get("controller_device_code") == code)
            if drones:
                steps.append(step(f"{code}: release {len(drones)} drone(s) to board", f"/devices/{code}",
                                  {"command": "release", "devices": drones}))
    return steps, withdrawn


def recall_steps(fleet: dict, devices: list[dict], inventory: dict[str, dict], haul_from: str | None,
                 radii: dict[str, float] | None = None, limit: float | None = None) -> list[dict]:
    """Stop the controllers, (haul) fill freighters, and bring every passenger back to a carrier."""
    r = roster(fleet, devices)
    ms = r["members"]
    steps, withdrawn = stop_controllers(ms)
    if haul_from:
        stock = dict(as_amounts(inventory.get(haul_from) or {}))
        for d in ms:
            if d.get("device_type") == "cargo_freighter" or "cargo_capacity" in d and flies_itself(d):
                free = int(d.get("cargo_capacity") or 0) - int(d.get("cargo_used") or 0)
                take: dict[str, int] = {}
                for res, q in sorted(stock.items(), key=lambda kv: -kv[1]):
                    n = int(min(q, free))
                    if n > 0:
                        take[res], free, stock[res] = n, free - n, q - n
                if take:
                    if d.get("location") != haul_from:
                        steps.append(step(f"{d['device_code']} → {haul_from}", f"/devices/{d['device_code']}",
                                          {"command": "travel", "destination": haul_from}, wait=["travel.arrived"],
                                          match={"destination": haul_from}))
                        steps[-1]["wait_device"] = d["device_code"]
                    steps.append(step(f"{d['device_code']}: load {sum(take.values())}", f"/devices/{d['device_code']}",
                                      {"command": "collect_resources", "resources": take}))
    board, _ = assemble_steps(fleet, devices, radii, limit)
    for st in board:
        code = str(st.get("path") or "").split("/")[2] if str(st.get("path") or "").startswith("/devices/") else ""
        if code in withdrawn and (st.get("body") or {}).get("command") == "travel":
            st["hint"] = {"not deployed": f"{code} is still not deployed after its withdraw: check its status in the game, "
                                          "then launch the recall again"}
    return steps + board


def ownership(fleet: dict, devices: list[dict]) -> dict:
    """Members not owned by the fleet's `owner` replicant: {"move": [devices], "hosts": [devices hosting a replicant,
    left alone]}. A replicant can only command its own devices, so a fleet works best with one owner."""
    owner = fleet.get("owner")
    out: dict[str, list[dict]] = {"move": [], "hosts": []}
    if not owner:
        return out
    for d in members(fleet, devices):
        if not d.get("replicant_code") or d.get("replicant_code") == owner:
            continue
        out["hosts" if d.get("hosting_replicant") else "move"].append(d)
    return out


def owner_steps(fleet: dict, devices: list[dict], skip: set[str] | None = None) -> list[dict]:
    """change_owner for every member that the fleet's owner doesn't own yet (not devices hosting a replicant)."""
    owner = fleet.get("owner")
    return [step(f"{d['device_code']} ({d.get('device_type')}): owner {d.get('replicant_code')} → {owner}",
                 f"/devices/{d['device_code']}", {"command": "change_owner", "target": owner})
            for d in ownership(fleet, devices)["move"] if d["device_code"] not in (skip or set())
            and "change_owner" in (d.get("available_commands") or ["change_owner"])
            # an occupied matrix can't change hands (live 2026-12-02: 24FDD5CC refused every 15 min)
            and not (_occupied_matrix(d))]


def _occupied_matrix(d: dict) -> bool:
    t = str(d.get("device_type") or "")
    return "matrix" in t and "container" not in t and bool(d.get("replicant_code"))


def outside_controllers(fleet: dict, devices: list[dict]) -> list[dict]:
    """Controllers that run members of this fleet but aren't in it themselves (seen live 2026-10-06: the Surveyors'
    survey controller had lost its fleet tag, so the recall left it out and it would have been left behind)."""
    ms = members(fleet, devices)
    mine = {d["device_code"] for d in ms}
    runs = {d.get("controller_device_code") for d in ms if d.get("controller_device_code")}
    return [d for d in devices if d.get("device_code") in runs - mine]


# --- extras: members beyond the loadout, dropped at a hub (owner 2026-10-27) ------------------------------------
CARGO_TYPES = ("ftl_relay", "deep_space_relay_station", "ftl_beacon", "system_ward")   # carried to be dropped or switched on where the fleet works
RESERVED_PREFIXES = ("contract:", "to:", "at:")
BUSY_STATES = ("mining", "searching", "tracking", "scanning", "collecting", "depositing", "printing", "repairing",
               "launched", "coordinating", "terraforming")


def kept_reason(d: dict, devices: list[dict], ignore: set[str] | frozenset = frozenset()) -> str | None:
    """Why a member is never let go as an extra (None: it may be): a replicant's vessel, a matrix or matrix container
    or anything with a matrix inside (project rule since 1.186.2), a reserved device (contract:, to:, at:, an ignored
    tag), one carrying others, the ferry's, or the fleet's relays, beacons and wards (cargo it drops where it works)."""
    from .logistics import holds_replicant
    tags = set(d.get("tags") or [])
    code = d.get("device_code")
    if holds_replicant(d, devices):
        return "holds a replicant or matrix"
    if ignore & tags or any(t.startswith(RESERVED_PREFIXES) for t in tags):
        return "reserved"
    if {"ferry", "taxi"} & tags or d.get("taxi_mode") == "taxi":
        return "the ferry's"
    if (d.get("device_type") or "") in CARGO_TYPES:
        return "fleet cargo"
    if code and any(code in (x.get("stowed_in_device_code"), x.get("attached_to_device_code")) for x in devices):
        return "carries other devices"
    return None


def extras(fleet: dict, devices: list[dict], ignore: set[str] | frozenset = frozenset(),
           prefer: set[str] | frozenset = frozenset()) -> list[dict]:
    """Members beyond the loadout (station_wants: its counts, 0 for the types its template sets to 0; a type left
    blank is "don't care" and never extra). The kept ones (kept_reason) still count; of the rest, those in a `prefer`
    star (where they can be dropped now) go first, then the most worn."""
    wants = station_wants(fleet)
    if not wants:
        return []
    by = {d.get("device_code"): d for d in devices}
    out = []
    for t, want in sorted(wants.items()):
        have = [d for d in members(fleet, devices) if (d.get("device_type") or "") == t]
        over = len(have) - int(want or 0)
        if over <= 0:
            continue
        free = [d for d in have if not kept_reason(d, devices, ignore)]
        free.sort(key=lambda d: (where_star(d, by) not in prefer, float(d.get("operational_capacity") or 100),
                                 d["device_code"]))
        out += free[:over]
    return out


def drop_steps(fleet: dict, ds: list[dict], devices: list[dict] | None = None) -> list[dict]:
    """Let extras go where they are: out of the carrier, released by a controller, then out of the fleet as spares
    (the loadout pass gathers spares at the depot and sends them to whoever is short). A controller let go first
    releases the devices it runs, so a spare controller never keeps the fleet's drones."""
    tag, steps = fleet_tag(fleet["id"]), []
    for d in ds:
        code = d["device_code"]
        runs_ = sorted(x["device_code"] for x in devices or [] if x.get("controller_device_code") == code)
        if runs_:
            steps.append(step(f"{code}: release {len(runs_)} before leaving", f"/devices/{code}",
                              {"command": "release", "devices": runs_}))
        if d.get("controller_device_code"):
            steps.append(step(f"{d['controller_device_code']}: release {code}", f"/devices/{d['controller_device_code']}",
                              {"command": "release", "devices": [code]}))
        if d.get("attached_to_device_code"):
            c = d["attached_to_device_code"]
            steps.append(step(f"{c}: detach {code}", f"/devices/{c}", {"command": "detach", "device": code}))
        elif d.get("stowed_in_device_code"):
            st = step(f"deploy {code} from {d['stowed_in_device_code']}", f"/devices/{code}", {"command": "deploy"},
                      wait=["device.deployed"], timeout=SHORT_TIMEOUT)
            st["wait_device"] = code
            steps.append(st)
        steps.append(step(f"{code} ({d.get('device_type')}) leaves {fleet.get('name') or fleet['id']} as a spare",
                          f"/devices/{code}", {"configuration": {"add_tags": ["spare"], "remove_tags": [tag]}},
                          method="PATCH"))
    return steps


WORK_DONE_STATES = ("exhausted", "depleted", "complete", "done", "idle:no_sources")   # a mining controller's _eval_state


IDLE_SURVEY_MINUTES = 3   # drones without a controller: idle this long (no scan, no trip, no job) before the survey's done
FRESH_LIST_S = 180        # a watch trusts the survey controller's directive only once the device list was re-read (every 2 min)


def watch_done(fleet: dict, mission: dict, devices: list[dict], now_iso: str,
               busy: set[str] | None = None) -> tuple[bool, str, dict]:
    """(done?, why, updates to mission). Mining: nothing left (belt exhausted or salvage used up; no controller: no
    drone mining) and no site being searched, for N minutes.
    Explore: the survey controller reports no_targets; without one, the drones have been idle — not scanning, not
    traveling and not in a job (auto-survey drives them body by body) — for a few minutes."""
    r = roster(fleet, devices)
    ms = r["members"]
    role = fleet.get("role")
    if role == "explore":
        ctrl = next((d for d in ms if kind(d) == "survey_controller"), None)
        st = str(((ctrl or {}).get("ami_directive") or {}).get("_eval_state") or "")
        if ctrl and str(ctrl.get("ami_directive_status") or ctrl.get("status") or "") == "paused" and not any(
                str(d.get("status") or "").startswith(("scanning", "searching", "travel", "cruis")) for d in ms):
            # the game paused it (the Season 4 time skip paused AMI directives): nothing is surveying (live 2026-11-10:
            # Surveyor 1 watched a paused survey_system at MUSPELION for 18 hours)
            return True, "survey controller paused by the game", {}
        if not ctrl:
            # seen live 2026-10-08 (DABAH): between one moon's scan and the trip to the next the drone looked idle for a
            # moment, the survey was called done and the recall then failed ("Cannot cruise while scanning")
            working = [d for d in ms if str(d.get("status") or "").startswith(("scanning", "searching", "travel", "cruis"))
                       or d.get("device_code") in (busy or set())]
            if working:
                return False, "drones still surveying", {"idle_since": None}
            since = mission.get("idle_since") or now_iso
            from datetime import datetime
            try:
                mins = (datetime.fromisoformat(now_iso) - datetime.fromisoformat(since)).total_seconds() / 60
            except ValueError:
                mins = 0
            if mins < IDLE_SURVEY_MINUTES:
                return False, f"drones idle for {mins:.0f} min — making sure they're finished", {"idle_since": since}
            return True, "drones finished", {"idle_since": since}
        from datetime import datetime
        try:
            age = (datetime.fromisoformat(now_iso) - datetime.fromisoformat(mission.get("phase_at") or "")).total_seconds()
        except (TypeError, ValueError):
            age = FRESH_LIST_S
        if mission.get("phase") == "watch" and age < FRESH_LIST_S:
            # the cached list can predate the work phase's set_directive and launch (live 2026-10-28: Surveyor 3's watch
            # saw no directive a minute after launch, recalled the drones mid-survey and the recall failed)
            return False, "waiting for a fresh device list", {}
        if not (ctrl.get("ami_directive") or {}).get("name") and not str(ctrl.get("status") or "").startswith(
                ("surveying", "scanning", "searching", "launched", "coordinating")):
            # its directive is gone (cleared by a recall, or stowed): nothing is surveying (seen live 2026-10-11:
            # Surveyors resumed after a stalled recall and waited here for hours, everyone already aboard)
            return True, "survey controller has no directive", {}
        return st.startswith(("no_targets", "done", "idle")), (st or "surveying"), {}
    ctrl = next((d for d in ms if kind(d) == "mining_controller"), None)
    st = str(((ctrl or {}).get("ami_directive") or {}).get("_eval_state") or "")
    searching = [d for d in ms if str(d.get("status") or "").startswith("searching")]
    mining = [d for d in ms if str(d.get("status") or "").startswith("mining")]
    # nothing left: the belt is exhausted, or (no belt) the salvage is used up — live 2026-10-07: Prospectors at
    # KELMONENT watched for ever on gather_salvage "depleted:complete"; with no controller, no drone mining
    finished = (st.startswith(WORK_DONE_STATES) if ctrl else not mining) and not mining
    if not finished or searching:
        return False, (st.split(":")[0] or ("mining" if mining or not ctrl else "working")) + (
            f", {len(searching)} searching" if searching else ""), {"exhausted_since": None}
    since = mission.get("exhausted_since") or now_iso
    from datetime import datetime
    try:
        mins = (datetime.fromisoformat(now_iso) - datetime.fromisoformat(since)).total_seconds() / 60
    except ValueError:
        mins = 0
    limit = int((mission.get("opts") or {}).get("exhausted_minutes") or 30)
    what = "salvage used up" if st.startswith(("depleted", "complete", "done")) else "exhausted" if ctrl else "no drone mining"
    return mins >= limit, f"{what} for {int(mins)}/{limit} min", {"exhausted_since": since}


def template_wants(phase: dict | None) -> dict[str, int]:
    """A template's (loadout phase's) counts as a fleet loadout: blank ("don't care") and 0 mean none."""
    out = {}
    for t, n in ((phase or {}).get("wants") or {}).items():
        try:
            if t and int(str(n).strip() or 0) > 0:
                out[t] = int(str(n).strip())
        except ValueError:
            pass
    return out


def resolve_template(fleet: dict, cfg: dict) -> dict:
    """A fleet that follows a template takes its loadout from it, so editing the template updates every fleet using it.
    If the template is gone, the fleet keeps the loadout it had. `zero`: the types the template sets to 0 — a stationed
    fleet makes any it has of those spare (blank stays "don't care")."""
    tid = fleet.get("template")
    fleet.setdefault("station", False)
    fleet.setdefault("materials", "")
    if tid:
        ph = next((p for p in cfg.get("phases") or [] if p.get("id") == tid), None)
        if ph:
            fleet["wants"] = template_wants(ph)
            fleet["zero"] = sorted(t for t, n in (ph.get("wants") or {}).items() if t and str(n).strip() == "0")
            fleet["stock"] = dict(ph.get("stock") or {})   # keep in stock (stock.py) follows the template too
            fleet["pick_matrix"] = bool(ph.get("pick_matrix"))   # fetch a spare replicant matrix (matrix_pickup_pass)
    return fleet


# --- stationed fleets: a fleet kept at its loadout in its home system ------------------------------------------
AWAY = ("running", "stalled", "ended", "stopped")   # mission states in which the fleet isn't at its station


def away(fleet: dict) -> bool:
    """On a mission (or one that was ended or stopped where it is): its devices are the mission's, not the home
    system's, until the mission is done or cleared ("Back to station")."""
    return (fleet.get("mission") or {}).get("status") in AWAY


def stationed(fleet: dict) -> bool:
    """Kept at its loadout in its home system by the loadout pass, and its devices there work that system."""
    return bool(fleet.get("station")) and bool(fleet.get("home")) and not away(fleet)


def station_wants(fleet: dict) -> dict[str, int]:
    """The loadout a stationed fleet is kept at: its wants, plus 0 for the types its template sets to 0."""
    out = {t: 0 for t in fleet.get("zero") or []}
    out.update({t: int(n) for t, n in (fleet.get("wants") or {}).items()})
    return out


def worked_systems(fleets: list[dict], devices: list[dict] | None = None) -> set[str]:
    """Systems that are home to a stationed fleet: only that fleet works them, so mining and explore missions
    can't target them (fleets may still pass through or wait there). With `devices` (mining missions): only homes
    where a stationed fleet has miners, in its loadout or among its members, so a hub without miners of its own
    can be mined by a mining fleet (owner 2026-10-24)."""
    homes = [f for f in fleets if f.get("station") and f.get("home")]
    if devices is None:
        return {f["home"] for f in homes}
    return {f["home"] for f in homes if has_miners(f, devices)}


def has_miners(fleet: dict, devices: list[dict]) -> bool:
    """Mining drones in the fleet's loadout or among its members."""
    from .ami_schedule import MINER_TYPES
    return any(station_wants(fleet).get(t, 0) > 0 for t in MINER_TYPES) \
        or any(d.get("device_type") in MINER_TYPES for d in members(fleet, devices))


def materials_target(fleet: dict, fleets: list[dict]) -> dict | None:
    """The fleet this fleet's materials go to: `materials` names another fleet, or is "supply" (the nearest fleet that
    takes materials in, worked out when fleets are saved: `supply_to`), else None."""
    m = fleet.get("materials") or ""
    if m == "supply":
        m = fleet.get("supply_to") or ""
    if not m or m == "self":
        return None
    return next((f for f in fleets if f.get("id") == m and f.get("id") != fleet.get("id")), None)


def resolve_supply(fleets: list[dict], pos: dict[str, dict]) -> None:
    """Each fleet set to supply gets the nearest fleet that takes materials in (by home system) as `supply_to`."""
    import math

    def dist(a: str, b: str) -> float:
        return _dist(a, b, pos)
    dests = destinations(fleets)
    for f in fleets:
        if f.get("materials") != "supply":
            f.pop("supply_to", None)
            continue
        cands = [d for d in dests if d.get("id") != f.get("id")]
        best = min(cands, key=lambda d: (dist(f.get("home") or "", d["home"]), d["home"])) if cands else None
        f["supply_to"] = best["id"] if best else None


def destinations(fleets: list[dict]) -> list[dict]:
    """Fleets that take materials in (`materials: self`)."""
    return [f for f in fleets if f.get("materials") == "self" and f.get("home")]


def _slug(text: str, taken: set[str]) -> str:
    fid = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:20] or "fleet"
    while fid in taken:
        fid += "-2"
    return fid


def migrate(cfg: dict, fleets: list[dict], pos: dict[str, dict] | None = None) -> tuple[dict, list[dict], bool]:
    """One-time move from home fleets to stationed fleets (1.18.0). Each system with a loadout phase becomes a
    stationed fleet homed there, following that phase as its template; the materials roles become fleet settings
    (a destination system's fleet takes materials in, a source system's fleet sends to the nearest destination's).
    Existing mobile fleets keep working as before: not stationed. The devices' `home:` tags are converted by the
    next loadout pass. Returns (cfg, fleets, changed)."""
    import math
    cfg, fleets = dict(cfg or {}), [dict(f) for f in fleets or []]
    if cfg.get("fleets_migrated"):
        return cfg, fleets, False
    for f in fleets:
        f.setdefault("station", False)
        f.setdefault("materials", "")
    taken = {f["id"] for f in fleets}
    phases = {p.get("id") for p in cfg.get("phases") or []}

    def fleet_at(star: str, create: bool) -> dict | None:
        f = next((x for x in fleets if x.get("home") == star and x.get("station")), None)
        if f or not create:
            return f
        f = {"id": _slug(f"{star}-home", taken), "name": f"{star.title()} home", "role": "mining", "home": star,
             "wants": {}, "station": True, "materials": ""}
        taken.add(f["id"])
        fleets.append(f)
        return f

    for star, pid in sorted((cfg.get("systems") or {}).items()):
        if pid in phases:
            f = fleet_at(star, True)
            f["template"] = pid
    roles = cfg.get("roles") or {}
    dests = [fleet_at(s, True) for s, r in sorted(roles.items()) if r == "destination"]
    for f in dests:
        f["materials"] = "self"
    pos = pos or {}

    def dist(a: str, b: str) -> float:
        pa, pb = (pos.get(a) or {}), (pos.get(b) or {})
        if not pa or not pb:
            return 1e9
        return math.dist([pa.get(k, 0) for k in "xyz"], [pb.get(k, 0) for k in "xyz"])
    for s, r in sorted(roles.items()):
        if r == "source":
            f = fleet_at(s, True)
            cands = [d for d in dests if d["home"] != s]
            if cands:
                f["materials"] = min(cands, key=lambda d: (dist(s, d["home"]), d["home"]))["id"]
    cfg.pop("systems", None)
    cfg.pop("roles", None)
    cfg["fleets_migrated"] = True
    return cfg, fleets, True


MINING_PLAN_FLAG = "mining_plan_2026_12_26"
TRIAL_FLEET, TRIAL_RIGS = "miner-8", 3


def mining_plan(cfg: dict, fleets: list[dict], now: str = "") -> tuple[dict, list[dict], bool]:
    """One-time change Joe approved 2026-12-26 ("apply all your recommendations"). Belts are search-bound: 5 searches
    of about 2 h 15 min find ~2,900, which 8 rigs mine in about 20 min, so rigs sat idle 85-90 % of the time.
    - (Withdrawn in 2.6.1, Joe 2026-12-26: a carrier of each fleet's own would sit idle between moves, which is why the
      logistics fleet exists. The Mining template keeps no mobile fleet; see MOBILE_FLEET_UNDO.)
    - Miner_8 leaves the template for a 24 h trial with 3 rigs (and the mobile fleet); compare its site.depleted
      count (33 on 12-25/26) before cutting the template. Its other rigs go back as spares.
    Returns (cfg, fleets, changed)."""
    cfg, fleets = dict(cfg or {}), [dict(f) for f in fleets or []]
    if cfg.get(MINING_PLAN_FLAG):
        return cfg, fleets, False
    phases = [dict(p) for p in cfg.get("phases") or []]
    cfg["phases"] = phases
    tpl = next((p for p in phases if p.get("id") == "printing-hub"), None)
    for f in fleets:
        if f.get("id") == TRIAL_FLEET and f.get("template") == "printing-hub" and tpl:
            wants = dict(tpl.get("wants") or {})
            wants["mining_rig"] = TRIAL_RIGS
            f["wants"] = template_wants({"wants": wants})
            f["zero"] = sorted(t for t, n in wants.items() if t and str(n).strip() == "0")
            f["stock"] = dict(tpl.get("stock") or {})
            f["pick_matrix"] = bool(tpl.get("pick_matrix"))
            f["template"] = None
            f["trial"] = {"started": now, "rigs": TRIAL_RIGS, "from_template": "printing-hub", "sites_per_day_before": 33}
    cfg[MINING_PLAN_FLAG] = True
    return cfg, fleets, True


FOUR_RIGS_FLAG = "mining_plan_2026_12_27_four_rigs"
TEMPLATE_RIGS = 4
NEW_BELT_FLEETS = 6          # new 4-rig belt fleets (Joe 2026-12-27); spare belt surveyors cover about 5
NEW_BELT_KV = "belt_fleets_opened"


def four_rig_template(cfg: dict, fleets: list[dict]) -> tuple[dict, list[dict], bool]:
    """Joe 2026-12-27 ("Open new belts with 4-rig fleets"): the 3-rig trial gave ~75 % of 8 rigs' output (26 sites in
    25 h vs 33 a day), so belts take 4 rigs and the freed rigs open new belts (new_belt_fleets). The Mining template
    goes to 4 rigs and Miner_8 follows it again. Runs once."""
    cfg, fleets = dict(cfg or {}), [dict(f) for f in fleets or []]
    if cfg.get(FOUR_RIGS_FLAG):
        return cfg, fleets, False
    phases = [dict(p) for p in cfg.get("phases") or []]
    for p in phases:
        if p.get("id") == "printing-hub":
            p["wants"] = {**(p.get("wants") or {}), "mining_rig": TEMPLATE_RIGS}
    cfg["phases"] = phases
    for f in fleets:
        if f.get("id") == TRIAL_FLEET and f.get("trial") and not f.get("template"):
            f["template"] = f["trial"].get("from_template") or "printing-hub"
            f.pop("trial", None)
    cfg[FOUR_RIGS_FLAG] = True
    return cfg, fleets, True


def belt_fleet(name: str, home: str, items: list[dict]) -> dict:
    """A new belt fleet on the Mining template; the loadout pass fills it from spares (then prints) at its home."""
    return {"id": fleet_id_for(name, items), "name": name, "role": "mining", "home": home, "wants": {}, "station": True,
            "materials": "supply", "template": "printing-hub", "supplied_from": "", "cone": 60,
            "auto_relocate": True, "auto_prospect": False, "stock": {}, "pick_matrix": False,
            "path_note": f"new belt fleet (Joe 2026-12-27): home {home}"}


def next_miner_names(items: list[dict], n: int) -> list[str]:
    """Miner_11, Miner_12 … after the highest Miner_N in use."""
    nums = [int(m.group(1)) for f in items for m in [re.fullmatch(r"Miner_(\d+)", str(f.get("name") or ""))] if m]
    top = max(nums or [0])
    return [f"Miner_{top + i}" for i in range(1, n + 1)]


MOBILE_FLEET_UNDO = "mining_plan_2026_12_26_undo_mobile"


def undo_mobile_fleet(cfg: dict, fleets: list[dict]) -> tuple[dict, list[dict], bool]:
    """2.6.1: take back the mobile fleet 2.6.0 put in the Mining template and Miner_8's trial loadout (Joe: a fleet's own
    carrier sits idle between moves; moves belong to the shared logistics pool). Runs once."""
    cfg, fleets = dict(cfg or {}), [dict(f) for f in fleets or []]
    if cfg.get(MOBILE_FLEET_UNDO):
        return cfg, fleets, False
    phases = [dict(p) for p in cfg.get("phases") or []]
    for p in phases:
        if p.get("id") == "printing-hub" and str((p.get("wants") or {}).get("mobile_fleet") or "").strip() == "1":
            p["wants"] = {**p["wants"], "mobile_fleet": 0}
    cfg["phases"] = phases
    for f in fleets:
        if f.get("id") == TRIAL_FLEET and (f.get("wants") or {}).get("mobile_fleet"):
            f["wants"] = {k: v for k, v in f["wants"].items() if k != "mobile_fleet"}
            f["zero"] = sorted(set(f.get("zero") or []) | {"mobile_fleet"})
    cfg[MOBILE_FLEET_UNDO] = True
    return cfg, fleets, True


def solo_flyers(fleet: dict, devices: list[dict]) -> set[str]:
    """Surge-capable members that needn't travel with the fleet on a relocation: they fly to the new home on their own
    after their current task (owner, 2026-10-13) — unless they're needed as a carrier: one holding or towing anything,
    or one of the carriers (biggest first) the members without a surge drive need seats on."""
    ms = members(fleet, devices)
    hosts = {d.get("stowed_in_device_code") or d.get("attached_to_device_code") for d in devices} - {None, ""}
    solo = {d["device_code"] for d in ms if flies_itself(d)}
    carriers = [d for d in ms if is_carrier(d)]
    need = sum(1 for d in ms if not is_carrier(d) and not flies_itself(d)
               and (d.get("stowed_in_device_code") or d.get("attached_to_device_code")) not in {c["device_code"] for c in carriers})
    # carriers where the seat-needing members are come first (they board there), then the biggest; a needed carrier
    # elsewhere flies to them (the move's gather tour / the loadout pass), the rest go straight to the new home
    riders = {star_of(d.get("location")) for d in ms if not is_carrier(d) and not flies_itself(d)}
    for c in sorted(carriers, key=lambda c: (star_of(c.get("location")) not in riders, -(capacity(c) + hold(c)))):
        if c["device_code"] in hosts:
            continue   # carrying something already
        if need > 0:
            need -= capacity(c) + hold(c)
            continue
        solo.add(c["device_code"])
    return solo


def readiness(fleet: dict, devices: list[dict], at: str | None = None, free: set[str] | None = None) -> dict:
    """Is the fleet's whole loadout ready to leave from `at` (default: its home)? Every line of its loadout must be met by
    members in that system — aboard a carrier there, deployed there, or on their way there; members anywhere else don't
    count. {"ready": bool, "short": {type: n}, "elsewhere": {type: [codes]}, "at": star}."""
    at = at or fleet.get("home") or ""
    by = {d.get("device_code"): d for d in devices}

    def where(d: dict) -> str:
        host = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code") or "")
        if host and host is not d:
            return where(host)
        trip = in_flight(d)
        return star_of(trip["destination"]) if trip else star_of(d.get("location"))
    have: dict[str, int] = {}
    elsewhere: dict[str, list[str]] = {}
    for d in members(fleet, devices):
        t = d.get("device_type") or "device"
        if where(d) == at or d.get("device_code") in (free or ()):   # `free`: flies to the new home on its own
            have[t] = have.get(t, 0) + 1
        else:
            elsewhere.setdefault(t, []).append(d.get("device_code"))
    wants = station_wants(fleet) if fleet.get("station") else {t: int(n) for t, n in (fleet.get("wants") or {}).items()}
    short = {t: n - have.get(t, 0) for t, n in wants.items() if n > have.get(t, 0)}
    return {"ready": not short, "short": short, "elsewhere": {t: c for t, c in elsewhere.items() if t in short}, "at": at}


def readiness_anywhere(fleet: dict, devices: list[dict], prefer: str | None = None, free: set[str] | None = None) -> dict:
    """readiness() in whichever system the fleet is gathered: it needn't be home to leave, only all in one place (seen
    live 2026-10-11: a fleet back from a mission elsewhere got a new home and waited for its loadout in its old one).
    Complete somewhere: that system (`prefer` first, e.g. the old home). Else the system where it's closest."""
    by = {d.get("device_code"): d for d in devices}

    def where(d: dict) -> str:
        host = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code") or "")
        if host and host is not d:
            return where(host)
        trip = in_flight(d)
        return star_of(trip["destination"]) if trip else star_of(d.get("location"))
    stars = list(dict.fromkeys([x for x in [prefer] + [where(d) for d in members(fleet, devices)
                                                       if d.get("device_code") not in (free or ())] if x]))
    rs = [readiness(fleet, devices, at=x, free=free) for x in stars] or [readiness(fleet, devices, at=prefer, free=free)]
    return min(rs, key=lambda r: (not r["ready"], sum(r["short"].values())))


def together(fleet: dict, devices: list[dict], prefer: str | None = None, free: set[str] | None = None) -> dict:
    """readiness_anywhere() with the fleet's own members as its loadout: are they all in one place, whatever the
    loadout asks for (a relocation waits for its members, not for a complete loadout: owner 2026-10-21)?"""
    have: dict[str, int] = {}
    for d in members(fleet, devices):
        if d.get("device_code") not in (free or ()):
            have[d.get("device_type") or "device"] = have.get(d.get("device_type") or "device", 0) + 1
    return readiness_anywhere({**fleet, "station": False, "wants": have}, devices, prefer=prefer, free=free)


def readiness_text(r: dict) -> str:
    parts = [f"{n}× {t.replace('_', ' ')}" + (f" ({len(r['elsewhere'][t])} elsewhere)" if r["elsewhere"].get(t) else "")
             for t, n in sorted(r["short"].items())]
    return f"loadout not complete in {r['at']}: short " + ", ".join(parts)


def short_list(fleet: dict, devices: list[dict]) -> dict[str, int]:
    return {r["type"]: r["short"] for r in roster(fleet, devices)["rows"] if r["short"]}


def summarize(x: Any) -> str:
    return ", ".join(f"{v}× {k.replace('_', ' ')}" for k, v in (x or {}).items())


# --- contracts & trades -----------------------------------------------------------------------------------------------
def deal(m: dict) -> dict:
    """The mission's deal, contract or trade: {"kind", "location", "star", "price" {res: n}, "rewards" {res: n},
    "label"}."""
    c, t = m.get("contract") or {}, m.get("trade") or {}
    if c:
        return {"kind": "contract", "location": c.get("location") or "", "star": star_of(c.get("location")),
                "price": as_amounts(c.get("price") or {}), "rewards": as_amounts(c.get("rewards") or {}),
                "label": f"contract {c.get('title') or c.get('designation')}", "designation": c.get("designation")}
    return {"kind": "trade", "location": t.get("location") or "", "star": star_of(t.get("location")) or t.get("star") or "",
            "price": as_amounts(t.get("price") or {}), "rewards": as_amounts(t.get("rewards") or {}),
            "label": f"trade {t.get('name') or t.get('trade_code')}", "controller": t.get("controller"),
            "trade_code": t.get("trade_code"), "devices": device_counts(t.get("devices")),
            "supply_key": f"trade:{t.get('controller')}:{t.get('trade_code')}"}


def device_counts(x) -> dict[str, int]:
    """A trade's device criteria as {type: n} (the game sends {type: n}; a list of {device_type, quantity} too)."""
    if isinstance(x, dict):
        return {str(k): int(v or 0) for k, v in x.items() if int(v or 0) > 0}
    out: dict[str, int] = {}
    for d in x or []:
        if isinstance(d, dict) and d.get("device_type"):
            out[d["device_type"]] = out.get(d["device_type"], 0) + int(d.get("quantity") or d.get("count") or 1)
    return out


def freighters(fleet: dict, devices: list[dict]) -> list[dict]:
    """Members that carry cargo and fly themselves (cargo freighters)."""
    return [d for d in members(fleet, devices) if flies_itself(d)
            and (d.get("device_type") == "cargo_freighter" or _int(d.get("cargo_capacity")) > 0)]


def site_short(price: dict, at_site: dict) -> dict[str, int]:
    """What the site still lacks: the price minus what's already stockpiled there."""
    have = as_amounts(at_site or {})
    return {r: int(n - have.get(r, 0) + 0.999) for r, n in as_amounts(price).items() if n - have.get(r, 0) > 0}


def pickup_plan(fleet: dict, devices: list[dict], need: dict[str, int], inventory: dict[str, dict], site: str,
                dist) -> tuple[list[dict], dict[str, int], list[str]]:
    """Which freighter collects what from which stockpile: piles nearest the site first (then the biggest), each
    freighter filled up to its free cargo space. Returns (legs [{freighter, pile, take}], still missing, problems)."""
    frs = sorted(freighters(fleet, devices), key=lambda d: d["device_code"])
    if not frs:
        return [], dict(need), ["the fleet has no cargo freighter to carry the materials"]
    left = {r: n for r, n in need.items() if n > 0}
    free = {d["device_code"]: _int(d.get("cargo_capacity")) - _int(d.get("cargo_used")) for d in frs}
    piles = sorted(((loc, as_amounts(items)) for loc, items in inventory.items() if loc != site),
                   key=lambda kv: (dist(star_of(kv[0]), star_of(site)), -sum(kv[1].values()), kv[0]))
    legs = []
    for loc, stock in piles:
        if not left:
            break
        avail = {r: int(stock.get(r, 0)) for r in left if stock.get(r, 0) >= 1}
        while avail and left:
            fr = next((d for d in frs if free[d["device_code"]] > 0), None)
            if not fr:
                break
            code, take = fr["device_code"], {}
            for r in sorted(avail, key=lambda r: -left.get(r, 0)):
                n = min(avail[r], left.get(r, 0), free[code])
                if n > 0:
                    take[r] = n
                    avail[r] -= n
                    left[r] -= n
                    free[code] -= n
            avail = {r: q for r, q in avail.items() if q > 0 and left.get(r, 0) > 0}
            left = {r: q for r, q in left.items() if q > 0}
            if take:
                leg = next((x for x in legs if x["freighter"] == code and x["pile"] == loc), None)
                if leg:
                    for r, q in take.items():
                        leg["take"][r] = leg["take"].get(r, 0) + q
                else:
                    legs.append({"freighter": code, "pile": loc, "take": take})
            if free[code] <= 0:
                continue
            break
    problems = []
    if left:
        if all(f <= 0 for f in free.values()):
            problems.append("the freighters are full: " + ", ".join(f"{q} {r}" for r, q in left.items()) + " left behind")
        else:
            problems.append("not enough in any stockpile: " + ", ".join(f"{q} {r}" for r, q in left.items()) + " missing")
    return legs, left, problems


def pickup_steps(legs: list[dict], devices: list[dict]) -> list[dict]:
    by = {d["device_code"]: d for d in devices}
    steps, at = [], {}
    for leg in legs:
        code, pile = leg["freighter"], leg["pile"]
        cur = at.get(code, (by.get(code) or {}).get("location"))
        if cur != pile:
            st = step(f"{code} → {pile} (pick up)", f"/devices/{code}", {"command": "travel", "destination": pile},
                      wait=["travel.arrived"], match={"destination": pile}, critical=True)
            st["wait_device"] = code
            steps.append(st)
            at[code] = pile
        steps.append(step(f"{code}: load {', '.join(f'{q} {r}' for r, q in leg['take'].items())} at {pile}", f"/devices/{code}",
                          {"command": "collect_resources", "resources": leg["take"]}, critical=True))
    return steps


def site_deliver_steps(fleet: dict, devices: list[dict], site: str, replicant_hosts: set[str],
                       loaded: set[str] | None = None) -> list[dict]:
    """Loaded freighters (`loaded`: the ones the load phase filled; the device list can lag) fly to the site and
    deposit; a member vessel hosting a replicant goes too (it fulfills)."""
    steps = []
    for d in freighters(fleet, devices):
        if _int(d.get("cargo_used")) <= 0 and d["device_code"] not in (loaded or set()):
            continue
        code = d["device_code"]
        if d.get("location") != site:
            st = step(f"{code} → {site}", f"/devices/{code}", {"command": "travel", "destination": site},
                      wait=["travel.arrived"], match={"destination": site}, critical=True)
            st["wait_device"] = code
            steps.append(st)
        steps.append(step(f"{code}: deposit at {site}", f"/devices/{code}", {"command": "deposit_resources"}, critical=True))
    for d in members(fleet, devices):
        if d["device_code"] in replicant_hosts and d.get("location") != site and not d.get("stowed_in_device_code") \
                and not d.get("attached_to_device_code"):
            st = step(f"{d['device_code']} → {site} (brings its replicant)", f"/devices/{d['device_code']}",
                      {"command": "travel", "destination": site}, wait=["travel.arrived"], match={"destination": site})
            st["wait_device"] = d["device_code"]
            steps.append(st)
    return steps


def fulfil_step(dl: dict, replicant: str | None = None, template: str | None = None) -> dict:
    """Fulfill the deal. A contract goes through the events settings' request template (default
    POST /locations/{location}/events/{designation}; {replicant} = the fleet's replicant); a trade is executed at its
    controller with the replicant there."""
    if dl["kind"] == "contract":
        import json as _json
        tmpl = template or "POST /locations/{location}/events/{designation}"
        filled = (tmpl.replace("{designation}", dl.get("designation") or "").replace("{location}", dl["location"])
                  .replace("{replicant}", replicant or "").replace("{criteria}", "default"))
        method, _, rest = filled.partition(" ")
        path, _, body = rest.partition(" ")
        return step(f"fulfill {dl['label']} at {dl['location']}" + (f" ({replicant})" if replicant else ""), path,
                    _json.loads(body) if body.strip() else None, method=method.upper() or "POST", critical=True)
    return step(f"execute {dl['label']} at {dl['controller']}", f"/devices/{dl['controller']}/trades/{dl['trade_code']}",
                None, critical=True)


def collect_steps(fleet: dict, devices: list[dict], site: str, goods: dict) -> tuple[list[dict], list[str]]:
    """Freighters at the site load the received goods (up to their free space)."""
    left = {r: int(q) for r, q in as_amounts(goods).items() if q >= 1}
    if not left:
        return [], []
    steps = []
    for d in freighters(fleet, devices):
        free = _int(d.get("cargo_capacity")) - _int(d.get("cargo_used"))
        take = {}
        for r in sorted(left, key=lambda r: -left[r]):
            n = min(left[r], free)
            if n > 0:
                take[r], free, left[r] = n, free - n, left[r] - n
        left = {r: q for r, q in left.items() if q > 0}
        if not take:
            continue
        code = d["device_code"]
        if d.get("location") != site:
            st = step(f"{code} → {site}", f"/devices/{code}", {"command": "travel", "destination": site},
                      wait=["travel.arrived"], match={"destination": site})
            st["wait_device"] = code
            steps.append(st)
        steps.append(step(f"{code}: load {', '.join(f'{q} {r}' for r, q in take.items())} (received)", f"/devices/{code}",
                          {"command": "collect_resources", "resources": take}))
    return steps, ([f"no room for {', '.join(f'{q} {r}' for r, q in left.items())}: left at {site}"] if left else [])


def nearest_drop_star(fleets: list[dict], star: str, home: str, dist) -> str:
    """Where received goods go: the nearest system whose fleet takes materials in, else home."""
    dests = sorted({f["home"] for f in destinations(fleets)}, key=lambda s: (dist(s, star), s))
    return dests[0] if dests else home


def activity(fleet: dict, devices: list[dict], status_class) -> dict:
    """Where a fleet is and what it's doing, for the galaxy map and the desktop wallpaper: the systems its members are
    in (most members first), its mission state and phase, the system it's headed for, and member counts by activity
    (status_class: web.status_class, passed in to keep this module free of web imports)."""
    ms = members(fleet, devices)
    by_code = {d["device_code"]: d for d in devices}
    where: dict[str, int] = {}
    counts = {"working": 0, "moving": 0, "idle": 0}
    for d in ms:
        loc = d.get("location")
        if not loc:   # riding in a carrier: count it where the carrier is
            c = by_code.get(d.get("attached_to_device_code") or d.get("stowed_in_device_code") or "")
            loc = (c or {}).get("location")
        s = star_of(loc)
        if s:
            where[s] = where.get(s, 0) + 1
        k = {"st-work": "working", "st-move": "moving", "st-idle": "idle"}.get(status_class(d.get("status")))
        if k:
            counts[k] += 1
    m = fleet.get("mission") or {}
    targets = m.get("targets") or []
    running = m.get("status") in ("running", "stalled")
    target = star_of(targets[min(m.get("idx", 0), len(targets) - 1)]) if running and targets else None
    state = m.get("status") if running else ("stationed" if stationed(fleet) else "idle")
    return {"id": fleet.get("id"), "name": fleet.get("name") or fleet.get("id"), "role": fleet.get("role"),
            "home": fleet.get("home") or None, "state": state, "phase": m.get("phase") if running else None,
            "target": target, "note": (m.get("watch_note") or "")[:120] if running else "",
            "stars": [s for s, _ in sorted(where.items(), key=lambda kv: (-kv[1], kv[0]))], "members": len(ms), **counts}


def supply_links(fleets: list[dict], devices: list[dict]) -> list[dict]:
    """Supply lines between systems, for the galaxy map and the desktop wallpaper. One per (from, to, kind):
      • materials — a fleet's Materials sends to another fleet (its home → theirs), or a mining mission in deliver
                    mode hauls from the system it works to its drop point
      • trade     — a trade fleet's run: home → the deal's site, and the site → where the rewards are dropped
    state: "moving" (something is traveling from → to right now), "ferrying" (an AMI transport controller in `from`
    runs a ferry to `to`), "active" (a running mission is using it), else "planned" (configured, nothing moving yet)."""
    from .transit import trip
    homes: dict[str, dict] = {}   # the fleet a system's deliveries go to: one that takes materials in, else any
    for f in sorted(fleets, key=lambda f: (f.get("materials") == "self", f.get("id") or ""), reverse=True):
        if f.get("home"):
            homes.setdefault(f["home"], f)
    links: dict[tuple, dict] = {}

    def add(src: str, dst: str, kind: str, frm: dict, to: dict | None, active: bool = False) -> None:
        if not src or not dst or src == dst:
            return
        x = links.setdefault((src, dst, kind), {"from": src, "to": dst, "kind": kind, "from_fleet": frm.get("name") or frm.get("id"),
                                                 "to_fleet": None, "active": False})
        x["to_fleet"] = x["to_fleet"] or ((to or {}).get("name") if to else None)
        x["active"] = x["active"] or active
    for f in sorted(fleets, key=lambda f: f.get("id") or ""):
        to = materials_target(f, fleets)
        if to:
            add(f.get("home") or "", to.get("home") or "", "materials", f, to)
        m = f.get("mission") or {}
        if m.get("status") not in ("running", "stalled"):
            continue
        if f.get("role") == "mining" and m.get("deliver_to"):
            targets = m.get("targets") or []
            here = star_of(targets[min(m.get("idx", 0), len(targets) - 1)]) if targets else ""
            dst = star_of(m["deliver_to"])
            add(here, dst, "materials", f, homes.get(dst), True)
        if f.get("role") == "trade":
            site = deal(m)["star"]
            add(f.get("home") or "", site, "trade", f, None, True)
            if m.get("drop_star"):
                add(site, m["drop_star"], "trade", f, homes.get(m["drop_star"]), True)
    moving: dict[tuple, int] = {}
    for d in devices:
        t = trip(d)
        if t:
            k = (star_of(t["origin"]), star_of(t["destination"]))
            moving[k] = moving.get(k, 0) + 1
    ferries: dict[tuple, str] = {}
    for d in devices:
        dirv = d.get("ami_directive") or {}
        if "transport" in (d.get("device_type") or "") and dirv.get("name") == "ferry" \
                and str(d.get("ami_directive_status") or "active") == "active":
            ferries[(star_of(d.get("location")), star_of((dirv.get("config") or {}).get("deliver")))] = d["device_code"]
    out = []
    for (src, dst, kind), x in sorted(links.items()):
        ctrl = ferries.get((src, dst))
        x["freighters"] = sum(1 for d in devices if ctrl and d.get("controller_device_code") == ctrl and "freighter" in (d.get("device_type") or ""))
        x["in_transit"] = moving.get((src, dst), 0)
        x["state"] = "moving" if x["in_transit"] else "ferrying" if ctrl else "active" if x.pop("active") else "planned"
        x.pop("active", None)
        out.append(x)
    return out


# --- trade runs: is the price at the site, and who fulfills ---------------------------------------------------
def fleet_replicant(fleet: dict, devices: list[dict], replicants: dict) -> tuple[str, dict] | None:
    """The replicant riding with the fleet (hosted on one of its vessels): the one that fulfills its trades."""
    codes = {d["device_code"] for d in members(fleet, devices)}
    return next(((c, r) for c, r in sorted(replicants.items()) if r.get("hosted_device_code") in codes), None)


def incoming_to(site: str, devices: list[dict]) -> dict[str, float]:
    """Cargo on its way to `site`: what vessels traveling there carry."""
    out: dict[str, float] = {}
    for d in devices:
        tr = d.get("travel") or {}
        if site in (tr.get("final_destination"), tr.get("destination")):
            for r, q in as_amounts(d.get("cargo")).items():
                out[r] = out.get(r, 0.0) + q
    return out


def deal_check(m: dict, inventory: dict[str, dict], devices: list[dict]) -> tuple[str, dict[str, int]]:
    """Before waiting for the replicant (and while waiting): ("ok", {}) when the site holds the whole price;
    ("incoming", short) when what's short is on its way there; ("redeliver", short) when a fleet freighter at the
    site still holds cargo (deposit it again); ("regather", left) when it's short and nothing covers it — back to
    gathering the materials."""
    dl = deal(m)
    site = dl["location"]
    short = site_short(dl["price"], inventory.get(site) or {})
    if not short:
        return "ok", {}
    inc = incoming_to(site, devices)
    left = {r: q for r, q in ((r, int(q - inc.get(r, 0))) for r, q in short.items()) if q > 0}
    if not left:
        return "incoming", short
    if any(d.get("location") == site and sum(as_amounts(d.get("cargo")).values()) > 0
           and d.get("device_code") in set(m.get("loaded") or []) for d in devices):
        return "redeliver", left
    return "regather", left


def deal_affordable(price: dict, inventory: dict[str, dict]) -> bool:
    """Your stockpiles together hold the price."""
    have: dict[str, float] = {}
    for items in inventory.values():
        for r, q in as_amounts(items).items():
            have[r] = have.get(r, 0.0) + q
    return all(have.get(r, 0.0) >= q for r, q in as_amounts(price).items())


STRAY_ALERT_MINUTES = 60   # a member away from its stationed fleet's home this long, with nothing bringing it, is reported


def where_star(d: dict, by: dict[str, dict]) -> str:
    """The system a device is in: its own location, or the location of what it rides (up the stow / attach chain)."""
    seen, c = set(), d
    while c and not c.get("location"):
        up = c.get("stowed_in_device_code") or c.get("attached_to_device_code")
        if not up or up in seen:
            return ""
        seen.add(up)
        c = by.get(up) or {}
    return star_of((c or {}).get("location"))


def on_ferry(d: dict, by: dict[str, dict], star: str) -> bool:
    """A device its transport controller ferries between two places, one of them in `star` (snapshot 2026-10-31:
    Miner_5's freighter B102EB12 shuttles MARKOB-BELT-1 to SOLARES-BELT-1 for C5820434 and was reported as a stray at
    SOLARES with nothing bringing it home)."""
    ctl = by.get(d.get("controller_device_code") or "") or {}
    ami = ctl.get("ami_directive") if isinstance(ctl.get("ami_directive"), dict) else {}
    cfg = ami.get("config") if isinstance(ami.get("config"), dict) else {}
    return bool(cfg) and star in {star_of(str(cfg.get(k) or "")) for k in ("collect", "deliver")}


def strays(fleets: list[dict], devices: list[dict], busy: set[str]) -> list[dict]:
    """Members of a stationed fleet that aren't in its home system (owner 2026-10-21): a fleet's devices are carried off
    or left behind on a move. Leaves out spares, placed relays and beacons, replicants and their matrices (moved by
    hand), and members on a mission. [{"code", "type", "fleet", "name", "home", "star", "riding", "riding_fleet",
    "moving", "busy"}] — `moving`: traveling or tagged for home; `busy`: in a job."""
    from .loadouts import SPARE, placed, to_tag
    from .logistics import holds_replicant
    by = {d.get("device_code"): d for d in devices}
    out = []
    for f in fleets or []:
        if not stationed(f):
            continue
        home = f["home"]
        for d in members(f, devices):
            tags = d.get("tags") or []
            if SPARE in tags or placed(d) or holds_replicant(d, devices):
                continue
            star = where_star(d, by)
            if not star or star == home or on_ferry(d, by, star):
                continue
            ride = d.get("stowed_in_device_code") or d.get("attached_to_device_code")
            st = str(d.get("status") or "").lower()
            out.append({"code": d["device_code"], "type": d.get("device_type"), "fleet": f["id"], "name": f.get("name"),
                        "home": home, "star": star, "riding": ride, "riding_fleet": fleet_of(by.get(ride) or {}) if ride else None,
                        "moving": st.startswith(("travel", "cruis", "surg")) or to_tag(home) in tags,
                        "busy": d["device_code"] in busy})
    return out


def stray_reason(s: dict) -> str:
    if s["riding"]:
        return f"riding {s['riding']}" + (f" (fleet {s['riding_fleet']})" if s.get("riding_fleet") else "")
    if s["moving"]:
        return "on its way"
    if s["busy"]:
        return "in a job"
    if s.get("queued"):
        # the loadout planner's own word on why nothing goes (live 2026-12-02: Delta Miner 2 waited a week "for a free
        # carrier" while the plan said ORPHERION is outside the relay network and needs a vessel with a replicant)
        return f"waiting: {s['why']}" if s.get("why") else "waiting for a free carrier to bring it home"
    return "nothing is bringing it home"


CANT_FILL_RE = re.compile(r"^can't fill .*? in ([A-Z0-9][A-Z0-9\-]*): (.+)$")


def stuck_reasons(lines: list[str]) -> dict[str, str]:
    """{star: why} from the loadout plan's "can't fill … in STAR: why" lines (the first one per star)."""
    out: dict[str, str] = {}
    for ln in lines or []:
        m = CANT_FILL_RE.match(str(ln))
        if m:
            out.setdefault(m.group(1), m.group(2))
    return out


def stray_groups(strays: list[dict]) -> list[dict]:
    """Strays one row per fleet and system: {fleet, name, star, home, codes, types, why, since}."""
    groups: dict[tuple, dict] = {}
    for s in strays or []:
        g = groups.setdefault((s.get("fleet"), s.get("star")), {
            "fleet": s.get("fleet"), "name": s.get("name"), "star": s.get("star"), "home": s.get("home"),
            "codes": [], "types": {}, "why": stray_reason(s), "since": s.get("since")})
        g["codes"].append(s["code"])
        t = (s.get("type") or "device").replace("_", " ")
        g["types"][t] = g["types"].get(t, 0) + 1
        if s.get("since") and (not g["since"] or s["since"] < g["since"]):
            g["since"] = s["since"]
    return sorted(groups.values(), key=lambda g: (g["name"] or "", g["star"] or ""))


def job_touches(job: dict, code: str) -> bool:
    """A job works this device: it's the job's device, listed in its meta, or a step commands it or names it."""
    if code in (job.get("device"), *((job.get("meta") or {}).get("devices") or [])):
        return True
    for s in job.get("steps") or []:
        body = s.get("body") if isinstance(s.get("body"), dict) else {}
        if f"/devices/{code}" in str(s.get("path") or "") or code in (body.get("device"), body.get("target")):
            return True
    return False


def job_now(job: dict) -> dict:
    """A job's title and the step it's on, for a one-line "what it's doing"."""
    steps = job.get("steps") or []
    i = min(int(job.get("idx") or 0), max(len(steps) - 1, 0))
    title = str(job.get("title") or job.get("rule") or "job")
    if job.get("rule") == "logistics" and title.startswith("logistics: "):
        title = title[len("logistics: "):]
    return {"id": job.get("id"), "rule": job.get("rule"), "title": title, "status": job.get("status"),
            "step": (steps[i].get("desc") if steps else None), "n": i + 1, "of": len(steps)}


def device_doing(code: str, dev: dict, fleets: list[dict], jobs: list[dict]) -> dict | None:
    """What a device is doing (Device page): its fleet's status for fleet members, the task it's on (a logistics run, a
    mission's step, any other automation job). None when it's in no fleet and no job."""
    live = [j for j in jobs if j.get("status") in ("running", "waiting") and job_touches(j, code)]
    task = job_now(live[-1]) if live else None
    fid = fleet_of(dev)
    f = next((x for x in fleets if x.get("id") == fid), None) if fid else None
    if not f and not task:
        return None
    out: dict = {"task": task}
    if f:
        m, role = f.get("mission") or {}, f.get("role") or ""
        tgt = (m.get("targets") or [None])[min(int(m.get("idx") or 0), max(len(m.get("targets") or []) - 1, 0))] \
            if m.get("targets") else None
        if m.get("status") in ("running", "stalled", "stopped"):
            if m.get("status") != "running":
                what = f"mission {m.get('status')}" + (f" ({tgt})" if tgt else "")
            else:
                what = f"relocating {m.get('from') or f.get('home')} → {tgt}" if m.get("relocate") \
                    else "on a mission" + (f" to {tgt}" if tgt else "")
                what += f" ({m['phase']} phase)" if m.get("phase") else ""
            last = ((m.get("log") or [{}])[-1] or {}).get("text")
        elif role == "logistics":
            what, last = ("logistics service: " + ("on a run" if task else "idle, waiting for a task")), None
        elif role == "prospector" and (f.get("tour") or {}).get("note"):
            what, last = f"prospecting: {f['tour']['note']}", None
        elif f.get("station"):
            where = star_of(dev.get("location"))
            what = f"stationed at {f.get('home')}" + ("" if not where or where == f.get("home") else f" (this device is at {where})")
            last = f.get("scout_note")
        else:
            what, last = f"at {f.get('home') or 'no home'}, not stationed", None
        out["fleet"] = {"id": f.get("id"), "name": f.get("name") or f.get("id"), "role": role, "status": what, "last": last}
    return out


# --- spare replicant matrices: a fleet without a replicant fetches one (loadout option pick_matrix, Joe 2026-11-10) ---
MATRIX_TYPE = "replicant_matrix"   # a matrix with a replicant in it (an empty one is empty_replicant_matrix)


def _carriers_up(d: dict, by: dict[str, dict]) -> list[dict]:
    """What a device rides in or on, innermost first (up the stow / attach chain)."""
    out, seen, c = [], set(), d
    while c:
        up = c.get("stowed_in_device_code") or c.get("attached_to_device_code")
        if not up or up in seen or up not in by:
            break
        seen.add(up)
        c = by[up]
        out.append(c)
    return out


def has_replicant(fleet: dict, devices: list[dict]) -> bool:
    """A member hosts a replicant, or a filled matrix is (or rides in) a member."""
    by = {d.get("device_code"): d for d in devices}
    codes = {d["device_code"] for d in members(fleet, devices)}
    if any(by[c].get("hosting_replicant") for c in codes if c in by):
        return True
    return any(x.get("device_type") == MATRIX_TYPE
               and (x.get("device_code") in codes or any(c.get("device_code") in codes for c in _carriers_up(x, by)))
               for x in devices)


def _off_limits(d: dict, ignore: set[str] | frozenset) -> bool:
    tags = set(d.get("tags") or [])
    return bool(ignore & tags) or "reserved" in tags or any(t.startswith(RESERVED_PREFIXES) for t in tags)


def spare_matrices(devices: list[dict], busy: set[str], ignore: set[str] | frozenset = frozenset()) -> list[dict]:
    """Filled replicant matrices a fleet may take: only ones tagged `spare` (Joe 2026-11-10), in no fleet themselves,
    not reserved / contract: / to: / at: / ignored (nor their host), not in a job, not in motion, in comms range. Each gets `_at` (the location to fetch it from) and
    `_from_host` when it has to be deployed out of something first."""
    by = {d.get("device_code"): d for d in devices}
    out = []
    for x in devices:
        if x.get("device_type") != MATRIX_TYPE or x.get("device_code") in busy or fleet_of(x) or _off_limits(x, ignore):
            continue
        ups = _carriers_up(x, by)
        if any(c.get("device_code") in busy or in_flight(c) or _off_limits(c, ignore) for c in ups):
            continue
        if x.get("in_control_range") is False or any(c.get("in_control_range") is False for c in ups):
            continue
        if "spare" not in (x.get("tags") or []):
            continue   # only a matrix you tagged spare (Joe 2026-11-10: never take an active replicant)
        loc = (ups[-1] if ups else x).get("location")
        if not loc or (ups[-1] if ups else x).get("location_stale"):
            continue
        out.append({**x, "_at": loc, **({"_from_host": ups[0]["device_code"]} if ups else {})})
    return out


def matrix_vessel(fleet: dict, devices: list[dict], busy: set[str]) -> dict | None:
    """The member that fetches a matrix: an idle vessel with a hold (heaven, cargo or racing vessel) and room in it."""
    for d in sorted(members(fleet, devices), key=lambda d: (d.get("device_type") != "heaven_vessel", d["device_code"])):
        if (d.get("device_type") or "") not in HOLD or d["device_code"] in busy or in_flight(d) or not d.get("location"):
            continue
        if d.get("stowed_in_device_code") or d.get("attached_to_device_code") or d.get("in_control_range") is False:
            continue
        if hold(d) and _int(d.get("stow_used")) >= hold(d):
            continue
        return d
    return None


def empty_cradles(fleet: dict, devices: list[dict], busy: set[str], any_status: bool = False) -> list[tuple[dict, dict]]:
    """[(carrier, cradle)]: the fleet's idle carriers with no replicant aboard and an empty cradle to fill (Joe
    2026-11-19, logistics fleets with "Needs an active replicant aboard"): the carrier's own (a heaven vessel), or a
    matrix container riding on it (a mobile fleet or surge platform). The carrier is free, grounded, in comms range
    (`any_status`: whatever it's doing, to say why none fetches one now)."""
    from .logistics import riding_hosts
    by = {d.get("device_code"): d for d in devices}
    hosts = riding_hosts(devices, {d["device_code"]: "?" for d in devices if d.get("hosting_replicant")})
    for x in devices:   # a filled matrix aboard counts even before the replicant list says so
        if x.get("device_type") == MATRIX_TYPE:
            for c in _carriers_up(x, by):
                hosts.setdefault(c["device_code"], "?")

    def empty(c: dict) -> bool:
        return (c["device_code"] not in hosts and "cradle" in (c.get("features") or [])
                and _int(c.get("stow_used")) < max(1, _int(c.get("stow_capacity")))
                and not any((x or {}).get("device_type") == MATRIX_TYPE for x in c.get("stowed_devices") or []))
    out = []
    for d in sorted(members(fleet, devices), key=lambda d: d["device_code"]):
        code = d["device_code"]
        if code in hosts or "surge" not in (d.get("features") or []):
            continue
        if not any_status and (code in busy or in_flight(d) or not d.get("location") or d.get("location_stale")
                or d.get("stowed_in_device_code") or d.get("attached_to_device_code") or d.get("in_control_range") is False
                or d.get("controller_device_code") or "surge" not in (d.get("features") or [])
                or not str(d.get("status") or "").lower().startswith(("idle", "inactive"))):
            continue
        riders = [x for x in devices if (x.get("attached_to_device_code") == code or x.get("stowed_in_device_code") == code)
                  and x.get("device_type") in CRADLE_TYPES and x["device_code"] not in busy]
        cradle = d if empty(d) else next((x for x in riders if empty(x)), None)
        if cradle:
            out.append((d, cradle))
    return out


def matrix_pickup(fleet: dict, devices: list[dict], spares: list[dict], stars: dict, busy: set[str],
                  reach: float = 0.0, vessel: dict | None = None,
                  cradle: dict | None = None) -> tuple[list[dict], dict | None, dict | None, str]:
    """(steps, matrix, vessel, note): the fleet's vessel flies to the nearest spare matrix within the supply range,
    the matrix joins the fleet (fleet tag in; spare / home: / to: out), is deployed out of its host if it rides one,
    stows into the vessel, and the vessel flies back to where it started. `vessel` / `cradle`: that carrier fetches it
    and the matrix stows into `cradle` (the carrier itself, or a matrix container riding on it)."""
    v = vessel or matrix_vessel(fleet, devices, busy)
    if not v:
        return [], None, None, "no idle vessel with room in its hold to fetch a matrix"
    if not spares:
        return [], None, v, "no spare replicant matrix available"
    pos = {k: (s or {}).get("position") or {} for k, s in stars.items()}
    here, reach = star_of(v["location"]), sector_reach(reach)
    near = [m for m in spares if not beyond_reach(here, star_of(m["_at"]), pos, reach)]
    if not near:
        return [], None, v, f"{len(spares)} spare matrix(es), none within the {reach:g} ly supply range"
    m = min(near, key=lambda m: (_dist(here, star_of(m["_at"]), pos), m["device_code"]))
    tag, code, vc = fleet_tag(fleet["id"]), m["device_code"], v["device_code"]
    rem = [t for t in m.get("tags") or [] if t == "spare" or t.startswith(("home:", "to:"))]
    steps = [step(f"{code} ({MATRIX_TYPE}) joins {fleet['name']}", f"/devices/{code}",
                  {"configuration": {"add_tags": [tag], **({"remove_tags": rem} if rem else {})}}, method="PATCH")]
    if m["_at"] != v["location"]:
        st = step(f"{vc} → {m['_at']} (pick up matrix {code})", f"/devices/{vc}",
                  {"command": "travel", "destination": m["_at"]}, wait=["travel.arrived"], match={"destination": m["_at"]},
                  critical=True)
        st["wait_device"] = vc
        steps.append(st)
    if m.get("_from_host"):
        steps.append(deploy_out_step(m))
    steps.append(board_step((cradle or v)["device_code"], code, "stow"))
    if m["_at"] != v["location"]:
        st = step(f"{vc} → {v['location']} (back with matrix {code})", f"/devices/{vc}",
                  {"command": "travel", "destination": v["location"]}, wait=["travel.arrived"],
                  match={"destination": star_of(v["location"])})
        st["wait_device"] = vc
        steps.append(st)
    return steps, m, v, f"{vc} fetches matrix {code} from {m['_at']}"
