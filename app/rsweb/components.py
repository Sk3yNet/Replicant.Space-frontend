"""Prints that use up component devices (blueprint `components`, e.g. a biosphere cultivator takes 2 hydroponic bays,
1 nutrient synthesizer and 1 orbital farm). The factory uses components deployed at its location, and its queue
waits at the head until they're there (`waiting_for.components: {type: {have, need}}`, live 2026-10-18).

- A new print (any enqueue_print the app sends) uses the components already at the factory (deployed there or queued
  there, less what earlier prints in its queue use up), then pins spare ones from elsewhere to the factory's location,
  and only queues the rest first, on the same factory, so they're printed there before the item. A component the game
  won't print (a locked blueprint) with none on hand anywhere refuses the item (it would block the queue for
  good, 1.400.0); otherwise it's logged and the item queued anyway: the factory waits for it. They carry the item's tags (its reservation: contract, fleet, spare …), with the item's
  to:/at: pins swapped for the factory's location so the loadout pass keeps them there.
- A factory already waiting for components gets them from spares (pinned to its location) or printed at another
  autofactory (component_pass in the engine). Components of the missing type already at its location are claimed
  (tagged `component`) first: printed before 1.292.0 they came out tagged spare/stock or untagged, the printing hub's
  loadout (impulse charge: 0) made them spare, and the two hubs' component passes sent them back and forth (live
  2026-10-28: both vector charge prints sat at 4 of 6 impulse charges while two charges crossed between the systems).
"""
from __future__ import annotations

import re
from typing import Any

PRINT_PATH = re.compile(r"^/?(?:v1/)?devices/([^/]+)$")
MAX_DEPTH = 3
COMPONENT = "component"   # loadouts.is_component: reserved for a print at its pinned location, never spare


def components(bp: dict | None) -> dict[str, int]:
    """{device type: count} one print of this blueprint uses up."""
    raw = (bp or {}).get("components") or {}
    if isinstance(raw, list):   # [{device_type, quantity}] just in case
        raw = {x.get("device_type"): x.get("quantity") or x.get("count") or 1 for x in raw if isinstance(x, dict)}
    out = {}
    for t, n in raw.items() if isinstance(raw, dict) else []:
        try:
            if t and int(n) > 0:
                out[str(t)] = int(n)
        except (TypeError, ValueError):
            pass
    return out


def total_resources(device_type: str, bps: dict[str, dict], depth: int = 0) -> dict[str, float]:
    """The materials one print takes, its components' prints included."""
    from .shapes import as_amounts
    bp = bps.get(device_type) or {}
    out = dict(as_amounts(bp.get("resources") or {}))
    if depth < MAX_DEPTH:
        for t, n in components(bp).items():
            for r, q in total_resources(t, bps, depth + 1).items():
                out[r] = out.get(r, 0.0) + q * n
    return out


def component_tags(tags: list[str] | None, location: str, parent: dict | None = None, hand: bool = False) -> list[str]:
    """The item's tags for its components: `component`, pinned to the factory's location; the item's location pins and
    the tags that would count them for a fleet or as stock left out. With the `parent` print (its body or queue item),
    a prio: tag ranks the component just ahead of it in the app's print queue (vqueue.component_rank)."""
    from . import vqueue as vqm
    from .loadouts import at_tag, to_tag
    keep = [t for t in tags or [] if t not in ("spare", "stock", COMPONENT)
            and not t.startswith(("to:", "at:", "fleet:", "home:", vqm.PRIO_TAG))]
    out = keep + [COMPONENT, to_tag(location.split("-")[0]), at_tag(location)]
    if parent is not None:
        out.append(prio_tag(parent_prio(parent, hand)))
    return out


def parent_prio(parent: dict, hand: bool = False) -> float:
    """The print queue priority of a print (an enqueue body or a queue item)."""
    from . import vqueue as vqm
    extra = parent.get("extra") or {}
    if isinstance(extra.get("rank"), (int, float)):
        return float(extra["rank"])
    return vqm.priority(parent, hand or extra.get("priority") == vqm.LABELS[0])


def prio_tag(parent: float) -> str:
    from . import vqueue as vqm
    return f"{vqm.PRIO_TAG}{vqm.component_rank(parent):g}"


def retag(d: dict, tags: list[str]) -> dict:
    """The PATCH configuration that makes a device a component with `tags`: its spare/stock tags and other pins go."""
    return {"add_tags": tags, "remove_tags": [t for t in d.get("tags") or [] if t not in tags and (
        t in ("spare", "stock") or t.startswith(("to:", "at:", "fleet:", "home:")))]}


