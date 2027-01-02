"""System loadouts: how many of each device a system should have, by its development phase.

Config (kv "loadouts"):
    phases:  [{id, name, order, wants: {device_type: n}}]     e.g. "1 Survey", "2 Mining outpost"
    systems: {STAR: phase_id}                                 the phase a system is at
    ignore_tags: ["keep", ...]   devices with any of these are invisible to loadouts (never counted, tagged or moved)
    settings: print_missing, need_stock, carriers_return, every_minutes

How a pass works (plan() is pure; the engine turns the plan into jobs):
  1. Count each phased system's devices by type. Devices tagged `to:<star>` count for that star.
  2. Above the loadout → the extras get the `spare` tag. At or below it → local spares lose the tag.
  3. Short → take `spare` devices from other systems (nearest first): they're tagged `to:<star>`
     and the `spare` tag is removed. Still short → print on an autofactory whose stock covers the
     cost (the system's own first); the print is tagged `to:<star>` so it is routed when it comes out.
     With several autofactories in that system, the prints are spread over them evenly by print time.
  4. Delivery: a device tagged for another system flies there itself if it can surge; otherwise a
     surge-capable carrier in its system stows it, flies, and deploys it. On arrival the `to:` tag goes.
Systems without a phase are left alone, except that `spare` devices there can be sent elsewhere.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any

from . import fleets as fl
from . import printqueue as pq
from .automations import SHORT_TIMEOUT, STEP_TIMEOUT, step
from .placement import is_lagrange
from .relaynet import RELAY_TYPES
from .shapes import as_amounts

SPARE = "spare"
COMPONENT_TAG = "component"
STOCK = "stock"     # a keep-in-stock print (stock.py); dropped with `spare` once it's reserved for a system
GATHER = "gather"   # on its way to the spare depot (stays spare on arrival)
# with an `at:` pin: a carrier takes it to that spot, as it would cruise too far there itself (a trip refused over
# Fleets › settings' max cruise, live 2026-10-30: 27925A12 ≈639 AU from ISOLITHOR-1 to the belt). Both go on arrival.
LIFT = "lift"
WORKING = ("mining", "searching", "tracking", "scanning", "collecting", "depositing", "printing", "repairing")
DEFAULT_SETTINGS = {"print_missing": True, "need_stock": True, "carriers_return": True,
                    "every_minutes": 15,
                    "gather_spares": True, "spare_depot": "",
                    "borrow_carriers": False,   # fleetless (spare) carriers may carry device moves (off since 1.496.0, Joe)   # "" = automatic (see spare_depot())
                    "max_cruise_au": 30,
                    "max_supply_ly": 1728.0}   # prints and spares only from within this many ly of the fleet (0 = any)   # a device further than this from its carrier (in-system) is fetched, not flown over


def spare_depot(cfg: dict, devices: list[dict]) -> str | None:
    """Where idle spares are gathered: the chosen system, else a materials 'destination' system with an autofactory,
    else any 'destination' system, else the system with the most autofactories."""
    s = cfg.get("settings") or {}
    if s.get("spare_depot"):
        return str(s["spare_depot"]).upper()
    fac_stars = Counter(star_of(d.get("location")) for d in devices if is_factory(d) and d.get("location")
                        and not any(str(t).startswith("fleet:") for t in d.get("tags") or []))
    dests = sorted({f["home"] for f in fl.destinations(cfg.get("fleets") or [])})
    for st in dests:
        if fac_stars.get(st):
            return st
    if dests:
        return dests[0]
    if fac_stars:
        return sorted(fac_stars.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return None


def gather_points(cfg: dict, devices: list[dict]) -> list[str]:
    """Where idle spares are gathered, each at the nearest of these: the chosen spare depot, else the homes of the
    receiving fleets (materials 'self', owner 2026-10-28), else spare_depot()'s pick."""
    s = cfg.get("settings") or {}
    if s.get("spare_depot"):
        return [str(s["spare_depot"]).upper()]
    homes = sorted({f["home"] for f in fl.destinations(cfg.get("fleets") or [])})
    if homes:
        return homes
    one = spare_depot(cfg, devices)
    return [one] if one else []


def can_travel(d: dict) -> bool:
    """Can fly on its own inside a system (beacons can't: a carrier has to come and pick them up)."""
    cmds = d.get("available_commands")
    if cmds is not None:
        return "travel" in cmds
    if d.get("features") is not None:
        return "cruise" in d["features"]
    return True   # nothing known: assume it can


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def to_tag(star: str) -> str:
    return "to:" + re.sub(r"[^a-z0-9\-_:.]", "", star.lower())[:29]


def at_tag(location: str) -> str:
    """Pin to an exact location (planet, moon, belt, L-point …): `at:<location>`, lower-case, ≤32 chars."""
    return "at:" + re.sub(r"[^a-z0-9\-_:.]", "", location.lower())[:29]


def is_place(code: str) -> bool:
    """Looks like a star or location code (STAR, STAR-3, STAR-BELT-1 …), not e.g. `fleet:prospectors` (seen live
    2026-10-06 as `to:fleet:prospectors` / `at:fleet:prospectors`, typed into a print's deliver-to box)."""
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9\-_.]*", code.lower())) and ":" not in code


def star_slugs(stars) -> dict[str, str]:
    """Tag slug → star, for place_tag_fix (build it once per pass: the catalog has tens of thousands of stars)."""
    return {to_tag(s)[3:]: s for s in stars}


def place_tag_fix(d: dict, stars, fleet_ids: set[str]) -> tuple[list[str], list[str]] | None:
    """`to:` naming a location rather than a system (`to:sol-3`, as typed by hand) reads as a star that doesn't exist:
    it becomes `to:sol` + `at:sol-3` (go to the system, then to that spot). A fleet's id (`to:sol-printing-hub`) stays.
    `stars` is star_slugs(...) (or a set of stars). Returns (add, remove), or None when nothing needs fixing."""
    tags = d.get("tags") or []
    if not any(t.startswith("to:") for t in tags):
        return None
    slugs = stars if isinstance(stars, dict) else star_slugs(stars)
    for t in tags:
        if not t.startswith("to:"):
            continue
        want = t[3:]
        if want in slugs or want in fleet_ids or "-" not in want or not is_place(want):
            continue
        star = slugs.get(want.split("-")[0])
        if not star:
            continue
        add = [x for x in (to_tag(star), at_tag(want)) if x not in tags]
        if any(x.startswith("at:") for x in tags if x != at_tag(want)):
            add = [x for x in add if not x.startswith("at:")]   # an existing pin wins
        return add, [t]
    return None


def delivery_tags(d: dict, dest: str, fleet_homes: dict[str, str] | None = None) -> tuple[list[str], list[str], str | None]:
    """Hand delivery (Joe 2026-11-07): the tags that make logistics take device `d` to `dest`, a star (`SOL`) or a spot
    in a system (`SOL-3`, `SOLARES-BELT-1`). Another system gets `to:<star>` (the loadout pass carries it there), a spot
    gets `at:<spot>` too (sent or carried to it in that system, as print pins are). Earlier to:/at:/lift tags, spare,
    stock and gather go; so does its fleet: tag unless `dest` is in the fleet's home (a stationed fleet would retag it to
    its home). Returns (add, remove, why not) — `why not` set when it can't or needn't go."""
    dest = (dest or "").strip().upper()
    if not dest or not is_place(dest):
        return [], [], f"{dest or 'nothing'} isn't a star or location code (e.g. SOL, SOL-3, FALQUORYX-BELT-1)"
    tags = d.get("tags") or []
    if is_component(d) or for_contract(d):
        return [], [], "reserved for a print or a contract (remove its component / contract: tag first)"
    star, loc, here = star_of(dest), (dest if "-" in dest else None), d.get("location")
    if (loc and here == loc) or (not loc and here and star_of(here) == star and not pinned_at(d)):
        return [], [], f"already at {dest}"
    want = ([to_tag(star)] if not here or star_of(here) != star else []) + ([at_tag(loc)] if loc else [])
    fleet = next((t for t in tags if t.startswith("fleet:")), None)
    drop = {t for t in tags if t.startswith(("to:", "at:")) or t in (LIFT, SPARE, STOCK, GATHER)}
    if fleet and star_of((fleet_homes or {}).get(fleet) or "") != star:   # fleet_homes: fleet: tag -> home
        drop.add(fleet)
    add = [t for t in want if t not in tags]
    remove = sorted(drop - set(want))
    return add, remove, None if add or remove else f"already tagged for {dest}"


def delivery_clear_tags(d: dict) -> list[str]:
    """Cancel a hand delivery: the to: / at: / lift tags to take off."""
    return sorted(t for t in d.get("tags") or [] if t.startswith(("to:", "at:")) or t == LIFT)


def pinned_at(d: dict) -> str | None:
    """The location a device is pinned to (`at:` tag), upper-case like the game's codes."""
    return next((t[3:].upper() for t in d.get("tags") or [] if t.startswith("at:") and len(t) > 3 and is_place(t[3:])), None)


def lifted(d: dict) -> bool:
    """Waiting for a carrier to take it to its `at:` pin (LIFT)."""
    return LIFT in (d.get("tags") or []) and bool(pinned_at(d))


def home_tag(star: str) -> str:
    return "home:" + re.sub(r"[^a-z0-9\-_:.]", "", star.lower())[:27]


def home_of(d: dict, stars: set[str]) -> str | None:
    """The system a device belongs to (`home:<star>` tag), matched back to a known star code.
    With more than one home tag (shouldn't happen), the one for the system it's in wins."""
    homes = []
    for t in d.get("tags") or []:
        if t.startswith("home:"):
            want = t[5:]
            homes.append(next((s for s in stars if home_tag(s)[5:] == want), want.upper()))
    if not homes:
        return None
    here = star_of(d.get("location"))
    return here if here in homes else homes[0]


def bound_for(d: dict, stars: set[str], fleets: dict[str, str] | None = None) -> str | None:
    """The star a device is tagged to go to (`to:<star>`), matched back to a known star code. A fleet's id
    (`to:sol-printing-hub`, seen live 2026-10-11 and sent to "SOL-PRINTING-HUB": Invalid destination format) means
    that fleet's home."""
    for t in d.get("tags") or []:
        if t.startswith("to:") and is_place(t[3:]):
            want = t[3:]
            if want in (fleets or {}):
                return fleets[want] or None
            if want.upper() in stars and to_tag(want.upper())[3:] == want:   # the usual case, without a pass over the catalog
                return want.upper()
            return next((s for s in stars if to_tag(s)[3:] == want), want.upper())
    return None


def normalize(cfg: Any) -> dict:
    cfg = dict(cfg or {})
    cfg.setdefault("phases", [])         # the templates
    cfg.setdefault("ignore_tags", [])
    cfg.setdefault("fleets", [])         # filled in by the engine (Engine.loadout_cfg)
    if (cfg.get("systems") or cfg.get("roles")) and not cfg.get("fleets_migrated"):
        # a config from before stationed fleets (e.g. an old diagnostics snapshot): read it the new way
        cfg, fleets, _ = fl.migrate(cfg, cfg["fleets"])
        cfg["fleets"] = [fl.resolve_template(f, cfg) for f in fleets]
    s = {**DEFAULT_SETTINGS, **(cfg.get("settings") or {})}
    if not s.get("supply_range_v2"):   # 1.47.1: the default went from 15 to 100 ly; a saved 15 was the old default
        if s.get("max_supply_ly") == 15:
            s["max_supply_ly"] = DEFAULT_SETTINGS["max_supply_ly"]
        s["supply_range_v2"] = True
    if not s.get("supply_range_v3"):   # 1.240.0: the default went from 100 ly to the sector range (logistics.SECTOR_RANGE_LY)
        if s.get("max_supply_ly") == 100:
            s["max_supply_ly"] = DEFAULT_SETTINGS["max_supply_ly"]
        s["supply_range_v3"] = True
    cfg["settings"] = s
    cfg["phases"] = sorted(cfg["phases"], key=lambda p: (p.get("order", 0), p.get("name", "")))
    return cfg


def stationed_fleets(cfg: dict) -> list[dict]:
    """Fleets the loadout pass keeps at their loadout in their home system, ordered by (home, id)."""
    return sorted((f for f in cfg.get("fleets") or [] if fl.stationed(f)), key=lambda f: (f["home"], f["id"]))


def worked_systems(cfg: dict) -> set[str]:
    """Systems that are home to a stationed fleet: only that fleet works them, so mining and explore missions can't
    target them, though fleets may pass through or wait there."""
    return fl.worked_systems(cfg.get("fleets") or [])


def template(cfg: dict, tid: str | None) -> dict | None:
    return next((p for p in cfg.get("phases") or [] if p.get("id") == tid), None) if tid else None


def _dist(a: str, b: str, pos: dict[str, dict]) -> float:
    from .wormhole import route_ly   # through a wormhole gate when shorter (2026-12-03)
    return route_ly(a, b, pos)


def _idle(d: dict) -> bool:
    return str(d.get("status") or "").startswith(("idle", "stowed", "inactive", "stationary"))


def _cap(d: dict) -> float:
    try:
        v = float(d.get("operational_capacity"))
        return v * 100 if v <= 1 else v
    except (TypeError, ValueError):
        return 100.0


def can_surge(d: dict) -> bool:
    return "surge" in (d.get("features") or []) and "travel" in (d.get("available_commands") or ["travel"])


FILL_ORDER = ("controller", "survey_drone", "mining_drone")


def fill_rank(device_type: str | None) -> int:
    """Order in which shortfalls are filled (spares, then prints): AMI controllers, survey drones, mining drones, the rest."""
    t = device_type or ""
    for i, k in enumerate(FILL_ORDER):
        if k in t:
            return i
    return len(FILL_ORDER)


PLACED_TYPES = ("ftl_beacon", "ftl_relay", "deep_space_relay_station")


def assigned(d: dict) -> bool:
    """A device given a destination (a `to:` / `at:` pin, e.g. by a locker request) that isn't just being gathered at
    the spare depot: it's no longer spare."""
    tags = d.get("tags") or []
    return GATHER not in tags and any(t.startswith(("to:", "at:")) for t in tags)


def placed(d: dict) -> bool:
    """A beacon or relay deployed and working at a location (monitoring / relaying): it stays where it is — never
    spare, never sent to fill a shortfall or gathered at the depot. Stowed ones (a survey crew's next drops) count as usual.
    One tagged `to:` another system isn't placed: it's waiting for its carrier (live 2026-10-23: beacons come out of the
    printer monitoring, and 22 ordered ones sat at the SOLARES and FALQUORYX belts for two days, unseen by the planner).
    Nor is one pinned (`at:`) somewhere else: a carrier takes it there (a beacon left at a relay's L4 point is pinned to
    the civilization's body by the civ beacon pass)."""
    here = to_tag(star_of(d.get("location")))[3:]
    pin = pinned_at(d)
    return ((d.get("device_type") or "") in PLACED_TYPES and bool(d.get("location")) and pin in (None, d.get("location"))
            and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")
            and str(d.get("status") or "").startswith(("monitoring", "relaying"))
            and not any(t.startswith("to:") and t[3:] != here for t in d.get("tags") or []))


def relaying_stars(devices: list[dict], exclude: set[str] | frozenset = frozenset()) -> set[str]:
    """Systems where a relay of ours is switched on (status relaying), not counting the `exclude` devices."""
    return {star_of(d.get("location")) for d in devices if (d.get("device_type") or "") == "ftl_relay"
            and d.get("location") and d.get("device_code") not in exclude and str(d.get("status") or "").startswith("relaying")}


def relays_on(devices: list[dict]) -> dict[str, set[str]]:
    """System → the relays of ours switched on there. `relays_on(devices).get(star, set()) - {code}` asks whether
    another relay covers the system, for many relays at once (relaying_stars walks the whole device list each time)."""
    out: dict[str, set[str]] = defaultdict(set)
    for d in devices:
        if (d.get("device_type") or "") == "ftl_relay" and d.get("location") and str(d.get("status") or "").startswith("relaying"):
            out[star_of(d["location"])].add(d.get("device_code"))
    return out


def survey_cargo(devices: list[dict], fleets: list[dict]) -> set[str]:
    """An explore fleet's relays and beacons: carried to be dropped one per new system, so the placement step and the
    wake-up rule leave them alone while they wait at home (seen live 2026-10-09: three Surveyors relays printed in
    FALQUORYX were each sent to its L4 point and switched on)."""
    tags = {fl.fleet_tag(f["id"]) for f in fleets or [] if f.get("role") == "explore"}
    return {d["device_code"] for d in devices if (d.get("device_type") or "") in PLACED_TYPES
            and tags & set(d.get("tags") or [])}


def is_component(d: dict) -> bool:
    """Kept for a print that uses it up (components.py): it goes to / stays at that factory, no fleet takes it."""
    return "component" in (d.get("tags") or [])


def tag_remove_fixes(devices: list[dict], cfg: dict, ignore: set, hosts: dict, tag_remove: dict) -> None:
    """Tags the Tags & controllers check used to list as "not handled" forever (Joe 2026-11-22), dropped by the plan:
    • to:<star> on a beacon or relay already working in that star: placed devices aren't the planner's, so no arrival
      step ever cleared it (live: relays relaying at VALRETHIEL, VELFAROM, LARPHLLAO, ZANHERAR, a beacon at SHINGSSA);
    • a fleet: tag naming no fleet (the planner ignores such a device for good);
    • a to:/at: tag that isn't a location (ignored everywhere);
    • more than one fleet tag: the first stays (the one the planner already counts it for; a controller of another
      fleet then lets it go by the usual rule)."""
    every = {fl.fleet_tag(f["id"]) for f in cfg.get("fleets") or [] if f.get("id")}
    for d in devices:
        code, tags = d.get("device_code"), list(d.get("tags") or [])
        if not code or ignore & set(tags) or code in (hosts or {}):
            continue
        rem = tag_remove[code]
        here = star_of(d.get("location"))
        if placed(d) and here and not for_contract(d):
            rem.update(t for t in tags if t == to_tag(here))
        rem.update(t for t in tags if t.startswith(("to:", "at:")) and not is_place(t[3:]))
        ftags = [t for t in tags if t.startswith("fleet:")]
        rem.update(t for t in ftags if t not in every)
        known = [t for t in ftags if t in every]
        rem.update(known[1:])


def for_contract(d: dict) -> bool:
    """Tagged for a contract (contractsupply.py): it goes to / stays at the contract's location, no fleet takes it."""
    return any(str(t).startswith("contract:") for t in d.get("tags") or [])


def priority_devices(devices: list[dict], job_pins: set[str] | frozenset = frozenset()) -> set[str]:
    """Devices whose collection goes ahead of everything but evacuations (Joe 2026-11-13): components pinned to a
    factory that is waiting for their type, devices paying a deal at a priority star (logistics.PRIORITY_STARS:
    Sol's shops cycle and sell out), and devices pinned where a running station job needs them (`job_pins`,
    stations.urgent_pins; Joe 2026-11-17). Only those not there yet."""
    from .logistics import PRIORITY_STARS
    awaited: set[tuple[str, str]] = set()
    for f in devices:
        wf = (f.get("waiting_for") or {}).get("components")
        if isinstance(wf, dict) and f.get("location"):
            awaited.update((f["location"], t) for t in wf)
    out: set[str] = set()
    for d in devices:
        pin, here = pinned_at(d), d.get("location") or ""
        if is_component(d) and pin and pin != here and (pin, d.get("device_type")) in awaited:
            out.add(d["device_code"])
        elif pin and pin in job_pins and pin != here:
            out.add(d["device_code"])
        elif for_contract(d):
            tags = d.get("tags") or []
            dest = star_of(pin) if pin else next((s for s in PRIORITY_STARS if to_tag(s) in tags), "")
            if dest in PRIORITY_STARS and star_of(here) != dest:
                out.add(d["device_code"])
    return out