def claimable(devices: list[dict]) -> list[tuple[dict, list[str]]]:
    """Devices at a factory waiting for components of their type that aren't tagged as its components yet:
    [(device, tags)], at most what the factory still needs."""
    from . import printqueue as pq
    from .loadouts import is_component
    out = []
    for f in devices:
        wf = (f.get("waiting_for") or {}).get("components") or {}
        if not isinstance(wf, dict) or not f.get("location"):
            continue
        tags = component_tags((pq.items(f) or [{}])[0].get("tags"), f["location"])
        for t, x in sorted(wf.items()):
            if not isinstance(x, dict):
                continue
            here = [d for d in devices if d.get("device_type") == t and usable_at(d, f["location"])]
            mine = sum(1 for d in here if is_component(d))
            for d in sorted((d for d in here if not is_component(d)), key=lambda d: d.get("device_code") or "")[
                    :max(0, int(x.get("need") or 0) - mine)]:
                out.append((d, tags))
    return out


LOCKED_KV = "locked_prints"   # {device type: when the game last refused it "Blueprint not yet unlocked"}
LOCKED_HOURS = 6


def recent_locked(lk: Any) -> set[str]:
    """Types the game refused as locked in the last LOCKED_HOURS (kv locked_prints)."""
    from datetime import datetime, timezone
    out = set()
    for t, at in (lk or {}).items() if isinstance(lk, dict) else []:
        try:
            ts = datetime.fromisoformat(str(at))
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - ts).total_seconds() < LOCKED_HOURS * 3600:
            out.add(str(t))
    return out


def locked_parts(device_type: str, bps: dict[str, dict], locked: set[str] | frozenset = frozenset(),
                 depth: int = 0) -> set[str]:
    """Component types (at any depth) a print of this type needs that the game won't print: their blueprint isn't on the
    account's list (/blueprints lists unlocked blueprints only) or was just refused as locked. Snapshot 2026-11-13 13:52:
    SOLARES autofactory 3245B486 sat for good on an atmospheric regulator (trade post SOL_Trader wants one of every
    type) waiting for an aquifer tap and a bio seeder, both locked, and nothing else printed there behind it."""
    if not bps or depth >= MAX_DEPTH:
        return set()
    out: set[str] = set()
    for t in components(bps.get(device_type)):
        if t in locked or t not in bps:
            out.add(t)
        else:
            out |= locked_parts(t, bps, locked, depth + 1)
    return out


def on_hand(devices: list[dict], device_type: str) -> int:
    """Devices of a type that could still serve as a component somewhere: spares, or already pinned as components."""
    from .loadouts import is_component
    return sum(1 for d in devices if d.get("device_type") == device_type
               and ("spare" in (d.get("tags") or []) or is_component(d)))


def stuck_parts(device_type: str, bps: dict[str, dict], locked: set[str], devices: list[dict]) -> set[str]:
    """The locked components of a type with none on hand anywhere: a print of it would wait at its factory's head for
    good, holding up everything queued behind it."""
    return {t for t in locked_parts(device_type, bps, locked) if on_hand(devices, t) <= 0}


def printable_bps(bps: dict[str, dict], locked: set[str], devices: list[dict]) -> dict[str, dict]:
    """The blueprints without stuck parts: what the automations may print."""
    return {t: b for t, b in bps.items() if not stuck_parts(t, bps, locked, devices)}


def stuck_heads(devices: list[dict], bps: dict[str, dict], locked: set[str]) -> list[dict]:
    """Factories whose queue head waits for components that will never come (locked, none on hand or pinned anywhere):
    [{factory, location, type, missing}]. Dequeued by the component pass so the prints behind it go."""
    from . import printqueue as pq
    out = []
    if not bps:
        return out
    for f in devices:
        wf = (f.get("waiting_for") or {}).get("components") or {}
        if not isinstance(wf, dict) or not wf or not f.get("location") or not f.get("device_code"):
            continue
        head = (pq.items(f) or [{}])[0]
        t = head.get("device_type")
        if not t or head.get("virtual"):
            continue
        missing = sorted(c for c, x in wf.items() if isinstance(x, dict)
                         and int(x.get("need") or 0) > int(x.get("have") or 0)
                         and (c in locked or c not in bps) and on_hand(devices, c) <= 0)
        if missing:
            out.append({"factory": f["device_code"], "location": f["location"], "type": t, "missing": missing})
    return out


def stuck_text(device_type: str, missing: Any) -> str:
    names = " and ".join(str(t).replace("_", " ") for t in sorted(missing))
    return (f"{device_type.replace('_', ' ')} needs {names}, whose blueprint isn't unlocked, and none is on hand "
            f"(decommissioning a {device_type.replace('_', ' ')} or a {names} unlocks it)")


async def before_print(api: Any, db: Any, path: str, body: Any, depth: int = 0) -> None:
    """Called before every POST the app sends: an enqueue_print of a type with components queues those first on the
    same factory (and theirs before them)."""
    if not isinstance(body, dict) or body.get("command") != "enqueue_print" or depth >= MAX_DEPTH:
        return
    m = PRINT_PATH.match(path or "")
    if not m:
        return
    from .shapes import normalize_blueprints
    bps = {b["device_type"]: b for b in normalize_blueprints(await db.kv_get("blueprints", []) or [])}
    need = components(bps.get(body.get("device_type")))
    if not need:
        return
    fac = next((d for d in await db.kv_get("devices", []) or [] if d.get("device_code") == m.group(1)), None) or {}
    from .loadouts import is_factory
    if not fac.get("location") or not is_factory(fac):
        return   # a replicant's vessel prints one at a time through the replicant: no queue to put them in
    qty = int(body.get("quantity") or 1)
    devices = await db.kv_get("devices", []) or []
    stuck = {t for t in stuck_parts(str(body.get("device_type")), bps, recent_locked(await db.kv_get(LOCKED_KV, {})), devices)
             if t not in need or free_here(devices, fac, t, bps) <= 0}   # one deployed there serves too
    if stuck:   # it would sit at the head of the queue for good, and nothing behind it would print (2026-11-13)
        from .api import ApiError
        raise ApiError(400, "Not queued: " + stuck_text(str(body.get("device_type")), stuck))
    from . import vqueue as vqm
    tags = component_tags(body.get("tags"), fac["location"])   # spares pinned for it
    ptags = tags + [prio_tag(parent_prio(body, vqm.HAND.get()))]   # prints: ranked just ahead of the item
    for t, n in sorted(need.items()):
        left = n * qty - free_here(devices, fac, t, bps)
        for d in spares_elsewhere(devices, fac["location"], t)[:max(0, left)]:   # pinned: the loadout pass brings them
            try:
                await api.request("PATCH", f"/devices/{d['device_code']}", json_body={"configuration": retag(d, tags)})
                left -= 1
            except Exception:  # noqa: BLE001  (not pinned: printed instead)
                pass
        if left <= 0:
            continue
        sub = {"command": "enqueue_print", "device_type": t, "quantity": left, "tags": ptags}
        try:
            await before_print(api, db, path, sub, depth + 1)
            await api.request("POST", path, json_body=sub, components_done=True)
        except Exception as e:  # noqa: BLE001
            # live 2026-10-19: climate processors need a terraform monitor, whose blueprint isn't unlocked ("Blueprint
            # not yet unlocked: terraform_monitor") — that refusal aborted the item's own print. The item is queued
            # anyway: the factory waits for the component, which can come from a spare or another source
            # since v3.6.1 decommissioning a device made from components unlocks the components' blueprints too
            hint = (f" (decommissioning a {str(body.get('device_type')).replace('_', ' ')} or a {t.replace('_', ' ')} "
                    "unlocks it)") if "not yet unlocked" in str(getattr(e, "message", e)).lower() else ""
            await _note(db, f"{m.group(1)}: couldn't queue {left} {t.replace('_', ' ')} for "
                            f"{str(body.get('device_type')).replace('_', ' ')} ({getattr(e, 'message', e)}); "
                            f"the {str(body.get('device_type')).replace('_', ' ')} waits for it" + hint)


async def _note(db: Any, text: str) -> None:
    """A warning in the automation log (rule "components")."""
    from .automations import MAX_LOG, now_iso
    entries = await db.kv_get("automation_log", []) or []
    entries.append({"at": now_iso(), "rule": "components", "level": "warning", "text": text})
    await db.kv_set("automation_log", entries[-MAX_LOG:])