# printers that only make one class of device (live 2026-11-03: a crystal synthesis lab, features print + epitaxy,
# answered "This printer can only fabricate epitaxy-class devices" to relay and beacon prints): never a general factory
CLASS_FEATURES = {"epitaxy"}
CLASS_PRINTERS: set[str] = set()   # device types the game refused a print on that way (kv class_printers)
CLASS_RE = re.compile(r"can only fabricate", re.I)
# the blueprint feature a class-limited printer makes (Joe 2026-11-12: epitaxy printers print exotic blueprints only)
CLASS_BLUEPRINT = {"epitaxy": "exotic"}
# device types a class-limited printer makes whatever their blueprint's features (Joe 2026-11-18: a resonance barge is
# grown by epitaxial deposition): only that class's printers take them
CLASS_TYPES = {"epitaxy": {"resonance_barge"}}
# set once a general printer refused an exotic print (kv exotic_class_only): exotic prints then go to class printers only
EXOTIC_CLASS_ONLY: list[bool] = [False]


def print_class(d: dict) -> str | None:
    """The one class of device this printer makes ("epitaxy"), or None for a general printer."""
    f = CLASS_FEATURES & set(d.get("features") or [])
    if f:
        return sorted(f)[0]
    return "epitaxy" if (d.get("device_type") or "") in CLASS_PRINTERS else None


def is_class_bp(bp: dict | None) -> bool:
    """A blueprint only a class-limited printer may be asked for (exotic, the epitaxy class)."""
    return bool(set(CLASS_BLUEPRINT.values()) & set((bp or {}).get("features") or [])) or _class_type(bp)


def _class_type(bp: dict | None) -> bool:
    t = (bp or {}).get("device_type") or ""
    return any(t in ts for ts in CLASS_TYPES.values())


def can_make(d: dict, bp: dict | None) -> bool:
    """Whether printer `d` takes a print of blueprint `bp`: a class-limited printer only its class's blueprints (an
    unknown blueprint counts as no), a general one everything, exotic too until the game refuses one."""
    cls = print_class(d)
    if cls:
        return (CLASS_BLUEPRINT.get(cls, cls) in set((bp or {}).get("features") or [])
                or (bp or {}).get("device_type") in CLASS_TYPES.get(cls, ()))
    return not _class_type(bp) and not (EXOTIC_CLASS_ONLY[0] and is_class_bp(bp))


def is_factory(d: dict) -> bool:
    """An autofactory, or another printer that works a queue (an orbital foundry, live 2026-11-19). Not a vessel: it lists enqueue_print but only prints through
    its replicant, one at a time (seen live 2026-10-09: a fleet's replenishment print queued on a heaven vessel instead
    of the system's autofactories, and never printed). Not a printer limited to one class of device either."""
    t = d.get("device_type") or ""
    if for_contract(d):   # goods for a contract print nothing (Joe 2026-11-24: structural fabricator 94700A36 took relays)
        return False
    if "autofactory" in t:
        return True
    if "vessel" in t or t in CLASS_PRINTERS or CLASS_FEATURES & set(d.get("features") or []):
        return False
    return "enqueue_print" in (d.get("available_commands") or [])


def queue_pool(d: dict) -> tuple:
    """The shared app queue a printer feeds from (Joe 2026-11-20): every general factory at one spot (autofactories,
    orbital foundries, structural fabricators) shares one, and the epitaxy printers there another."""
    if not d.get("location"):
        return (d.get("device_code"),)
    return (d.get("location"), print_class(d) or "general")


def is_printer(d: dict) -> bool:
    """Any printer working a queue, class-limited ones included (is_factory leaves those out)."""
    t = d.get("device_type") or ""
    return "autofactory" in t or ("vessel" not in t and "enqueue_print" in (d.get("available_commands") or []))


def in_service(d: dict) -> bool:
    """A printer that can take prints now: deployed (not compacted, stowed, towed or flying) and not itself goods for a
    contract. Live 2026-11-17: autofactory 7C5D7A36, compacted at SOLARES-BELT-1 as payment for a RASTUBAN-2 contract,
    was given two contract prints that sat in its queue while its four neighbors stood idle."""
    st = str(d.get("status") or "")
    return not (d.get("folded") or st.startswith(("compact", "unfurl", "stowed", "attach", "travel", "moving", "cruis", "surg"))
                or d.get("stowed_in_device_code") or d.get("attached_to_device_code") or for_contract(d))


def plan(cfg: dict, devices: list[dict], blueprints: list[dict], inventory: dict[str, dict], stars: dict[str, dict],
         replicant_hosts: dict[str, str], busy: set[str], orders: list[dict], stowed_map: dict[str, list[str]],
         only: set[str] | None = None, open_sites: dict[str, int] | None = None, protect: set[str] | None = None,
         geo: dict[str, dict] | None = None, commandable: set[str] | None = None,
         stuck: dict[str, str] | None = None, dispatch: Any = None, job_pins: set[str] | frozenset = frozenset()) -> dict:
    """Work out what to tag, print and move. `commandable`: systems you can give commands in (an active relay network's
    coverage, or a replicant there — relaynet.coverage); a delivery anywhere else rides a vessel hosting a replicant, or
    waits (owner's rule, 2026-10-12: outside the network nothing arrives unaccompanied). `only`: limit shortfall filling to these stars.
    `open_sites`: star → open mining sites on its belts (recently read); a system known to have none gets no extra
    mining drones (they'd sit idle) until sites open."""
    open_sites = open_sites or {}
    protect = protect or set()   # devices that must stay where they are (e.g. the beacon at a civilization's body)
    # a carrier towing or holding a replicant's host (a surge platform with a populated matrix container attached)
    # counts as a replicant vessel everywhere below (owner 2026-10-23); `hosted` keeps the direct hosts for travel
    from .logistics import riding_hosts
    hosted, replicant_hosts = replicant_hosts, riding_hosts(devices, replicant_hosts)
    cfg = normalize(cfg)
    s = cfg["settings"]
    ignore = set(cfg["ignore_tags"])
    known_stars = set(stars) | {star_of(d.get("location")) for d in devices} | {f.get("home") for f in cfg["fleets"] if f.get("home")}
    fleet_homes = {f["id"]: f.get("home") for f in cfg["fleets"] if f.get("id")}
    pos = {k: (v or {}).get("position") or {} for k, v in stars.items()}
    bps = {b["device_type"]: b for b in blueprints}
    stowed_in = {c: carrier for carrier, kids in (stowed_map or {}).items() for c in kids}
    for d in devices:  # the device list says it directly
        if d.get("stowed_in_device_code") or d.get("attached_to_device_code"):
            stowed_in[d["device_code"]] = d.get("stowed_in_device_code") or d.get("attached_to_device_code")

    groups = stationed_fleets(cfg)           # fleets kept at their loadout in their home system, by (home, id)
    by_tag = {fl.fleet_tag(f["id"]): f for f in groups}
    # members of an unstationed fleet whose recall had no carrier to board (Joe 2026-11-24): pinned to:<hub>, they're
    # the planner's to deliver until they're there (engine_fleets._end_carrierless_recall)
    carried = {fl.fleet_tag(f["id"]): (f.get("mission") or {})["carried_to"] for f in cfg["fleets"]
               if f.get("id") and f not in groups and (f.get("mission") or {}).get("status") == "done"
               and (f.get("mission") or {}).get("carried_to")}
    # logistics fleets (logistics.py) carry everyone's devices: their carriers join the delivery pool, and are picked first
    logistics_tags = {fl.fleet_tag(f["id"]) for f in cfg["fleets"] if f.get("role") == "logistics" and f.get("id")}

    # a bootstrap's heaven vessel does its mass transport (owner 2026-10-25): once the hub stands it carries the
    # outposts' kits, though it hosts the replicant and its bootstrap fleet isn't stationed
    boot_vessels = {f["boot"]["vessel"]: f"boot:{f['id']}" for f in cfg.get("fleets") or []
                    if f.get("role") == "bootstrap" and (f.get("boot") or {}).get("vessel")
                    and f["boot"].get("stage") in ("outposts", "operate") and not f["boot"].get("paused")}

    def fam(d: dict | None) -> str | None:
        """A bootstrap's devices carry boot:<id> (bootstrap.py): they're only ever used by that bootstrap's fleets, and
        its fleets use nothing else — no spares, factories or carriers lent either way."""
        return boot_vessels.get((d or {}).get("device_code")) or next((t for t in (d or {}).get("tags") or [] if t.startswith("boot:")), None)

    def fleet_fam(tag: str | None) -> str | None:
        f = by_tag.get(tag or "")
        return f"boot:{f['family']}" if f and f.get("family") else None

    homes_of = defaultdict(list)             # star -> its stationed fleets
    for f in groups:
        homes_of[f["home"]].append(f)

    def fleet_tag_of(d: dict) -> str | None:
        return next((t for t in d.get("tags") or [] if t.startswith("fleet:")), None)

    def visible(d: dict) -> bool:
        """Ignored devices, the replicants' vessels and the devices of fleets that aren't stationed (on a mission, or
        never stationed) are left out; a stationed fleet's devices and fleetless devices are the planner's."""
        tags = set(d.get("tags") or [])
        f = fleet_tag_of(d)
        if placed(d) and not (f in by_tag and by_tag[f]["home"] == star_of(d.get("location"))):
            return False   # a beacon / relay at work where it is: not the planner's to count, spare or move
        return not (ignore & tags) and d.get("device_code") not in replicant_hosts and (
            not f or f in by_tag or (f in carried and to_tag(carried[f]) in tags))
    # A stationed fleet's device tagged to:<old home> (e.g. printed before the fleet moved) goes to its current home.
    # Seen live 2026-10-07: Miner 1's observatory still tagged to:kelmornea after the fleet moved to LARSELAN.
    retag: dict[str, tuple[str, str]] = {}
    fixed = []
    for d in devices:
        f = by_tag.get(fleet_tag_of(d) or "")
        dest = bound_for(d, known_stars, fleet_homes)
        if f and dest and dest != f["home"] and not d.get("location_stale"):
            retag[d["device_code"]] = (to_tag(dest), to_tag(f["home"]))
            # `_was_to`: the game still has the old tag until a step drops it — a move or arrival step does (its tag
            # step replaces the planner's; snapshot 2026-11-01: Miner_1's rigs kept to:anoaaieon at SOLFAMAR and got a
            # new "arrived" job every pass)
            d = {**d, "tags": [t for t in d.get("tags") or [] if t != to_tag(dest)] + [to_tag(f["home"])],
                 "_was_to": to_tag(dest)}
        fixed.append(d)
    devices = fixed
    # a relay bound for a system that already has one relaying, or a second one bound for the same system, isn't sent:
    # it's made spare where it waits (owner 2026-10-21: mark them before they're delivered). One already on a running
    # job, or already aboard a carrier, keeps its trip (spared on arrival instead).
    unbind: dict[str, str] = {}
    relaying_now = relaying_stars(devices)
    bound_relays: dict[str, list[dict]] = defaultdict(list)
    for d in devices:
        dest = bound_for(d, known_stars, fleet_homes)
        # a print's component or a contract's relay isn't for the network: it goes where it's pinned (snapshot
        # 2026-11-03 23:43: relays for FALQUORYX's relay stations were unbound at SOLARES and both queues waited)
        if (dest and (d.get("device_type") or "") == "ftl_relay" and not fleet_tag_of(d) and to_tag(dest) in (d.get("tags") or [])
                and not str(d.get("status") or "").startswith("relaying") and not is_component(d) and not for_contract(d)
                and not (pinned_at(d) and star_of(pinned_at(d)) == dest)):   # pinned to a spot there (a hand delivery): it goes
            bound_relays[dest].append(d)
    for dest, ds in bound_relays.items():
        moving_ = lambda x: x["device_code"] in busy or bool(x.get("stowed_in_device_code") or x.get("attached_to_device_code"))  # noqa: E731
        ds = sorted(ds, key=lambda x: (not moving_(x), star_of(x.get("location")) != dest, x["device_code"]))  # there first
        for i, d in enumerate(ds):
            if moving_(d) or (dest not in relaying_now and i == 0):
                continue
            unbind[d["device_code"]] = to_tag(dest)
    if unbind:
        devices = [{**d, "tags": [t for t in d.get("tags") or [] if t != unbind[d["device_code"]]] + [SPARE]}
                   if d["device_code"] in unbind else d for d in devices]
    pool = [d for d in devices if visible(d)]
    stale = [d for d in pool if d.get("location_stale") or not (d.get("location") or d.get("stowed_in_device_code")
                                                                   or d.get("attached_to_device_code"))]
    loc_of = {d.get("device_code"): d.get("location") for d in devices}
    busy = set(busy)
    job_busy = set(busy)   # used by a running job (as opposed to busy because of what it's doing right now)
    for d in devices:
        if d.get("in_control_range") is False:  # out of comms range: can't be commanded right now
            busy = set(busy) | {d.get("device_code")}
        if str(d.get("status") or "").startswith(("tracking", "searching")):  # moving it would close its site
            busy = set(busy) | {d.get("device_code")}
        if d.get("location_stale"):  # last known position only (partial snapshot): count it, don't command it
            busy = set(busy) | {d.get("device_code")}
    dark = {d.get("device_code") for d in devices if d.get("in_control_range") is False}
    for d in devices:   # aboard a carrier out of comms range: nobody can let it off (live 2026-11-25: relay station
        # BB89F788 hung on stowed surge plate 25876BE0 at FALQUORYX-1-L4; 07B7A647's run to fetch it failed every hour)
        if (d.get("attached_to_device_code") or d.get("stowed_in_device_code")) in dark - {None}:
            busy = set(busy) | {d.get("device_code")}
    on_busy: dict[str, str] = {}   # aboard a carrier a running job holds: it goes where the carrier goes, not before
    for d in devices:
        c = d.get("attached_to_device_code") or d.get("stowed_in_device_code")
        if c and c in job_busy and d.get("device_code") not in job_busy:
            on_busy[d["device_code"]] = c
            busy = set(busy) | {d.get("device_code")}

    def ctrl_star(d: dict) -> str | None:
        c = d.get("controller_device_code")
        return star_of(loc_of.get(c)) if c and loc_of.get(c) else None

    by_code_all = {d.get("device_code"): d for d in devices}

    def is_ferry_ctrl(code: str | None) -> bool:
        c = by_code_all.get(code) or {}
        return "transport" in (c.get("device_type") or "") and (
            ((c.get("ami_directive") or {}).get("name") == "ferry") or FERRY_TAG in (c.get("tags") or []))

    def ferry_side(d: dict) -> bool:
        """Part of the ferry (its freighters, drones, taxi plates): it belongs to the ferry, never to a fleet or spare."""
        return (FERRY_TAG in (d.get("tags") or []) or "taxi" in (d.get("tags") or []) or d.get("taxi_mode") == "taxi"
                or is_ferry_ctrl(d.get("controller_device_code")))

    def unassigned_star(d: dict) -> str | None:
        """The system a fleetless device counts for: where its controller has adopted it, else an old `home:` tag
        (devices from before stationed fleets), else where it is."""
        cs = ctrl_star(d)
        if cs and (cs == star_of(d.get("location")) or is_ferry_ctrl(d.get("controller_device_code"))):
            return cs   # adopted where it is, or one of a ferry's devices: it belongs to the controller's system
        return home_of(d, known_stars) or star_of(d.get("location")) or None
    report: dict[str, dict] = {}
    tag_add: dict[str, set] = defaultdict(set)
    tag_remove: dict[str, set] = defaultdict(set)
    moves: dict[str, str] = {}        # device -> destination star
    for d in devices:   # leftover spare tags on placed relays go (seen live 2026-10-08: 13 working beacons tagged spare);
        # a placed fleetless beacon without a destination keeps it: the civ beacon pass tags redundant ones spare so a vessel can
        # take them to a civilization's body (removing it here made the two passes flap, live 2026-10-22)
        tags = d.get("tags") or []
        if (SPARE in tags and not (ignore & set(tags))
                and ((placed(d) and (d.get("device_type") != "ftl_beacon" or fleet_tag_of(d))) or assigned(d))):
            tag_remove[d["device_code"]].add(SPARE)
    tag_remove_fixes(devices, cfg, ignore, replicant_hosts, tag_remove)
    # an explore fleet's relay switched on at home (before survey_cargo kept them aboard) stays as the system's relay and
    # leaves the fleet — the first one where no other relay of ours works; the others go with the fleet next mission
    cargo = survey_cargo(devices, cfg["fleets"])
    covered = relaying_stars(devices, cargo)
    for d in sorted((x for x in devices if x["device_code"] in cargo and placed(x)
                     and (x.get("device_type") or "") == "ftl_relay"), key=lambda x: x["device_code"]):
        st = star_of(d.get("location"))
        if st in covered or not is_place(d.get("location") or ""):
            continue
        covered.add(st)
        tag_remove[d["device_code"]].update(t for t in d.get("tags") or [] if t.startswith("fleet:"))
        tag_add[d["device_code"]].add(at_tag(d["location"]))
    for code, (old_t, new_t) in retag.items():
        tag_remove[code].add(old_t)
        tag_add[code].add(new_t)
    for code, old_t in unbind.items():
        tag_remove[code].add(old_t)
        tag_add[code].add(SPARE)
    assign: dict[str, str] = {}       # device -> fleet tag it joins (set by its move, or straight away)
    unmet: list[dict] = []

    # incoming to each fleet: members on their way home, plus prints ordered for it
    incoming: dict[str, Counter] = defaultdict(Counter)
    sent_spare: list[str] = []   # spares sent to a hub's stock (`gather` + `to:`, stock.py): they stay spare there
    for d in pool:
        dest = bound_for(d, known_stars, fleet_homes)
        if dest and star_of(d.get("location")) != dest:
            moves[d["device_code"]] = dest
            if GATHER in (d.get("tags") or []) and SPARE in (d.get("tags") or []) and not fleet_tag_of(d):
                sent_spare.append(d["device_code"])
            f = by_tag.get(fleet_tag_of(d) or "")
            if (not fleet_tag_of(d) and GATHER not in (d.get("tags") or []) and homes_of.get(dest) and not for_contract(d)
                    and not is_component(d)):
                f = homes_of[dest][0]   # sent before stationed fleets (no fleet tag yet): it joins the fleet there on arrival
            if f and f["home"] == dest:
                incoming[f["id"]][d.get("device_type")] += 1
    pending: dict[tuple[str, str], list[dict]] = defaultdict(list)   # (fleet, type) -> its prints not out yet
    for o in orders:
        fid = o.get("fleet") or next((f["id"] for f in homes_of.get(o.get("star") or "", [])), None)
        if fid:
            incoming[fid][o["device_type"]] += 1
            if not o.get("device_code") and o.get("factory"):
                pending[(fid, o["device_type"])].append(o)

    def members(f: dict) -> list[dict]:
        """A stationed fleet's devices, wherever they are right now (a carrier out on a delivery still counts at home).
        One on its way somewhere else doesn't; one on its way home counts once it has arrived (until then: incoming)."""
        tag = fl.fleet_tag(f["id"])
        out = []
        for d in pool:
            if fleet_tag_of(d) != tag:
                continue
            dest = bound_for(d, known_stars, fleet_homes)
            if dest and not (dest == f["home"] and star_of(d.get("location")) == dest):
                continue
            out.append(d)
        return out

    # fleetless devices each stationed fleet may take: in its home system, not spare, not on the way elsewhere
    unassigned: dict[str, list[dict]] = defaultdict(list)
    for d in pool:
        if fleet_tag_of(d) or d["device_code"] in replicant_hosts or for_contract(d) or is_component(d):
            continue   # a device on its way to (or kept at) a contract's location, or a print's component, isn't the fleet there's to take
        tags = set(d.get("tags") or [])
        dest = bound_for(d, known_stars, fleet_homes)
        if dest and star_of(d.get("location")) != dest and not ferry_side(d):
            continue
        if not dest and SPARE in tags and not home_of(d, known_stars):
            continue  # spare = belongs to no fleet until it's sent somewhere (one that has arrived counts there)
        st = unassigned_star(d) if ferry_side(d) else (dest or unassigned_star(d))
        if st in homes_of:
            unassigned[st].append(d)

    made_spare: set[str] = set()   # extras this pass: tagged spare and let go by their controller
    taken: set[str] = set()        # fleetless devices a fleet takes this pass

    def pinned(d: dict) -> bool:
        """Can't be made spare: busy (tracking a site, mid-job, out of range), protected, or the ferry's."""
        return d["device_code"] in busy or d["device_code"] in protect or ferry_side(d) or placed(d)

    # 1-2: per stationed fleet: count, mark extras as spare, take fleetless devices at home, un-spare what's needed
    donors: dict[str, list[dict]] = defaultdict(list)  # type -> spare devices anywhere
    from . import wards
    warded = wards.foreign(stars, devices)   # another player's ward or hub: nothing of ours can mine there
    # a replicant's vessel tagged into a fleet is a member: it counts toward the loadout, though the planner never
    # moves, spares or swaps it (seen live 2026-10-08: SOL's heaven_vessel, hosting a replicant, wasn't counted and a
    # second one was printed for the fleet)
    riders: dict[str, Counter] = defaultdict(Counter)
    for d in devices:
        if d.get("device_code") in replicant_hosts and fleet_tag_of(d) in by_tag and not (ignore & set(d.get("tags") or [])):
            riders[fleet_tag_of(d)][d.get("device_type") or "device"] += 1
    # members on their way home that haven't left yet (no carrier, no job): a fleet already at its count without them
    # lets the surplus go where it waits (live 2026-10-27: Delta Force had 7 of 8 miners home and 4 more waiting in
    # ISOLITHOR for a carrier to ANLOREN)
    waiting_in: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for d in pool:
        f = by_tag.get(fleet_tag_of(d) or "")
        dest = bound_for(d, known_stars, fleet_homes)
        if (f and dest == f["home"] and d.get("location") and star_of(d["location"]) != dest and d["device_code"] not in busy
                and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code") and not for_contract(d)
                and not pinned_at(d) and str(d.get("status") or "").startswith("idle")):
            waiting_in[(f["id"], d.get("device_type") or "device")].append(d)
    for f in groups:
        star, fid, tag = f["home"], f["id"], fl.fleet_tag(f["id"])
        mine = members(f)
        free = [d for d in unassigned.get(star, []) if d["device_code"] not in taken and fam(d) == fleet_fam(tag)]
        rows = []
        wants = fl.station_wants(f)
        for t in sorted(wants):  # types the loadout doesn't mention are "don't care": never spare, never filled
            want = int(wants.get(t) or 0)
            ride = min(want, riders[tag][t])   # the replicants' vessels in the fleet fill part of the loadout
            want -= ride
            have = [d for d in mine if (d.get("device_type") or "device") == t] + \
                   [d for d in free if (d.get("device_type") or "device") == t]
            ward_hold = star in warded and t in wards.MINING_TYPES and want > len(have)
            if ward_hold:   # home warded by another player: send no more miners (the ones there stay)
                want = len(have)
            inc = incoming[fid][t]
            wait = sorted(waiting_in.get((fid, t), []), key=lambda d: d["device_code"])
            for d in wait[:max(0, min(len(wait), len(have) + inc - want))]:
                code = d["device_code"]
                moves.pop(code, None)
                made_spare.add(code)
                tag_add[code].add(SPARE)
                tag_remove[code].update({tag} | {x for x in d.get("tags") or [] if x.startswith(("to:", "home:"))})
                inc -= 1
            surplus = max(0, len(have) - want)
            # who stays: members first, then non-spare, controller-run, already tagged home here (from before stationed
            # fleets), at home, busy ones (can't be moved anyway), then idle-less-healthy last
            # (seen live: FALQUORYX's home-tagged autofactory was about to be made spare in favor of a fresh untagged one)
            # a controller running the fleet's drones stays over an empty one (Surveyor 6, 2026-11-10: the one made
            # spare kept all 8 survey drones)
            ranked = sorted(have, key=lambda d: (fleet_tag_of(d) != tag, SPARE in (d.get("tags") or []),
                                                 -sum(1 for x in devices if x.get("controller_device_code") == d["device_code"]),
                                                 not d.get("controller_device_code"),
                                                 home_tag(star) not in (d.get("tags") or []),
                                                 star_of(d.get("location")) != star,
                                                 d["device_code"] not in busy, _idle(d), -_cap(d), d["device_code"]))
            keep, extra = ranked[:len(have) - surplus], ranked[len(have) - surplus:]
            stuck = [d for d in extra if fleet_tag_of(d) == tag and pinned(d)]
            if stuck:   # a member that can't be let go stays
                extra = [d for d in extra if d not in stuck]
                keep = keep + stuck
            for d in keep:
                code, tags = d["device_code"], set(d.get("tags") or [])
                if SPARE in tags:
                    tag_remove[code].add(SPARE)
                if fleet_tag_of(d) != tag:   # a fleetless device here joins the fleet
                    taken.add(code)
                    tag_add[code].add(tag)
                    assign[code] = tag
                tag_remove[code].update(x for x in tags if x.startswith("home:"))
            for d in extra:
                if fleet_tag_of(d) != tag:
                    continue  # fleetless: another fleet here may take it; if none does, it's made spare below
                code, tags = d["device_code"], set(d.get("tags") or [])
                made_spare.add(code)   # spare: it leaves the fleet and belongs to none until it's assigned again
                tag_add[code].add(SPARE)
                # with the fleet's pins too: a pin left behind makes it "assigned", which takes the spare tag off again
                # next pass (owner 2026-11-15: a trade post's 17th controller flapped spare every 16 minutes)
                tag_remove[code].update({tag} | {x for x in tags if x.startswith(("home:", "to:", "at:"))})
            away = [d["device_code"] for d in keep if star_of(d.get("location")) != star]
            spares_here = [d["device_code"] for d in pool if d.get("device_type") == t and star_of(d.get("location")) == star
                           and SPARE in (d.get("tags") or []) and not fleet_tag_of(d) and not home_of(d, known_stars)]
            rows.append({"type": t, "want": want + ride, "have": len(have) + ride, "riders": ride, "incoming": inc, "away": away, "spares_here": spares_here,
                         "warded": ward_hold,
                         "short": max(0, want - len(have) - inc), "surplus": surplus,
                         "spare": [d["device_code"] for d in extra if fleet_tag_of(d) == tag]})
        ph = next((p for p in cfg["phases"] if p.get("id") == f.get("template")), None)
        if star in warded and any(t in wants for t in wards.MINING_TYPES):
            unmet.append({"star": star, "fleet": f.get("name"), "type": "mining", "n": 0,
                          "why": f"another player's system ward or hub is in {star}: no mining controllers or drones are sent there"})
        report[fid] = {"fleet": f, "star": star, "phase": ph or {"id": "", "name": "custom loadout"}, "rows": rows,
                       "warded": star in warded,
                       "short": sum(r["short"] for r in rows), "surplus": sum(r["surplus"] for r in rows)}
    # fleetless devices at a stationed fleet's home that no fleet there took: spare, if a fleet there counts their type
    for star, ds in unassigned.items():
        counted = {t for f in homes_of[star] for t in fl.station_wants(f)}
        for d in ds:
            code, tags = d["device_code"], set(d.get("tags") or [])
            if code in taken or (d.get("device_type") or "device") not in counted or pinned(d) or assigned(d):
                continue   # pinned somewhere (`at:`): it waits for its carrier, never spare (it would flap with the hygiene above)
            made_spare.add(code)
            if SPARE not in tags:
                tag_add[code].add(SPARE)
            tag_remove[code].update(x for x in tags if x.startswith("home:"))
    # an extra relay where one of yours already relays (e.g. a second one delivered for an order that expired and was
    # placed again): spare, so the next relay order sends it on instead of printing another (owner 2026-10-21)
    relaying = relaying_stars(devices)
    for d in devices:
        code, tags = d["device_code"], set(d.get("tags") or [])
        if (d.get("device_type") == "ftl_relay" and d.get("location") and star_of(d["location"]) in relaying
                and str(d.get("status") or "").startswith(("idle", "inactive")) and SPARE not in tags
                and not any(t.startswith(("fleet:", "to:", "at:", "contract:", "boot:")) for t in tags)
                and code not in busy and code not in protect and not d.get("stowed_in_device_code")):
            tag_add[code].add(SPARE)

    def fleet_now(code: str) -> str | None:
        d = by_code_all.get(code) or {}
        tag = fleet_tag_of(d)
        if tag and tag in tag_remove.get(code, set()):
            tag = None
        return assign.get(code) or tag

    for d in pool:
        code = d["device_code"]
        tags = set(d.get("tags") or [])
        spare_now = (SPARE in tags or SPARE in tag_add[code]) and SPARE not in tag_remove[code]
        if (spare_now and not fleet_now(code) and code not in moves and code not in busy and not ferry_side(d)
                and not for_contract(d) and not is_component(d)):
            donors[d.get("device_type") or "device"].append(d)

    def working(d: dict) -> bool:
        """Busy in place: not borrowed as a donor from elsewhere (a miner could be stopped with deactivate — modular.
        with_untracking does that for moves that are planned — but taking it would cost its production)."""
        return str(d.get("status") or "").startswith(WORKING)

    # 3: fill shortfalls — spares first, then prints
    tp_over = [dict(o) for o in cfg.get("trade_overage") or []]   # tradepost.overage, per post (engine)
    tp_claimed = {f: dict(v) for f, v in (cfg.get("trade_claimed") or {}).items()}
    trade_claims: list[dict] = []
    reserved: dict[str, Counter] = defaultdict(Counter)  # location -> resources set aside in this plan
    prints: list[dict] = []
    cancel_orders: list[dict] = []   # loadout orders a spare at home replaces: their prints come off the queue
    # class-limited printers (epitaxy) work their own class's prints only: `fits` keeps every other print off them
    factories = [d for d in pool if (is_factory(d) or (is_printer(d) and print_class(d))) and d["device_code"] not in busy
                 and in_service(d)]

    def fits(f: dict, t: str | None) -> bool:
        return t is None or can_make(f, bps.get(t))

    qcap_default = {b["device_type"]: int(b.get("queue_size") or 0) for b in blueprints}
    queue_free: dict[str, int] = {}
    for f in factories:
        cap = int(qcap_default.get(f.get("device_type")) or f.get("queue_capacity") or 10)
        used_q = pq.slots_used(f) + (1 if f.get("printing") or str(f.get("status") or "").startswith("printing") else 0)
        queue_free[f["device_code"]] = max(0, cap - used_q)
    load = {f["device_code"]: pq.load_seconds(f, bps) for f in factories}   # seconds of printing queued, per factory
    # Prints this app ordered that the device list doesn't show yet count too: with stock for one print a pass, each pass
    # saw every factory idle and the same one (lowest code) got every print (seen live 2026-10-06: 3 on one of 3 factories).
    ordered: dict[str, float] = defaultdict(float)
    for o in orders:
        if o.get("factory"):
            ordered[o["factory"]] += float((bps.get(o.get("device_type")) or {}).get("print_time") or 0) or 1.0
    for code in load:
        load[code] = max(load[code], ordered.get(code, 0.0))

    from .fleets import sector_reach
    reach = sector_reach(s.get("max_supply_ly"))   # never past the sector range (owner 2026-11-02)

    def near(d: dict, star: str) -> bool:
        """Close enough to supply `star`: within max_supply_ly (seen live 2026-10-08: a fleet in SOL was given prints on
        FALQUORYX's autofactories, too far away to be of use)."""
        dist = _dist(star_of(d.get("location")), star, pos)
        return not reach or dist <= reach or dist >= 1e9   # positions unknown: can't tell, so allowed

    from .logistics import SECTOR_RANGE_LY
    hub_tags = {t for t, f in by_tag.items() if f.get("materials") == "self"}   # the printing hubs

    def shared(f: dict, star: str | None) -> bool:
        """A printing hub's autofactory within the sector range of `star`: the hubs print for each other (owner 2026-10-26:
        FALQUORYX and SOLARES, ~500 ly apart); one further away (Delta's, at ISOLITHOR) isn't lent."""
        return bool(star) and fleet_tag_of(f) in hub_tags and _dist(star_of(f.get("location")), star, pos) <= SECTOR_RANGE_LY

    def usable(tag: str | None, star: str | None = None, t: str | None = None) -> list[dict]:
        """Factories with queue room a fleet may print on: fleetless ones, its own and the printing hubs' in range of
        `star`; another fleet's only when there's nothing else (e.g. every autofactory belongs to the printing hub).
        With `t`, only those that make that type (an epitaxy printer exotic blueprints alone)."""
        open_f = [f for f in factories if queue_free.get(f["device_code"], 1) > 0 and fam(f) == fleet_fam(tag) and fits(f, t)]
        mine = [f for f in open_f if not fleet_tag_of(f) or fleet_tag_of(f) == tag or shared(f, star)]
        return mine or open_f

    def covers(f: dict, cost: dict[str, float], k: int = 1) -> bool:
        stock = as_amounts(inventory.get(f.get("location")) or {})
        return all(stock.get(r, 0) - reserved[f.get("location")][r] >= v * k for r, v in cost.items())

    def factory_for(t: str, star: str, tag: str | None = None) -> tuple[dict | None, str]:
        bp = bps.get(t)
        if not bp:
            return None, f"no blueprint for {t}"
        if t in (stuck or {}):   # its components are locked and none is on hand (components.stuck_parts)
            return None, stuck[t]
        cost = as_amounts(bp.get("resources"))
        if not factories:
            return None, "no autofactory"
        best = None
        open_f = usable(tag, star, t)
        if not open_f:
            if not any(fits(f, t) for f in factories):
                return None, f"no printer makes {t}" + (" (exotic: an epitaxy printer)" if is_class_bp(bp) else "")
            return None, "every autofactory's print queue is full"
        open_f = [f for f in open_f if near(f, star)]
        if not open_f:
            return None, f"no autofactory within {reach:g} ly of {star} (Fleets › settings: supply range)"
        # an exotic print goes to an epitaxy printer first (a general one only when none is open)
        for f in sorted(open_f, key=lambda f: (is_class_bp(bp) and not print_class(f),
                                               star_of(f.get("location")) != star,
                                               _dist(star_of(f.get("location")), star, pos))):
            stock = as_amounts(inventory.get(f.get("location")) or {})
            free = {r: stock.get(r, 0.0) - reserved[f.get("location")][r] for r in cost}
            if all(free[r] >= v for r, v in cost.items()):
                return f, ""
            best = best or f
        if s["need_stock"]:
            return None, f"no autofactory has the materials for {t}"
        return best, "queued without enough stock (it waits for materials)"

    order = sorted(report, key=lambda k: (-report[k]["short"], report[k]["star"], k))
    # fill by role, across all fleets: controllers, then survey drones (they open the sites), then miners, then the rest
    # — with one autofactory, miners queued ahead of the surveyors would only sit idle at a belt with no open sites
    work = sorted(((k, row) for k in order if not (only and k not in only and report[k]["star"] not in only)
                   for row in report[k]["rows"]),
                  key=lambda kr: (fill_rank(kr[1]["type"]), order.index(kr[0])))
    for fid, row in work:
        star, tag = report[fid]["star"], fl.fleet_tag(fid)
        if True:
            need = row["short"]
            # a spare sitting at home takes the place of a print ordered for the fleet and not out yet: the print is
            # taken off its queue (snapshot 2026-11-11 01:08: Delta Printing Hub had a system hub queued while spare hubs
            # 13A4BCE6, relaying, and 5B9A394D sat at ISOLITHOR-1-L4; the order counted as incoming, so they never got used)
            pend = list(pending.get((fid, row["type"])) or [])
            # prints ordered beyond what the fleet still lacks (it has its count now, members or devices on their way
            # included) come off the queue too (snapshot 2026-11-12 20:22: Delta Printing Hub had hub 13A4BCE6 and a
            # second hub ordered at 00:00 queued on DA0371E9; an order is only canceled for a spare, so it stayed)
            extra = min(len(pend), max(0, row["have"] + row["incoming"] - row["want"]))
            for o in pend[::-1][:extra]:   # the newest first
                cancel_orders.append({"factory": o["factory"], "device_type": row["type"], "fleet": fid,
                                      "star": star, "job": o.get("job"), "at": o.get("at"), "spare": None})
            pend = pend[:len(pend) - extra]
            if need <= 0 and pend:
                home_spares = sorted((d for d in donors.get(row["type"], []) if star_of(d.get("location")) == star
                                      and fam(d) == fleet_fam(tag) and not working(d)),
                                     key=lambda d: (not str(d.get("status") or "").startswith(("relaying", "monitoring")),
                                                    not _idle(d), -_cap(d), d["device_code"]))
                for d, o in zip(home_spares, pend[::-1]):   # the newest order first: it's the furthest from printing
                    donors[row["type"]].remove(d)
                    code = d["device_code"]
                    tag_remove[code].add(SPARE)
                    tag_add[code].discard(SPARE)
                    moves[code] = star
                    assign[code] = tag
                    row.setdefault("from_spares", []).append(code)
                    cancel_orders.append({"factory": o["factory"], "device_type": row["type"], "fleet": fid,
                                          "star": star, "job": o.get("job"), "at": o.get("at"), "spare": code})
            if need <= 0:
                continue
            if row["type"] in ("mining_drone", "mining_rig") and open_sites.get(star) == 0:
                # its belts have no open sites right now: more miners would only sit idle
                unmet.append({"star": star, "type": row["type"], "n": need,
                              "why": "waiting — no open mining sites in its belts right now (survey drones must open some first)"})
                continue
            cands = sorted((d for d in donors.get(row["type"], []) if (star_of(d.get("location")) == star or not working(d))
                            and near(d, star) and fam(d) == fleet_fam(tag)),
                           key=lambda d: (_dist(star_of(d.get("location")), star, pos), not _idle(d), -_cap(d), d["device_code"]))
            held = [d for d in donors.get(row["type"], []) if d not in cands and near(d, star) and fam(d) == fleet_fam(tag)]
            for d in cands[:need]:
                donors[row["type"]].remove(d)
                code = d["device_code"]
                tag_remove[code].add(SPARE)
                tag_add[code].discard(SPARE)
                moves[code] = star
                assign[code] = tag
                row.setdefault("from_spares", []).append(code)
                need -= 1
            # spares at home that can't be taken right now (on a job, mid-command …) are waited for: printing another
            # would leave the fleet one over once they're free (snapshot 2026-11-11: a system hub was ordered for Delta
            # Printing Hub with two spare hubs at ISOLITHOR-1-L4)
            held += [d for d in pool if (d.get("device_type") or "device") == row["type"] and d not in held
                     and d not in cands and star_of(d.get("location")) == star and SPARE in (d.get("tags") or [])
                     and SPARE not in tag_remove.get(d["device_code"], set()) and not fleet_now(d["device_code"])
                     and moves.get(d["device_code"], star) == star and not for_contract(d) and not is_component(d)
                     and not ferry_side(d) and d["device_code"] not in made_spare
                     and bound_for(d, known_stars, fleet_homes) in (None, star) and fam(d) == fleet_fam(tag)]
            if need > 0 and held:
                # spares that are still working (mining, tracking …): they'll be sent once idle — don't print instead
                wait = held[:need]
                for d in wait:
                    if d in donors[row["type"]]:
                        donors[row["type"]].remove(d)
                row["held_spares"] = [d["device_code"] for d in wait]
                busy_home = [d for d in wait if star_of(d.get("location")) == star and not working(d)]
                why = f"spare(s) {', '.join(d['device_code'] for d in wait)} still working — sent once idle" if not busy_home else \
                    f"spare(s) {', '.join(d['device_code'] for d in wait)} here, busy right now — taken once free"
                unmet.append({"star": star, "type": row["type"], "n": len(wait), "why": why})
                need -= len(wait)
            # a trade post's overage (listed beyond its stock number) is a spare too (owner 2026-11-17): the post delists
            # it and tags it for the fleet; claimed and not handed over yet, it counts as on its way
            k = min(max(need, 0), tp_claimed.get(fid, {}).get(row["type"], 0))
            if k:
                tp_claimed[fid][row["type"]] -= k
                unmet.append({"star": star, "type": row["type"], "n": k, "why": "claimed from a trade post's overage (delisting)"})
                need -= k
            for o in tp_over:
                if need <= 0:
                    break
                if o.get("type") != row["type"] or int(o.get("n") or 0) <= 0 or not near({"location": o.get("spot")}, star):
                    continue
                k = min(need, int(o["n"]))
                o["n"] = int(o["n"]) - k
                trade_claims.append({"post": o.get("post"), "fleet": fid, "type": row["type"], "n": k})
                unmet.append({"star": star, "type": row["type"], "n": k, "why": f"claimed from trade post {o.get('post')}'s overage"})
                need -= k
            own = [g for g in factories if fleet_tag_of(g) == tag and queue_free.get(g["device_code"], 1) > 0 and near(g, star)
                   and fits(g, row["type"])]
            if need > 0 and s["print_missing"] and own and row["type"] in bps:
                # its own stockpile can't cover one: another hub's autofactory that can prints it instead (owner 2026-10-26)
                cost = as_amounts((bps.get(row["type"]) or {}).get("resources"))
                if not any(covers(g, cost) for g in own):
                    alt, _ = factory_for(row["type"], star, tag)
                    if alt and alt not in own and covers(alt, cost):
                        own = []
            if need > 0 and s["print_missing"] and own and row["type"] in bps:
                # Seen live (2026-10-06): three fleets each with an autofactory, all three prints on one of them. A fleet
                # with its own autofactory prints there; short of stock, the print waits for materials in its queue.
                cost = as_amounts((bps.get(row["type"]) or {}).get("resources"))
                parts = pq.split(own, row["type"], need, bps, load, queue_free)
                n = sum(k for _, k in parts)
                for g, k in parts:
                    stock = as_amounts(inventory.get(g.get("location")) or {})
                    short = any(stock.get(r, 0) - reserved[g["location"]][r] < v * k for r, v in cost.items())
                    for r, v in cost.items():
                        reserved[g["location"]][r] += v * k
                    prints.append({"factory": g["device_code"], "factory_star": star_of(g.get("location")),
                                   "device_type": row["type"], "n": k, "star": star, "fleet": fid,
                                   "note": "the fleet's own autofactory; waits for materials" if short else ""})
                row["printing"] = n
                need -= n
                if need > 0:
                    unmet.append({"star": star, "type": row["type"], "n": need,
                                  "why": f"the fleet's autofactory queue is full ({', '.join(g['device_code'] for g in own)})"})
            elif need > 0 and s["print_missing"]:
                f, why = factory_for(row["type"], star, tag)
                if f:
                    cost = as_amounts((bps.get(row["type"]) or {}).get("resources"))
                    n = need
                    if s["need_stock"]:  # only as many as the stock covers
                        stock = as_amounts(inventory.get(f.get("location")) or {})
                        n = min(need, min((int((stock.get(r, 0) - reserved[f["location"]][r]) // v) for r, v in cost.items() if v > 0),
                                          default=need))
                    # every autofactory in that system shares the work, evenly by print time (with need_stock, only
                    # those at the same stockpile, since the stock check above was for that one)
                    peers = [g for g in factories if star_of(g.get("location")) == star_of(f.get("location"))
                             and (not s["need_stock"] or g.get("location") == f.get("location"))
                             and g in usable(tag, star, row["type"])]
                    # Seen live (2026-10-07): Miner 1 and Miner 2 have no autofactory, all three are Printing Hub 1's; both
                    # their prints went on one of them while another sat idle — the split only had the first one to use.
                    parts = pq.split(peers, row["type"], n, bps, load, queue_free)
                    n = sum(k for _, k in parts)
                    for g, k in parts:
                        for r, v in cost.items():
                            reserved[g["location"]][r] += v * k
                        prints.append({"factory": g["device_code"], "factory_star": star_of(g.get("location")),
                                       "device_type": row["type"], "n": k, "star": star, "fleet": fid, "note": why})
                    row["printing"] = n
                    need -= n
                    if need > 0:
                        on = ", ".join(g["device_code"] for g in peers)
                        unmet.append({"star": star, "type": row["type"], "n": need,
                                      "why": f"room/materials for only {n} on {on} this pass"})
                else:
                    unmet.append({"star": star, "type": row["type"], "n": need, "why": why})
            elif need > 0:
                unmet.append({"star": star, "type": row["type"], "n": need, "why": "no spares (printing is off)"})

    # devices away from their home system with nothing to do there (e.g. printed on another system's autofactory,
    # or left behind) go home — by surging themselves or on a carrier, like any other delivery
    # Seen live (2026-10-06): Miner 1's home moved from ITHVALAI to KELMORNEA. Its controllers kept coordinating there and
    # their drones stayed adopted (or searching), so none of them counted as free to go and 30 devices were left behind.
    # A whole working group left in another system goes home together: the controllers drop their directives and let
    # their drones go as they leave (leave_steps), and sites the survey drones hold there are given up.
    def left_behind(d: dict, home: str, tag: str) -> bool:
        code, st = d["device_code"], str(d.get("status") or "")
        if star_of(d.get("location")) in ("", home):
            return False
        if pinned_at(d) and star_of(pinned_at(d)) == star_of(d.get("location")):
            return False   # pinned where it is (`at:` tag), e.g. a fleet's autofactory kept at the main stockpile
        if (code in job_busy or d.get("location_stale") or d.get("in_control_range") is False
                or st.startswith(("travel", "cruis", "surg", "mining", "collecting", "depositing", "printing", "repairing"))):
            return False
        tags = set(d.get("tags") or [])
        # a taxi plate or a ferry's freighter: away from home is its job — while it has one. A plate still tagged taxi but
        # not in taxi mode and run by no controller is idle where its ferry left it (seen live 2026-10-08: Printing
        # Hub 1's four surge plates idle in ITHVALAI, flagged by the check but never sent home)
        orphan = not d.get("controller_device_code") and d.get("taxi_mode") != "taxi" and st.startswith(("idle", "stowed"))
        if d.get("taxi_mode") == "taxi" or ("taxi" in tags and not orphan) or (FERRY_TAG in tags and not is_ami_controller(d)):
            return False
        c = by_code_all.get(d.get("controller_device_code") or "")
        if d.get("controller_device_code") and not c:
            return False   # run by a controller we can't see: leave it to it
        if c and is_ferry_ctrl(c["device_code"]) and not left_behind(c, home, tag):
            return False   # run by a working ferry (its freighters travel between systems)
        if c and star_of(c.get("location")) == star_of(d.get("location")):
            # run by a controller where it is: only if that controller is this fleet's and is going home too
            return fleet_tag_of(c) == tag and not c.get("controller_device_code") and left_behind(c, home, tag)
        return True

    returning = []
    carriers_away: list[tuple[str, str]] = []
    for f in groups:
        tag = fl.fleet_tag(f["id"])
        for d in members(f):
            code, home = d["device_code"], f["home"]
            here = star_of(d.get("location"))
            if (here and here != home and code not in moves and SPARE not in (d.get("tags") or [])
                    and not bound_for(d, known_stars, fleet_homes) and fleet_now(code) and left_behind(d, home, tag)):
                if can_surge(d) and _carrier_cap(d, bps) > 0:
                    # a carrier: deliveries may need it where it is; it goes home afterwards only if none does (below).
                    # Seen live 2026-10-07: Miner 1's only carrier was sent home every pass, so it never fetched the
                    # 31 devices waiting for it.
                    carriers_away.append((code, home))
                    continue
                moves[code] = home
                returning.append(code)
                busy.discard(code)
    # already on their way home (to: tag from an earlier pass) but holding a site in the old system: same rule
    for code, dest in list(moves.items()):
        d = by_code_all.get(code) or {}
        f = by_tag.get(fleet_tag_of(d) or "")
        if code in busy and f and f["home"] == dest and left_behind(d, dest, fl.fleet_tag(f["id"])):
            busy.discard(code)

    # spares nobody needs this pass are gathered at the nearest receiving fleet's home (or the chosen spare depot) for later use
    gathering: list[str] = [c for c in sent_spare if c in moves]
    points = gather_points(cfg, devices) if s.get("gather_spares", True) and not only else []

    def kept_in_stock(d: dict) -> bool:
        """A keep-in-stock print at a hub that keeps its type in stock: gathering it away would only get it printed
        again there (SOLARES printed ~130 propulsors for the FALQUORYX depot, 2026-10-27)."""
        t = d.get("device_type")
        return STOCK in (d.get("tags") or []) and any(int((f.get("stock") or {}).get(t) or 0) > 0
                                                       for f in homes_of.get(star_of(d.get("location")), []))

    def nearest_point(d: dict) -> str:
        here = star_of(d.get("location"))
        return min(points, key=lambda st: (_dist(here, st, pos), st))
    if points:
        for t, ds in donors.items():
            for d in ds:
                code = d["device_code"]
                if code in moves or code in busy or not d.get("location") or star_of(d.get("location")) in points:
                    continue
                depot = nearest_point(d)
                if (d.get("controller_device_code") or working(d) or pinned_at(d) or d.get("location_stale")
                        or d.get("taxi_mode") == "taxi" or "taxi" in (d.get("tags") or []) or fam(d)
                        or kept_in_stock(d)
                        or not near(d, depot)   # never flown further than the supply range just to be parked
                        # compacted ones too (Joe 2026-11-13: old prospecting observatories sat compacted at far stars)
                        or not (str(d.get("status") or "").startswith(("idle", "stowed", "inactive", "monitoring", "deployed"))
                                or str(d.get("status") or "") == "compacted")):
                    continue
                moves[code] = depot
                gathering.append(code)

    def governed(d: dict) -> bool:
        """A stationed fleet at home where it is counts its type (so 'spare' there is the loadout's own call)."""
        t = d.get("device_type") or "device"
        return any(t in fl.station_wants(f) for f in homes_of.get(star_of(d.get("location")), []))

    # tag hygiene, for every device (whether or not its type is in a phase):
    #  • run by a controller (working) or a taxi plate → never spare
    #  • spare → no home tag (spare = belongs to no system)
    for d in pool:
        code, tags = d["device_code"], set(d.get("tags") or [])
        if code in moves or SPARE not in tags or SPARE in tag_remove[code]:
            continue
        taxi = d.get("taxi_mode") == "taxi" or "taxi" in tags
        if taxi or is_ferry_ctrl(d.get("controller_device_code")):
            # a taxi plate, or a ferry's freighter/plate: it belongs to its ferry, never spare
            tag_remove[code].add(SPARE)
            tag_add[code].discard(SPARE)
            made_spare.discard(code)
        elif d.get("controller_device_code") and not governed(d):
            # spare tag left over, but no loadout covers this type here and a controller is using it: it's working
            tag_remove[code].add(SPARE)
            tag_add[code].discard(SPARE)
            made_spare.discard(code)
        elif d.get("controller_device_code"):
            # spare (the loadout doesn't need it) but a controller still runs it: let it go, keep it spare
            made_spare.add(code)
            homes = {t for t in tags if t.startswith("home:")}
            if homes:
                tag_remove[code].update(homes)
        else:
            homes = {t for t in tags if t.startswith("home:")}
            if homes:
                tag_remove[code].update(homes)

    # `home:` tags are from before stationed fleets: whatever they still sit on, they go
    for d in pool:
        code = d["device_code"]
        old = {t for t in d.get("tags") or [] if t.startswith("home:")}
        if old and code not in moves:
            tag_remove[code].update(old)

    # a device run by a controller in another system (e.g. delivered without being released) is let go
    releases: dict[str, list[str]] = defaultdict(list)
    for d in pool:
        cs = ctrl_star(d)
        if is_ferry_ctrl(d.get("controller_device_code")) or d.get("taxi_mode") == "taxi":
            continue  # a ferry's drones, freighters and taxi plates are meant to be in other systems
        # anything else (incl. an in-system transport controller on delivery/shuttle/consolidate) can't use a device
        # that's in another system: release it so it can work where it is
        if cs and cs != star_of(d.get("location")) and d["device_code"] not in busy and d["device_code"] not in moves:
            releases[d["controller_device_code"]].append(d["device_code"])
    # a device the loadout no longer wants (made spare) is let go by its controller, so the spare tag sticks and the
    # device is free to be sent where it's needed (a ferry's freighters and taxi plates stay with their ferry)
    for code in sorted(made_spare):
        d = by_code_all.get(code) or {}
        c = d.get("controller_device_code")
        if (c and code not in busy and code not in moves and not is_ferry_ctrl(c) and d.get("taxi_mode") != "taxi"
                and code not in releases.get(c, [])):
            releases[c].append(code)
    # a controller made spare lets go of what it runs: it leaves the fleet, its drones stay (live 2026-11-12: Surveyor
    # 6's survey controller E085567D, spare at SOLARES, still ran the fleet's 8 drones at AELTHORION two days later)
    for code in sorted(made_spare):
        if "controller" not in ((by_code_all.get(code) or {}).get("device_type") or "") or is_ferry_ctrl(code) or code in busy:
            continue
        for d in devices:
            if (d.get("controller_device_code") == code and d["device_code"] not in busy
                    and d["device_code"] not in releases.get(code, [])):
                releases[code].append(d["device_code"])

    # a device of one fleet run by another fleet's controller is let go (owner 2026-10-27: Miner_8's drones mined for
    # Miner_9's controller at SOLARES-BELT-1), so its own fleet's controller adopts it again
    for d in devices:
        code, c = d["device_code"], d.get("controller_device_code")
        own, theirs = fleet_tag_of(d), fleet_tag_of(by_code_all.get(c) or {})
        if (c and own and theirs and own != theirs and code not in busy and code not in moves and not ferry_side(d)
                and not (ignore & set(d.get("tags") or [])) and code not in releases.get(c, [])):
            releases[c].append(code)

    # a fleetless device run by an unstationed fleet's controller in its system (live 2026-10-28: hauler F0A908ED under
    # Delta Logistics' consolidate controller A0B8F5C7 at ISOLITHOR) joins that fleet while the fleet has room for its
    # type (or doesn't count it): it is already working for the fleet, and releasing a loaded hauler mid-run would drop
    # its cargo run. With the fleet full, the controller lets it go instead. (Under a stationed fleet's controller a
    # fleetless device is one of the home system's devices: same_side lets it work there.)
    unstationed = {fl.fleet_tag(f["id"]): f for f in cfg["fleets"] if f.get("id") and not f.get("station")}
    joined: Counter = Counter()
    for d in pool:
        code, c = d["device_code"], d.get("controller_device_code")
        f = unstationed.get(fleet_tag_of(by_code_all.get(c) or {}) or "")
        if (not c or not f or fleet_tag_of(d) or any(t.startswith("fleet:") for t in tag_add.get(code, ()))
                or code in moves or code in releases.get(c, []) or ferry_side(d) or SPARE in (d.get("tags") or [])
                or ignore & set(d.get("tags") or []) or ctrl_star(d) != star_of(d.get("location"))):
            continue
        tag, t = fl.fleet_tag(f["id"]), d.get("device_type") or ""
        want = fl.station_wants(f).get(t)
        have = sum(1 for x in devices if tag in (x.get("tags") or []) and (x.get("device_type") or "") == t) + joined[tag, t]
        if want is None or have < want:
            tag_add[code].add(tag)
            joined[tag, t] += 1
        elif code not in busy:
            releases[c].append(code)

    # controllers and the devices they run (a controller leaving lets its drones go and drops its directive first)
    managed_map: dict[str, list[str]] = defaultdict(list)
    for d in devices:
        if d.get("controller_device_code"):
            managed_map[d["controller_device_code"]].append(d["device_code"])

    # 4: deliveries for everything bound somewhere else
    by_code = {d["device_code"]: d for d in pool}
    arrived, self_moves, batches = [], [], defaultdict(list)
    def why_busy(d: dict) -> str:
        st = str(d.get("status") or "")
        if d.get("in_control_range") is False:
            return "out of comms range"
        if d.get("location_stale"):
            return "its position is unknown right now"
        if st.startswith(("tracking", "searching")):
            return f"it is {st} (moving it would close the site)"
        if d.get("device_code") in on_busy:
            return f"it rides {on_busy[d['device_code']]}, which a running job is using (see Automations)"
        return "a running job is using it, or its last delivery failed lately (see Automations)"

    from .modular import compacted as _compacted, folded as _folded, is_modular
    compact: list[tuple[str, str]] = []   # large devices to compact now, before any carrier is assigned
    for code, dest in moves.items():
        d = by_code.get(code)
        if not d:
            continue
        if (code not in busy and star_of(d.get("location")) not in ("", dest) and is_modular(d)
                and not _folded(d)):
            # Compacting takes hours (≈30 % of the print time; an observatory well over 2 h). It starts as soon as the
            # move is planned, on its own; a carrier is only assigned once the device reports compacted.
            if not _compacted(d):
                compact.append((code, dest))
            unmet.append({"star": dest, "type": d.get("device_type") or "device", "n": 1,
                          "why": f"{code} is {'compacting' if _compacted(d) else 'being compacted'} for the trip — "
                                 "a carrier is sent once it's done"})
            continue
        if code in busy:
            if star_of(d.get("location")) != dest:
                unmet.append({"star": dest, "type": d.get("device_type") or "device", "n": 1,
                              "why": f"{code} can't leave {star_of(d.get('location')) or '?'} yet: {why_busy(d)}"})
            continue
        here = star_of(d.get("location"))
        host = stowed_in.get(code)
        if not here and host:   # aboard a carrier (seen live 2026-10-13: a beacon stowed in E1029CB0 at SOLARES reported
            # the carrier may be a replicant's vessel, left out of the pool (snapshot 2026-11-03 23:43: a drone for the
            # SOLARES rig stayed aboard Wendell's idle vessel at SOLARES-BELT-1, so the rig waited at 2 of 3 drones)
            if in_transit(d, by_code_all, stowed_in):   # no location, and the carrier was sent to fly in from "")
                continue
            here = star_of((by_code_all.get(host) or {}).get("location"))
        if not here:
            continue   # nowhere known to fetch it from
        if here == dest and in_transit(d, by_code_all, stowed_in):
            continue   # its carrier is still on the way (seen live 2026-10-11: "arrived" mid-surge, detach refused for 3 h)
        if here == dest and host and (d.get("device_type") or "") in ESCORTED_TYPES:
            # a relay (or beacon) still aboard a free carrier in the system it's for: a delivery of its own, so the
            # dispatcher drops it at an L4/L5 point and switches it on before that carrier is given other work (live
            # 2026-12-02: the PINGA relay rode 08B41810 on three more runs out of PINGA, then 530 ly back to FALQUORYX;
            # the arrival step runs only every 15 minutes, and the carrier never sat idle that long)
            batches[(here, here, d.get("replicant_code"))].append(code)
        elif here == dest:
            arrived.append(code)
        elif can_surge(d) and code not in stowed_in and (commandable is None or dest in commandable):
            self_moves.append((code, dest))
        else:
            batches[(here, dest, d.get("replicant_code"))].append(code)
    for d in pool:  # tagged earlier and already there
        dest = bound_for(d, known_stars, fleet_homes)
        if dest and star_of(d.get("location")) == dest and d["device_code"] not in busy and d["device_code"] not in arrived \
                and not in_transit(d, by_code_all, stowed_in):
            arrived.append(d["device_code"])
    for d in pool:  # pinned to a spot in the system it is in, but elsewhere there, and it can't fly: a carrier takes it
        code, pin, here = d["device_code"], pinned_at(d), star_of(d.get("location"))
        if (pin and here and star_of(pin) == here and d.get("location") != pin and (not can_travel(d) or lifted(d))
                and code not in busy and code not in moves and code not in arrived and not bound_for(d, known_stars, fleet_homes)
                and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code") and not d.get("location_stale")
                and str(d.get("status") or "").startswith(("idle", "inactive", "monitoring"))):   # (a beacon at work)
            batches[(here, here, d.get("replicant_code"))].append(code)

    carriers = [d for d in devices if d["device_code"] not in busy and can_surge(d) and _carrier_cap(d, bps) > 0
                and not (ignore & set(d.get("tags") or []))
                and not str(d.get("status") or "").startswith(("travel", "cruis", "surg", "stowed"))
                and not d.get("controller_device_code")    # run by a controller (e.g. a ferry's taxi plates) = busy
                # fleetless (spare) carriers are borrowed only with the borrow_carriers setting (Joe 2026-11-19: spare heaven
                # vessels flew relays and were stranded; spares gather at the hubs for him to assign); a fleet on a mission
                # keeps its carriers
                and ((s.get("borrow_carriers", DEFAULT_SETTINGS["borrow_carriers"]) and not fleet_tag_of(d)) or fleet_tag_of(d) in by_tag
                     or fleet_tag_of(d) in logistics_tags or d["device_code"] in boot_vessels)]
    moving = set(moves) | {c for c, _ in self_moves}
    carriers = [c for c in carriers if c["device_code"] not in moving and not bound_for(c, known_stars, fleet_homes)]
    used: set[str] = set()
    deliveries = []
    escorts = replicant_hosts   # a carrier with a replicant's matrix aboard brings that replicant
    def same_owner(c: dict, owner: str | None, codes: list[str]) -> bool:
        """A carrier can only take on devices of its own replicant (seen live 2026-10-06: 'Target device belongs to a
        different account'). Since 1.26.0 the job hands each device to the carrier's owner as it boards
        (modular.with_owner_handoff), so any carrier will do — except for a batch whose owner is unknown-mixed or that
        holds a device hosting a replicant (never handed over)."""
        if codes and fam(c) != fam(by_code.get(codes[0])):
            return False   # a bootstrap's carriers carry only its own devices, and its devices only ride them
        if not owner or not c.get("replicant_code") or c["replicant_code"] == owner:
            return True
        return not any((by_code.get(x) or {}).get("hosting_replicant") for x in codes)

    carrying: dict[str, set[str]] = defaultdict(set)   # carrier -> devices aboard it that are on their way somewhere
    for codes_ in batches.values():
        for x in codes_:
            if stowed_in.get(x):
                carrying[stowed_in[x]].add(x)

    def fits(c: dict, codes_: list[str]) -> bool:
        """It can take them all: ones already aboard it count as taken; the rest must stow (or it attaches). A device that
        can't fly rides on attach points too when it could stow (a beacon: the carrier flies to it and attaches it,
        owner 2026-10-23); one that neither flies nor stows can't board."""
        rest = [x for x in codes_ if stowed_in.get(x) != c["device_code"]]
        attach_ = carry_mode(c, bps) == "attach"
        if attach_ and not all(fl.attachable(by_code[x]) for x in rest):
            return False   # the game refuses large devices on attach points (vector charge 0BAC6062, 2026-11-17)
        stow_ok = all("stow" in (by_code[x].get("available_commands") or ["stow"]) for x in rest)
        return stow_ok or (attach_ and all(can_travel(by_code[x]) for x in rest))

    def boardable(c: dict, codes_: list[str]) -> list[str]:
        """The ones of a batch this carrier can take, each on its own terms: aboard it already, stowable, or (attach
        points) able to fly. A batch mixing stow-only devices with fly-only ones, or holding one that does neither,
        never fit any carrier whole (live 2026-11-13: SOL_Trader's 27 devices at SOLARES, a hull plate among them,
        waited for hours while carriers came and went)."""
        attach_ = carry_mode(c, bps) == "attach"
        return [x for x in codes_ if stowed_in.get(x) == c["device_code"]
                or ((not attach_ or fl.attachable(by_code[x]))
                    and ("stow" in (by_code[x].get("available_commands") or ["stow"]) or (attach_ and can_travel(by_code[x]))))]

    def unboardable(x: str) -> bool:
        """Neither stows nor flies, and isn't aboard anything: no carrier can take it (a hull plate)."""
        d = by_code.get(x) or {}
        return (not stowed_in.get(x) and d.get("available_commands") is not None
                and "stow" not in d["available_commands"] and not can_travel(d))

    def may_carry(c: dict, codes_: list[str]) -> bool:
        """Deliveries are the logistics fleets' work (and a spare carrier's, in no fleet); another fleet's carrier only
        picks up its own fleet's members (live 2026-10-18: Miner 0.5's cargo vessel was borrowed to carry compute cores
        and its fleet's move stalled)."""
        if any(fam(by_code.get(x)) != fam(c) for x in codes_):
            return False   # a bootstrap's carriers (its vessel too) carry only its own devices, and its devices only ride them
        ct = fleet_tag_of(c)
        if not ct or ct in logistics_tags or c["device_code"] in boot_vessels:
            return True
        return all((fleet_tag_of(by_code.get(x) or {}) or assign.get(x)) == ct for x in codes_)

    def keeps(c: dict, codes_: list[str]) -> bool:
        """A carrier with passengers bound somewhere only takes on a batch that includes them."""
        mine = carrying.get(c["device_code"])
        return not mine or bool(mine & set(codes_))
    # relays and beacons go on multi-drop runs (beacons since 1.235.0: 17 ordered ones waited for a carrier each, live
    # 2026-10-23, while the hold-carriers' relay runs left seats empty)
    relay_only = lambda xs: bool(xs) and all((by_code.get(x) or {}).get("device_type") in ESCORTED_TYPES for x in xs)  # noqa: E731
    taken: set[str] = set()   # relays and beacons already given to a carrier's multi-drop run
    split: dict[tuple, list[str]] = defaultdict(list)   # a bootstrap's devices ride apart from everyone else's (fam)
    for k, codes_ in batches.items():
        for x in codes_:
            split[(*k, fam(by_code.get(x)) or "")].append(x)
    batches = split
    # components a factory is waiting for go first (Joe 2026-11-13: three observatories pinned to FALQUORYX for a
    # parallax array lost every carrier to bigger batches for 10 hours, one-device batches sorting last)
    awaited_types: set[tuple[str, str]] = set()
    for f in devices:
        wf = (f.get("waiting_for") or {}).get("components")
        if isinstance(wf, dict) and f.get("location"):
            awaited_types.update((f["location"], t) for t in wf)

    def awaited(codes_: list[str]) -> bool:
        return any(is_component(by_code.get(x) or {}) and ((pinned_at(by_code.get(x) or {}) or ""),
                                                           (by_code.get(x) or {}).get("device_type")) in awaited_types
                   for x in codes_)
    prio = priority_devices(devices, job_pins)
    job_devs = prio - priority_devices(devices) if job_pins else set()   # a running station job's devices

    def whole(c: dict, codes_: list[str]) -> bool:
        """This carrier can take every one of them in one trip."""
        return len(boardable(c, codes_)) == len(codes_) and int(_free(c, bps, stowed_map, codes_)) >= len(codes_)

    def carry(b: dict, allow: Any = None) -> None:
        """Give the devices of one batch still waiting (b["left"]) to carriers: b["deliveries"] grows, b["left"] keeps
        the ones no carrier took and b["why"] says why (replaced on every call). `allow(carrier)`: the carriers this
        call may take (default: any) — the dispatcher (logistics.plan) hands each batch the carriers of its turn."""
        here, dest, owner, _fam = b["key"]
        why: list[dict] = []
        open_carriers = carriers if allow is None else [c for c in carriers if allow(c)]
        codes = sorted(x for x in b["left"] if x not in taken)
        # beyond an active relay network, at either end (live 2026-10-20: a surge platform with no replicant flew into
        # SOL to pick up a gas separator and was stranded there itself)
        outside = commandable is not None and (dest not in commandable or bool(here) and here not in commandable)
        while codes:
            # a vessel hosting a replicant carries only as a member of a logistics fleet (owner 2026-10-20: every
            # logistics vessel is there for automation; another fleet's replicant vessel stays with its fleet), or as
            # the escort a trip beyond the network needs
            cpool = [c for c in open_carriers if (c["device_code"] in escorts if outside else
                                             (c["device_code"] not in replicant_hosts or fleet_tag_of(c) in logistics_tags
                                              or c["device_code"] in boot_vessels))] \
                if commandable is not None else [c for c in open_carriers if c["device_code"] not in replicant_hosts
                                                 or fleet_tag_of(c) in logistics_tags or c["device_code"] in boot_vessels]
            options = [c for c in cpool if star_of(c.get("location")) == here and c["device_code"] not in used and keeps(c, codes)
                       and same_owner(c, owner, codes) and c["device_code"] not in codes and boardable(c, codes) and may_carry(c, codes)
                       ]
            fetched_from = None
            btag = fleet_tag_of(by_code.get(codes[0]) or {}) or assign.get(codes[0])
            remote = [c for c in cpool if star_of(c.get("location")) not in (here, "") and c["device_code"] not in used and keeps(c, codes)
                      and same_owner(c, owner, codes) and c["device_code"] not in codes and boardable(c, codes)
                      and may_carry(c, codes) and _free(c, bps, stowed_map) > 0
                      # a borrowed carrier only comes from within the supply range of the pick-up (seen live 2026-10-10:
                      # five carriers flew ~500 ly empty to move one drone each); the fleet's own may come from anywhere
                      and (not reach or not (reach < _dist(star_of(c.get("location")), here, pos) < 1e9)
                           or (btag and fleet_tag_of(c) == btag))] if not options or len(codes) > 1 else []
            remote.sort(key=lambda c: (bool(owner) and c.get("replicant_code") != owner, fleet_tag_of(c) not in logistics_tags,
                                       _dist(star_of(c.get("location")), here, pos), -_free(c, bps, stowed_map), c["device_code"]))
            if options and remote and not any(whole(c, codes) for c in options):
                # one carrier for the whole batch (Joe 2026-12-26): when nothing here seats them all but a free pool carrier
                # elsewhere does (a mobile fleet seats 36), it comes for them all, instead of a one-seat plate here taking
                # one and the rest waiting for whatever turns up (Miner_3's 8 rigs, MEKBEDA → DINGULAY: 3 carriers, rigs
                # 1-4.5 h apart)
                big = [c for c in remote if whole(c, codes)
                       and _dist(star_of(c.get("location")), here, pos) <= WHOLE_FETCH_LY
                       and not any(stowed_in.get(x) == o["device_code"] for o in options for x in codes)]
                if big:
                    options, fetched_from = big[:1], big[0].get("location")
            if not options and remote:
                # none in this system: send the nearest free carrier from another system to pick them up
                options, fetched_from = remote[:1], remote[0].get("location")
            if not options and outside:
                why.append({"star": dest, "type": ", ".join(sorted({by_code[c].get('device_type') for c in codes})),
                              "n": len(codes), "escort_from": here,
                              "why": f"{dest} is outside an active relay network: it needs a vessel hosting "
                                                      f"a replicant to carry it there (none free in {here} or within "
                                                      f"{reach:g} ly) — nothing goes unaccompanied"})
                break
            if not options:
                what = "gather at the depot" if set(codes) <= set(gathering) else f"go to {dest}"
                hosts = any((by_code.get(x) or {}).get("hosting_replicant") for x in codes)
                whose = f" owned by {owner}" if owner and hosts else ""
                why.append({"star": dest, "type": ", ".join(sorted({by_code[c].get('device_type') for c in codes})),
                              "n": len(codes), "why": f"waiting for a surge-capable carrier{whose} in {here} (or a free one "
                                                      + (f"within {reach:g} ly" if reach else "elsewhere") + f") to {what}" + (" — a device hosting a replicant only rides its own replicant's carrier" if whose else "")})
                break
            c = max(options, key=lambda c: (any(stowed_in.get(x) == c["device_code"] for x in codes),   # already aboard
                                            not owner or c.get("replicant_code") == owner, fleet_tag_of(c) in logistics_tags,
                                            _free(c, bps, stowed_map, codes),
                                            c["device_code"]))   # a carrier of the devices' own replicant first
            room = int(_free(c, bps, stowed_map, codes))
            if room <= 0:
                used.add(c["device_code"])
                continue
            on_c = {x.get("device_code") for x in (c.get("attached_devices") or []) + (c.get("stowed_devices") or [])
                    if isinstance(x, dict)} | set((stowed_map or {}).get(c["device_code"], []))
            can = boardable(c, codes)
            can = sorted(can, key=lambda x: x not in on_c)   # already aboard first: they hold their seat (_free)
            load = can[:room]
            codes = [x for x in codes if x not in load]   # the rest (overflow, or ones it can't take) wait for another
            taken.update(load)
            used.add(c["device_code"])
            dl = {"carrier": c["device_code"], "carrier_loc": c.get("location"), "from": here, "to": dest,
                  "devices": load, "replicant": hosted.get(c["device_code"]), "mode": carry_mode(c, bps)}
            if not dl["replicant"] and escorts.get(c["device_code"]):
                dl["riding_replicant"] = escorts[c["device_code"]]   # its matrix rides aboard: the carrier flies itself
            if (by_tag.get(fleet_tag_of(c) or "") or {}).get("home") == dest:
                dl["stay"] = True   # the carrier's own fleet lives there: it stays home instead of flying back
            elif fleet_tag_of(c) in logistics_tags and commandable is not None and dest in commandable:
                dl["stay"] = True   # a logistics device waits for its next call where it is, inside the relay network
            elif codes and not fleet_tag_of(c) and commandable is not None and dest in commandable:
                # a borrowed fleetless carrier with more of the batch still waiting stays at the drop, a short hop from the
                # pick-up, instead of flying home and back each time (live 2026-10-23: three one-seat surge plates moved
                # Miner 5 SADICHBIA → BADU one drone per trip, 2 min to deliver and 20 min to fly in from home and back)
                dl["stay"] = True
            own_home = (by_tag.get(fleet_tag_of(c) or "") or {}).get("home")
            if not dl.get("stay") and own_home and own_home != star_of(fetched_from or c.get("location")):
                # its fleet has moved since (seen live 2026-10-18: Miner 0.5's cargo vessel, borrowed at its old home,
                # flew back there with fleet members aboard): it goes home to its fleet instead
                dl["back_to"] = own_home
            left = room - len(load)
            if not codes and relay_only(load) and (left > 0 or bool(carrying.get(c["device_code"]))):
                # relays (and beacons): the carrier fills its hold with more waiting at the same pick-up point and drops them
                # system by system, nearest first (owner 2026-10-20: as many as its free stowage holds)
                dest_of, cur, stops = {}, dest, []
                more = {k: [x for x in v if x not in taken and x not in load] for k, v in batches.items()
                        if k[0] == here and k[1] != dest and relay_only(v)
                        # another replicant's relays are handed over as they board, like the first batch (live
                        # 2026-10-21: 40 relays at SOLARES owned by the factory's replicant went one per trip)
                        and (not k[2] or not c.get("replicant_code") or k[2] == c["replicant_code"]
                             or not any((by_code.get(x) or {}).get("hosting_replicant") for x in v))
                        and (commandable is None or k[1] in commandable or c["device_code"] in escorts)
                        and may_carry(c, v) and fits(c, v)}
                # relays already aboard this carrier hold their own seats (_free counts them as taken): they always go
                # along (live 2026-12-02: 08B41810's run broke off at PINGA with 7 relays aboard, and with its hold
                # counted full it flew them out from PINGA 2, 4 and 1 at a time, back to PINGA between the runs)
                while True:
                    nxt = min((k for k, v in more.items() if v and (left > 0 or on_c & set(v))),
                              key=lambda k: (_dist(cur, k[1], pos), k[1]), default=None)
                    if nxt is None:
                        break
                    mine_ = [x for x in more[nxt] if x in on_c]
                    rest_ = [x for x in more[nxt] if x not in on_c]
                    extra = mine_ + rest_[:max(left, 0)]
                    more[nxt] = rest_[max(left, 0):]
                    left -= len(extra) - len(mine_)
                    dl["devices"] = dl["devices"] + extra
                    dest_of.update({x: nxt[1] for x in extra})
                    if nxt[1] not in stops:
                        stops.append(nxt[1])
                    taken.update(extra)
                    cur = nxt[1]
                if stops:
                    dl.update(dest_of=dest_of, stops=stops)
            if fetched_from:
                # it flies in first and loads where most of them are
                spots = Counter(by_code[x].get("location") for x in load if can_travel(by_code[x]))
                dl.update({"fetch_from": fetched_from, "carrier_loc": (spots.most_common(1)[0][0] if spots else by_code[load[0]].get("location"))})
            b["deliveries"].append(dl)
        b["left"], b["why"] = codes, why

    todo: list[dict] = []   # the batches, most urgent first
    for key, codes in sorted(batches.items(), key=lambda kv: (not (awaited(kv[1]) or bool(prio & set(kv[1]))), not awaited(kv[1]),
                                                              # relays aboard in their own system first: dropped before
                                                              # their carrier flies on with the rest
                                                              not (kv[0][0] == kv[0][1] and relay_only(kv[1])),
                                                              -len(kv[1]), kv[0][0], kv[0][1], kv[0][2] or "", kv[0][3])):
        here, dest = key[0], key[1]
        stuck = [x for x in codes if unboardable(x)]
        if stuck:
            codes = [x for x in codes if x not in stuck]
            unmet.append({"star": dest, "type": ", ".join(sorted({by_code[x].get("device_type") for x in stuck})),
                          "n": len(stuck), "why": f"can't leave {here}: it neither stows nor flies, so no carrier can "
                                                  "take it (move it by hand or drop its to: tag)"})
        todo.append({"key": key, "from": here, "to": dest, "codes": sorted(codes), "left": sorted(codes),
                     "urgent": awaited(codes) or bool(prio & set(codes)), "job": bool(job_devs & set(codes)),
                     "types": dict(Counter((by_code.get(x) or {}).get("device_type") or "device" for x in codes)),
                     "deliveries": [], "why": []})
    if dispatch is None:
        for b in todo:
            carry(b)
    else:
        # one carrier assignment for devices and materials (owner 2026-11-13): the dispatcher takes the batches in
        # its order of priority, between the logistics requests, calling carry() with the carriers of each turn
        dispatch(todo, carry)
    for b in todo:
        b["left"] = [x for x in b["left"] if x not in taken]   # (some rode along on another batch's multi-drop run)
        deliveries.extend(b["deliveries"])
        unmet.extend(b["why"] if b["left"] else [])

    for code, home in carriers_away:   # fleet carriers away from home that no delivery needed: home they go
        if code not in used and code not in moves and code not in busy:
            moves[code] = home
            returning.append(code)
            self_moves.append((code, home))

    # pinned devices (`at:<location>`) in their pin's system but somewhere else in it: send them to the spot
    pins, pins_off = [], []   # pins_off: relays switched off before they move (relay_off_to_pin)
    lit_by = relays_on(devices)
    for d in pool:
        code, pin = d["device_code"], pinned_at(d)
        if (pin and star_of(pin) == star_of(d.get("location")) and d.get("location") != pin and code not in busy
                and code not in moves and code not in arrived and not bound_for(d, known_stars, fleet_homes) and not working(d)
                and not lifted(d) and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")
                and not d.get("location_stale") and (str(d.get("status") or "").startswith(("idle", "inactive"))
                                                     or relay_off_to_pin(d, devices))
                and "travel" in (d.get("available_commands") or ["travel"])):
            pins.append((code, pin))
            if relay_off_to_pin(d, devices):
                pins_off.append(code)

    # placement: relays at a Lagrange point, mining controllers at the belt, survey controllers at the belt (or the inner
    # system without one) — see placement.py. Idle ones are sent there; working ones are only reported.
    from . import placement as pl
    places, misplaced = [], []
    pinned_codes = {c for c, _ in pins}
    geo = dict(geo or {})
    in_pool = {d["device_code"] for d in pool}
    for d in pool + [x for x in devices if placed(x) and x["device_code"] not in in_pool]:   # placed: report only
        code, t, loc = d["device_code"], d.get("device_type"), d.get("location")
        if (not pl.rule_for(t) or not loc or pinned_at(d) or code in moves or code in arrived or code in pinned_codes
                or bound_for(d, known_stars, fleet_homes) or d.get("stowed_in_device_code") or d.get("attached_to_device_code")
                or d.get("location_stale") or SPARE in (d.get("tags") or []) or code in cargo):
            continue
        star = star_of(loc)
        if t == "ftl_relay" and lit_by.get(star, set()) - {code}:
            continue   # one working relay covers the system: another isn't sent to its L4/L5 point
        g = geo.get(star) or geo.setdefault(star, pl.geography(star, devices, None, (stars.get(star) or {}).get("entry_point")))
        if pl.ok(t, loc, g):
            continue
        dest = pl.target(t, g)
        idle = str(d.get("status") or "").startswith(("idle", "inactive"))
        if (dest and idle and code not in busy and not working(d) and d.get("in_control_range") is not False
                and "travel" in (d.get("available_commands") or ["travel"])):
            places.append((code, dest))
        else:
            why = ("no " + ("L4/L5 Lagrange point" if pl.rule_for(t) == "lagrange" else "belt or planet") + f" known in {star} — scan it"
                   if not dest else f"left alone while it's {d.get('status') or 'busy'}")
            misplaced.append({"code": code, "type": t, "location": loc, "target": dest, "why": f"{pl.WHY[pl.rule_for(t)]}; {why}"})

    for code, add in tag_add.items():   # a print's component is never made spare here: component_pass releases it
        if SPARE in add and is_component(by_code_all.get(code) or {}) and COMPONENT_TAG not in tag_remove.get(code, ()):
            add.discard(SPARE)   # once no print needs it (Joe 2026-11-24: spare + component devices were recruited)
    if pool and len(stale) > len(pool) / 2:
        # most positions unknown (e.g. mid-surge snapshot): report, but act on nothing this pass
        unmet.append({"star": "", "type": "data", "n": len(stale),
                      "why": f"{len(stale)} of {len(pool)} devices have no current location — skipping this pass"})
        return {"returning": [], "releases": {}, "report": report, "tag_add": {}, "tag_remove": {}, "moves": {}, "prints": [],
                "self_moves": [], "deliveries": [], "arrived": [], "unmet": unmet, "by_code": by_code, "stale": len(stale),
                "assign": {}}
    return {"compact": compact, "pins": pins, "pins_off": pins_off, "places": places, "misplaced": misplaced, "returning": returning, "releases": {k: sorted(v) for k, v in releases.items()}, "report": report, "tag_add": {k: sorted(v) for k, v in tag_add.items() if v},
            "tag_remove": {k: sorted(v) for k, v in tag_remove.items() if v}, "moves": moves, "prints": prints, "cancel_orders": cancel_orders,
            "priority": sorted(prio), "self_moves": self_moves, "deliveries": deliveries, "arrived": sorted(set(arrived)), "unmet": unmet,
            "by_code": by_code, "managed": managed_map, "made_spare": sorted(made_spare), "gathering": sorted(gathering),
            "depot": ", ".join(sorted({moves[c] for c in gathering})) or ", ".join(points) or None, "assign": assign,
            "trade_claims": trade_claims}


ATTACH_CARRIERS = ("surge_plate", "surge_platform", "surge_carrier", "mobile_fleet")


# a carrier that seats a whole device batch comes from at most this far instead of a smaller one in the system taking part
# of it (150 ly is about 2 h of surge; Miner_3's piecemeal move had rigs 1-4.5 h apart)
WHOLE_FETCH_LY = 150.0


def carry_mode(d: dict, bps: dict) -> str:
    """"attach" for surge plates/platforms/carriers/fleets (devices attach to them and ride along on a surge),
    "stow" for vessels with a hold."""
    t = d.get("device_type") or ""
    if any(k in t for k in ATTACH_CARRIERS):
        return "attach"
    for src in (d, bps.get(t) or {}):
        try:
            if float(src.get("attach_capacity") or 0) > 0 and not float(src.get("stow_capacity") or 0):
                return "attach"
        except (TypeError, ValueError):
            pass
    return "stow"


def _carrier_cap(d: dict, bps: dict) -> float:
    from .fleets import CRADLE_TYPES
    if (d.get("device_type") or "") in CRADLE_TYPES:
        return 0   # its one slot is the replicant's cradle: cargo rides on what it is attached to (fleets.cargo_carrier)
    for src in (d, bps.get(d.get("device_type")) or {}):
        for key in ("stow_capacity", "attach_capacity"):
            try:
                v = float(src.get(key))
                if v > 0:
                    return v
            except (TypeError, ValueError):
                pass
    t = d.get("device_type") or ""
    return {"surge_plate": 1, "surge_platform": 4, "surge_carrier": 9, "mobile_fleet": 36}.get(t, 0)


def _free(d: dict, bps: dict, stowed_map: dict, mine: list[str] | tuple = ()) -> float:
    """Room left on a carrier: what we stowed in it and what the game lists aboard (attached or stowed, or its
    attach_used / stow_used counts) take a seat each, except `mine`, the devices it is about to carry anyway (live
    2026-10-19: two logistics haulers attached to 89D9AB0D weren't counted, and the third attach hit "Carrier is at
    full capacity (4)")."""
    kind = "attach" if carry_mode(d, bps) == "attach" else "stow"   # the seats it carries in (_carrier_cap)
    aboard = set((stowed_map or {}).get(d["device_code"], []))
    aboard |= {x.get("device_code") for x in (d.get("attached_devices" if kind == "attach" else "stowed_devices") or [])
               if isinstance(x, dict) and x.get("device_code")}
    try:
        counted = int(d.get(f"{kind}_used") or 0)
    except (TypeError, ValueError):
        counted = 0
    return _carrier_cap(d, bps) - max(len(aboard), counted) + len(aboard & set(mine))


def destination(star: str, stars: dict[str, dict]) -> str:
    """Where to send things in a system: its entry point when the catalog knows it, else the star."""
    return (stars.get(star) or {}).get("entry_point") or star


# --- turning a plan into job steps -----------------------------------------------------------------------
def tag_step(code: str, add: list[str] | None = None, remove: list[str] | None = None) -> dict:
    cfg: dict = {}
    if add:
        cfg["add_tags"] = add
    remove = [t for t in remove or [] if t not in (add or [])]   # a tag in both add and remove is refused
    if remove:
        cfg["remove_tags"] = remove
    what = " ".join([f"+{t}" for t in add or []] + [f"−{t}" for t in remove or []])
    return step(f"tag {code} {what}", f"/devices/{code}", {"configuration": cfg}, method="PATCH")


def tag_steps(p: dict) -> list[dict]:
    """Spare marking only — tags for moves are set by the delivery jobs themselves."""
    out = []
    arrived = set(p.get("arrived") or [])
    for code in sorted(set(p["tag_add"]) | set(p["tag_remove"])):
        if code in p["moves"] or code in arrived:   # the arrival step sets those (and the fleet it joins)
            continue
        add, rem = p["tag_add"].get(code, []), p["tag_remove"].get(code, [])
        if add or rem:
            out.append(tag_step(code, add, rem))
    return out


def print_steps(pr: dict) -> list[dict]:
    from .modular import MODULAR_TYPES
    body = {"command": "enqueue_print", "device_type": pr["device_type"], "quantity": pr["n"],
            "tags": pr.get("tags") or [to_tag(pr["star"])] + ([fl.fleet_tag(pr["fleet"])] if pr.get("fleet") else [])}
    if pr["device_type"] in MODULAR_TYPES and pr.get("factory_star") and pr["factory_star"] != pr["star"]:
        body["flatpack"] = True   # bound for another system: printed compacted, so it needn't fold up (hours) to travel
    return [step(f"print {pr['n']}× {pr['device_type']} on {pr['factory']} for {pr['star']}"
                 + (" (flat-packed)" if body.get("flatpack") else ""), f"/devices/{pr['factory']}", body)]


def release_step(d: dict) -> list[dict]:
    """A device leaving for another system is released from its AMI controller first, or the controller keeps
    commanding it from the old system."""
    c = d.get("controller_device_code")
    if not c:
        return []
    return [step(f"{c}: release {d['device_code']}", f"/devices/{c}", {"command": "release", "devices": [d["device_code"]]})]


def is_ami_controller(d: dict) -> bool:
    return "set_directive" in (d.get("available_commands") or []) or (
        "controller" in (d.get("device_type") or "") and "ami" in (d.get("device_type") or ""))


def leave_steps(d: dict, managed: dict[str, list[str]] | None = None, leaving: set[str] | frozenset = frozenset()) -> list[dict]:
    """Before a device leaves its system: free it from its own controller, and if it *is* an AMI controller
    (e.g. a new survey controller put to work where it was printed), stop its directive and let its drones go.
    `leaving`: devices going with it; one whose controller is among them is let go by that controller instead."""
    steps = [] if d.get("controller_device_code") in leaving else release_step(d)
    if is_ami_controller(d):
        code = d["device_code"]
        kids = sorted((managed or {}).get(code) or [])
        if kids:
            steps.append(step(f"{code}: release {len(kids)} device(s) before leaving", f"/devices/{code}",
                              {"command": "release", "devices": kids}))
        if d.get("ami_directive") or kids:
            steps.append(step(f"{code}: clear directive before leaving", f"/devices/{code}", {"command": "clear_directive"}))
    return steps


def self_move_steps(code: str, dest_star: str, stars: dict, d: dict, managed: dict | None = None,
                    gathering: bool = False, join: str | None = None) -> list[dict]:
    """`join`: the fleet tag it gets as it leaves (a spare sent to a stationed fleet), so it counts as that fleet's
    incoming from then on."""
    tags = set(d.get("tags") or [])
    steps = leave_steps(d, managed)
    drop = sorted(({SPARE, STOCK} & tags) | set(_other_fleets(d, join))) if not gathering else []
    add = ([to_tag(dest_star)] if to_tag(dest_star) not in tags else []) + ([GATHER] if gathering else []) \
        + ([join] if join and join not in tags else [])
    if add or drop:
        steps.append(tag_step(code, add or None, drop or None))
    dest = destination(dest_star, stars)
    st = step(f"{code} → {dest}", f"/devices/{code}", {"command": "travel", "destination": dest},
              wait=["travel.arrived"], match={"destination": dest_star}, critical=True)
    st["wait_device"] = code
    steps.append(st)
    steps.append(rehome_step(code, d, dest_star, keep_spare=gathering, join=join))
    return steps


def _other_fleets(d: dict, join: str | None) -> list[str]:
    """The fleet: tags a device joining `join` leaves (snapshot 2026-11-01: rigs handed from Miner_10 to Miner_2 and
    Miner_7 kept fleet:miner-10, so two fleets counted them)."""
    return [t for t in d.get("tags") or [] if join and t.startswith("fleet:") and t != join]


def rehome_step(code: str, d: dict, star: str, keep_spare: bool = False, join: str | None = None) -> dict:
    """On arrival: drop the to: tag (and any spare / old home: tag); `join`: the fleet it now belongs to.
    keep_spare: a spare gathered at the depot — it stays spare and belongs to no fleet."""
    if keep_spare:
        old = [t for t in d.get("tags") or [] if t.startswith(("home:", "at:", "to:"))]
        return tag_step(code, None, sorted(set(old) | {to_tag(star), GATHER}))
    old = [t for t in d.get("tags") or [] if t.startswith(("home:", "to:")) or t == SPARE
           or (t.startswith("at:") and star_of(t[3:].upper()) != star)]   # a pin for another system no longer applies
    old += [d["_was_to"]] if d.get("_was_to") else []
    old += _other_fleets(d, join)
    if lifted(d):   # carried to its spot: the lift and its pin are done
        old += [LIFT] + [t for t in d.get("tags") or [] if t.startswith("at:")]
    return tag_step(code, [join] if join and join not in (d.get("tags") or []) else None, sorted(set(old) | {to_tag(star)}))


def delivery_steps(dl: dict, by_code: dict, stars: dict, carriers_return: bool, managed: dict | None = None,
                   gathering: set[str] | frozenset = frozenset(), assign: dict[str, str] | None = None,
                   radii: dict[str, float] | None = None, max_cruise_au: float | None = None,
                   info_targets: dict[str, dict] | None = None) -> list[dict]:
    """`gathering`: spares being taken to the depot — they stay spare and join no fleet there.
    `info_targets`: information beacons' deploy locations (kv info_beacon_targets): one dropped at its own is deployed,
    given its text and switched on before the carrier leaves (Joe 2026-11-28: out of reach it can't be switched on).
    `assign`: device -> the fleet tag it gets as it leaves (spares sent to a stationed fleet).
    Devices near the pick-up point fly over and board; devices that can't fly (beacons) and devices far from it (more than
    `max_cruise_au` of cruising) are fetched by the carrier afterwards, nearest first."""
    assign = assign or {}
    carrier, cloc, dest_star = dl["carrier"], dl["carrier_loc"], dl["to"]
    dest_of = dl.get("dest_of") or {}   # a relay run: the system each relay goes to (the rest go to dest_star)
    rep = dl.get("replicant")
    travel_path = f"/replicants/{rep}/travel" if rep else f"/devices/{carrier}"

    def move(to: str, why: str, match: str) -> dict:
        body = {"destination": to} if rep else {"command": "travel", "destination": to}
        st = step(f"{carrier} → {to} ({why})", travel_path, body, wait=["travel.arrived"], match={"destination": match},
                  critical=True)
        st["wait_device"] = carrier
        return st

    steps: list[dict] = []
    by_code = dict(by_code)
    aboard, unload = set(), []
    for code in dl["devices"]:   # already riding: in this carrier (nothing to board), or in another one (out first)
        d = by_code.get(code) or {}
        host = d.get("stowed_in_device_code") or d.get("attached_to_device_code")
        if d.get("location") or not host:
            continue
        if host == carrier:
            aboard.add(code)
        elif (by_code.get(host) or {}).get("location"):
            if d.get("attached_to_device_code"):   # the carrier it hangs on lets go of it
                st = step(f"{host}: detach {code} (for {carrier})", f"/devices/{host}", {"command": "detach", "device": code},
                          wait=["device.detached"], timeout=SHORT_TIMEOUT, critical=True)
                st["wait_device"] = host
                unload.append(st)
            else:                                   # it deploys out of the hold it's in
                unload.append(fl.deploy_out_step({**d, "_from_host": host}))
            by_code[code] = {**d, "location": by_code[host]["location"], "stowed_in_device_code": None,
                             "attached_to_device_code": None}
    if dl.get("fetch_from"):   # the carrier comes over from another system first
        steps.append(move(destination(dl["from"], stars), f"fly in from {star_of(dl['fetch_from'])} to pick up", dl["from"]))
        if cloc and cloc != destination(dl["from"], stars):
            steps.append(move(cloc, "pick-up point", cloc))
    steps += unload
    for code in dl["devices"]:
        steps += leave_steps(by_code.get(code, {}) or {"device_code": code}, managed, set(dl["devices"]))
    for code in dl["devices"]:  # mark them as on their way (and not spare any more, unless just being gathered)
        tags = set(by_code.get(code, {}).get("tags") or [])
        to = to_tag(dest_of.get(code, dest_star))
        add = ([to] if to not in tags else []) + ([GATHER] if code in gathering else []) \
            + ([assign[code]] if assign.get(code) and assign[code] not in tags else [])
        add = add or None
        rem = (sorted(({SPARE, STOCK} & tags) | set(_other_fleets(by_code.get(code, {}), assign.get(code)))) or None) \
            if code not in gathering else None
        if add or rem:
            steps.append(tag_step(code, add, rem))
    first = len(steps)
    todo = [c for c in dl["devices"] if c not in aboard]
    grounded = [c for c in todo if (not can_travel(by_code.get(c, {}) or {}) or lifted(by_code.get(c, {}) or {}))
                and by_code.get(c, {}).get("location") != cloc]
    far = [c for c in todo if c not in grounded and by_code.get(c, {}).get("location") != cloc
           and fl.far_apart(by_code.get(c, {}).get("location"), cloc, radii, max_cruise_au)]
    fly = [c for c in todo if by_code.get(c, {}).get("location") != cloc and c not in grounded and c not in far]
    for code in fly:
        steps.append(step(f"{code} → {cloc} (to board {carrier})", f"/devices/{code}", {"command": "travel", "destination": cloc}))
    for i, code in enumerate(fly):
        w = step(f"wait for {code} at {cloc}", "", None, method="WAIT", wait=["travel.arrived"], match={"destination": cloc},
                 timeout=STEP_TIMEOUT)
        w["wait_device"] = code
        w["seq0_from"] = first + i
        steps.append(w)
    attach = dl.get("mode") == "attach"
    # Boarding and unloading are critical: if a device doesn't get on, the carrier must not fly off without it
    # (and it must not be re-homed to a system it never reached); if it can't get off, it must not ride back.
    # First everyone at (or flown to) the pick-up point, before the carrier goes anywhere …
    for code in [c for c in todo if c not in grounded and c not in far]:
        steps.append(fl.board_step(carrier, code, "attach" if attach else "stow"))
    # … then the carrier fetches the rest, nearest first: devices that can't fly (beacons: into its hold) and far ones
    stops: dict[str, list[str]] = {}
    for code in grounded + far:
        stops.setdefault(by_code[code].get("location"), []).append(code)
    cur = cloc
    while stops:
        loc = min(stops, key=lambda x: (fl.cruise_au(cur, x, radii), x))
        codes = stops.pop(loc)
        steps.append(move(loc, "pick up " + ", ".join(codes), loc))
        cur = loc
        for code in codes:
            steps.append(fl.board_step(carrier, code, "attach" if attach else "stow"))
    def drop_steps(codes_: list[str], stop: str, spot: str = "") -> list[dict]:
        out = []
        for code in codes_:
            if attach:
                st = step(f"{carrier}: detach {code} in {stop}", f"/devices/{carrier}", {"command": "detach", "device": code},
                          critical=True)
            else:
                st = step(f"deploy {code} in {stop}", f"/devices/{code}", {"command": "deploy"}, wait=["device.deployed"],
                          timeout=SHORT_TIMEOUT, critical=True)
                st["wait_device"] = code
            out.append(st)
            t = (info_targets or {}).get(code) or {}
            if (by_code.get(code) or {}).get("device_type") == "information_beacon" and t and code not in gathering \
                    and star_of(t.get("dest")) == stop:
                if attach:   # a detached beacon still waits to be deployed (live 2026-11-25)
                    dp = step(f"deploy {code} in {stop}", f"/devices/{code}", {"command": "deploy"}, wait=["device.deployed"],
                              timeout=SHORT_TIMEOUT)
                    dp["wait_device"] = code
                    out.append(dp)
                if t.get("text"):
                    out.append(step(f"{code}: write its text", f"/devices/{code}",
                                    {"configuration": {"settings": {"description": t["text"]}}}, method="PATCH"))
                if t.get("activate"):
                    out.append(activate_step(code, critical=True))   # refused: the job stops with the carrier still there
            if (by_code.get(code) or {}).get("device_type") in RELAY_TYPES and code not in gathering \
                    and not (spot and not is_lagrange(spot)):
                # (one pinned to a spot that isn't an L4/L5 point is there for a deal, which takes it as it is: live
                # 2026-12-02, three relay stations for the DORBARAS-4 contract were consumed off, while each run had
                # stopped on "can only be deployed at L4 or L5 Lagrange points")
                # switched on while the carrier is still there: left off out of everyone's reach it can't be commanded
                # any more (live 2026-10-15: F6A3A357 dropped at KAMUYIS, "out_of_range"); placement takes it to L4/L5 after
                out.append(activate_step(code, critical=True))   # refused: the job stops with the carrier still there
            out.append(rehome_step(code, by_code.get(code, {}), stop, keep_spare=code in gathering, join=assign.get(code)))
        return out

    for stop in [dest_star] + list(dl.get("stops") or []):   # a relay run (dest_of / stops) drops system by system
        here_codes = [c for c in dl["devices"] if dest_of.get(c, dest_star) == stop]
        # a device pinned to a spot in this system (`at:`, e.g. a locker's price) is dropped right there: one that can't
        # fly can't get there on its own (live 2026-10-21: 3 compute cores for the TWAFFY-OORT locker left at TWAFFY-11-L4)
        spots: dict[str, list[str]] = {}
        for code in here_codes:
            pin = pinned_at(by_code.get(code) or {})
            spots.setdefault(pin if pin and star_of(pin) == stop else "", []).append(code)
        for spot in sorted(spots):
            if spot:
                steps.append(move(spot, f"deliver {len(spots[spot])} to {spot}", spot))
            else:
                steps.append(move(destination(stop, stars), f"deliver {len(spots[spot])} to {stop}", stop))
                if (not is_lagrange(destination(stop, stars))
                        and any((by_code.get(c) or {}).get("device_type") in RELAY_TYPES and c not in gathering
                                for c in spots[spot])):
                    # game v4.0.0: a relay switches on only at an L4/L5 point, and a new system's entry point is unknown
                    # until it's explored (live 2026-11-09: 18 relays dropped at Oort clouds and Kuiper belts, left dark):
                    # the job runner picks the spot once the carrier is there (_to_entry)
                    st = move(stop, "to an L4/L5 point: relays switch on only there", stop)
                    st["to_entry"] = stop
                    steps.append(st)
            steps += drop_steps(spots[spot], stop, spot)
    back = destination(dl["back_to"], stars) if dl.get("back_to") else dl.get("fetch_from") or cloc
    if (carriers_return or dl.get("back_to")) and back and not dl.get("stay"):
        steps.append(move(back, f"home to its fleet in {dl['back_to']}" if dl.get("back_to") else "return", star_of(back)))
    return steps


def in_transit(d: dict, by_code: dict, stowed_in: dict | None = None) -> bool:
    """The device, or the carrier it rides in, is still traveling (a carried device can report the destination's
    location while its carrier is mid-surge)."""
    host = by_code.get(d.get("attached_to_device_code") or d.get("stowed_in_device_code")
                       or (stowed_in or {}).get(d.get("device_code")) or "")
    for x in (d, host or {}):
        if fl.in_flight(x) or str(x.get("status") or "").lower().startswith(("travel", "cruis", "surg")):
            return True
    return False


def arrived_steps(code: str, d: dict, stowed_in: dict, join: str | None = None) -> list[dict]:
    steps = []
    status = str(d.get("status") or "")
    if d.get("attached_to_device_code") or "attach" in status:
        carrier = d.get("attached_to_device_code") or stowed_in.get(code)
        steps.append(step(f"{carrier}: detach {code}", f"/devices/{carrier}", {"command": "detach", "device": code}, critical=True))
    elif code in stowed_in or status.startswith("stowed"):
        st = step(f"deploy {code}", f"/devices/{code}", {"command": "deploy"}, wait=["device.deployed"], timeout=SHORT_TIMEOUT,
                  critical=True)
        st["wait_device"] = code
        steps.append(st)
    here = star_of(d.get("location"))
    tagged = next((t[3:].upper() for t in d.get("tags") or [] if t.startswith("to:") and is_place(t[3:])), None)
    dest = tagged if tagged and star_of(tagged) == here else here   # a to: tag naming a place here, else where it landed
    gathered = GATHER in (d.get("tags") or [])   # taken to the depot as a spare: it stays spare there
    steps.append(rehome_step(code, d, dest, keep_spare=gathered, join=join))
    if gathered:
        return steps
    pin = pinned_at(d)
    spot = d.get("location")
    if pin and star_of(pin) == dest and d.get("location") != pin and can_travel(d):   # (a grounded one waits for a carrier)
        steps.append(pin_step(code, pin))   # delivered to the system: now the exact spot it was ordered for
        spot = pin
    if relay_ready_at(d, spot):
        steps.append(activate_step(code))
    return steps


# information beacons too (Joe 2026-11-28: bulk-imported story beacons, one per system, ride a vessel's hold together)
ESCORTED_TYPES = ("ftl_relay", "ftl_beacon", "deep_space_relay_station", "information_beacon")


HELD_AFTER_RUN_S = 1800


def held_carriers(devices: list[dict], jobs: list[dict], busy: set[str], now: Any) -> dict[str, str]:
    """Free carriers whose loadouts run ended in the last HELD_AFTER_RUN_S with relays or beacons still aboard that are
    tagged for other systems: the next loadout plan takes them on from there, not logistics' idle moves. {carrier: star}"""
    from datetime import datetime, timezone
    ended: set[str] = set()
    for j in jobs:
        if j.get("rule") != "loadouts" or j.get("status") in ("running", "waiting") or not j.get("device"):
            continue
        try:
            t = datetime.fromisoformat(str(j.get("finished_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        if (now - t).total_seconds() < HELD_AFTER_RUN_S:
            ended.add(j["device"])
    by = {d.get("device_code"): d for d in devices}
    out: dict[str, str] = {}
    for d in devices:
        c = d.get("stowed_in_device_code") or d.get("attached_to_device_code")
        if not c or c not in ended or c in busy or (d.get("device_type") or "") not in ESCORTED_TYPES:
            continue
        here = star_of((by.get(c) or {}).get("location"))
        if any(str(t).startswith("to:") and is_place(t[3:]) and star_of(t[3:].upper()) != here for t in d.get("tags") or []):
            out[c] = here or "?"
    return out


def escort_wanted(p: dict) -> dict[str, int]:
    """Systems where relays or beacons wait for a vessel hosting a replicant to take them beyond the network: {star: how
    many}. The logistics pass keeps one such vessel free near each (it runs first and took them all, live 2026-10-23)."""
    out: dict[str, int] = {}
    for u in p.get("unmet") or []:
        if u.get("escort_from") and any(t.strip() in ESCORTED_TYPES for t in str(u.get("type") or "").split(",")):
            out[u["escort_from"]] = out.get(u["escort_from"], 0) + int(u.get("n") or 1)
    return out


def relay_ready_at(d: dict, loc: str | None) -> bool:
    """An FTL relay arriving at, or moved to, an L4/L5 point is switched on there (owner, 2026-10-15). (A delivery
    switches it on at the drop-off anyway, while its carrier is still there: see delivery_steps.)"""
    from .placement import is_lagrange
    return (d.get("device_type") or "") in RELAY_TYPES and is_lagrange(loc) \
        and not str(d.get("status") or "").startswith("relaying") and SPARE not in (d.get("tags") or [])


def relay_off_to_pin(d: dict, devices: list[dict]) -> bool:
    """A relay switched on away from its pin (live 2026-10-29: B2B8B2EA, sent to the OTHILETH-1-EVT-007 contract,
    relaying at OTHILETH-1-L4 for days) is switched off and moved, but only while another relay keeps its system
    covered."""
    return (d.get("device_type") or "") == "ftl_relay" and str(d.get("status") or "").startswith("relaying") \
        and star_of(d.get("location")) in relaying_stars(devices, {d.get("device_code")})


def deactivate_step(code: str) -> dict:
    return step(f"deactivate {code}", f"/devices/{code}", {"command": "deactivate"})


def activate_step(code: str, critical: bool = False) -> dict:
    return step(f"activate {code}", f"/devices/{code}", {"command": "activate"}, critical=critical)


def pin_step(code: str, loc: str, why: str = "its at: pin") -> dict:
    st = step(f"{code} → {loc} ({why})", f"/devices/{code}", {"command": "travel", "destination": loc},
              wait=["travel.arrived"], match={"destination": loc})
    st["wait_device"] = code
    return st


def describe(p: dict) -> list[str]:
    """Plain-language list of what a pass would do."""
    out = []
    for c in p.get("cancel_orders") or []:
        who = f"spare {c['spare']} takes the place of" if c.get("spare") else f"{c['star']} has its count without"
        out.append(f"{who} the {c['device_type']} queued on {c['factory']} for {c['star']}: that print comes off the queue")
    for ctrl, codes in sorted((p.get("releases") or {}).items()):
        spare = [c for c in codes if c in set(p.get("made_spare") or [])]
        other = [c for c in codes if c not in spare]
        if spare:
            out.append(f"{ctrl} releases {', '.join(spare)} (no longer in the loadout: spare)")
        if other:
            out.append(f"{ctrl} releases {', '.join(other)} (run from another system, or another fleet's)")
    joins = Counter(t for code, tags in p["tag_add"].items() if code not in p["moves"] for t in tags if t.startswith("fleet:"))
    for t, n in sorted(joins.items()):
        out.append(f"{n} device(s) join {t} (they count for that fleet wherever they go)")
    old = sorted(code for code, tags in p["tag_remove"].items() if any(t.startswith("home:") for t in tags))
    if old:
        out.append(f"drop the old home: tag from {len(old)} device(s)")
    for code, tags in sorted(p["tag_add"].items()):
        if code not in p["moves"] and SPARE in tags:
            d = p["by_code"].get(code, {})
            out.append(f"mark {code} ({d.get('device_type')}, {star_of(d.get('location'))}) as spare")
    for code, tags in sorted(p["tag_remove"].items()):
        if code not in p["moves"] and SPARE in tags:
            out.append(f"{code} is needed where it is: remove spare")
    for pr in p["prints"]:
        out.append(f"print {pr['n']}× {pr['device_type']} on {pr['factory']} ({pr['factory_star']}) for {pr['star']}"
                   + (f" — {pr['note']}" if pr.get("note") else ""))
    for code, dest in p["self_moves"]:
        out.append(f"{code} ({p['by_code'][code].get('device_type')}) flies to {dest}")
    for dl in p["deliveries"]:
        how = "attaches" if dl.get("mode") == "attach" else "stows"
        came = f" (flies in from {star_of(dl['fetch_from'])} to pick them up at {dl['carrier_loc']})" if dl.get("fetch_from") else ""
        out.append(f"{dl['carrier']} {how} {', '.join(dl['devices'])} and carries them from {dl['from']} to {', '.join([dl['to']] + list(dl.get('stops') or []))}{came}")
    if p.get("gathering"):
        out.append(f"gather {len(p['gathering'])} idle spare(s) at the depot {p.get('depot')}: {', '.join(p['gathering'])}"
                   if ", " not in (p.get("depot") or "") else f"gather {len(p['gathering'])} idle spare(s) at the nearest "
                   f"receiving point: {', '.join(c + ' → ' + p['moves'].get(c, '?') for c in p['gathering'])}")
    for code in p.get("returning") or []:
        d = p["by_code"].get(code, {})
        out.append(f"{code} ({d.get('device_type')}) is away from its fleet's home, in {star_of(d.get('location'))}: "
                   f"send it back to {p['moves'].get(code)}")
    for code in p["arrived"]:
        out.append(f"{code} has arrived: deploy if stowed, clear its to:/spare tags"
                   + (f", then go to {pinned_at(p['by_code'][code])}" if pinned_at(p["by_code"].get(code, {})) else ""))
    for code, loc in p.get("pins") or []:
        out.append(f"{code} ({p['by_code'][code].get('device_type')}) goes to {loc} (pinned there)")
    for code, loc in p.get("places") or []:
        out.append(f"{code} ({p['by_code'][code].get('device_type')}) is at {p['by_code'][code].get('location')}: "
                   f"move it to {loc}")
    for m in p.get("misplaced") or []:
        out.append(f"{m['code']} ({m['type']}) is at {m['location']}: {m['why']}")
    for r in p.get("routes") or []:
        if r.get("retire"):
            out.append(f"{r.get('from_fleet') or r['source']}: the ferry at {r['source']} stops (the logistics fleet returns "
                       f"the piles)" + (f"; {len(r.get('hand') or [])} freighter(s) join the logistics fleet" if r.get("hand") else ""))
            continue
        bits = []
        if r.get("adopt"):
            bits.append(f"adopts freighter(s) {', '.join(a['code'] for a in r['adopt'])}")
        if r.get("resend", True):
            bits.append(f"ferries {r['collect']} → {r['deliver']}")
        fleet = len(r.get("fleet") or []) + len(r.get("adopt") or [])
        out.append(f"{r['controller']} {' and '.join(bits)} ({r.get('from_fleet') or r['source']} → {r.get('to_fleet') or r['dest']}, "
                   f"{r['source']} → {r['dest']}, {fleet} freighter(s))")
    for u in p["unmet"]:
        if u["type"] == "data":
            out.append(f"waiting for good data: {u['why']}")
        elif u["type"] == "materials":
            out.append(f"materials from {u.get('fleet') or u['star']}: {u['why']}")
        else:
            out.append(f"can't fill {u['n']}× {u['type']} in {u['star']}: {u['why']}")
    return out


# --- materials: a fleet's home system ferries to the fleet it names ------------------------------------------
def _stock_total(items: dict) -> float:
    return sum(as_amounts(items).values())


def drop_point(star: str, devices: list[dict], inventory: dict[str, dict], stars: dict[str, dict]) -> str:
    """Where materials should land in a destination: the spot with the most autofactories (then other working printers,
    then the bigger pile), else its biggest stockpile, else its entry point. A spare printer never counts (live
    2026-11-14: a spare structural fabricator at SOLARES-4-L4 sorted before the 3 autofactories at SOLARES-BELT-1, so the
    belt's whole stockpile was being consolidated away from them)."""
    spots: dict[str, list[int]] = {}
    for d in devices:
        loc = d.get("location")
        if not loc or star_of(loc) != star or not is_factory(d) or "spare" in (d.get("tags") or []):
            continue
        s = spots.setdefault(loc, [0, 0])
        s[0] += 1   # every general factory counts alike (autofactory, orbital foundry)
    if spots:
        return min(spots, key=lambda l: (-spots[l][0], -spots[l][1], -_stock_total(inventory.get(l) or {}), l))
    piles = sorted(((loc, _stock_total(items)) for loc, items in inventory.items() if star_of(loc) == star), key=lambda kv: -kv[1])
    if piles:
        return piles[0][0]
    return destination(star, stars)


def pickup_point(star: str, inventory: dict[str, dict]) -> str | None:
    """The biggest pile in `star`, never an asteroid's own location: a ferry collecting there keeps its freighters
    waiting at the rock until it strikes (live 2026-11-16, RENGRELOR-OBJ-1: 3 freighters lost)."""
    from .rockchase import is_rock
    piles = sorted(((loc, _stock_total(items)) for loc, items in inventory.items() if star_of(loc) == star
                    and _stock_total(items) > 0 and not is_rock(loc)),
                   key=lambda kv: -kv[1])
    return piles[0][0] if piles else None


FERRY_TAG = "ferry"
IN_SYSTEM_HAULERS = ("transport_drone", "transport_hauler")


def is_freighter(d: dict) -> bool:
    return "freighter" in (d.get("device_type") or "")


def is_transport_controller(d: dict) -> bool:
    t = d.get("device_type") or ""
    return ("transport" in t and "controller" in t) or (
        "transport" in t and "set_directive" in (d.get("available_commands") or []) and not any(h in t for h in IN_SYSTEM_HAULERS))


def material_routes(cfg: dict, devices: list[dict], inventory: dict[str, dict], stars: dict[str, dict], busy: set[str],
                    current: dict[str, dict], managed: dict[str, str] | None = None,
                    logistics: str | None = None) -> tuple[list[dict], list[dict]]:
    """([route], [unmet]). One ferry per source system: a fleet whose `materials` names another fleet sends its home
    system's biggest stockpile to that fleet's home system (a fleet set to take materials in is a destination).

    Interstellar hauling is done by cargo freighters (surge drive) under a *ferry controller*: an AMI
    transport controller in the source that is tagged `ferry`, or already runs freighters, or manages
    nothing else. Transport drones and haulers stay on in-system work, so the controller that runs them
    is never given the ferry. Each pass, idle unmanaged freighters in the source are adopted by the
    ferry controller (flying to it first if they are elsewhere in the system).

    current: controller -> its latest directive {"directive", "configuration", "finished"}.
    managed: device -> the controller that manages it.
    logistics: the id of a logistics fleet, when there is one. Then no fleet ferries (Joe 2027-01-02): the logistics
    fleet returns the piles, scarce resources first, and logistics trips no longer find a ferry took the pile (live
    2027-01-02: Miner_10's ferry emptied MENIOLEI-BELT-1 under three runs, Chaser_1's took RENGRELOR-3-L4's 1,557
    conductive). A running ferry is stopped once its freighters are empty ({"retire": True} routes); a mining fleet's
    empty idle freighters join the logistics fleet (a rock chaser keeps its own for the rock shuttles).
    """
    cfg = normalize(cfg)
    managed = managed or {}
    ignore = set(cfg["ignore_tags"])
    pos = {k: (v or {}).get("position") or {} for k, v in stars.items()}
    fleets = cfg.get("fleets") or []
    by_code = {d.get("device_code"): d for d in devices}
    routes, unmet = [], []
    pairs: dict[str, tuple[str, dict, dict]] = {}   # source star -> (dest star, from fleet, to fleet)
    for f in sorted(fleets, key=lambda f: f.get("id") or ""):
        if not f.get("materials") or f.get("materials") == "self" or not f.get("home"):
            continue
        to = fl.materials_target(f, fleets)
        if not to or not to.get("home"):
            unmet.append({"star": f.get("home") or "", "fleet": f.get("name"), "type": "materials", "n": 0,
                          "why": "the fleet it sends to is gone or has no home system"})
        elif to["home"] == f["home"]:
            unmet.append({"star": f["home"], "fleet": f.get("name"), "type": "materials", "n": 0,
                          "why": f"{to.get('name')} is in the same system, nothing to ferry"})
        elif f["home"] in pairs:
            unmet.append({"star": f["home"], "fleet": f.get("name"), "type": "materials", "n": 0,
                          "why": f"{f['home']} already ferries to {pairs[f['home']][2].get('name')} (one route per system)"})
        else:
            pairs[f["home"]] = (to["home"], f, to)

    def runs(ctrl: str) -> list[dict]:
        return [by_code[d] for d, c in managed.items() if c == ctrl and d in by_code]

    for src in sorted(pairs):
        dest, from_f, to_f = pairs[src]
        if logistics:
            r = retire_ferry(src, from_f, devices, busy, current, managed, logistics, ignore)
            if r:
                routes.append(r)
            continue
        ctrls = [d for d in devices if star_of(d.get("location")) == src and is_transport_controller(d)
                 and not (ignore & set(d.get("tags") or []))]
        if not ctrls:
            unmet.append({"star": src, "type": "materials", "n": 0, "why": f"no AMI transport controller in {src} to ferry to {dest}"})
            continue

        IN_SYSTEM = ("delivery", "shuttle", "consolidate")

        def directive_of(c: dict) -> str | None:
            cur = current.get(c["device_code"]) or {}
            return None if cur.get("finished") else cur.get("directive")

        # never the controller on in-system work (delivery/shuttle/consolidate): a ferry would replace that job.
        # A controller already ferrying keeps its fleet as it is — the game's ferry also uses transport
        # drones riding surge plates in taxi mode, so drones under a ferry controller are fine.
        ferry_ctrls = [c for c in ctrls if directive_of(c) not in IN_SYSTEM or FERRY_TAG in (c.get("tags") or [])]
        if not ferry_ctrls:
            busy_c = ", ".join(f"{c['device_code']} ({directive_of(c)})" for c in ctrls)
            unmet.append({"star": src, "type": "materials", "n": 0,
                          "why": f"every transport controller in {src} is on in-system work [{busy_c}] — add one for ferrying"})
            continue

        def rank(c: dict) -> tuple:
            fleet = runs(c["device_code"])
            return (FERRY_TAG not in (c.get("tags") or []), directive_of(c) != "ferry",
                    not any(is_freighter(x) for x in fleet), c["device_code"])
        ctrl = sorted(ferry_ctrls, key=rank)[0]
        code = ctrl["device_code"]
        fleet = [x for x in runs(code) if is_freighter(x)]
        held = [d for d in devices if is_freighter(d) and star_of(d.get("location")) == src
                and managed.get(d["device_code"]) not in (None, code) and str(d.get("status") or "").startswith("idle")
                and directive_of(by_code.get(managed[d["device_code"]], {"device_code": ""})) in IN_SYSTEM]
        release: dict[str, list[str]] = {}
        for d in held:  # a freighter stuck under the in-system controller moves over to the ferry controller
            release.setdefault(managed[d["device_code"]], []).append(d["device_code"])
        adopt = sorted((d for d in devices if is_freighter(d) and star_of(d.get("location")) == src
                        and str(d.get("status") or "").startswith("idle")
                        and (d["device_code"] not in managed or d in held)
                        and d["device_code"] not in busy and not (ignore & set(d.get("tags") or []))
                        and bound_for(d, set(stars) | {src, dest}) in (None, src)), key=lambda d: d["device_code"])
        if not fleet and not adopt and not runs(code):
            unmet.append({"star": src, "type": "materials", "n": 0, "why": f"no cargo freighter in {src} for {code} to ferry with"})
            continue
        collect = pickup_point(src, inventory)
        if not collect:
            unmet.append({"star": src, "type": "materials", "n": 0, "why": "nothing stockpiled to send yet"})
            continue
        deliver = drop_point(dest, devices, inventory, stars)
        conf = {"collect": collect, "deliver": deliver}
        cur = current.get(code) or {}
        cc = cur.get("configuration") or {}
        from .rockchase import is_rock
        same_route = not is_rock(cc.get("collect")) and (star_of(cc.get("collect")) == src and star_of(cc.get("deliver")) == dest
                      and _stock_total(inventory.get(cc.get("collect")) or {}) > 0 or cc == conf)
        running = cur.get("directive") == "ferry" and not cur.get("finished") and same_route
        if running:  # keep its current pick-up while that still has stock — re-sending just resets the run
            conf = {"collect": cc.get("collect"), "deliver": cc.get("deliver")}
            collect, deliver = conf["collect"], conf["deliver"]
        if running and not adopt:
            continue  # already ferrying this route with everything it can use
        if code in busy:
            unmet.append({"star": src, "type": "materials", "n": 0, "why": f"{code} is busy with another job"})
            continue
        routes.append({"controller": code, "source": src, "dest": dest, "collect": collect, "deliver": deliver,
                       "from_fleet": from_f.get("name"), "to_fleet": to_f.get("name"), "fleet_id": from_f.get("id"),
                       "distance": _dist(src, dest, pos), "controller_loc": ctrl.get("location"),
                       "adopt": [{"code": d["device_code"], "location": d.get("location")} for d in adopt],
                       "fleet": [x["device_code"] for x in fleet], "resend": not running, "release": release,
                       "tag": FERRY_TAG not in (ctrl.get("tags") or [])})
    for u in unmet:   # name the sending fleet
        if not u.get("fleet") and u["star"] in pairs:
            u["fleet"] = pairs[u["star"]][1].get("name")
    return routes, unmet


def _empty(d: dict) -> bool:
    return float(d.get("cargo_used") or 0) < 1 and not any(float((c or {}).get("quantity") or 0) >= 1 for c in d.get("cargo") or [])


def retire_ferry(src: str, f: dict, devices: list[dict], busy: set[str], current: dict[str, dict],
                 managed: dict[str, str], logistics: str, ignore: set[str]) -> dict | None:
    """The stop of `src`'s ferry (material_routes, with a logistics fleet): its controller's directive is cleared once
    every freighter it runs is empty (cargo aboard is delivered by the ferry first), and a mining fleet's empty idle
    freighters move to the logistics fleet."""
    tag, ltag = fl.fleet_tag(f["id"]), fl.fleet_tag(logistics)
    ctrls = [d for d in devices if star_of(d.get("location")) == src and is_transport_controller(d)
             and not (ignore & set(d.get("tags") or [])) and d["device_code"] not in busy]
    stop, release = [], {}
    for c in ctrls:
        code = c["device_code"]
        cur = current.get(code) or {}
        ferrying = cur.get("directive") == "ferry" and not cur.get("finished")
        runs_ = [d for d in devices if managed.get(d.get("device_code")) == code and is_freighter(d)]
        if ferrying and any(not _empty(d) for d in runs_):
            continue   # cargo aboard: the ferry delivers it first
        # a rock chaser's controller also runs its rock shuttle (and keeps the ferry tag the chaser pass goes by)
        untag = FERRY_TAG in (c.get("tags") or []) and f.get("role") != "rock_chaser"
        if ferrying or untag:
            stop.append((code, ferrying, untag))
        if runs_ and f.get("role") != "rock_chaser":
            release[code] = [d["device_code"] for d in runs_ if d["device_code"] not in busy and _empty(d)]
    hand = []
    if f.get("role") != "rock_chaser":
        for d in devices:
            code = d.get("device_code")
            if not is_freighter(d) or tag not in (d.get("tags") or []) or code in busy or not _empty(d) \
                    or d.get("in_control_range") is False:
                continue
            ctl = managed.get(code) or d.get("controller_device_code")
            if ctl and code not in release.get(ctl, []):
                continue   # still run by a ferry that hasn't stopped
            if ctl or str(d.get("status") or "").startswith("idle"):
                hand.append((code, sorted(x for x in d.get("tags") or [] if x in (tag, FERRY_TAG, SPARE)
                                          or x.startswith(("home:", "to:", "at:")))))
    stopped = {c for c, _, _ in stop}
    release = {c: codes for c, codes in release.items()
               if codes and (c in stopped or not (current.get(c) or {}).get("directive") or (current.get(c) or {}).get("finished"))}
    by = {d.get("device_code"): d for d in devices}
    hand = [(c, rm) for c, rm in hand
            if not ((managed.get(c) or by[c].get("controller_device_code")) and not any(c in codes for codes in release.values()))]
    if not stop and not hand:
        return None
    return {"retire": True, "source": src, "dest": src, "from_fleet": f.get("name"), "fleet_id": f.get("id"),
            "controller": ([c for c, _, _ in stop] or sorted(release) or [None])[0], "stop": stop, "release": release,
            "hand": sorted(hand), "to_tag": ltag}


def retire_steps(r: dict) -> list[dict]:
    steps = []
    for code, ferrying, untag in r.get("stop") or []:
        if ferrying:
            steps.append(step(f"{code}: stop the ferry (logistics returns {r['source']}'s piles)", f"/devices/{code}",
                              {"command": "clear_directive"}))
        if untag:
            steps.append(tag_step(code, remove=[FERRY_TAG]))
    for ctrl, codes in sorted((r.get("release") or {}).items()):
        steps.append(step(f"{ctrl}: release {', '.join(codes)} (to the logistics fleet)", f"/devices/{ctrl}",
                          {"command": "release", "devices": codes}))
    for code, rm in r.get("hand") or []:
        steps.append(tag_step(code, [r["to_tag"]], rm))
    return steps


def ferry_steps(r: dict) -> list[dict]:
    if r.get("retire"):
        return retire_steps(r)
    code, cloc = r["controller"], r.get("controller_loc")
    steps = []
    if r.get("tag"):
        steps.append(tag_step(code, [FERRY_TAG]))  # marks it as the interstellar controller; in-system planners skip it
    away = [a for a in r.get("adopt") or [] if cloc and a["location"] != cloc]
    first = len(steps)
    for a in away:
        steps.append(step(f"{a['code']} → {cloc} (join {code})", f"/devices/{a['code']}", {"command": "travel", "destination": cloc}))
    for i, a in enumerate(away):
        w = step(f"wait for {a['code']} at {cloc}", "", None, method="WAIT", wait=["travel.arrived"], match={"destination": cloc},
                 timeout=STEP_TIMEOUT)
        w["wait_device"] = a["code"]
        w["seq0_from"] = first + i
        steps.append(w)
    for other, codes in sorted((r.get("release") or {}).items()):
        steps.append(step(f"{other}: release {len(codes)} cargo freighter(s) to {code}", f"/devices/{other}",
                          {"command": "release", "devices": codes}))
    if r.get("adopt"):
        codes = [a["code"] for a in r["adopt"]]
        steps.append(step(f"{code}: adopt {len(codes)} cargo freighter(s)", f"/devices/{code}", {"command": "adopt", "devices": codes}))
    if r.get("resend", True):
        steps.append(step(f"{code}: ferry {r['collect']} → {r['deliver']}", f"/devices/{code}",
                          {"command": "set_directive", "directive": "ferry",
                           "configuration": {"collect": r["collect"], "deliver": r["deliver"]}}, critical=True))
    steps.append(step(f"{code}: launch", f"/devices/{code}", {"command": "launch"}))
    return steps

# --- audit: do tags and controller assignments match the loadouts? ---------------------------------------------
def audit(cfg: dict, devices: list[dict], stars: dict[str, dict], p: dict, handoff_drones: set[str] | None = None,
          replicant_hosts: dict | None = None, busy: set[str] | None = None) -> list[dict]:
    """Inconsistencies between tags, controller assignments and the fleets, each with whether the next pass (`p`, the
    current plan) or the arrival hand-off fixes it. Devices of fleets away on a mission and ignored devices are left out,
    like in the planner."""
    cfg = normalize(cfg)
    ignore = set(cfg["ignore_tags"])
    stationed = {fl.fleet_tag(f["id"]): f for f in stationed_fleets(cfg)}
    every = {fl.fleet_tag(f["id"]): f for f in cfg["fleets"]}
    known = set(stars) | {star_of(d.get("location")) for d in devices} | {f["home"] for f in stationed.values()}
    by = {d.get("device_code"): d for d in devices}
    loc_of = {d.get("device_code"): d.get("location") for d in devices}
    releases = {c for codes in (p.get("releases") or {}).values() for c in codes}
    tag_rem = p.get("tag_remove") or {}
    moves, arrived = p.get("moves") or {}, set(p.get("arrived") or [])
    handoff_drones, busy = handoff_drones or set(), busy or set()
    tag_add = p.get("tag_add") or {}
    out: list[dict] = []

    def add(d: dict, issue: str, fixed: bool, how: str) -> None:
        # what can't be done right now isn't an open problem (Joe 2026-11-22: rows that never resolved): a device on a
        # running job, out of comms range or with no known position is handled by the pass after that clears
        wait = "" if fixed else waits(d)
        out.append({"code": d["device_code"], "type": d.get("device_type"), "location": d.get("location"),
                    "issue": issue, "fixed": fixed, "how": wait or how, "wait": bool(wait)})

    def waits(d: dict) -> str:
        if d.get("in_control_range") is False or str(d.get("status") or "").startswith("out_of_range"):
            return "out of comms range: handled once it's back in reach (stranded devices get a logistics rescue)"
        if d.get("location_stale"):
            return "its position is unknown right now: handled once the game reports it"
        if d["device_code"] in busy:
            return "a running job uses it: handled when that job ends"
        return ""

    for d in devices:
        tags_in_order = list(d.get("tags") or [])
        tags = set(tags_in_order)
        code = d.get("device_code")
        ftags = sorted(t for t in tags if t.startswith("fleet:"))
        if ignore & tags or code in (replicant_hosts or {}) or any(t not in stationed for t in ftags if t in every):
            continue
        here = star_of(d.get("location"))
        homes = sorted(t for t in tags if t.startswith("home:"))
        ctrl = d.get("controller_device_code")
        ctrl_dev = by.get(ctrl) or {}
        ferry = "transport" in (ctrl_dev.get("device_type") or "") and (
            (ctrl_dev.get("ami_directive") or {}).get("name") == "ferry" or FERRY_TAG in (ctrl_dev.get("tags") or []))
        taxi = d.get("taxi_mode") == "taxi" or "taxi" in tags
        removed = set(tag_rem.get(code, []))
        if SPARE in tags and ctrl and not ferry and not taxi:
            add(d, f"tagged spare but still run by {ctrl}", code in releases or SPARE in removed,
                "released by its controller" if code in releases else "spare removed (still needed)")
        if SPARE in tags and ftags:
            add(d, f"tagged spare and {', '.join(ftags)}", bool(set(ftags) & removed) or SPARE in removed,
                "fleet tag removed" if set(ftags) & removed else "spare removed")
        if len(ftags) > 1:
            gone = sorted(set(ftags) & removed)
            add(d, f"{len(ftags)} fleet tags: {', '.join(ftags)}", bool(gone), f"{', '.join(gone)} removed" if gone
                else "remove all but one on its device page")
        unknown = [t for t in ftags if t not in every]
        if unknown:
            add(d, f"{', '.join(unknown)}: no such fleet", set(unknown) <= removed, "tag removed")
        bad = sorted(t for t in tags if t.startswith(("to:", "at:")) and not is_place(t[3:]))
        if bad:
            add(d, f"{', '.join(bad)}: not a location (ignored)", set(bad) <= removed, "tag removed")
        if homes:
            add(d, f"old {', '.join(homes)} tag (from before stationed fleets)", bool(set(homes) & removed) or code in moves,
                "converted: it joins the fleet stationed there, or the tag is dropped")
        if ctrl and loc_of.get(ctrl) and star_of(loc_of[ctrl]) != here and here and not ferry and not taxi:
            add(d, f"run by {ctrl} in {star_of(loc_of[ctrl])} from another system", code in releases or code in moves,
                "released" if code in releases else "moved")
        dest = bound_for(d, known)
        if dest and here == dest:
            # a device still aboard its carrier, or on a running delivery job, is cleared by that job's last step (live
            # 2026-10-28: 7B1B81BA attached to 3E6D7DD7 at ANLOREN-7-L4, its job's detach and -to:anloren still to come)
            riding = code in busy or in_transit(d, by)
            dropped = any(t.startswith("to:") for t in removed)
            add(d, f"arrived in {dest} but still tagged to:{dest.lower()}", code in arrived or riding or dropped,
                "arrival step clears it" if code in arrived else "tag removed (it's working there)" if dropped
                else "its delivery job clears it on drop-off")
        kept = [t for t in tags_in_order if t.startswith("fleet:") and t not in removed]   # the planner's: first stays
        f = stationed.get(kept[0]) if kept else None
        if f and here and here != f["home"] and not dest and SPARE not in tags and not ctrl and d.get("taxi_mode") != "taxi" \
                and str(d.get("status") or "").startswith(("idle", "stowed")) and not d.get("location_stale"):
            add(d, f"idle in {here}, away from {f['name']}'s home {f['home']}", code in moves or code in busy,
                "sent home" if code in moves else "its delivery job brings it home" if code in busy
                else "the plan doesn't send it home (see the plan's notes)")
        cfleet = next((t for t in ctrl_dev.get("tags") or [] if t.startswith("fleet:")), None)
        if ctrl and cfleet and cfleet not in ftags and not (not ftags and cfleet in stationed):
            joins = cfleet in tag_add.get(code, ())
            add(d, f"run by {ctrl}, a controller of {cfleet}, but not in that fleet", code in releases or joins,
                f"joins {cfleet}" if joins else f"released by {ctrl}" if code in releases
                else f"release it from {ctrl}, or add it to the fleet")
        if code in handoff_drones:
            add(d, "idle in its system with no controller", True, "adopted by the system's controller")
    star_order = {s: i for i, s in enumerate(sorted(known))}
    return sorted(out, key=lambda x: (x["fixed"], x.get("wait", False), star_order.get(star_of(x["location"]), 0), x["code"]))


# --- prints ordered by this app (kv "loadout_orders") ------------------------------------------------------
# They count as incoming for their fleet until the device shows up. Seen live (2026-10-07): prints removed from a queue by
# hand kept counting for 48 h, so the fleet looked complete and nothing could be queued to fill it.
ORDER_GRACE_S = 600   # a fresh enqueue may not be in the device list yet


def forget_queued(orders: list[dict], factory: str, device_type: str | None = None, n: int | None = None) -> list[dict]:
    """Drop not-yet-printed orders on `factory` (of `device_type`, the newest `n` of them; all when n is None)."""
    drop = [i for i, o in enumerate(orders) if o.get("factory") == factory and not o.get("device_code")
            and (device_type is None or o.get("device_type") == device_type)]
    drop = set(drop[::-1][:n] if n is not None else drop)
    return [o for i, o in enumerate(orders) if i not in drop]


def queued_counts(dev: dict) -> tuple[Counter, int]:
    """What an autofactory still has to print, by type (its queue plus the current print), and how many it holds
    whose type isn't known (waiting for resources with no type shown)."""
    from . import printqueue as pq
    have: Counter = Counter()
    for it in pq.items(dev):
        have[it["device_type"]] += max(1, int(it.get("quantity") or 1))
    st = str(dev.get("status") or "")
    pr = dev.get("printing")
    if isinstance(pr, dict) and pr.get("device_type"):
        have[pr["device_type"]] += 1
        return have, 0
    if st.startswith("printing") and "(" in st:
        have[st[st.find("(") + 1:st.rfind(")")]] += 1
        return have, 0
    return have, 1 if st.startswith(("printing", "waiting")) else 0


def reconcile_orders(orders: list[dict], devices: list[dict], now_ts: float) -> list[dict]:
    """Drop orders their autofactory no longer holds (removed or cleared by hand, canceled, or lost), and printed
    ones whose new device code never came through after 30 minutes."""
    from .automations import _ts
    by = {d.get("device_code"): d for d in devices}
    out, groups = [], defaultdict(list)
    for o in orders:
        at = _ts(o.get("printed_at") or o.get("at"))
        age = now_ts - at.timestamp() if at else 0
        if o.get("device_code") == "?" and age > 1800:
            continue
        if not o.get("device_code") and o.get("factory") in by and age > ORDER_GRACE_S:
            groups[o["factory"]].append(o)
            continue
        out.append(o)
    # factories of one type at one spot share their prints (the virtual queue's feeder, owner 2026-11-03): an order
    # placed on one may print on a neighbor, so it counts against what the whole group holds (live 2026-11-09: each
    # system hub ordered on E76D3831 was fed to DA0371E9 or 9D363A2F, its order dropped, and 5 got queued for one)
    def spot(code: str) -> tuple:
        return queue_pool(by[code])
    pooled: dict[tuple, tuple[Counter, list[int]]] = {}
    for code, d in by.items():
        if code and (code in groups or any(spot(f) == spot(code) for f in groups)):
            have, unknown = queued_counts(d)
            c, u = pooled.setdefault(spot(code), (Counter(), [0]))
            c.update(have)
            u[0] += unknown
    for f, os_ in groups.items():
        have, unk = pooled[spot(f)]
        unknown = unk[0]
        for o in os_:   # oldest first: those print first
            t = o.get("device_type")
            if have[t] > 0:
                have[t] -= 1
            elif unknown > 0:
                unknown -= 1
            else:
                continue
            out.append(o)
        unk[0] = unknown
    order = {id(o): i for i, o in enumerate(orders)}
    return sorted(out, key=lambda o: order[id(o)])