def usable_at(d: dict, loc: str | None) -> bool:
    """A device deployed at `loc` that a print there may use up. Fleet members, contract goods and other places' pins
    working there aren't (snapshot 2026-11-01 20:41: the fleet drones mining at SOLARES-BELT-1 counted, so 10 rigs each
    were queued there without a drone). A component pinned there is, whatever contract its parent print serves: it
    keeps that print's contract tag (component_tags), and before 1.629.0 that hid it, so 175 compute cores printed for
    the EILAIWO-OBJ-1 delivery sat idle at FALQUORYX-BELT-1 while backfill ordered ~20 more every few minutes (live
    2026-12-23). The game uses whatever is deployed there anyway."""
    from .loadouts import for_contract, is_component, pinned_at
    if not loc or d.get("location") != loc or d.get("stowed_in_device_code") \
            or str(d.get("status") or "").startswith(("stowed", "compact")):
        return False
    pin = pinned_at(d)
    if is_component(d) and pin == loc:
        return True
    return not any(str(g).startswith("fleet:") for g in d.get("tags") or []) and not for_contract(d) and pin in (None, loc)


def free_here(devices: list[dict], fac: dict, device_type: str, bps: dict[str, dict]) -> int:
    """Components of a type the factory can use for a new print: deployed at its location, plus the ones its queue is
    printing, minus what the prints already in its queue will use up."""
    from . import printqueue as pq
    loc = fac.get("location")
    n = sum(1 for d in devices if d.get("device_type") == device_type and usable_at(d, loc))
    queued = list(pq.items(fac)) if pq.has_queue(fac) else []
    if isinstance(fac.get("printing"), dict):
        queued.append(fac["printing"])
    for it in queued:
        q = int(it.get("quantity") or 1)
        if it.get("device_type") == device_type:
            n += q
        n -= components(bps.get(it.get("device_type"))).get(device_type, 0) * q
    return max(0, n)


def spares_elsewhere(devices: list[dict], location: str, device_type: str) -> list[dict]:
    """Spare components of a type away from the location and not pinned anywhere (another factory's components stay)."""
    from .loadouts import is_component, pinned_at
    return sorted((d for d in devices if d.get("device_type") == device_type and "spare" in (d.get("tags") or [])
                   and d.get("location") != location and not pinned_at(d) and not is_component(d)),
                  key=lambda d: d.get("device_code") or "")


def coming(devices: list[dict], location: str, device_type: str) -> int:
    """Devices of a type on their way to `location` or queued to print for it (pinned there by an at: tag)."""
    from .loadouts import at_tag, to_tag
    from . import printqueue as pq
    pin = at_tag(location)

    def bound(d: dict) -> bool:   # pinned to two places (before 1.292.0): the one its to: tag names
        tags = d.get("tags") or []
        return sum(1 for t in tags if t.startswith("at:")) < 2 or to_tag(location.split("-")[0]) in tags
    n = sum(1 for d in devices if d.get("device_type") == device_type and pin in (d.get("tags") or [])
            and (d.get("location") != location or d.get("stowed_in_device_code")) and bound(d))
    for f in devices:
        for it in pq.items(f) if pq.has_queue(f) else []:
            if it.get("device_type") == device_type and pin in (it.get("tags") or []):
                n += max(1, int(it.get("quantity") or 1))
        pr = f.get("printing") or {}
        if isinstance(pr, dict) and pr.get("device_type") == device_type and pin in (pr.get("tags") or []):
            n += 1
    return n


def shortfalls(devices: list[dict], every: bool = False) -> list[dict]:
    """Factories waiting for components: [{factory, location, type, short, tags}] — what's still missing beyond what's
    there or already on its way (`every`: also the ones with nothing missing any more)."""
    from . import printqueue as pq
    out = []
    for f in devices:
        wf = (f.get("waiting_for") or {}).get("components") or {}
        if not isinstance(wf, dict) or not f.get("location"):
            continue
        head = (pq.items(f) or [{}])[0]
        for t, x in sorted(wf.items()):
            if not isinstance(x, dict):
                continue
            short = int(x.get("need") or 0) - int(x.get("have") or 0) - coming(devices, f["location"], t)
            if short > 0 or every:
                out.append({"factory": f["device_code"], "location": f["location"], "type": t, "short": short,
                            "tags": component_tags(head.get("tags"), f["location"], head if head else None)})
    return out


def far_pins(devices: list[dict], pos: dict) -> list[dict]:
    """Components pinned to a factory known to be beyond the sector range from where they are (their carrier's place
    while aboard): no trip there is ever sent without a Confirm, so they go back to being spares where they are
    (snapshot 2026-11-01 20:41: mining drones at ANLOREN, in the Delta sector, pinned to FALQUORYX and SOLARES)."""
    from .automations import star_of
    from .loadouts import _dist, is_component
    from .logistics import SECTOR_RANGE_LY
    by = {d.get("device_code"): d for d in devices}
    out = []
    for d in devices:
        if not is_component(d):
            continue
        host = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code")) or {}
        here = star_of(d.get("location") or host.get("location") or "")
        pins = {star_of(t[3:].upper()) for t in d.get("tags") or [] if t.startswith("at:") and len(t) > 3}
        if here and pins and any(SECTOR_RANGE_LY < _dist(here, p, pos) < 1e9 for p in pins):
            out.append(d)
    return out


def unbound(devices: list[dict]) -> list[tuple[dict, dict]]:
    """Components pinned to a factory in another system that lost their to: tag (snapshot 2026-11-03 23:43: three relays
    for FALQUORYX's relay stations sat at SOLARES pinned at:falquoryx-belt-1 with no to:, made spare by the loadout
    pass's relay unbinding; `coming` counted them, so no relay was printed and both FALQUORYX queues waited):
    [(device, PATCH configuration)] that puts the trip back."""
    from .automations import star_of
    from .loadouts import GATHER, SPARE, is_component, pinned_at, to_tag
    by = {d.get("device_code"): d for d in devices}
    out = []
    for d in devices:
        pin = pinned_at(d)
        if not is_component(d) or not pin:
            continue
        host = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code")) or {}
        here = star_of(d.get("location") or host.get("location") or "")
        want = to_tag(star_of(pin))
        tags = d.get("tags") or []
        if not here or here == star_of(pin) or want in tags:
            continue
        out.append((d, {"add_tags": [want], "remove_tags": [t for t in tags if t in (SPARE, GATHER, "stock")
                                                            or (t.startswith("to:") and t != want)]}))
    return out


def surplus(devices: list[dict], bps: dict[str, dict], pos: dict | None = None) -> list[dict]:
    """Component types a factory spot has more of on the way than its queues need (snapshot 2026-11-13 03:58: six spare
    observatories pinned to FALQUORYX-BELT-1 and one printing, for a parallax array needing 3; started prints don't count): [{location, type,
    excess, prints: [(factory, queue item)] not started yet, newest first, pins: [devices] furthest first}]. Spares beat
    prints (Joe 2026-11-13): the prints go first, then the furthest pins."""
    from . import printqueue as pq
    from .automations import star_of
    from .loadouts import _dist, at_tag, is_component, is_factory, pinned_at
    need: dict[tuple[str, str], int] = {}
    prints: dict[tuple[str, str], list] = {}
    started: dict[tuple[str, str], int] = {}
    for f in devices:
        loc = f.get("location")
        if not loc or not is_factory(f):
            continue
        queued = list(pq.items(f))
        pr = f.get("printing") if isinstance(f.get("printing"), dict) else None
        for it in queued + ([{"device_type": pr.get("device_type"), "quantity": 1}] if pr else []):
            for t, n in components(bps.get(it.get("device_type"))).items():
                need[(loc, t)] = need.get((loc, t), 0) + n * max(1, int(it.get("quantity") or 1))
        for it in queued:
            if COMPONENT in (it.get("tags") or []) and at_tag(loc) in (it.get("tags") or []):
                prints.setdefault((loc, it["device_type"]), []).append((f, it))
        if pr and COMPONENT in (pr.get("tags") or []) and at_tag(loc) in (pr.get("tags") or []):
            started[(loc, pr.get("device_type"))] = started.get((loc, pr.get("device_type")), 0) + 1
    out = []
    for (loc, t), n in sorted(need.items()):
        here = [d for d in devices if d.get("device_type") == t and usable_at(d, loc)]
        pins = [d for d in devices if d.get("device_type") == t and is_component(d) and pinned_at(d) == loc
                and (d.get("location") != loc or d.get("stowed_in_device_code"))]
        ps = prints.get((loc, t), [])
        # a print already started isn't counted: the spares are used, and what it turns out stays a spare there
        total = len(here) + len(pins) + sum(max(1, int(it.get("quantity") or 1)) for _, it in ps)
        if total <= n:
            continue
        home = star_of(loc)
        pins.sort(key=lambda d: (-min(_dist(star_of(d.get("location") or ""), home, pos or {}), 1e8), d.get("device_code") or ""))
        out.append({"location": loc, "type": t, "excess": total - n, "prints": ps[::-1], "pins": pins, "here": len(here)})
    return out


ORPHAN_KV = "component_orphans"   # {device code: when it was first seen as a component no print needs}
ORPHAN_MINUTES = 30
ORPHANS_PER_PASS = 40   # PATCHes a pass sends at most (the game allows about 60 commands a minute)


def needs(devices: list[dict], bps: dict[str, dict]) -> dict[tuple[str, str], int]:
    """(factory location, component type) -> how many the prints queued or printing there take."""
    from . import printqueue as pq
    from .loadouts import is_factory
    need: dict[tuple[str, str], int] = {}
    for f in devices:
        loc = f.get("location")
        if not loc or not is_factory(f):
            continue
        pr = f.get("printing") if isinstance(f.get("printing"), dict) else None
        for it in list(pq.items(f)) + ([{"device_type": pr.get("device_type"), "quantity": 1}] if pr else []):
            for t, n in components(bps.get(it.get("device_type"))).items():
                need[(loc, t)] = need.get((loc, t), 0) + n * max(1, int(it.get("quantity") or 1))
    return need


def orphans(devices: list[dict], bps: dict[str, dict]) -> list[tuple[dict, dict]]:
    """Components no print needs any more (Joe 2026-11-24: 100+ devices kept `component` + `prio:` after their print
    was done or dropped, among them a sensor array working in a rock chaser fleet): no print queued or printing at
    their pinned factory location (or where they are, unpinned) takes their type. [(device, PATCH configuration)]:
    the print's tags go (component, prio:, its pins, the contract: it inherited, gather) and a fleetless device that
    isn't deployed at work becomes a spare. Only with blueprints known (else every need would look like none)."""
    from .loadouts import GATHER, SPARE, is_component, pinned_at, placed
    if not bps:
        return []
    need = needs(devices, bps)
    by = {d.get("device_code"): d for d in devices}
    out = []
    for d in devices:
        if not is_component(d) or not d.get("device_type") or not d.get("device_code"):
            continue
        host = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code")) or {}
        loc = pinned_at(d) or d.get("location") or host.get("location")
        if not loc or need.get((loc, d["device_type"]), 0) > 0:
            continue
        tags = d.get("tags") or []
        rem = [t for t in tags if t in (COMPONENT, GATHER) or t.startswith(("prio:", "to:", "at:", "contract:"))]
        fleet = any(str(t).startswith("fleet:") for t in tags)
        add = [SPARE] if not fleet and not placed(d) and SPARE not in tags else []
        out.append((d, {**({"add_tags": add} if add else {}), "remove_tags": rem}))
    return out


def release(d: dict) -> dict:
    """The PATCH configuration that makes a component a plain spare again: its component tag and pins go."""
    return {"add_tags": ["spare"], "remove_tags": [t for t in d.get("tags") or [] if t == COMPONENT
                                                   or t.startswith(("to:", "at:", "prio:"))]}


def backfill(devices: list[dict], bps: dict[str, dict]) -> list[dict]:
    """Components every queued print at a location still needs (snapshot 2026-11-02 00:33: 38 mining rigs queued, drones
    ordered only for the first rig of each factory, 3 at a time): [{factory, location, type, short, tags}], split over
    the factories there by what their queues need. Counted against the free ones deployed there and the ones on their
    way or queued for there (coming)."""
    from . import printqueue as pq
    from .loadouts import is_factory
    need: dict[tuple[str, str], dict[str, int]] = {}
    best: dict[tuple[str, str], float] = {}   # the most urgent print each component goes into: it ranks just ahead
    for f in devices:
        loc = f.get("location")
        if not loc or not is_factory(f) or not f.get("device_code"):
            continue
        for it in pq.items(f):
            for t, n in components(bps.get(it.get("device_type"))).items():
                pp = parent_prio(it)
                best[(loc, t)] = min(best.get((loc, t), pp), pp)
                per = need.setdefault((loc, t), {})
                per[f["device_code"]] = per.get(f["device_code"], 0) + n * max(1, int(it.get("quantity") or 1))
    out = []
    for (loc, t), per in sorted(need.items()):
        total = sum(per.values())
        short = total - free_here(devices, {"location": loc}, t, {}) - coming(devices, loc, t)
        if short <= 0 or t not in bps:
            continue
        left = short
        for i, (code, n) in enumerate(sorted(per.items(), key=lambda x: (-x[1], x[0]))):
            k = left if i == len(per) - 1 else min(left, round(short * n / total))
            left -= k
            if k > 0:
                out.append({"factory": code, "location": loc, "type": t, "short": k, "tags": component_tags([], loc) + [prio_tag(best[(loc, t)])]})
    return out
