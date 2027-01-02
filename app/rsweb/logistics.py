"""The logistics service: materials delivered on demand by your logistics fleets (Fleets: role logistics; Fleets › Logistics).

Demand, tracked every pass (engine stage logistics_pass), one request per destination:
  print     an autofactory's queue (the print waiting for resources and every print queued behind it): their blueprint
            cost minus what's stocked at the factory and on its way
  contract  an open contract you approved, or one from a civilization you pre-approved (Contracts page): its price minus
            what's at its location
  trade     a trade you approved (Shop: approve; fulfilled once): its price minus what's at the shop's location. Shop
            listings nobody approved are never fulfilled.
  return    a stray stockpile (not in a home system, not where something is printed or asked for): brought back to the
            nearest gather point (a fleet that takes materials in) when a logistics device has nothing better to do; in a
            system a destination fleet (one that takes materials in) moved away from, it follows that fleet instead

Priority (owner's order, 2026-10-12): 1 queued prints (the ones waiting for resources first), 2 local deliveries (the
stock is in the same system), 3 long-range transfers, 4 stockpile returns. A request can be bumped or skipped on the
Logistics page. Each home system keeps what its own prints need (a reserve): only the surplus is taken.
Urgent (priority 0, owner 2026-11-13): evacuations, then station jobs' resources (owner 2026-11-17: done within the job's
deadline; soonest first), trades at Sol (PRIORITY_STARS: its shops cycle and sell out), then prints a factory is stalled
on (waiting for resources). Devices too: components a factory waits for, devices a running station job needs (deploy,
courier) and devices paying a Sol trade are urgent device moves, taken right after evacuations.

Device moves (owner 2026-11-13): devices bound for another place (loadouts.plan: tagged to:/at:, fleet members going
home, relays and beacons on their way out) are requests in the same list (kind `devices`, one per pick-up, destination
and owner), a category of their own with the priority of queued prints. So one pass gives every carrier its work,
materials and devices alike (Engine.dispatch); carriers outside the logistics fleets only ever carry devices.

Task categories (owner 2026-10-23): each request falls in one category (CATEGORIES: device moves, prints, trades & contracts, rescues,
shop listings, repair patrols, hub upkeep, stockpile returns). Every free logistics carrier is given one category that has work and
keeps it, pass after pass, until that category runs dry; a category with work and no carrier takes one from the
biggest. Priority orders the requests within a category. Evacuations (priority 0) go first with every carrier; after
each category has worked with its own carriers, the ones left over help any category, stockpile returns last.

The logistics devices: every member of a logistics fleet. Materials ride in cargo devices: freighters and cargo vessels fly anywhere;
transport drones and haulers work inside their system, or are towed (attached) to another by a logistics carrier (plate,
platform, carrier, cargo vessel), which also fetches them from another system to the stockpile first. Anywhere outside an active relay network (relaynet.coverage)
a logistics device hosting a replicant flies alongside — a cargo vessel hosting one carries its own escort — or nothing goes.
After a delivery outside the network the logistics devices come back to wait in it: their fleet's home when that's covered, else
the nearest covered system. Inside the network an idle logistics device gathers at the nearest printing hub (a fleet that
takes materials in): it flies there, or a free carrier tows it (members of a stationed logistics fleet stay at its home). When a delivery completes a contract's or trade's price, the escort's replicant (or one
already there) fulfills it at once; a request already stocked waits for a replicant logistics device to come and fulfill it.

Inside one system the system's own free AMI transport controller (drones / haulers) takes the delivery when there is
one (a `delivery` directive); the logistics devices cover the rest. A replicant counts wherever its matrix rides: a fleet carrier
holding a matrix container with the replicant's matrix in it is that replicant's escort.

Rescues (last tier): a device of yours out of command range — beyond an active relay network with no replicant in its
system; placed relays and beacons, wards, hubs and fleets on a mission excepted — is brought home (its fleet's home,
else the nearest covered system). One that can surge is reached by a logistics device hosting a replicant, in its own
system or anywhere its dark relay network covers (nearest first), and commanded home; one that can't is picked up from
its last known location by a logistics carrier with a free seat, with a replicant alongside unless the carrier hosts one.
A rescue whose trips add up to more than the sector range (SECTOR_RANGE_H, a day at the game's surge pace) is never sent
(owner 2026-11-14). Carriers only serve stars within the sector range (SECTOR_RANGE_LY), so a
sector of its own gets a logistics fleet of its own; a star with no known position is out of range.

Repair patrols (owner 2026-10-22): repair devices of the logistics fleets are taken to the systems with the most wear
and too few repair devices (one per six worn devices), worst first, by a free logistics carrier (or on their own, if
they can surge), and set to patrol there. Like rescues, a trip of more than a day is never sent.

Convoys (owner 2026-11-11): the ships of a run leave for their stockpiles at once; a print delivery from another system
fills its holds from what is spare (fill_holds); cargo devices left attached to an idle carrier are let off.


Drop-offs (owner 2026-10-20): an idle logistics carrier inside the network with leftover cargo, or with devices aboard
that aren't its work (stray_aboard), goes to the nearest receiving point (a fleet that takes materials in, or a working
system hub of yours), deposits the cargo and lets those devices off.
"""
from __future__ import annotations

import json
import re

import math
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from .automations import STEP_TIMEOUT, step
from .db import now_iso
from .shapes import as_amounts

KV_RESCUE_SINCE = "logistics_rescue_since"   # {rescue request id: when it was first seen}
RESCUE_URGENT_H = 24   # a rescue waiting longer than this goes first (priority 0)
RESCUE_GRACE_MIN = 15  # out of range for less than this: the cached device list may still show it in flight
KV_STATE = "logistics_state"        # the last pass: requests, runs, unmet
KV_PREFS = "logistics_prefs"        # {"bump": {request id: tier}, "skip": [request ids], "confirm": {request id: iso}}
KV_RESCUE_PAUSE = "logistics_rescue_pause"   # {"all": {"until": iso | None}, "fleets": {fleet id: {"until": iso | None}}}
SURGE_S_PER_LY = 50.0               # the game's surge pace between systems (hubroute: 37.5 into a hub of ours)
SECTOR_RANGE_H = 24.0               # the sector range (owner 2026-10-22): an automated trip longer than this waits for your OK
SECTOR_RANGE_LY = SECTOR_RANGE_H * 3600 / SURGE_S_PER_LY   # 1728 ly: logistics carriers serve only stars this near
KV_PICKUPS = "logistics_pickups"   # {deal location: {"types": {type: n}, "to": gather star, "at"}} — devices paid out
KV_MOVES = "logistics_moves"   # {old home star: {"to": new home star, "fleet", "at"}} — a destination fleet's stock follows it
KV_TRADES = "trade_approvals"  # {"trades": {controller:trade_code: iso}, "counts": {key: n}, "done": {key: iso}}


def trade_times(ok: dict, key: str, stock=None) -> int:
    """Units of an approved trade to buy (Shop: approve ×n; default 1), at most the listed stock. The game's buy call
    fulfills one unit and takes no quantity, so a delivery pays n prices and executes the trade n times."""
    try:
        n = max(1, int((ok.get("counts") or {}).get(key) or 1))
    except (TypeError, ValueError):
        n = 1
    if isinstance(stock, int) and stock > 0:
        n = min(n, stock)
    return n


def settle_trades(ok: dict, jobs: list[dict]) -> bool:
    """Count what each ended fulfil job bought (its trade executions that went through) against the approval: one
    left over stays approved for the rest (a convoy's replicant can arrive before the rest of the price; owner
    2026-10-28: 10 vector charges approved, one or two bought, approval gone). True when anything changed."""
    by_id = {j["id"]: j for j in jobs}
    changed = False
    for key, jid in list((ok.get("running") or {}).items()):
        j = by_id.get(jid)
        if j and j.get("status") in ("running", "waiting", "pending"):
            continue
        ctrl, _, code = key.partition(":")
        path = f"/devices/{ctrl}/trades/{code}"
        bought = sum(1 for st in (j or {}).get("steps") or [] if st.get("path") == path and st.get("status") == "done")
        left = trade_times(ok, key) - bought if j else 0
        ok["running"].pop(key)
        closed = next((st.get("error") for st in (j or {}).get("steps") or []
                       if st.get("path") == path and st.get("status") == "failed" and SHOP_CLOSED_RE.search(str(st.get("error") or ""))), None)
        if closed:
            hold_trade(ok, key, closed)
        elif bought:
            (ok.get("held") or {}).pop(key, None)
        if left > 0 and key in (ok.get("trades") or {}):
            ok.setdefault("counts", {})[key] = left
        else:
            (ok.get("trades") or {}).pop(key, None)
            (ok.get("counts") or {}).pop(key, None)
            ok.setdefault("done", {})[key] = now_iso()
        changed = True
    return changed


# the shop's owner paused or closed it (Joe 2026-11-16: CF8D0EFF at MENKUNT-2-L4, a fulfil job every 2-3 minutes for days)
SHOP_CLOSED_RE = re.compile(r"trade controller is not active", re.I)
HOLD_HOURS = (6, 12, 24)   # an approved trade at a closed shop waits this long before the next try, then the next


def hold_trade(ok: dict, key: str, why: str) -> dict:
    """Hold an approved trade whose shop answered that it's closed: no delivery or fulfil until `until`, then one try;
    each closed answer in a row waits longer (6, 12, then 24 h)."""
    from datetime import timedelta
    h = ok.setdefault("held", {})
    n = int((h.get(key) or {}).get("n") or 0) + 1
    hours = HOLD_HOURS[min(n, len(HOLD_HOURS)) - 1]
    h[key] = {"n": n, "why": why, "at": now_iso(),
              "until": (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")}
    return h[key]


def trade_held(ok: dict, key: str) -> dict | None:
    """The hold on an approved trade while its hold time runs, else None."""
    e = (ok.get("held") or {}).get(key)
    try:
        return e if e and datetime.fromisoformat(e["until"]) > datetime.now(timezone.utc) else None
    except (KeyError, TypeError, ValueError):
        return None


def times(amounts: dict, n: int) -> dict:
    return {k: v * n for k, v in amounts.items()} if n > 1 else dict(amounts)
ROLE = "logistics"
MIN_RETURN = 25.0              # a stray pile smaller than this isn't worth a trip
# a resource its gather hub's system already holds this much of is plentiful there (owner 2026-11-15: scarce resources
# come home first; plentiful ones only on carriers nothing else wants, after every scarce load of the pass)
RETURN_PLENTY = 20000.0
# stars whose trades go first (Joe 2026-11-13: Sol's shops cycle and sell out), with stalled prints (a factory waiting
# for materials) and the components a factory waits for (loadouts.priority_devices): priority 0, right after evacuations
PRIORITY_STARS = ("SOL",)
TIERS = {0: "urgent", 1: "queued prints", 2: "local delivery", 3: "long-range transfer", 4: "stockpile return", 5: "rescue",
         6: "shop listing", 7: "repair patrol"}
# task categories (owner 2026-10-23): each free logistics carrier works one category until it runs dry, so a small
# category isn't starved by a big one; stockpile returns (reallocations) get no carrier of their own and come last
CATEGORIES = {"stations": "station jobs", "devices": "device moves", "prints": "queued prints", "deals": "trades & contracts", "rescues": "rescues", "shop": "shop listings",
              "repairs": "repair patrols", "upkeep": "hub upkeep", "reserves": "hub reserves", "returns": "stockpile returns",
              "urgent": "urgent: evacuations, awaited devices, station jobs, Sol trades, stalled prints"}
LANES = ("stations", "devices", "prints", "deals", "rescues", "shop", "repairs", "upkeep")
# Joe 2026-12-28: a hub's own upkeep (a few hundred units at its spot) waited 10-14 h behind the 2-day reserves, which
# shared its lane and took ~40 carriers (a reserve asks for tens of thousands, so its lane never ran dry). The upkeep
# that keeps a hub working is tier 1 and goes first. Reserves (hubreserve) never come before an existing need (Joe
# 2026-12-28): they are no lane, so no carrier is set aside for them, and they take only carriers every other category
# but stockpile returns left free; a carrier that took one goes back to the pool next pass.
RESERVE_PREFIX = "reserve:"
PATROL_LOAD = 6                # worn devices one patrolling repair device looks after (upkeep.report's "covered")
KEPT_OUT = ("system_ward", "system_hub")   # at work where they stand, like placed relays and beacons: never "rescued"
REPAIR_ALONE_BELOW = 70.0     # a repair patrol goes to a system with one worn device only when it is below this %
MIN_LOAD = 0.25               # a cross-system print delivery leaves with its hold at least this full (or all that's wanted)
LONG_HAUL_LY = 15.0            # beyond this a part load waits even when a print is stalled for materials
BIG_RIDE_SEATS = 4             # rides with more attach seats (mobile fleets, surge carriers) tow haulers only as a last resort
FULL_LOAD = 500.0              # a cargo freighter's hold: a system sparing less is a sliver when nothing covers a need
SMALL_SHARE = 0.5              # a carrier holding less than this share of a pile waits for a bigger one that's busy
RELAY_HOP = 7.5                # distances compared in relay hops: anything in the same hop counts as equally near
RESCUE_NEAR_LY = 15.0          # a rescue carrier with seats to spare also picks up devices stranded this near
MOVING = ("travel", "cruis", "surg", "moving", "recall", "returning", "collecting", "depositing", "mining", "printing")


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def logistics_fleets(fleets: list[dict], held: bool = False) -> list[dict]:
    """Logistics fleets; a recalled one (recall_hold: flying back or parked until Resume) only with `held`."""
    return [f for f in fleets or [] if f.get("role") == ROLE and (held or not f.get("recall_hold"))]


def _within(reach: float, star: str) -> str:
    """How far an unmet reason looked: 'within N ly of STAR', or 'to reach STAR' when logistics reaches everywhere (the default)."""
    return f"within {reach:g} ly of {star}" if math.isfinite(reach) else f"to reach {star}"


def _body_order(loc: str) -> tuple:
    """A location name in body order (STAR-2 < STAR-2-15 < STAR-10): numbers compare as numbers."""
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in (loc or "").split("-"))


def _dist(a: str, b: str, pos: dict[str, Any]) -> float:
    """Light years between two systems as planners count them: through a wormhole gate when shorter, plus a penalty
    so same-region carriers come first (wormhole.route_ly, 2026-12-03); 1e9 for a star off the catalog."""
    from .wormhole import route_ly
    return route_ly(a, b, pos)


def in_reach(a: str, b: str, pos: dict[str, Any], reach: float) -> bool:
    """Within `reach` ly, or of unknown distance (a star missing from the catalog is left to the trip gate)."""
    d = _dist(a, b, pos)
    return d <= reach or d >= 1e9


def beyond_sector(reqs: list[dict], pool: list[dict], fleets: list[dict], pos: dict[str, Any],
                  reach: float) -> tuple[list[dict], list[dict]]:
    """Deliveries beyond the sector range aren't considered at all (owner 2026-11-01): a request whose destination is
    farther than `reach` from every logistics carrier and logistics fleet home, and a return whose pile is farther than
    that from where it would go. Returns (kept, far); far = [{req, label, to, ly}] for the Logistics page."""
    if not math.isfinite(reach):
        return reqs, []
    bases = {star_of(d.get("location")) for d in pool if d.get("location")} \
        | {f["home"] for f in logistics_fleets(fleets, held=True) if f.get("home")}
    bases.discard("")
    kept, far = [], []
    for r in reqs:
        dstar = star_of(r.get("to"))
        ly = None
        if dstar and r.get("from") and not in_reach(star_of(r["from"]), dstar, pos, reach):
            ly = _dist(star_of(r["from"]), dstar, pos)
        elif dstar and bases:
            near = min(_dist(b, dstar, pos) for b in bases)
            if reach < near < 1e9:
                ly = near
        if ly is None:
            kept.append(r)
        else:
            far.append({"req": r["id"], "label": r["label"], "to": r.get("to"), "ly": round(ly)})
    return kept, far


def _trip_hours(legs: list[tuple[str | None, str | None]], pos: dict[str, Any]) -> float:
    """Hours of surging for (from star, to star) legs at the game's pace. A star with no known position makes it
    infinite: that trip asks for your OK (live 2026-10-22: DELTA, about 28,900 ly from SOLARES, isn't in the catalog)."""
    ly = sum(_dist(a, b, pos) for a, b in legs if a and b)
    return math.inf if ly >= 1e9 else ly * SURGE_S_PER_LY / 3600


def rescue_pauses(raw: dict | None, now: datetime | None = None) -> dict:
    """The rescue pauses still in force (owner 2026-10-26): {"all": entry | None, "fleets": {fleet id: entry}}. An entry
    with no "until" holds until resumed by hand; a timed one lapses by itself."""
    now = now or datetime.now(timezone.utc)
    def live(e: Any) -> bool:
        if not isinstance(e, dict):
            return False
        if not e.get("until"):
            return True
        try:
            return datetime.fromisoformat(e["until"]) > now
        except (TypeError, ValueError):
            return False
    raw = raw or {}
    return {"all": raw.get("all") if live(raw.get("all")) else None,
            "fleets": {f: e for f, e in (raw.get("fleets") or {}).items() if live(e)}}


def _needs_ok(req: dict, hours: float, prefs: dict | None, unmet: list[dict]) -> bool:
    """A rescue or repair trip that adds up to more than SECTOR_RANGE_H is never sent (owner 2026-11-14: "block all
    automated travel requests beyond the sector limit"; it waited for a Confirm since 2026-10-22). A trip of unknown
    length (a star off the catalog) is planned: the job runner measures it with the game's preview and blocks it there
    if it's too long. True: drop this run."""
    req["trip_h"] = round(hours, 1) if math.isfinite(hours) else None
    if not math.isfinite(hours) or hours <= SECTOR_RANGE_H:
        return False
    req["beyond"] = True
    unmet.append({"req": req["id"], "why": f"not sent: about {hours:.0f} h of travel, beyond the "
                                           f"{SECTOR_RANGE_H:.0f} h sector range"})
    return True


def _short(price: dict, have: dict) -> dict[str, float]:
    return {r: n - have.get(r, 0.0) for r, n in as_amounts(price).items() if n - have.get(r, 0.0) >= 1}


def _paced(cost: dict, have: dict, prints: int, factories: int, avail: dict | None = None) -> dict[str, float]:
    """What a factory spot's print queue still needs, paced by the input the account can't cover (Joe 2026-12-26: 30
    carriers hauled structural and silicates for 79 NIO harmonic emitters while 276k conductive, more than the account
    held, kept them from printing for days, and every other request waited). `avail`: what the account's other piles can
    spare. When some resource can't pay for the whole queue, that one is needed in full and every other one only as far
    ahead of it (at the spot or on its way) as one print per factory, at least a tenth of the queue."""
    cost = as_amounts(cost)
    full = _short(cost, have)
    if not avail or prints <= max(1, factories) or len(cost) < 2:
        return full
    cost = {r: n for r, n in cost.items() if n > 0}
    afford = {r: (have.get(r, 0.0) + avail.get(r, 0.0)) / n for r, n in cost.items()}
    low = min(afford, key=lambda r: (afford[r], r))
    if afford[low] >= 1:
        return full
    ahead = min(1.0, have.get(low, 0.0) / cost[low] + max(0.1, max(1, factories) / prints))
    return _short({r: (n if r == low else n * ahead) for r, n in cost.items()}, have)


def is_reserve(u: dict) -> bool:
    """A 2-day reserve (hubreserve.rows, or its request), not a hub's own upkeep."""
    return str(u.get("code") or u.get("hub") or "").startswith("reserve:")


def _add(a: dict, b: dict, sign: float = 1.0) -> dict:
    out = dict(a)
    for r, q in (b or {}).items():
        out[r] = out.get(r, 0.0) + sign * float(q)
    return out


def print_costs(devices: list[dict], bps: dict[str, dict]) -> dict[str, dict]:
    """{factory location: {"cost": {res: n}, "waiting": bool, "types": {type: n}}} — every print still to be paid for: the
    one waiting for resources and those queued behind it (a print already running has been paid)."""
    from .loadouts import is_printer, queued_counts
    out: dict[str, dict] = {}
    for d in devices:
        loc = d.get("location")
        if not loc or not is_printer(d):   # epitaxy printers too: the game only queues their exotic prints
            continue
        counts, _ = queued_counts(d)
        st = str(d.get("status") or "")
        running = (d.get("printing") or {}).get("device_type") if isinstance(d.get("printing"), dict) else None
        if st.startswith("printing"):
            running = running or (st[st.find("(") + 1:st.rfind(")")] if "(" in st else None)
            if running and counts.get(running):
                counts[running] -= 1
        e = out.setdefault(loc, {"cost": {}, "waiting": False, "types": defaultdict(int), "factories": [], "stock_only": True})
        e["waiting"] |= st.startswith("waiting_for_resources")
        # only keep-in-stock prints to pay for here (stock.py): supplied last
        from . import printqueue as pq
        from .stock import is_stock
        pr = d.get("printing") if isinstance(d.get("printing"), dict) else {}
        if any(not is_stock(it) for it in pq.items(d)) or (st.startswith("waiting_for_resources") and not is_stock(pr)):
            e["stock_only"] = False
        from .vqueue import JOB_TAG   # a print a station job needs (Joe 2026-11-17): its materials are urgent
        e["job"] = e.get("job", False) or any(JOB_TAG in (it.get("tags") or []) for it in pq.items(d) + [pr or {}])
        e["factories"].append(d.get("device_code"))
        from .vqueue import priority   # the best print waiting there (Joe 2026-12-31: fleets > megastructures > contracts)
        for it in pq.items(d) + ([pr] if pr else []):
            ex = it.get("extra") or {}
            r_ = ex["rank"] if isinstance(ex.get("rank"), (int, float)) else (it.get("rank") if isinstance(it.get("rank"), (int, float))
                                                                             else priority(it))
            e["rank"] = min(e.get("rank", 9.0), float(r_))
        for t, n in counts.items():
            if n <= 0:
                continue
            e["types"][t] += n
            e["cost"] = _add(e["cost"], {r: q * n for r, q in as_amounts((bps.get(t) or {}).get("resources") or {}).items()})
    for e in out.values():
        e["types"] = dict(e["types"])
    return {k: v for k, v in out.items() if v["cost"]}


def ami_collected(devices: list[dict]) -> set[str]:
    """Piles an AMI controller's active directive (ferry, delivery ...) collects from: its own work, not spare."""
    out = set()
    for d in devices:
        dv = d.get("ami_directive")
        if not isinstance(dv, dict) or str(d.get("ami_directive_status") or "") != "active":
            continue
        loc = (dv.get("config") or {}).get("collect")
        if loc and d.get("controlled_devices") and loc != (dv.get("config") or {}).get("deliver"):
            out.add(loc)
    return out


def ferry_systems(devices: list[dict]) -> set[str]:
    """Systems an active AMI ferry collects from (with devices to ferry with), less the systems it delivers into."""
    out, into = set(), set()
    for d in devices:
        dv = d.get("ami_directive")
        if not isinstance(dv, dict) or dv.get("name") != "ferry" or str(d.get("ami_directive_status") or "") != "active" \
                or not d.get("controlled_devices"):
            continue
        conf = dv.get("config") or {}
        if conf.get("collect"):
            out.add(star_of(conf["collect"]))
        if conf.get("deliver"):
            into.add(star_of(conf["deliver"]))
    return out - into


def take_from(inventory: dict[str, Any], pile: str, take: dict[str, float]) -> None:
    """Count `take` as gone from a stockpile (a trip already on its way to pick it up)."""
    have = dict(as_amounts(inventory.get(pile) or {}))
    for r, q in (take or {}).items():
        have[r] = max(0.0, have.get(r, 0.0) - float(q))
    inventory[pile] = {r: q for r, q in have.items() if q > 0}


def queue_items(devices: list[dict], bps: dict[str, dict]) -> dict[str, dict]:
    """{star: {"items": [(seconds, cost)], "factories": n, "dest": factory location}} — each system's prints still to pay
    for, in the order they'll run (factories interleaved by when each item starts; a print already running is paid)."""
    from .loadouts import is_printer
    from . import printqueue as pq
    per: dict[str, list] = defaultdict(list)
    dests: dict[str, str] = {}
    nfac: dict[str, int] = defaultdict(int)
    for d in devices:
        loc = d.get("location")
        if not loc or not is_printer(d):
            continue
        star = star_of(loc)
        nfac[star] += 1
        st = str(d.get("status") or "")
        types = []
        cur = (d.get("printing") or {}).get("device_type") if isinstance(d.get("printing"), dict) else None
        if st.startswith("waiting_for_resources") and cur:
            types.append(cur)
        for it in pq.items(d):
            types += [it["device_type"]] * max(1, int(it.get("quantity") or 1))
        t0 = 0.0
        for t in types:
            secs = float((bps.get(t) or {}).get("print_time") or 600)
            per[star].append((t0, secs, as_amounts((bps.get(t) or {}).get("resources") or {}), loc))
            t0 += secs
        if types:
            dests.setdefault(star, loc)
    out = {}
    for star, items in per.items():
        items.sort(key=lambda x: (x[0], x[3]))
        out[star] = {"items": [(secs, cost) for _, secs, cost, _ in items], "factories": max(1, nfac[star]), "dest": dests[star],
                     "starts": [t0 for t0, _, _, _ in items]}
    return out


def funded_hours(q: dict, stock: dict[str, float]) -> tuple[float, int]:
    """(hours of printing the stock pays for, in queue order, until the first print it can't pay; index of that print)."""
    left, secs = dict(stock), 0.0
    for i, (s_, cost) in enumerate(q["items"]):
        if any(left.get(r, 0.0) + 1e-9 < n for r, n in cost.items()):
            return secs / 3600 / q["factories"], i
        for r, n in cost.items():
            left[r] = left.get(r, 0.0) - n
        secs += s_
    return secs / 3600 / q["factories"], len(q["items"])


def waiting_for_res(devices: list[dict]) -> dict[str, set[str]]:
    """{star: resources a printer there is waiting for right now} (the game's `waiting_for`, need > have)."""
    from .loadouts import is_printer
    out: dict[str, set[str]] = defaultdict(set)
    for d in devices:
        wf = d.get("waiting_for")
        if not d.get("location") or not isinstance(wf, dict) or not is_printer(d):
            continue
        for r, v in wf.items():
            if r != "components" and isinstance(v, dict) and float(v.get("need") or 0) > float(v.get("have") or 0):
                out[star_of(d["location"])].add(r)
    return dict(out)


def balance(queues: dict[str, dict], kept: dict[str, dict], spare: dict[str, dict], incoming: dict[str, dict],
            max_steps: int = 200, waiting: dict[str, set[str]] | None = None) -> dict[str, dict[tuple[str, str], float]]:
    """Share hubs' reserves so every system's queue is paid for about as many hours ahead: while the system with the
    fewest funded hours can't pay its next print from its own stock (plus everything spare anywhere), the system with
    the most funded hours gives what that print lacks, as long as it still has at least as many hours left afterwards.
    A system never gives a resource its own printers are waiting for (`waiting`, waiting_for_res), nor one its whole
    queue needs more of than it holds: they use up whatever
    lands in their pile before a carrier gets there, and what's on its way to them only looks like stock (live
    2026-12-30/31: about ten loads a day of conductive at LAOWAOI-OORT and FALQUORYX-BELT-1 for other hubs found 2-74
    units, while carriers were bringing conductive to those same piles for their own waiting prints).
    Returns {destination factory location: {(donor pile, resource): amount}}."""
    waiting = waiting or {}
    # what the print each of a system's factories starts next takes: it may start any moment, before a carrier
    # reaches the pile (live 2027-01-01: four conductive loads at FALQUORYX-BELT-1 found 8-89 of 59-154 units; its
    # first print waited on components, not conductive, so `waiting` didn't keep its conductive, and it took it)
    keep: dict[str, dict[str, float]] = {}
    for star, q in queues.items():
        k_: dict[str, float] = defaultdict(float)
        for i, (_, c) in enumerate(q["items"]):
            if (q.get("starts") or [0.0] * len(q["items"]))[i] <= 0:
                for r, n in c.items():
                    k_[r] += n
        keep[star] = dict(k_)
    total_spare: dict[str, float] = defaultdict(float)
    for l, s_ in spare.items():
        for r, q in s_.items():
            total_spare[r] += q
    own: dict[str, dict[str, float]] = {}
    for star in queues:
        st: dict[str, float] = defaultdict(float)
        for l, k in kept.items():
            if star_of(l) == star:
                for r, q in k.items():
                    st[r] += q
        for l, inc in incoming.items():
            if star_of(l) == star:
                for r, q in inc.items():
                    st[r] += q
        own[star] = dict(st)
    # a resource a system's own queue is short of (its whole queue needs more than its piles and deliveries on the
    # way hold) is never shared: its factories start print after print while a carrier travels there and use it up
    # (live 2027-01-01/02: FALQUORYX-BELT-1's eight autofactories started several prints an hour, and four loads of
    # conductive for ISOLITHOR and NIO found 10-94 of 80-399 units; keeping only each factory's next print wasn't enough)
    short: dict[str, set[str]] = {}
    for star, q in queues.items():
        tot: dict[str, float] = defaultdict(float)
        for _, c in q["items"]:
            for r, n in c.items():
                tot[r] += n
        short[star] = {r for r, n in tot.items() if n > own[star].get(r, 0.0) + 1e-9}
    shares: dict[str, dict[tuple[str, str], float]] = defaultdict(lambda: defaultdict(float))
    kept = {l: dict(k) for l, k in kept.items()}
    for _ in range(max_steps):
        hours = {s_: funded_hours(q, {r: own[s_].get(r, 0.0) + total_spare.get(r, 0.0) for r in set(own[s_]) | set(total_spare)})
                 for s_, q in queues.items()}
        needy = [s_ for s_, (h, i) in hours.items() if i < len(queues[s_]["items"])]
        if not needy:
            break
        d = min(needy, key=lambda s_: (hours[s_][0], s_))
        cost = queues[d]["items"][hours[d][1]][1]
        mine = own[d]
        # what the next print lacks once the system's own stock has paid for everything before it
        paid: dict[str, float] = defaultdict(float)
        for s_, c in queues[d]["items"][:hours[d][1]]:
            for r, n in c.items():
                paid[r] += n
        lack = {r: n - max(0.0, mine.get(r, 0.0) + total_spare.get(r, 0.0) - paid[r]) for r, n in cost.items()}
        lack = {r: math.ceil(q) for r, q in lack.items() if q > 1e-9}
        best = None
        for s_, q in queues.items():
            if s_ == d or any(own[s_].get(r, 0.0) < n or r in waiting.get(s_, ()) or r in short.get(s_, ())
                              for r, n in lack.items()):
                continue
            # only from the piles themselves (what's on its way there isn't loadable yet), less what its own prints take soon
            if any(sum(k.get(r, 0.0) for l, k in kept.items() if star_of(l) == s_) - keep[s_].get(r, 0.0) < n
                   for r, n in lack.items()):
                continue
            after = funded_hours(q, {r: own[s_].get(r, 0.0) - lack.get(r, 0.0) for r in own[s_]})[0]
            d_after = funded_hours(queues[d], {r: mine.get(r, 0.0) + total_spare.get(r, 0.0) + lack.get(r, 0.0)
                                                for r in set(mine) | set(total_spare) | set(lack)})[0]
            if after + 1e-9 >= d_after and (best is None or after > best[0]):
                best = (after, s_)
        if not best:
            break
        donor = best[1]
        for r, n in lack.items():   # out of the donor's piles, biggest first
            for l in sorted((l for l in kept if star_of(l) == donor), key=lambda l: -kept[l].get(r, 0.0)):
                q = min(n, kept[l].get(r, 0.0))
                if q > 0:
                    kept[l][r] -= q
                    shares[queues[d]["dest"]][(l, r)] += q
                    n -= q
                if n <= 0:
                    break
            own[donor][r] = own[donor].get(r, 0.0) - lack[r]
            mine[r] = mine.get(r, 0.0) + lack[r]
    return {k: dict(v) for k, v in shares.items()}


def surplus(inventory: dict[str, dict], costs: dict[str, dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """(what each pile can spare, reserve per system). A system keeps what its own prints need: the reserve is taken
    from the factory's own pile first, then the system's biggest piles."""
    reserve: dict[str, dict] = defaultdict(dict)
    for loc, e in costs.items():
        reserve[star_of(loc)] = _add(reserve[star_of(loc)], e["cost"])
    spare = {loc: dict(as_amounts(items)) for loc, items in inventory.items()}
    for star, res in reserve.items():
        piles = sorted((l for l in spare if star_of(l) == star),
                       key=lambda l: (l not in costs, -sum(spare[l].values()), l))
        left = dict(res)
        for l in piles:
            for r in list(left):
                take = min(left[r], spare[l].get(r, 0.0))
                if take > 0:
                    spare[l][r] -= take
                    left[r] -= take
    return {l: {r: q for r, q in s.items() if q >= 1} for l, s in spare.items()}, dict(reserve)


def requests(*, devices: list[dict], bps: dict[str, dict], inventory: dict[str, dict], pos: dict[str, Any],
             contracts: list[dict], trades: list[dict], incoming: dict[str, dict], fleets: list[dict],
             gather: dict[str, str], busy_stars: set[str], prefs: dict | None = None,
             moved: dict[str, tuple[str, str]] | None = None, home_drop: dict[str, str] | None = None,
             no_consolidate: set[str] | None = None, evacuate: dict[str, str] | None = None,
             upkeep: list[dict] | None = None) -> tuple[list[dict], dict, dict]:
    """(requests by priority, spare per pile, reserve per system). `gather`: gather star → its drop point. `moved`: a
    fleet's old home → (its new home, the drop point there): what's left there follows the fleet. `upkeep`: our active
    hubs' upkeep (wardhub.upkeep_rows: {code, location, target, urgent}): the game draws it from the stockpile at the
    hub's own location (owner 2026-10-25), so that pile is kept and topped up to `target`."""
    moved = moved or {}
    prefs = prefs or {}
    costs = print_costs(devices, bps)
    upkeep = [u for u in upkeep or [] if u.get("location") and u.get("target")]
    held = {l: dict(e) for l, e in costs.items()}
    for u in upkeep:   # a hub's pile is spoken for like a factory's
        if is_reserve(u):   # a 2-day reserve holds back nothing an existing need wants (Joe 2026-12-28)
            continue
        e = held.setdefault(u["location"], {"cost": {}})
        e["cost"] = _add(e.get("cost") or {}, u["target"])
    spare, reserve = surplus(inventory, held)
    # a contract's or trade's own pile pays it: never a source for other deliveries (live 2026-10-28: two MENKUNT-2-L4
    # trade runs loaded 40 carbon and 20 volatiles at KAMUYIS-4, the pile an approved contract there was waiting on)
    for deal in [*contracts, *trades]:
        pile = spare.get(deal.get("location") or "")
        for x, q in as_amounts(deal.get("price") or {}).items():
            if pile and x in pile:
                pile[x] -= q
                if pile[x] < 1:
                    del pile[x]
    stock = {l: as_amounts(i) for l, i in inventory.items()}
    out: list[dict] = []

    def have(loc: str) -> dict:
        return _add(stock.get(loc) or {}, incoming.get(loc) or {})
    hub_cache: dict[str, dict] = {}

    def hub_have(star: str) -> dict:
        """What a system holds, every pile in it plus what's on its way there."""
        if star not in hub_cache:
            tot: dict[str, float] = {}
            for l in set(stock) | set(incoming):
                if star_of(l) == star:
                    for x, q in have(l).items():
                        tot[x] = tot.get(x, 0.0) + q
            hub_cache[star] = tot
        return hub_cache[star]
    account: dict[str, float] = {}   # what every pile can spare, for pacing print queues (_paced)
    for l, sp in spare.items():
        for x, q in sp.items():
            account[x] = account.get(x, 0.0) + q
    for loc, e in sorted(costs.items()):
        need = _paced(e["cost"], have(loc), sum(e["types"].values()), len(e["factories"]), account)
        # held back by the pacing: carriers going anyway top up with it at their stops (Joe 2026-12-26)
        topup = {x: q - need.get(x, 0.0) for x, q in _short(e["cost"], have(loc)).items() if q - need.get(x, 0.0) >= 1}
        types = ", ".join(f"{n}× {t.replace('_', ' ')}" for t, n in sorted(e["types"].items()))
        for_stock = e.get("stock_only", False)
        out.append({"id": f"print:{loc}", "kind": "print", "to": loc, "need": need, "price": e["cost"],
                    "tier": 4 if for_stock else 1, "waiting": e["waiting"], "job": e.get("job", False),
                    "rank": e.get("rank", 3.0),
                    "label": f"prints at {loc}: {types}" + (" (keep in stock)" if for_stock else "")})
        if topup:
            out[-1]["topup"] = topup
    for c in contracts:
        out.append({"id": f"contract:{c['designation']}", "kind": "contract", "to": c["location"], "price": c["price"],
                    "need": _short(c["price"], have(c["location"])), "label": f"contract {c.get('title') or c['designation']}",
                    "on_way": _short(c["price"], stock.get(c["location"]) or {}),
                    "designation": c["designation"], "devices_short": c.get("devices_short", False),
                    "fulfilling": c.get("fulfilling", False),
                    "rewards": as_amounts(c.get("rewards") or {}), "reward_devices": c.get("reward_devices") or {}})
    for t in trades:
        out.append({"id": f"trade:{t['key']}", "kind": "trade", "to": t["location"], "price": t["price"],
                    "need": _short(t["price"], have(t["location"])), "label": f"trade {t.get('name') or t['trade_code']}",
                    "on_way": _short(t["price"], stock.get(t["location"]) or {}),
                    "controller": t["controller"], "trade_code": t["trade_code"], "once": t.get("once", False),
                    "times": t.get("times", 1),
                    "devices_short": t.get("devices_short", False), "supply_note": t.get("supply_note") or "",
                    "rewards": as_amounts(t.get("rewards") or {}), "reward_devices": t.get("reward_devices") or {}})
    # what the existing needs ask for, account-wide: a 2-day reserve only asks for what is left over after them (Joe
    # 2026-12-28: "they should not have priority over an existing need"; 26 carriers hauled ISOLITHOR's conductive to
    # FALQUORYX's reserve while NIO's stalled emitter prints lacked 131k of it)
    asks: dict[str, float] = {}
    for r in out:
        for x, q in (r.get("need") or {}).items():
            asks[x] = asks.get(x, 0.0) + q
    for u in upkeep:
        if not is_reserve(u):
            for x, q in _short(u["target"], have(u["location"])).items():
                asks[x] = asks.get(x, 0.0) + q
    for u in upkeep:
        need = _short(u["target"], have(u["location"]))
        if need and is_reserve(u):
            held_back = {x: q for x, q in need.items() if account.get(x, 0.0) - asks.get(x, 0.0) < q}
            need = {x: math.floor(min(q, account.get(x, 0.0) - asks.get(x, 0.0))) for x, q in need.items()}
            need = {x: q for x, q in need.items() if q >= 1}
            for x, q in need.items():
                asks[x] = asks.get(x, 0.0) + q
            if held_back and not need:
                continue
        if need:
            kind = u.get("kind") or "upkeep"   # "job": a station job's resources (stations.logistics_rows)
            reserve = str(u["code"]).startswith(RESERVE_PREFIX)
            hub = kind == "upkeep" and bool(u.get("hub_upkeep"))   # a hub's own upkeep (wardhub.upkeep_rows)
            out.append({"id": f"{kind}:{u['code']}", "kind": kind, "to": u["location"], "need": need, "price": u["target"],
                        "tier": 1 if u.get("urgent") or hub else 2, "hub": u["code"], "due": u.get("due"),
                        "station": bool(u.get("station")), "source": u.get("source"),
                        "label": u.get("label") or f"hub upkeep for {u['code']} at {u['location']}"})
            if reserve:
                out[-1]["reserve"] = True
            if kind == "job":   # a station job must be done within its deadline (Joe 2026-11-17): urgent
                out[-1].update(tier=0, urgent="station job")
    for r in out:
        if r["kind"] not in ("print", "upkeep", "job"):   # local when the system itself can spare a needed resource
            here = star_of(r["to"])
            local = any(spare.get(l, {}).get(x, 0) >= 1 for l in spare if star_of(l) == here and l != r["to"] for x in r["need"])
            r["tier"] = 2 if local else 3
    for r in out:   # urgent (Joe 2026-11-13): trades at Sol (its shops sell out) and prints a factory is stalled on
        if (r["kind"] == "trade" and star_of(r["to"]) in PRIORITY_STARS) or \
                (r["kind"] == "print" and (r.get("waiting") or r.get("job")) and r["tier"] == 1):
            r["tier"] = 0
            r["urgent"] = ("Sol trade" if r["kind"] == "trade" else "station job print" if r.get("job")
                           else "stalled print")
    for loc, to in sorted((evacuate or {}).items()):   # an asteroid is due there: its pile goes first (evacuate.py)
        items = stock.get(loc) or {}
        if sum(items.values()) >= 1 and to:
            out.append({"id": f"evacuate:{loc}", "kind": "return", "to": to, "from": loc, "tier": 0,
                        "need": {r: q for r, q in items.items() if q >= 1},
                        "label": f"evacuate the {loc} stockpile to {to} before impact"})
    asked = {r["to"] for r in out} | set(costs) | set(evacuate or {}) | {u["location"] for u in upkeep} \
        | {u["source"] for u in upkeep if u.get("source")}   # a station job's handed-over pile stays for its delivery
    # a trade post's home isn't one (tradepost.py): the proceeds piling up at its shop are brought to a printing hub
    homes = {f.get("home") for f in fleets if f.get("home") and (f.get("station") or f.get("materials") == "self")
             and f.get("role") != "trade_post"}
    # a bootstrap fleet builds from what it mines at its home: its piles stay (live 2026-10-22: Delta Force's ISOLITHOR
    # stock was sent for, 28 874 ly from SOLARES)
    building = {f.get("home") for f in fleets if f.get("home") and f.get("role") == "bootstrap"}
    # systems an AMI ferry (Loadouts › materials) already empties: a return trip there finds the pile gone (live
    # 2026-10-20, ALPHARDAN-BELT-1: six freighters arrived after the ferry's hauler)
    # Only a ferry directive that runs counts: the loadouts' `ferry` tag stays on an idle controller (live 2026-12-19:
    # Chaser_5's and Chaser_3's controllers kept it while idle or shuttling, and 700k units at SARKARUS-4-L4 were never
    # returned). A shuttle delivers into its system, so its drop pile still needs a return.
    ferried = {star_of(((d.get("ami_directive") or {}).get("config") or {}).get("collect") or d.get("location"))
               for d in devices if "transport" in (d.get("device_type") or "")
               and "controller" in (d.get("device_type") or "") and d.get("location")
               and (d.get("ami_directive") or {}).get("name") == "ferry"
               and str(d.get("ami_directive_status") or "active").lower() == "active"}
    for loc, items in sorted(stock.items()):
        total = sum(items.values())
        star = star_of(loc)
        if total < MIN_RETURN or loc in asked or star in busy_stars or star in building:
            continue
        if star in homes:   # a home system's piles gather at its drop point (its autofactory, else its biggest pile)
            to = (home_drop or {}).get(star)
            if not to or to == loc or star in (no_consolidate or set()):
                continue   # already there, or the Consolidate rule's AMI controller has this system
            lacks = {x for r_ in out if r_["kind"] == "print" and star_of(r_["to"]) == star for x in r_["need"]}
            out.append({"id": f"consolidate:{loc}", "kind": "return", "to": to, "from": loc,
                        "need": {r: q for r, q in items.items() if q >= 1}, "tier": 4,
                        "waiting": bool(lacks & set(items)),   # holds what the system's prints lack: first
                        "label": f"consolidate the {loc} stockpile at {to}"})
            continue
        if star in ferried:
            continue
        if star in moved:   # a fleet moved away from here: its stock follows it to the new home
            to_star, to = moved[star]
            label = f"move the {loc} stockpile to {to_star} (its fleet's new home)"
        elif gather and star not in gather:
            to_star = min(gather, key=lambda g: (_dist(star, g, pos), g))
            to, label = gather[to_star], f"return the {loc} stockpile to {to_star}"
        else:   # nowhere to take it: shown on the Logistics page, not silently skipped
            to = None
            label = (f"return the {loc} stockpile: no gather point — set a fleet to take materials in"
                     if not gather else f"the {loc} stockpile is in a gather system already")
            if gather:
                continue
        need = {r: q for r, q in items.items() if q >= 1}
        if to:
            lacks = {x for r_ in out if r_["kind"] == "print" and star_of(r_["to"]) == star_of(to) for x in r_["need"]}
            plenty = sorted(x for x in need if x not in lacks and hub_have(star_of(to)).get(x, 0.0) >= RETURN_PLENTY)
        else:
            plenty = []
        out.append({"id": f"return:{loc}", "kind": "return", "to": to, "from": loc, "need": need, "tier": 4,
                    "label": label, "plenty": plenty})
    for r in out:
        r["base_tier"] = r["tier"]
        if r["id"] in (prefs.get("bump") or {}):
            r["tier"] = int(prefs["bump"][r["id"]])
        r["skipped"] = r["id"] in set(prefs.get("skip") or [])
    # among the urgent ones: evacuations, then station jobs (soonest deadline first), Sol trades, stalled prints
    out.sort(key=lambda r: (r["tier"], {"return": 0, "job": 1, "trade": 2}.get(r["kind"], 1 if r.get("job") else 3)
                            if r["tier"] == 0 else 0,
                            r.get("due") or "~" if r["kind"] == "job" else "",
                            bool(r.get("reserve")), r.get("rank", 3.0) if r["tier"] else 0, not r.get("waiting"), bool(r.get("plenty")) and set(r["need"]) <= set(r["plenty"]), r["id"]))
    _batch_deals(out, stock, incoming)
    return out, spare, reserve


def _batch_deals(out: list[dict], stock: dict, incoming: dict) -> None:
    """Contracts and trades at the same location share one delivery (owner 2026-10-22): the stock there pays the
    first ones in priority order; the first one it can't pay (the head) asks for what all the rest still lack, so one
    trip loads it all (as far as the carriers hold), and its replicant fulfills them all on arrival. The others wait
    for it (`with`)."""
    by_loc: dict[str, list[dict]] = defaultdict(list)
    for r in out:
        if r["kind"] in ("contract", "trade") and not r["skipped"] and not r.get("devices_short"):
            by_loc[r["to"]].append(r)
    for loc, deals in by_loc.items():
        if len(deals) < 2:
            continue
        st, hv = dict(stock.get(loc) or {}), _add(stock.get(loc) or {}, incoming.get(loc) or {})
        rest = []
        for r in deals:   # what's there pays these in turn
            if not rest and not _short(r["price"], st):
                for x, q in as_amounts(r["price"]).items():
                    st[x] = st.get(x, 0.0) - q
                    hv[x] = hv.get(x, 0.0) - q
            else:
                rest.append(r)
        if len(rest) < 2:
            continue
        head, others = rest[0], rest[1:]
        total: dict[str, float] = {}
        for r in rest:
            total = _add(total, as_amounts(r["price"]))
        head["need"], head["on_way"] = _short(total, hv), _short(total, st)
        head["also"] = [{**_deal(r), "req": r["id"]} for r in others]
        head["label"] += f" (+{len(others)} more at {loc})"
        for r in others:
            head["rewards"] = _add(head.get("rewards") or {}, r.get("rewards") or {})
            rd = dict(head.get("reward_devices") or {})
            for t, n in (r.get("reward_devices") or {}).items():
                rd[t] = rd.get(t, 0) + n
            head["reward_devices"] = rd
            r["need"], r["with"] = {}, head["id"]


def category(r: dict) -> str:
    """A request's task category (CATEGORIES). Station jobs' resources and devices (Joe 2026-11-24) are their own category
    with its own carriers; otherwise priority 0 (evacuations, or bumped there) goes before every category."""
    if r.get("kind") == "job" or r.get("station"):
        return "stations"
    if r.get("tier") == 0:
        return "urgent"
    if r.get("reserve") or str(r.get("hub") or "").startswith(RESERVE_PREFIX):
        return "reserves"
    return {"print": "prints", "contract": "deals", "trade": "deals", "rescue": "rescues", "listing": "shop",
            "repair": "repairs", "upkeep": "upkeep", "job": "deals", "devices": "devices"}.get(r["kind"], "returns")


def _free(d: dict) -> bool:
    st = str(d.get("status") or "").lower()
    return (bool(d.get("location")) and not d.get("location_stale") and not d.get("stowed_in_device_code")
            and not d.get("controller_device_code")   # run by an AMI controller: released first (logistics_pass)
            and not d.get("attached_to_device_code") and not st.startswith(MOVING)
            # the game's word on comms (live 2026-11-14: mobile fleet 15DFB014 at SOL was picked to tow a hauler there,
            # "attach failed: Device is out of comms range")
            and d.get("in_control_range") is not False)


def fleet_devices(fleets: list[dict], devices: list[dict]) -> list[dict]:
    from . import fleets as fl
    out = []
    for f in logistics_fleets(fleets):
        for d in fl.members(f, devices):
            out.append({**d, "_fleet": f})
    return out


def repairs(d: dict) -> bool:
    return "repair" in (d.get("features") or [])


def repair_runs(*, reqs: list[dict], runs: list[dict], unmet: list[dict], used: set[str], free: dict[str, dict],
                pool: list[dict], devices: list[dict], pos: dict[str, Any], commandable: set[str], hosts: dict[str, str],
                reach: float, prefs: dict | None, threshold: float, incoming: dict[str, int],
                evacuate: dict[str, str], targets: set[str] | None = None,
                broken: set[str] | frozenset = frozenset(), fleets: list[dict] | None = None) -> list[tuple[dict, Any]]:
    """Repair patrols (owner 2026-10-22): the logistics fleets' own repair devices go to the systems with the most wear
    that lack one and patrol there. A system wants one repair device per PATROL_LOAD worn devices (below `threshold`);
    those it has already (any owner's, placed there, or on their way: `incoming`) count. Worst first: the most missing
    capacity, then the lowest device. A repair device leaves only a system that has enough without it, and one at work
    (repairing) stays until it's done. `targets`: the systems a patrol may be sent to (default: all commandable). One that can surge flies itself; the others ride a free logistics carrier (stowed or
    attached). Trips over SECTOR_RANGE_H are never sent, like rescues. All of them are kept out of the idle passes:
    a patrolling repair device stays where it works. Mutates reqs, runs, unmet and used; returns (request, work) pairs:
    work() sends what it can for that request with the carriers in `free` at the time of the call."""
    from . import fleets as fl
    from . import upkeep as up
    from .loadouts import _carrier_cap, can_surge
    from .rockchase import is_rock
    mine = {c: d for c, d in free.items() if repairs(d) and c not in used}
    if not any(repairs(d) for d in pool):
        return []
    homes = {fl.fleet_tag(f["id"]): f.get("home") for f in fleets or [] if f.get("id") and f.get("home")}

    def passing(d: dict) -> bool:
        """A worn device only passing through: in flight, or a cargo ship that flies itself away from its fleet's home. It
        counts where it stays (live 2026-12-18: freighter FBB0473B, shuttling ANLOREN ↔ ISOLITHOR, drew a patrol to each)."""
        if repairs(d):
            return False
        if str(d.get("status") or "").lower().startswith(("travel", "cruis", "surg")):
            return True
        home = next((homes[t] for t in d.get("tags") or [] if t in homes), None)
        cargo_ship = (d.get("device_type") or "") in ("cargo_freighter", "cargo_vessel") or (d.get("cargo_capacity") or 0) > 0
        return bool(home) and cargo_ship and can_surge(d) and star_of(d.get("location")) != home
    report = {r["star"]: r for r in up.report([d for d in devices if not passing(d)], threshold)}
    there: dict[str, list[str]] = defaultdict(list)   # placed repair devices per star
    for d in devices:
        if repairs(d) and up.placed(d) and d.get("location"):
            there[star_of(d["location"])].append(d["device_code"])

    def want(star: str) -> int:
        n = len((report.get(star) or {}).get("damaged") or [])
        return -(-n // PATROL_LOAD)
    spare: dict[str, dict] = {}
    for star, codes in there.items():   # what a system can do without: ours beyond its need, not mid-repair
        extra = len(codes) - want(star)
        for c in sorted((c for c in codes if c in mine), key=lambda c: (up.patrolling(mine[c]), c)):
            if extra <= 0:
                break
            if not up.repairing(mine[c]):
                spare[c] = mine[c]
                extra -= 1
    for c, d in mine.items():   # a repair device of ours staying in a system that needs it: patrolling there
        star = star_of(d.get("location"))
        if c not in spare and want(star) and not up.patrolling(d) and up.placed(d) and star in commandable \
                and "set_directive" in (d.get("available_commands") or ["set_directive"]):
            runs.append({"req": None, "kind": "repair", "cargos": [], "ride": None, "escort": None, "repairer": c,
                         "mode": "stay", "point": d["location"], "to": d["location"], "carry": {}, "back": None,
                         "label": f"{c} patrols {star}"})
    used |= set(mine)
    danger = {star_of(l) for l in evacuate}
    needs = []
    for star, r in report.items():
        short = want(star) - len(there.get(star) or []) - int(incoming.get(star) or 0)
        if short > 0 and star in (commandable if targets is None else targets & commandable) and star not in danger:
            if len(r["damaged"]) < 2 and r["min"] >= REPAIR_ALONE_BELOW:
                continue   # one device a little worn isn't worth a trip (live 2026-11-12: FENIRON, one at 77 %)
            wear = sum(100 - x["capacity"] for x in r["damaged"])
            needs.append((star, short, wear, r))
    needs.sort(key=lambda x: (-x[2], x[3]["min"], x[0]))
    tasks = []

    def work(req: dict, star: str, worst: dict, left: list[int]) -> None:
        rid = req["id"]
        while left[0] > 0:
            best = None   # (ly, repairer, carrier or None, mode)
            for c, d in spare.items():
                here = star_of(d.get("location"))
                if is_rock(d.get("location")) and not can_surge(d):
                    continue   # never a pick-up at a rock (live 2026-11-28: 666EAB02 waited at XANDUNYR-OBJ-12 and was destroyed)
                if not in_reach(here, star, pos, reach):
                    continue   # Delta's repair devices never patrol the home sector (live 2026-11-24: 8 patrols "405 h")
                if can_surge(d) and here in commandable and _dist(here, star, pos) <= reach:
                    cand = (_dist(here, star, pos), c, "", "self")
                    best = min(best or cand, cand)
                    continue
                for k, e in free.items():
                    there_k = star_of(e.get("location"))
                    if k in used or not can_surge(e) or (here not in commandable and k not in hosts) \
                            or (there_k not in commandable and k not in hosts) or _dist(there_k, here, pos) > reach:
                        continue
                    mode = fl.take_seat(dict(fl.seats(e, devices)), d)
                    if mode:
                        cand = (_dist(there_k, here, pos) + _dist(here, star, pos), c, k, mode)
                        best = min(best or cand, cand)
            if not best:
                if not any(u["req"] == rid for u in unmet):
                    unmet.append({"req": rid, "why": "no spare logistics repair device" if not spare else
                                  f"no free logistics carrier with a free seat {_within(reach, star)} to bring one"})
                return
            _, c, k, mode = best
            d = spare[c]
            legs = [(star_of(d.get("location")), star)]
            if k:
                legs.insert(0, (star_of(free[k].get("location")), star_of(d.get("location"))))
            if _needs_ok(req, _trip_hours(legs, pos), prefs, unmet):
                return
            spare.pop(c)
            left[0] -= 1
            if k:
                used.add(k)
            runs.append({"req": rid, "kind": "repair", "cargos": [], "ride": k or None, "escort": None, "repairer": c, "mode": mode,
                         "point": worst["location"], "to": worst["location"], "carry": {}, "back": None,
                         "patrolling": up.patrolling(d), "label": req["label"]})
    for star, short, wear, r in needs:
        rid = f"repair:{star}"
        # the patrol starts at the worst worn device off the rocks: a rock may be gone before the trip ends (live
        # 2026-11-28: 3750A26D sent to XANDUNYR-OBJ-12, due 2 h after its impact); the patrol finds the rest itself
        dead = [x for x in r["damaged"] if x["code"] in broken and not is_rock(x.get("location"))]
        worst = dead[0] if dead else next((x for x in r["damaged"] if not is_rock(x.get("location"))), None)
        if worst is None:
            continue
        # a non-operational device (broken.py) can't be commanded at all until repaired: priority 0, not 7
        tier = 0 if dead else 7
        req = {"id": rid, "kind": "repair", "to": worst["location"], "need": {}, "tier": tier, "base_tier": tier,
               "label": f"repair patrol for {star}: {len(r['damaged'])} worn, "
                        + (f"{', '.join(x['code'] for x in dead)} non-operational" if dead else
                           f"worst {worst['code']} at {worst['capacity']:g} %")}
        if rid in ((prefs or {}).get("bump") or {}):
            req["tier"] = int(prefs["bump"][rid])
        req["skipped"] = rid in set((prefs or {}).get("skip") or [])
        reqs.append(req)
        if not req["skipped"]:
            tasks.append((req, lambda req=req, star=star, worst=worst, left=[short]: work(req, star, worst, left)))
    return tasks


def plan(*, fleets: list[dict], devices: list[dict], bps: dict[str, dict], inventory: dict[str, dict],
         pos: dict[str, Any], commandable: set[str], hosts: dict[str, str], busy: set[str], reach: float = math.inf,
         contracts: list[dict], trades: list[dict], incoming: dict[str, dict], replicants: dict[str, dict],
         drop: Any, busy_stars: set[str] | frozenset = frozenset(), prefs: dict | None = None,
         ami: list[dict] | None = None, moved: dict[str, str] | None = None,
         dark_nets: list[set[str]] | None = None, away_fleets: set[str] | frozenset = frozenset(),
         no_consolidate: set[str] | frozenset = frozenset(), evacuate: dict[str, str] | None = None,
         listings: list[dict] | None = None, repair_threshold: float = 80.0,
         repair_to: dict[str, int] | None = None, repair_stars: set[str] | None = None,
         broken: set[str] | None = None,
         lanes: dict[str, str] | None = None, upkeep: list[dict] | None = None,
         rescue_pause: dict | None = None, moves: tuple[list[dict], Any] | None = None,
         device_escorts: set[str] | frozenset = frozenset(), rescue_since: dict[str, str] | None = None,
         serving: dict[str, set[str]] | None = None, station_carriers: set[str] | frozenset = frozenset()) -> dict:
    """What the logistics devices do this pass, and (`moves`) which carriers take the devices bound somewhere:
    `moves` is (batches, carry) from loadouts.plan — each batch of devices is a request here (kind `devices`), taken in
    its turn with the carriers of that turn; carriers outside the logistics fleets (spare ones, a fleet's own) are
    always open to it, and so are `device_escorts` (replicant vessels kept back for relays waiting for an escort). `hosts`: device → the replicant it hosts. `drop(star)`: where materials land in a
    system. `listings`: shops whose trades you asked for ({controller, location, label}): a logistics device hosting a
    replicant goes there, last of all (the engine reads the trades once a replicant is in the system). `repair_to`: repair
    devices already on their way, per star. `repair_stars`: where repair patrols may go (default: commandable). `lanes`:
    the task category each carrier worked last pass (device → CATEGORIES key). `rescue_pause`: rescue_pauses() (paused
    rescues are listed, not run). `serving`: request id → carriers on a delivery job for it (a far carrier isn't sent
    when one of them is back for the rest sooner).
    Returns {"requests", "runs", "unmet", "spare", "reserve", "fleet_devices", "lanes"}."""
    from .rockchase import is_rock   # Joe 2026-11-21: never a pick-up at a rock (STAR-OBJ-n, -KUIPER-n, -OORT-n): it may
    sources = {u["source"] for u in upkeep or [] if u.get("source")}   # a station job's pile (a station is no rock)
    inventory = {l: i for l, i in inventory.items() if not is_rock(l) or l in sources}   # be gone before a carrier from afar arrives
    # a pile an AMI controller's active directive collects is that controller's to move: a carrier sent there finds it
    # gone (live 2026-12-25/26: Miner_9's ferry DCA72E67 hauled NIONOOO-BELT-1 to NIO-3-L4 while about 14 logistics runs
    # for the NIO prints flew to that belt and stopped on "Insufficient conductive at location ... have 0")
    ferried = ami_collected(devices)
    # a materials ferry moves its collect point to its system's biggest pile each pass (loadouts.pickup_point), so every
    # pile in that system is its (live 2027-01-02: Miner_10's ferry pointed at MENIOLEI-2 for half an hour; three runs
    # were planned from MENIOLEI-BELT-1 then, and the ferry had emptied it by the time they arrived)
    # A deal's own pile stays in sight: it is never a source, and hidden it would look unpaid and be sent again.
    ferry_stars = ferry_systems(devices)
    deal_piles = {x.get("location") for x in [*(contracts or []), *(trades or [])] if x.get("location")}
    inventory = {l: i for l, i in inventory.items()
                 if l in sources or (l not in ferried and (star_of(l) not in ferry_stars or l in deal_piles))}
    from . import cargo as cg
    from .loadouts import _carrier_cap, can_surge, can_travel
    gather = {f["home"]: drop(f["home"]) for f in fleets or [] if f.get("materials") == "self" and f.get("home")}
    reqs, spare, reserve = requests(devices=devices, bps=bps, inventory=inventory, pos=pos, contracts=contracts,
                                    trades=trades, incoming=incoming, fleets=fleets, gather=gather,
                                    busy_stars=set(busy_stars), prefs=prefs,
                                    moved={o: (n, drop(n)) for o, n in (moved or {}).items()},
                                    home_drop={f["home"]: drop(f["home"]) for f in fleets or [] if f.get("home")
                                               and (f.get("station") or f.get("materials") == "self") and f["home"] in commandable},
                                    no_consolidate=set(no_consolidate), evacuate=evacuate, upkeep=upkeep)
    hosts = riding_hosts(devices, hosts)   # a carrier with a replicant's matrix aboard escorts like its host
    # the vessel the replicant's matrix is in travels as the replicant; a carrier towing that vessel flies by its own travel
    # (live 2026-10-20: /replicants/…/travel moved the towed matrix container: "Device does not have surge capability")
    towed = {c: d.get("attached_to_device_code") or d.get("stowed_in_device_code") for d in devices
             if (c := d.get("device_code")) in hosts}
    direct = {c: r for c, r in hosts.items() if not any(towed.get(x) == c and hosts[x] == r for x in hosts)}
    ami_free = {c["device_code"]: c for c in ami or []}
    ami_level: dict[str, dict[str, float]] = {}   # per destination: what AMI deliveries this pass bring it up to
    pool = fleet_devices(fleets, devices)
    reqs, far = beyond_sector(reqs, pool, fleets, pos, reach)
    bpl = list(bps.values())
    free = {d["device_code"]: d for d in pool if d["device_code"] not in busy and _free(d)}
    runs, unmet, used = [], [], set()
    sent_to: set[str] = set()   # print destinations a convoy already left for this pass: the next part load waits
    rep_at = defaultdict(list)
    for code, r in (replicants or {}).items():
        rep_at[r.get("location") or r.get("current_location")].append(code)

    def room(d: dict) -> float:
        cap = cg.capacity_of(d, bpl, None) or 0.0
        return max(0.0, float(cap) - float(d.get("cargo_used") or 0))

    def held(d: dict) -> dict[str, float]:
        return cg.used_of(d, None)[1]

    def no_cargo_why(first: str, fstar: str, dest: str, same: bool) -> str:
        """Why no cargo device could take a request: counts of the logistics cargo devices that are on jobs, moving or
        taken by a higher request this pass, and why the nearest free one was passed over."""
        carriers = [d for d in pool if (cg.capacity_of(d, bpl, None) or 0) > 0]
        head = f"no logistics cargo device free to load at {first} for {dest}"
        if not carriers:
            return f"{head}: your logistics fleets have no cargo devices (freighter, cargo vessel or hauler)"
        on_job = [d for d in carriers if d["device_code"] in busy]
        away = [d for d in carriers if d["device_code"] not in busy and d["device_code"] not in free]
        taken = [d for d in carriers if d["device_code"] in used]
        parts = [f"{len(on_job)} on jobs" if on_job else "", f"{len(away)} moving, stowed or attached" if away else "",
                 f"{len(taken)} taken by higher requests this pass" if taken else ""]
        rest = [d for d in carriers if d["device_code"] in free and d["device_code"] not in used]
        out = f"{head} ({len(carriers)} cargo devices: " + ", ".join(x for x in parts if x) + ")" if any(parts) else head
        if rest:
            d = min(rest, key=lambda d: (_dist(star_of(d.get("location")), fstar, pos), d["device_code"]))
            at, ly = star_of(d.get("location")), _dist(star_of(d.get("location")), fstar, pos)
            if room(d) < 1 and not held(d):
                why = "its hold is full"
            elif at not in commandable and d["device_code"] not in hosts:
                why = f"it is at {at}, outside the relay network"
            elif ly > reach:
                why = f"it is {ly:.0f} ly away, beyond the {reach:g} ly reach"
            elif not can_surge(d):
                why = f"it can't surge and is at {at}" + ("" if same else ", with no free carrier there to tow it")
            else:
                why = "nothing else fits"
            out += f"; the nearest free one, {d['device_code']} ({(d.get('device_type') or '').replace('_', ' ')}): {why}"
        return out

    def no_escort_why(star: str) -> str:
        """Why no logistics device hosting a replicant could go to `star`: each one and what keeps it."""
        mine = [d for d in pool if d["device_code"] in hosts]
        head = f"no free logistics device hosting a replicant to reach {star} or its relay network"
        if not mine:
            return f"{head}: none of your logistics fleets' devices has a replicant aboard"
        notes = []
        for d in sorted(mine, key=lambda d: (_dist(star_of(d.get("location")), star, pos), d["device_code"]))[:4]:
            c, ly = d["device_code"], _dist(star_of(d.get("location")), star, pos)
            why = ("on a job" if c in busy else "taken by a higher request this pass" if c in used
                   else "moving, stowed or attached" if c not in free else "can't surge" if not can_surge(d)
                   else f"{ly:.0f} ly away, beyond the {reach:g} ly reach" if ly > reach else "free")
            notes.append(f"{c} ({(d.get('device_type') or '').replace('_', ' ')}): {why}")
        return f"{head} — " + "; ".join(notes)

    def attach_free(d: dict) -> int:
        from . import fleets as fl
        return fl.seats(d, devices)["attach"]   # attach_used (v3.5.1) or what our list shows attached

    def wait_point(d: dict, near: str) -> str | None:
        """Where a logistics device waits after a trip that ended outside the network: its fleet's home if covered, else the
        nearest covered system. A home beyond the sector range is no wait point (live 2026-11-03: freighter 2D6BFDF1 and
        Delta's only replicant were sent from DELTA to FALQUORYX-BELT-1, ~29,000 ly, after a print run)."""
        home = (d.get("_fleet") or {}).get("home")
        near_ok = not reach or not pos.get(star_of(near) if near else "")
        if home and home in commandable and (near_ok or _dist(star_of(near), home, pos) <= reach):
            return drop(home)
        cands = [s for s in commandable if pos.get(s) and (not reach or _dist(star_of(near), s, pos) <= reach)]
        if cands:
            return drop(min(cands, key=lambda s: (_dist(star_of(near), s, pos), s)))
        return drop(home) if home and home in commandable and near_ok else None

    def escort_for(stops: list[str], exclude: set[str]) -> dict | None:
        first = star_of(stops[0])
        one_system = len({star_of(s) for s in stops}) == 1
        cands = [d for c, d in free.items() if c not in used and c not in exclude and c in hosts
                 and (can_surge(d) or (one_system and star_of(d.get("location")) == first and can_travel(d)))
                 and (_dist(star_of(d.get("location")), first, pos) <= reach or star_of(d.get("location")) == first)]
        return min(cands, key=lambda d: (_dist(star_of(d.get("location")), first, pos), d["device_code"]), default=None)

    def ready_replicant(r: dict, escort: dict | None, cargo: dict | None) -> str | None:
        for d in (escort, cargo):
            if d and d["device_code"] in hosts:
                return hosts[d["device_code"]]
        mine = rep_at.get(r["to"]) or []
        return mine[0] if mine else None

    # a home system's reserve only keeps its stock from leaving the system: moving it to that system's own printing
    # factory is what it's for, so a print request may draw on the reserve in its own system (returned afterwards)
    kept = {l: {x: q - spare.get(l, {}).get(x, 0.0) for x, q in as_amounts(items).items() if q - spare.get(l, {}).get(x, 0.0) >= 1}
            for l, items in inventory.items()}
    released: dict[tuple[str, str], float] = {}
    shares = balance(queue_items(devices, bps), kept, spare, incoming,   # hubs keep their queues equally busy
                     waiting=waiting_for_res(devices))

    def give_back() -> None:
        for (l, x), q in released.items():
            back = min(q, spare.get(l, {}).get(x, 0.0))
            if back > 0:
                spare[l][x] -= back
                kept.setdefault(l, {})[x] = kept.get(l, {}).get(x, 0.0) + back
        released.clear()
    phase = {"scarce": False}
    reserve_spots = {u.get("location") for u in upkeep or [] if is_reserve(u) and u.get("location")}

    def deliver(r: dict) -> None:
        if r["skipped"]:
            return
        left = r.get("_left")   # a second try (with every free carrier) takes on what the first left
        need = {x: q for x, q in (r["need"] if left is None else left).items() if q >= 1}
        if left is not None and r.get("_rest"):   # the plentiful part, held back while scarce loads went first
            for x, q in r.pop("_rest").items():
                need[x] = need.get(x, 0.0) + q
        if left is not None and not need:
            return
        dest, dstar = r["to"], star_of(r["to"])
        if r.get("_with"):   # its pile is loaded by the first return from its system (owner 2026-11-15)
            unmet.append({"req": r["id"], "why": f"loaded together with {r['_with']} (one trip per system)"})
            return
        # consolidation in a home system too (live 2026-12-18: five ARAVALA piles of 32-430 units got five freighters)
        if r["id"].startswith(("return:", "consolidate:")) and dest and left is None:
            # every stray pile of a system rides home on the same trip (owner 2026-11-15: freighters flew SOLARES ↔
            # APAMVATS for 73 or 80 units each, one body pile at a time, with 14 piles there): the first return of a
            # system takes on the others with the same gather point, and its cargo devices fill up pile after pile
            fstar_ = star_of(r.get("from"))
            # and the piles of systems within a relay hop of it (owner 2026-11-15)
            fam = r["id"].split(":", 1)[0] + ":"
            mates = [m for m in reqs if m is not r and m["id"].startswith(fam) and m.get("to") == dest
                     and _dist(star_of(m.get("from")), fstar_, pos) <= RELAY_HOP and not m["skipped"]
                     and not m.get("_with") and m.get("_left") is None]
            r["_piles"] = {r.get("from")} | {m.get("from") for m in mates}
            rest: dict[str, float] = {}
            for m in [r] + mates:
                if m is not r:
                    m["_with"] = r["id"]
                for x, q in m["need"].items():
                    if q >= 1:
                        if m is not r:
                            need[x] = need.get(x, 0.0) + q
                        if x in (m.get("plenty") or ()):
                            rest[x] = rest.get(x, 0.0) + q
            if phase["scarce"] and rest:   # first round: scarce resources only; the rest waits for the second round
                for x, q in rest.items():
                    need[x] -= q
                need = {x: q for x, q in need.items() if q >= 1}
                r["_rest"] = rest
                if not need:
                    r["_left"], r["_assigned"] = {}, False
                    unmet.append({"req": r["id"], "why": "only plentiful resources: they go home on carriers nothing else needs"})
                    return
        if r["kind"] in ("print", "upkeep", "job") and dest:
            for l, h in kept.items():
                if star_of(l) == dstar and l != dest:
                    for x, q in h.items():
                        spare.setdefault(l, {})[x] = spare.get(l, {}).get(x, 0.0) + q
                        released[(l, x)] = released.get((l, x), 0.0) + q
                    kept[l] = {}
            for (l, x), q in (shares.get(dest) or {}).items() if r["kind"] == "print" else ():   # what another hub shares with this one's queue
                q = min(q, kept.get(l, {}).get(x, 0.0))
                if q > 0:
                    kept[l][x] -= q
                    spare.setdefault(l, {})[x] = spare.get(l, {}).get(x, 0.0) + q
                    released[(l, x)] = released.get((l, x), 0.0) + q
        if not dest:
            unmet.append({"req": r["id"], "why": "no gather point: give a fleet 'takes materials in' (Fleets) to bring it back"})
            return
        if not need:
            if r.get("with"):   # delivered and fulfilled together with the first deal at its location
                head = next((h for h in reqs if h["id"] == r["with"]), None)
                unmet.append({"req": r["id"], "why": f"delivered together with {head['label'] if head else r['with']}"})
            elif r["kind"] in ("contract", "trade") and r.get("devices_short"):
                note = f": {r['supply_note']}" if r.get("supply_note") else ""
                unmet.append({"req": r["id"], "why": f"materials are there; waiting for the devices it asks for at {dest} "
                                                     f"(delivered by the contract's device supply){note}"})
            elif r["kind"] in ("contract", "trade") and {x: q for x, q in (r.get("on_way") or {}).items() if q >= 1}:
                # covered only with deliveries still on their way: fulfilling now fails "Event criteria not met"
                # (live 2026-10-20, Construction Boom at PERHALIEL-4 retried every pass with 0 of 400 there)
                way = ", ".join(f"{q:g} {x}" for x, q in sorted(r["on_way"].items()) if q >= 1)
                unmet.append({"req": r["id"], "why": f"waiting for {way} on its way to {dest}"})
            elif r.get("fulfilling"):   # a replicant is already on its way to fulfill it
                unmet.append({"req": r["id"], "why": "a logistics job is on its way to fulfill it"})
            elif r["kind"] in ("contract", "trade"):   # stocked: a replicant fulfills it
                rep = ready_replicant(r, None, None)
                esc = None
                if not rep:
                    esc = escort_for([dest], set())
                    if not esc:
                        unmet.append({"req": r["id"], "why": f"{dest} holds the price; waiting for a free logistics device hosting a replicant to fulfill it"})
                        return
                    used.add(esc["device_code"])
                    rep = hosts[esc["device_code"]]
                runs.append({"req": r["id"], "kind": r["kind"], "cargos": [], "escort": esc and esc["device_code"],
                             "legs": [], "to": dest, "carry": {}, "fulfil": _deal(r), "also": r.get("also") or [], "replicant": rep,
                             "back": wait_point(esc, dstar) if esc and dstar not in commandable else None, "label": r["label"]})
            return
        def can_escort() -> bool:
            return any(c not in used and c in hosts and can_surge(d) for c, d in free.items())

        def sources_ok(l: str) -> bool:
            if r["kind"] == "return":
                return l in (r.get("_piles") or {r.get("from")})
            if l in reserve_spots and is_reserve(r):   # a reserve never takes another hub's (no shuffling between them)
                return False
            # piles beyond the network count while a replicant is free to go along
            if l == dest or not in_reach(star_of(l), dstar, pos, reach):   # never a pile beyond the sector range
                return False
            return star_of(l) in commandable or can_escort()
        assigned = bool(r.get("_assigned"))
        shuttle = False   # a carrier on this run comes back for the rest: no far one is sent this pass
        # systems no carrier could load at this pass: the request tries the next one instead of giving up (Joe
        # 2026-12-28: NIO's 38 emitters gave up on a 7-unit pile no carrier reached and never got to ISOLITHOR's 91k)
        no_carrier: set[str] = set()
        no_carrier_why = ""
        while need:
            piles = [l for l, s in spare.items() if sources_ok(l) and star_of(l) not in no_carrier
                     and any(s.get(x, 0) >= 1 for x in need)]
            # a system that can spare all of it first (the destination's own system before any): the rest comes from
            # farther anyway, so a near sliver only adds a trip (live 2026-10-28: three freighters for one Geothermal
            # Surplus contract, two of them for 19 and 10 units from KELCERUM-BELT-1)
            has = defaultdict(lambda: defaultdict(float))
            for l in piles:
                for x in need:
                    has[star_of(l)][x] += spare[l].get(x, 0.0)
            covers = {st_: all(h[x] >= q for x, q in need.items()) for st_, h in has.items()}
            # a system that can't spare a full load (or all of the need) is a sliver: when no system covers the need,
            # the ones giving a full trip go first (live 2026-12-28: 131k conductive for NIO went to piles of 7 and
            # 168 nearby while ISOLITHOR spared 91k)
            whole = sum(need.values())
            sliver = {st_: sum(min(h[x], q) for x, q in need.items()) < min(FULL_LOAD, whole) - 1e-9
                      for st_, h in has.items()}
            if r.get("_piles"):   # a system's stray piles: body by body, so a cargo device's stops stay near each other
                piles.sort(key=lambda l: (round(_dist(star_of(l), star_of(r.get("from")), pos), 3), _body_order(l)))
            else:
                piles.sort(key=lambda l: (l != r.get("source"), star_of(l) != dstar, not covers[star_of(l)],
                                          sliver[star_of(l)], _dist(star_of(l), dstar, pos),
                                          -sum(spare[l].get(x, 0) for x in need), l))
            if not piles:
                if not assigned and no_carrier_why:
                    unmet.append({"req": r["id"], "why": no_carrier_why})
                elif not assigned:
                    unmet.append({"req": r["id"], "why": "no stockpile can spare " + ", ".join(f"{q:g} {x}" for x, q in sorted(need.items()))
                                  + " (home systems keep what their own prints need)"})
                break
            first = piles[0]
            fstar = star_of(first)
            same = fstar == dstar
            ctrl = next((c for c in sorted(ami_free) if star_of(ami_free[c].get("location")) == dstar), None) \
                if same and dstar in commandable else None
            if ctrl:   # in-system: the system's free AMI transport controller takes it (one pile per controller)
                take = {x: math.floor(min(q, spare[first].get(x, 0.0))) for x, q in need.items()}
                take = {x: q for x, q in take.items() if q >= 1}
                if take:
                    ami_free.pop(ctrl)
                    for x, q in take.items():
                        spare[first][x] -= q
                        need[x] -= q
                    need = {x: q for x, q in need.items() if q >= 1}
                    assigned = True
                    # the game's `requirement` is what the destination should hold ("deliver until"): what's there,
                    # plus what this pass already sent there, plus this take (live 2026-10-28: SOLARES-4-L4 held
                    # 69/158 and a requirement of 57/130 completed at once, moving nothing, every 5 min for hours)
                    at = ami_level.setdefault(dest, dict(as_amounts(inventory.get(dest) or {})))
                    for x, q in take.items():
                        at[x] = at.get(x, 0.0) + q
                    runs.append({"req": r["id"], "kind": r["kind"], "ami": ctrl, "cargos": [], "escort": None,
                                 "require": {x: math.ceil(at[x] - 1e-9) for x in take},
                                 "legs": [{"pile": first, "take": take}], "to": dest, "carry": take, "fulfil": None,
                                 "replicant": None, "back": None, "label": r["label"]})
                    continue
            # one run per source system: cargo devices load there, travel together (riding a carrier when one is free
            # for a long trip) and share one escort; the carrier also fetches haulers and drones from another system
            # (owner 2026-10-27)
            ride = None
            if not same:
                rides = [d for c, d in free.items() if c not in used and can_surge(d) and attach_free(d) >= 1
                         and (star_of(d.get("location")) in commandable or c in hosts)
                         and (star_of(d.get("location")) == fstar or _dist(star_of(d.get("location")), fstar, pos) <= reach)]
                # the smallest ride that seats the haulers this run would use: mobile fleets (and other big attach
                # carriers) are kept for fleet moves, which need many seats (Joe 2026-11-13: four mobile fleets towed one
                # or two 80-unit haulers each while mining fleets' rigs moved one per trip on one-seat surge plates)
                total = sum(min(q, sum(spare[l].get(x, 0.0) for l in piles if star_of(l) == fstar)) for x, q in need.items())
                hauls = sorted((room(d) for c, d in free.items() if c not in used and not can_surge(d) and room(d) >= 1
                                and star_of(d.get("location")) == fstar), reverse=True)
                n_seats, got = 0, 0.0
                for h in hauls:
                    if got >= total:
                        break
                    n_seats, got = n_seats + 1, got + h
                n_seats = max(1, n_seats)
                ride = min(rides, key=lambda d: (_dist(star_of(d.get("location")), fstar, pos) > 0,
                                                 round(_dist(star_of(d.get("location")), fstar, pos) / RELAY_HOP),
                                                 _carrier_cap(d, bps) > BIG_RIDE_SEATS, attach_free(d) < n_seats,
                                                 attach_free(d) if attach_free(d) >= n_seats else -attach_free(d),
                                                 _dist(star_of(d.get("location")), fstar, pos),
                                                 d["device_code"]), default=None)
            seats = attach_free(ride) if ride else 0
            group, taken, waits = [], {}, False

            def fetch_detour(d: dict, fstar: str = fstar) -> float:
                """The extra light years the ride flies to fetch `d` from its system before the pile."""
                if not ride:
                    return 0.0
                rs, ds = star_of(ride.get("location")), star_of(d.get("location"))
                return _dist(rs, ds, pos) + _dist(ds, fstar, pos) - _dist(rs, fstar, pos)

            def held_here(d: dict, fstar: str = fstar) -> dict[str, float]:
                # a return moves one pile: a hold loaded somewhere else doesn't empty it (live 2026-12-04: freighters
                # that had just deposited at a hub, still listed full, flew empty for hours "returning" far piles)
                if r["kind"] == "return" and star_of(d.get("location")) != fstar:
                    return {}
                return held(d)
            while need:
                left = sum(min(q, sum(spare[l].get(x, 0.0) for l in piles if star_of(l) == fstar)) for x, q in need.items())
                if left < 1:
                    break
                cands = [d for c, d in free.items() if c not in used and c != (ride or {}).get("device_code")
                         and (room(d) >= 1 or any(held_here(d).get(x, 0.0) >= 1 for x in need))
                         and (can_surge(d) or (star_of(d.get("location")) == fstar and fstar in commandable
                                               and (same or (ride and seats >= 1)))
                              or (ride and seats >= 1 and star_of(d.get("location")) != fstar))
                         and (star_of(d.get("location")) in commandable or c in hosts)
                         and (star_of(d.get("location")) == fstar or _dist(star_of(d.get("location")), fstar, pos) <= reach)
                         # a hauler the carrier must first fetch from another system doesn't hold up a ship that flies
                         # itself (live 2026-11-12: a loaded 500 freighter at ANCENON waited 4.5 h for an 80-unit hauler)
                         and not (not can_surge(d) and star_of(d.get("location")) != fstar
                                  and any(can_surge(g["dev"]) for g in group))
                         # nor one whose fetch is a long detour for the ride: more than the delivery itself (live
                         # 2026-12-18: a carrier at FALQUORYX flew 655 ly to ISOLITHOR for haulers to move 400 units
                         # 37 ly from URURUS back to FALQUORYX, ~45 h, while 11 freighters sat idle there)
                         and not (not can_surge(d) and star_of(d.get("location")) != fstar
                                  and fetch_detour(d) > max(_dist(fstar, dstar, pos), RELAY_HOP))]
                if not cands:
                    break
                # one already holding what's needed first (e.g. loaded on a trip that failed), then one big enough for
                # the pile (a hauler doesn't nibble at a 500-unit pile a freighter takes in one go: Joe 2026-11-20), then
                # nearest (by relay hop), then the smallest that takes the rest in one go, else the biggest
                def aboard(d: dict) -> float:
                    return sum(min(q, held_here(d).get(x, 0.0)) for x, q in need.items())

                def small(d: dict) -> bool:
                    return room(d) < SMALL_SHARE * left and aboard(d) < 1
                cargo = min(cands, key=lambda d: (-aboard(d), small(d),
                                                  round(_dist(star_of(d.get("location")), fstar, pos) / RELAY_HOP),
                                                  room(d) < left, room(d) if room(d) >= left else -room(d), d["device_code"]))
                code = cargo["device_code"]
                # a carrier already on this run (this pass, or a job still delivering for it) is back for the rest
                # sooner than a far one gets here: it shuttles (Joe 2026-11-22: not several freighters flying a huge
                # distance when one is already there). Urgent ones too: the shuttle is the quicker way.
                far = _dist(star_of(cargo.get("location")), fstar, pos)
                trip = _dist(fstar, dstar, pos)
                mates = [g["dev"] for g in group if can_surge(g["dev"])] + [d for d in r.get("_mates") or [] if can_surge(d)] + [
                    d for d in pool if d["device_code"] in (serving or {}).get(r["id"], ()) and can_surge(d)]
                # weighed by what the mates carry: an 80-unit tow back for the rest of 1,100 units takes many rounds
                # (live 2026-12-18: single-hauler tows kept idle freighters off MAINOONEE and OWMEE, 430 ly from NIO)
                def carries(m: dict) -> float:
                    own = cg.capacity_of(m, bpl, None) or 0.0
                    return own or sum(cg.capacity_of(x, bpl, None) or 0.0 for x in devices
                                      if x.get("attached_to_device_code") == m["device_code"])
                mate_cap = sum(carries(m) for m in {m["device_code"]: m for m in mates}.values())
                rounds = math.ceil(left / mate_cap) if mate_cap >= 1 else 0
                if (mates and rounds and can_surge(cargo) and aboard(cargo) < 1
                        and far > 2 * trip * max(1, rounds - 1) + RELAY_HOP):
                    if not any(u["req"] == r["id"] for u in unmet):
                        unmet.append({"req": r["id"], "why": f"{mates[0]['device_code']} comes back for the rest of "
                                                             f"{fstar} sooner than {code} gets there ({far:.0f} ly)"})
                    waits = shuttle = True
                    break
                if not group and small(cargo) and r.get("tier", 9) > 0:
                    # only small carriers are free: a big one busy elsewhere (on a job, in another lane, taken this
                    # pass) takes the pile later in one trip instead of a hauler taking a bite now
                    big = next((d for d in pool if d["device_code"] != code and can_surge(d)
                                and (d["device_code"] in busy or d["device_code"] in used
                                     or (d["device_code"] in every and d["device_code"] not in free))
                                and (cg.capacity_of(d, bpl, None) or 0) >= SMALL_SHARE * left
                                and _dist(star_of(d.get("location")), fstar, pos) <= reach), None)
                    if big:
                        if not any(u["req"] == r["id"] for u in unmet):
                            unmet.append({"req": r["id"], "why": f"waiting for a carrier big enough for {left:g} units at "
                                                                 f"{fstar} ({big['device_code']} is busy; {code} takes only "
                                                                 f"{room(cargo):g})"})
                        waits = True   # the reason is given: no "no cargo devices" below
                        break
                cap, legs, carry = room(cargo), [], {}
                for x, h in held_here(cargo).items():   # what it already carries counts first: nothing to pick up for that
                    q = math.floor(min(need.get(x, 0.0), h))
                    if q >= 1:
                        need[x] -= q
                        carry[x] = carry.get(x, 0) + q
                        taken[x] = taken.get(x, 0) + q
                need = {x: q for x, q in need.items() if q >= 1}
                # a ship that flies itself tops up at the batch's piles in nearby systems (riders stay in theirs)
                near_ = [l for l in piles if star_of(l) != fstar] if r.get("_piles") and can_surge(cargo) else []
                plenty_ = set(r.get("plenty") or ())
                for l in [l for l in piles if star_of(l) == fstar] + near_:
                    if cap < 1:
                        continue
                    take = {}
                    for x in sorted(need, key=lambda x: (x in plenty_, -need[x])):
                        q = math.floor(min(need[x], spare[l].get(x, 0.0), cap))
                        if q >= 1:
                            take[x] = q
                            cap -= q
                    if take:
                        legs.append({"pile": l, "take": take})
                        for x, q in take.items():
                            spare[l][x] -= q
                            need[x] -= q
                            carry[x] = carry.get(x, 0) + q
                            taken[x] = taken.get(x, 0) + q
                        need = {x: q for x, q in need.items() if q >= 1}
                rest_ = r.get("_rest")
                if rest_ and carry:   # scarce round: room left is filled with plentiful ones at the stops it makes anyway
                    for g_ in legs:
                        l = g_["pile"]
                        for x in sorted(rest_, key=lambda x: -rest_[x]):
                            q = math.floor(min(rest_[x], spare[l].get(x, 0.0), cap))
                            if q >= 1:
                                g_["take"][x] = g_["take"].get(x, 0) + q
                                cap -= q
                                spare[l][x] -= q
                                rest_[x] -= q
                                carry[x] = carry.get(x, 0) + q
                                taken[x] = taken.get(x, 0) + q
                    r["_rest"] = {x: q for x, q in rest_.items() if q >= 1}
                topup_ = r.get("topup")
                if topup_ and carry and cap >= 1:   # a paced print queue (_paced): room left takes what it will need later
                    for g_ in legs:
                        l = g_["pile"]
                        for x in sorted(topup_, key=lambda x: -topup_[x]):
                            q = math.floor(min(topup_[x], spare[l].get(x, 0.0), cap))
                            if q >= 1:
                                g_["take"][x] = g_["take"].get(x, 0) + q
                                cap -= q
                                spare[l][x] -= q
                                topup_[x] -= q
                                carry[x] = carry.get(x, 0) + q
                                taken[x] = taken.get(x, 0) + q
                    r["topup"] = {x: q for x, q in topup_.items() if q >= 1}
                if not carry:
                    break
                used.add(code)
                # haulers and drones ride; freighters fly themselves ("Cannot attach a large device", live 2026-10-12)
                rides_it = bool(ride) and seats >= 1 and not can_surge(cargo)
                if rides_it:
                    seats -= 1
                group.append({"code": code, "legs": legs, "carry": carry, "rides": rides_it, "dev": cargo, "room": room(cargo)})
            if not group:
                if not waits and not r.get("_piles"):   # no carrier for this system: try the next one
                    no_carrier.add(fstar)
                    no_carrier_why = no_carrier_why or no_cargo_why(first, fstar, dest, same)
                    continue
                if not assigned and not waits:
                    unmet.append({"req": r["id"], "why": no_cargo_why(first, fstar, dest, same)})
                break
            if ride and not any(g["rides"] for g in group):
                ride = None
            hold = sum(g["room"] for g in group)
            far = _dist(fstar, dstar, pos) > LONG_HAUL_LY
            if r["kind"] == "print" and not same and need and hold and sum(taken.values()) < MIN_LOAD * hold \
                    and (far or not r.get("waiting") or dest in sent_to
                         or any(q >= 1 for q in (incoming.get(dest) or {}).values())):
                # a part load for a print queue: more was wanted but this is all that can be spared now — wait and load
                # more on a later pass instead of sending a near-empty hold (a long haul even when a print waits)
                for g in group:
                    used.discard(g["code"])
                    for g2 in g["legs"]:
                        for x, q in g2["take"].items():
                            spare[g2["pile"]][x] += q
                for x, q in taken.items():
                    need[x] = need.get(x, 0.0) + q
                unmet.append({"req": r["id"], "why": f"waiting for a fuller load: {sum(taken.values()):g} of {hold:g} units can be "
                                                     f"spared from {fstar} now (a trip leaves once it's {MIN_LOAD:.0%} full)"})
                break
            stops = sorted({g2["pile"] for g in group for g2 in g["legs"]} | {g["dev"].get("location") for g in group if not g["legs"]}) + [dest]
            locs = [g["dev"].get("location") for g in group] + [(ride or {}).get("location")]
            outside = [x for x in stops + locs if x and star_of(x) not in commandable]
            esc = None
            members = [g["code"] for g in group] + ([ride["device_code"]] if ride else [])
            if outside and not any(c in hosts for c in members):
                esc = escort_for(stops, set(members))
                if not esc:
                    for g in group:   # undo: nothing goes unaccompanied
                        used.discard(g["code"])
                        for g2 in g["legs"]:
                            for x, q in g2["take"].items():
                                spare[g2["pile"]][x] += q
                    for x, q in taken.items():
                        need[x] = need.get(x, 0.0) + q
                    unmet.append({"req": r["id"], "why": f"{', '.join(sorted({star_of(x) for x in outside}))} is outside an active "
                                                         "relay network: it needs a logistics device hosting a replicant alongside (none free)"})
                    break
                used.add(esc["device_code"])
            if ride:
                used.add(ride["device_code"])
            assigned = True
            done = not need
            host = next((by_c for by_c in [esc, ride] + [g["dev"] for g in group] if by_c and by_c["device_code"] in hosts), None)
            rep = ready_replicant(r, host, None) if done and r["kind"] in ("contract", "trade") and not r.get("devices_short") else None
            back = wait_point(ride or group[0]["dev"], dstar) if dstar not in commandable else None
            # what the deal pays out: the convoy loads it there and then and takes it to the nearest gather point
            rewards = {x: q for x, q in (r.get("rewards") or {}).items() if q >= 1} if rep else {}
            # devices it pays out are picked up too (owner 2026-11-03: the crystal synthesis lab bought at DELTA-OBJ-2
            # was left there): taken to the same gather point by carriers with room (KV_PICKUPS, the loadout pass)
            rdev = (r.get("reward_devices") or {}) if rep else {}
            home = None
            near_g = [g_ for g_ in gather if _dist(dstar, g_, pos) <= reach]   # never a hub beyond the sector range
            if (rewards or rdev) and near_g:
                gstar = min(near_g, key=lambda g_: (_dist(dstar, g_, pos), g_))
                home = gather[gstar] if gather[gstar] != dest else None
            elif rdev and back:
                home = back
            runs.append({"req": r["id"], "kind": r["kind"],
                         "cargos": [{k: g[k] for k in ("code", "legs", "carry", "rides", "room")} for g in group],
                         "ride": ride and ride["device_code"], "escort": esc and esc["device_code"], "to": dest,
                         "carry": taken, "fulfil": _deal(r) if rep else None, "also": (r.get("also") or []) if rep else [],
                         "replicant": rep, "back": back,
                         "label": (f"{'consolidate' if r['id'].startswith('consolidate:') else 'return'} {len(stops) - 1} "
                                   f"{'/'.join(sorted({star_of(x) for x in stops[:-1]}))} stockpiles "
                                   f"{'at ' + dest if r['id'].startswith('consolidate:') else 'to ' + dstar}"
                                   if r.get("_piles") and len(stops) > 2 else r["label"]),
                         "escort_pickup": any(star_of(x) not in commandable for x in stops[:-1]),
                         "rewards": rewards if home else {}, "home": home,
                         "reward_devices": rdev})
            if r["kind"] == "print":
                sent_to.add(dest)
            r.setdefault("_mates", []).extend(g["dev"] for g in group)
            if shuttle:
                break
        r["_left"], r["_assigned"] = need, assigned
    # rescues: your devices out of command range (beyond an active relay network, no replicant with them), last tier.
    # A device that can surge home is reached by a replicant (in its system, or anywhere its own dark relay network
    # covers, nearest first) and commanded home; one that can't is picked up by a carrier, with a replicant along.
    from . import fleets as fl
    from .ami_schedule import in_transit
    from .gameevents import at_place
    from .loadouts import at_tag, for_contract, pinned_at, placed
    fleet_home = {fl.fleet_tag(f["id"]): f.get("home") for f in fleets or [] if f.get("id")}
    rescue_reqs = []
    paused_tags = {fl.fleet_tag(f): e for f, e in ((rescue_pause or {}).get("fleets") or {}).items()}
    for d in devices:
        code, loc = d.get("device_code"), d.get("location")
        tag = next((t for t in d.get("tags") or [] if t.startswith("fleet:")), None)
        if (not loc or code in hosts or code in busy or code in used or placed(d) or (d.get("device_type") or "") in KEPT_OUT
                or at_tag(loc) in (d.get("tags") or [])    # stocked there on purpose (an at: tag for where it is)
                or (pinned_at(d) and at_place(d, pinned_at(d)))   # the same, out of range: the game names only the star
                or d.get("stowed_in_device_code") or d.get("attached_to_device_code") or tag in away_fleets
                or any(t.startswith("boot:") for t in d.get("tags") or [])   # a bootstrap's own: out there on purpose
                or str(d.get("status") or "").lower().startswith(MOVING)):
            continue
        out_of_range = d.get("in_control_range") is False or (d.get("in_control_range") is None and star_of(loc) not in commandable)
        if not out_of_range:
            continue
        # reserved devices (a contract's, or tagged to: another system) are left to their delivery for a day; still
        # stranded after that, they're rescued like the rest (Joe 2026-11-20: trade-post surge plates and a cargo vessel
        # stranded with relays in tow since 11-17 were never rescued)
        reserved = for_contract(d) or in_transit(d)
        rid = f"rescue:{code}"
        since = (rescue_since or {}).get(rid) or now_iso()
        req = {"id": rid, "kind": "rescue", "to": loc, "need": {}, "tier": 5, "base_tier": 5, "device": code,
               "since": since,
               "label": f"rescue {code} ({(d.get('device_type') or '').replace('_', ' ')}) stranded at {loc}"}
        try:
            waited = (datetime.now(timezone.utc) - datetime.fromisoformat(since)).total_seconds()
        except (TypeError, ValueError):
            waited = 0
        if waited < RESCUE_GRACE_MIN * 60:
            # just arrived: the device list still holds its in-flight comms flag (live 2026-12-18: freighter 7679496E
            # unloaded at NIO at 14:04:10, was "rescued" at 14:05:32 and flew home empty for 2.7 h)
            req["settling"] = True
        if waited > RESCUE_URGENT_H * 3600:
            req["tier"] = 0   # waited a day behind everything else (Joe 2026-11-20): it goes first, any carrier
            req["urgent"] = "stranded over a day"
        elif reserved:
            req["reserved"] = True   # listed (its wait counts), not run yet
        if rid in ((prefs or {}).get("bump") or {}):
            req["tier"] = int(prefs["bump"][rid])
        req["skipped"] = rid in set((prefs or {}).get("skip") or []) or bool(req.get("reserved"))
        pause = (rescue_pause or {}).get("all") or paused_tags.get(tag or "")
        if pause:
            req["skipped"] = True
            req["paused"] = "all rescues" if (rescue_pause or {}).get("all") else "its fleet"
            req["paused_until"] = pause.get("until")
        rescue_reqs.append((req, d, fleet_home.get(tag)))
    reqs.extend(r for r, _, _ in rescue_reqs)
    together: dict[str, str] = {}   # a device picked up by another rescue's carrier this pass → that rescue's device

    def self_flyer(d: dict) -> bool:
        return can_surge(d) and "travel" in (d.get("available_commands") or ["travel"])

    def rescue(r: dict, d: dict, home: str | None) -> None:
        if r["skipped"]:
            return
        if r.get("settling"):
            unmet.append({"req": r["id"], "why": f"out of range for under {RESCUE_GRACE_MIN} min: waiting for the next "
                                                 "device list before a rescue"})
            return
        code, loc, star = d["device_code"], d["location"], star_of(d["location"])
        if code in used:   # taken as a carrier this pass, or picked up with another
            if code in together and not any(u["req"] == r["id"] for u in unmet):
                unmet.append({"req": r["id"], "why": f"picked up together with {together[code]}"})
            return
        fleet_home = home
        if not (home and home in commandable):   # fleetless (or its home is dark): the nearest covered printing hub,
            # else the nearest covered home system (Joe 2026-11-22: a conduit stranded at SOL went to Miner_9's belt at
            # ALPHARDAN, 0.3 ly nearer than the SOLARES hub, where nothing uses it)
            hubs = [f["home"] for f in fleets or [] if f.get("home") in commandable and f.get("materials") == "self"]
            homes = hubs or [f["home"] for f in fleets or [] if f.get("home") in commandable and f.get("station")]
            home = min(homes, key=lambda h: (_dist(star, h, pos), h), default=None)
        home_loc = drop(home) if home else wait_point({"_fleet": {}}, star)
        if not home_loc:
            unmet.append({"req": r["id"], "why": "no system inside an active relay network to bring it to"})
            return
        if home_loc == loc:
            # already where a rescue would bring it (live 2026-12-18: a heaven vessel flew 2 h to pick up vector charge
            # 63EE2F00 at XANDUNYR-3-L4 and bring it to XANDUNYR-3-L4): it waits for comms to come back there
            unmet.append({"req": r["id"], "why": f"already at {loc}, where a rescue would bring it; waiting for a "
                                                 "replicant or relay to reach it"})
            return
        if self_flyer(d):
            # a replicant where it can command it: its own system, or any system its dark network covers
            spots = sorted({star} | next((n for n in dark_nets or [] if star in n), set()))
            best = None
            for c, e in free.items():
                if c in used or c not in hosts or not can_surge(e):
                    continue
                here = star_of(e.get("location"))
                for sp in spots:
                    dd = _dist(here, sp, pos)
                    if dd <= reach and (best is None or dd < best[0]):
                        best = (dd, e, sp)
            if not best:
                unmet.append({"req": r["id"], "why": no_escort_why(star)})
                return
            _, esc, sp = best
            point = loc if sp == star else drop(sp)
            back = wait_point(esc, sp) if star_of(point) not in commandable else None
            hours = _trip_hours([(star_of(esc.get("location")), sp), (sp, star_of(home_loc)), (sp, star_of(back) if back else sp)], pos)
            if _needs_ok(r, hours, prefs, unmet):
                return
            used.add(esc["device_code"])
            runs.append({"req": r["id"], "kind": "rescue", "cargos": [], "ride": None, "escort": esc["device_code"],
                         "rescued": code, "mode": "self", "point": point, "to": home_loc, "carry": {},
                         "back": back, "label": r["label"]})
            return
        # it can't fly home: a carrier picks it up (stowed or attached; large devices are compacted first). Owner
        # 2026-10-28: the seats every device stranded in this system (for the same home) needs decide the carrier: the
        # smallest that seats them all (no big carrier for one device), else the one that seats the most and the rest get
        # another; seats left over pick up rescues in nearby systems on the way.
        others = [(r2, d2) for r2, d2, h2 in rescue_reqs if r2 is not r and not r2["skipped"] and h2 == fleet_home
                  and d2["device_code"] not in used and not self_flyer(d2)]
        group = [(r2, d2) for r2, d2 in others if star_of(d2["location"]) == star]
        near = sorted(((r2, d2) for r2, d2 in others if star_of(d2["location"]) != star
                       and _dist(star_of(d2["location"]), star, pos) <= RESCUE_NEAR_LY),
                      key=lambda x: (_dist(star_of(x[1]["location"]), star, pos), x[1]["device_code"]))
        cands = []
        for c, e in free.items():
            if c in used or not can_surge(e) or not (star_of(e.get("location")) == star or _dist(star_of(e.get("location")), star, pos) <= reach):
                continue
            if star_of(e.get("location")) not in commandable and c not in hosts:
                continue
            seats_left = dict(fl.seats(e, devices))
            mode = fl.take_seat(seats_left, d)
            if mode:
                more = [(r2, d2, m2) for r2, d2 in group if (m2 := fl.take_seat(seats_left, d2))]
                full = len(more) == len(group)
                fit = seats_left["hold"] + seats_left["attach"] if full else -len(more)   # fewest seats to spare / most aboard
                cands.append(((not full, fit, c not in hosts, _dist(star_of(e.get("location")), star, pos), c), e, mode, more,
                              seats_left))
        if not cands:
            hold_only = "" if fl.attachable(d) else " in its hold (the game won't attach a large device)"
            unmet.append({"req": r["id"], "why": f"no free logistics carrier with a free seat{hold_only} {_within(reach, star)}"})
            return
        cands.sort(key=lambda x: x[0])   # then one hosting a replicant (no escort), nearest
        (*_, c), carrier, mode, more, seats_left = cands[0]
        more += [(r2, d2, m2) for r2, d2 in near if (m2 := fl.take_seat(seats_left, d2))]
        if _needs_ok(r, _trip_hours([(star_of(carrier.get("location")), star), (star, star_of(home_loc))], pos), prefs, unmet):
            return
        esc = None
        if c not in hosts:
            esc = escort_for([loc, home_loc], {c})
            if not esc:
                unmet.append({"req": r["id"], "why": f"{star} is outside an active relay network: the pick-up needs a logistics "
                                                     "device hosting a replicant alongside (none free)"})
                return
            used.add(esc["device_code"])
        used.add(c)
        for r2, d2, _ in more:
            used.add(d2["device_code"])
            together[d2["device_code"]] = code
        runs.append({"req": r["id"], "kind": "rescue", "cargos": [], "ride": c, "escort": esc and esc["device_code"],
                     "rescued": code, "mode": mode, "point": loc, "to": home_loc, "carry": {}, "back": None, "label": r["label"],
                     "more": [{"code": d2["device_code"], "mode": m2, "req": r2["id"]} for r2, d2, m2 in more]})

    # shop listings you asked for: a replicant to the shop's system, lowest priority (owner, 2026-10-20)
    listing_tasks = []
    for li in listings or []:
        rid = f"listing:{li['controller']}"
        req = {"id": rid, "kind": "listing", "to": li["location"], "need": {}, "tier": 6, "base_tier": 6,
               "controller": li["controller"], "label": li["label"]}
        if rid in ((prefs or {}).get("bump") or {}):
            req["tier"] = int(prefs["bump"][rid])
        req["skipped"] = rid in set((prefs or {}).get("skip") or [])
        reqs.append(req)
        listing_tasks.append((req, li))

    def shop(req: dict, li: dict) -> None:
        rid = req["id"]
        star = star_of(li["location"])
        best = None
        for c, e in free.items():
            if c in used or c not in hosts or not can_surge(e):
                continue
            dd = _dist(star_of(e.get("location")), star, pos)
            if dd <= reach and (best is None or (dd, c) < best[:2]):
                best = (dd, c, e)
        if not best:
            unmet.append({"req": rid, "why": f"no free logistics device hosting a replicant {_within(reach, star)}"})
            return
        used.add(best[1])
        runs.append({"req": rid, "kind": "listing", "cargos": [], "escort": best[1], "point": li["location"],
                     "to": li["location"], "carry": {}, "controller": li["controller"], "label": li["label"]})

    repair_tasks = repair_runs(reqs=reqs, runs=runs, unmet=unmet, used=used, free=free, pool=pool, devices=devices, pos=pos,
                               commandable=commandable, hosts=hosts, reach=reach, prefs=prefs, threshold=repair_threshold,
                               incoming=repair_to or {}, evacuate=evacuate or {}, targets=repair_stars,
                               broken=set(broken or ()), fleets=fleets)

    # Task categories (owner 2026-10-23): every free carrier is given one category (LANES) that has work, and keeps it
    # pass after pass until that category runs dry; a category with work and no carrier takes one from the biggest.
    # First evacuations (priority 0) with every free carrier, then each category with its own carriers, then whatever
    # is left over with every carrier still free (categories in turn, stockpile returns last).
    # Device moves (owner 2026-11-13): the batches of devices the loadout planner wants carried are requests in this
    # same list, so one assignment gives every carrier its work — before, the loadout pass picked carriers on its own
    # every 15 minutes, after this pass had taken the free ones, and two extra passes patched the urgent cases.
    # Urgent batches (components a factory waits for, devices paying a Sol trade) go right after evacuations.
    batches, carry = moves or ([], None)
    pool_codes = {d["device_code"] for d in pool}
    move_tasks: list[tuple[dict, dict]] = []
    for b in batches:
        here, dest, owner, fam_ = b["key"]
        rid = f"devices:{here}>{dest}" + "".join(f":{x}" for x in (owner, fam_) if x)
        what = ", ".join(f"{n} {str(t).replace('_', ' ')}" for t, n in sorted(b["types"].items()))
        req = {"id": rid, "kind": "devices", "from": here, "to": dest, "need": {}, "tier": 0 if b["urgent"] else 1,
               "devices": list(b["codes"]), "label": f"move {what}: {here} → {dest}" if here != dest else f"move {what} within {here}"}
        req["base_tier"] = req["tier"]
        if b["urgent"]:
            req["urgent"] = "awaited devices"
        if b.get("job"):   # devices a running station job needs: the station jobs category
            req["station"] = True
        if rid in ((prefs or {}).get("bump") or {}):
            req["tier"] = int(prefs["bump"][rid])
        req["skipped"] = rid in set((prefs or {}).get("skip") or [])
        if req["skipped"]:
            b["why"] = [{"star": dest, "type": ", ".join(sorted(b["types"])), "n": len(b["left"]),
                         "why": f"waits in {here}: skipped on Fleets › Logistics"}]
        reqs.append(req)
        move_tasks.append((req, b))

    def move(r: dict, b: dict) -> None:
        in_runs = {c for run in runs for c in run_devices(run)}
        b["left"] = [x for x in b["left"] if x not in in_runs and x not in used]   # a run of this pass has it

        def allow(c: dict) -> bool:
            code = c["device_code"]
            return (code not in used and code not in in_runs
                    and (code not in pool_codes or code in free or code in device_escorts))
        n0 = len(b["deliveries"])
        carry(b, allow)
        for dl in b["deliveries"][n0:]:
            used.add(dl["carrier"])
            used.update(dl["devices"])
        r["sent"] = sum(len(dl["devices"]) for dl in b["deliveries"])
        r["carriers"] = [dl["carrier"] for dl in b["deliveries"]]
        if b["left"]:
            unmet.append({"req": r["id"], "why": (b["why"][-1]["why"] if b["why"] else "waits for a carrier")})

    tasks = [(r, lambda r=r: deliver(r)) for r in reqs if r["kind"] in ("print", "contract", "trade", "return", "upkeep", "job")]
    tasks += [(r, lambda r=r, b=b: move(r, b)) for r, b in move_tasks]
    tasks += [(r, lambda r=r, d=d, h=h: rescue(r, d, h)) for r, d, h in sorted(rescue_reqs, key=lambda x: (x[0]["tier"], x[0]["id"]))]
    tasks += [(r, lambda r=r, li=li: shop(r, li)) for r, li in listing_tasks]
    tasks += repair_tasks
    for r in reqs:
        r["category"] = category(r)
    tasks = sorted(((r, fn) for r, fn in tasks if not r["skipped"]),
                   key=lambda t: (t[0]["tier"], 0 if t[0]["tier"] else (0 if t[0]["id"].startswith("evacuate:") else
                                                                       1 if t[0]["kind"] == "devices" else 2)))
    every = dict(free)
    prev = lanes or {}
    pending = {r["category"] for r, _ in tasks} & set(LANES)

    def fits(d: dict, cat: str) -> bool:
        c, s = d["device_code"], fl.seats(d, devices)
        if cat == "stations":   # resources, devices or the replicant that completes the job
            return room(d) >= 1 or c in hosts or can_surge(d)
        if cat in ("prints", "deals", "upkeep"):   # cargo, a ride for haulers, or an escort
            return room(d) >= 1 or bool(held(d)) or c in hosts or (can_surge(d) and s["attach"] > 0)
        if cat == "shop":
            return can_surge(d) and c in hosts
        return can_surge(d) and (s["hold"] + s["attach"] > 0 or (cat == "rescues" and c in hosts))
    count: dict[str, int] = defaultdict(int)
    for d in pool:   # carriers on a job still belong to their category
        if d["device_code"] not in every and prev.get(d["device_code"]) in pending:
            count[prev[d["device_code"]]] += 1
    lane: dict[str, str] = {}
    open_ = sorted(c for c in every if c not in used)
    # the station jobs carriers (Joe 2026-11-24) work station jobs while there are any, other categories after
    dedicated = {c for c in open_ if c in station_carriers} if "stations" in pending else set()
    for c in sorted(dedicated):
        lane[c] = "stations"
        count["stations"] += 1
    for c in open_:
        if c in lane:
            continue
        if prev.get(c) in pending and fits(every[c], prev[c]) and (prev[c] != "stations" or c in station_carriers):
            lane[c] = prev[c]
            count[lane[c]] += 1
    for c in open_:
        opts = [k for k in LANES if k in pending and fits(every[c], k) and (k != "stations" or not station_carriers)]
        if c not in lane and opts:
            lane[c] = min(opts, key=lambda k: (count[k], LANES.index(k)))
            count[lane[c]] += 1
    for k in LANES:   # a category with work and no carrier at all takes one from the biggest
        donors = [c for c in lane if k in pending and not count[k] and count[lane[c]] > 1 and fits(every[c], k)
                  and c not in dedicated]
        if donors:
            c = min(donors, key=lambda c: (-count[lane[c]], c))
            count[lane[c]] -= 1
            lane[c] = k
            count[k] += 1

    def view(cat: str | None) -> None:   # the carriers a category may take: `free` is what every helper looks at
        free.clear()
        free.update({c: d for c, d in every.items() if cat is None or lane.get(c) == cat})
    tried: set[str] = set()

    def attempt(r: dict, fn: Any) -> None:
        unmet[:] = [u for u in unmet if u["req"] != r["id"]]   # a second try replaces the first one's reasons
        tried.add(r["id"])
        fn()
        give_back()
    free.clear()   # evacuations and the other urgent requests: every free carrier but the station jobs' own
    free.update({c: d for c, d in every.items() if c not in dedicated})
    for r, fn in tasks:
        if r["category"] == "urgent":
            attempt(r, fn)
    cats = sorted({r["category"] for r, _ in tasks} - {"urgent"},
                  key=lambda k: (k == "returns", k == "reserves", min(r["tier"] for r, _ in tasks if r["category"] == k),
                                 (LANES + ("reserves", "returns")).index(k)))
    for k in cats:
        if k in LANES:
            view(k)
            for r, fn in tasks:
                if r["category"] == k:
                    attempt(r, fn)
        if k == "stations":   # a job has a deadline: what its own carriers can't take, any free carrier does (as before)
            view(None)
            for r, fn in tasks:
                if r["category"] == k and (r.get("_rest") or any(u["req"] == r["id"] for u in unmet)):
                    attempt(r, fn)
    view(None)
    for k in cats:
        # stockpile returns in two rounds: scarce resources from every pile first, then the plentiful ones
        for phase["scarce"] in ((True, False) if k == "returns" else (False,)):
            for r, fn in tasks:
                if r["category"] == k and (r["id"] not in tried or r.get("_rest")
                                           or any(u["req"] == r["id"] for u in unmet)):
                    attempt(r, fn)
    by_id = {r["id"]: r for r in reqs}
    worked = {c: prev[c] for c in prev if c in {d["device_code"] for d in pool} and c not in every}   # still on a job
    worked.update(lane)
    for run in runs:   # a carrier that took another category's request in the leftover round works that one now
        k = (by_id.get(run.get("req")) or {}).get("category")
        if k in LANES:
            for c in run_devices(run):
                if c in every and c not in (run.get("rescued"), run.get("repairer")):
                    worked[c] = k
    for r, b in move_tasks:   # and one that carried devices works device moves
        for dl in b["deliveries"]:
            if dl["carrier"] in every and r.get("category") in LANES:
                worked[dl["carrier"]] = r["category"]
    for r in reqs:
        for k_ in ("_left", "_assigned", "_with", "_piles", "_rest", "_mates"):
            r.pop(k_, None)

    # logistics devices hosting a replicant idle outside the network come back to wait in it (the rest can't be commanded there)
    for c, d in free.items():
        if c in used or star_of(d.get("location")) in commandable or c not in hosts or not can_surge(d):
            continue
        w = wait_point(d, star_of(d.get("location")))
        if w:
            runs.append({"req": None, "kind": "reposition", "cargos": [], "escort": c, "legs": [], "to": w, "carry": {},
                         "fulfil": None, "replicant": None, "back": None, "label": f"{c} back to wait in the relay network"})
    # idle logistics carriers dump what doesn't belong to their work at the nearest receiving point (owner 2026-10-20):
    # leftover cargo is deposited, and devices aboard that aren't theirs are let off
    from . import fleets as fl
    receive = {**gather, **{star_of(d.get("location")): drop(star_of(d.get("location"))) for d in devices
                            if d.get("device_type") == "system_hub" and d.get("location")
                            and str(d.get("status") or "").startswith("relaying")}}
    docks = sorted(s for s in receive if s in commandable and receive[s])
    own = {d["device_code"] for d in pool}
    # cargo devices left hanging on an idle logistics carrier (a run that broke off after the attach) are let off, so
    # they count as free again (live 2026-11-08 to 11-11: nine of ten haulers sat attached to plates for days, 412
    # units still aboard, and no run ever took them). Away from the printing hubs the carrier's own trip back to
    # one brings them along first.
    from .loadouts import GATHER
    hub_stars = {s for s in gather if s in commandable and gather[s]}
    for c, d in sorted(free.items()):
        here = star_of(d.get("location"))
        if c in used or here not in commandable or (hub_stars and here not in hub_stars and can_surge(d)
                                                    and not fl.stationed(d.get("_fleet") or {})):
            continue
        hanging = [{"code": x["device_code"], "mode": "attach" if x.get("attached_to_device_code") == c else "stow"}
                   for x in pool if c in (x.get("attached_to_device_code"), x.get("stowed_in_device_code"))
                   and x["device_code"] not in busy
                   # 1.606.1: repair devices too (live 2026-12-17: 15 logistics service bots towed for days on unrelated
                   # runs while 26 repair patrols waited on "no spare logistics repair device")
                   and ((cg.capacity_of(x, bpl, None) or 0) > 0 or repairs(x))
                   and not holds_replicant(x, devices)
                   and not any(t == GATHER or str(t).startswith(("to:", "at:")) for t in x.get("tags") or [])]
        if hanging:
            used.add(c)
            runs.append({"req": None, "kind": "dump", "cargos": [], "escort": c, "legs": [], "to": d["location"],
                         "carry": {}, "dump": hanging, "fulfil": None, "replicant": None, "back": None,
                         "label": f"{c} lets its cargo and repair devices off to work"})
    tag_of = {e.get("device_code"): next((t for t in e.get("tags") or [] if str(t).startswith("fleet:")), None)
              for e in devices}
    for c, d in sorted(free.items()):
        here = star_of(d.get("location"))
        if c in used or here not in commandable:
            continue
        cargo = {r: q for r, q in as_amounts(d.get("cargo")).items() if q > 0}
        extra = stray_aboard(d, devices, own, busy)
        # another fleet's members aboard go to their fleet's home, never to a drop-off point (owner 2026-10-21); one
        # home per trip, the nearest (a tag of a fleet that's gone counts as none); members of a fleet away on a mission or with a dark home stay aboard for now
        homes: dict[str, list[dict]] = {}
        for x in [x for x in extra if fleet_home.get(tag_of.get(x["code"]) or "")]:
            extra.remove(x)
            tag = tag_of[x["code"]]
            h = fleet_home.get(tag)
            if h and h in commandable and tag not in away_fleets:
                homes.setdefault(h, []).append(x)
        if homes:
            h = min(homes, key=lambda h: (_dist(here, h, pos), h))
            used.add(c)
            runs.append({"req": None, "kind": "dump", "cargos": [], "escort": c, "legs": [], "to": drop(h),
                         "carry": cargo if h in receive else {}, "dump": homes[h], "fulfil": None, "replicant": None,
                         "back": None, "label": f"{c} brings {', '.join(x['code'] for x in homes[h])} home to {h}"})
            continue
        if (not cargo and not extra) or not docks:
            continue
        to_star = min(docks, key=lambda h: (_dist(here, h, pos), h))
        if to_star != here and not can_surge(d):
            continue   # a hauler can't fly there: the tow to the printing hub (below) brings it and its cargo
        used.add(c)
        runs.append({"req": None, "kind": "dump", "cargos": [], "escort": c, "legs": [], "to": receive[to_star],
                     "carry": cargo, "dump": extra, "fulfil": None, "replicant": None, "back": None,
                     "label": f"{c} drops off what isn't its work at {to_star}"})
    # the way back (owner 2026-10-28: "a lower priority run would be better than a wasted trip"): a delivery's ships
    # would fly home empty, so they load a stray pile near the drop-off and bring it to the nearest printing hub
    backhaul(runs, spare, gather, reqs, pool, commandable, pos, bpl)
    fill_holds(runs, spare, {r["id"]: r["topup"] for r in reqs if "topup" in r})
    # the rest of the idle logistics devices gather at the nearest printing hub (a fleet that takes materials in, inside
    # the network; owner's request 2026-10-17): those that can surge fly there, the others are towed by a free carrier
    hubs = sorted(s for s in gather if s in commandable and gather[s])
    for c, d in sorted(free.items()):
        here = star_of(d.get("location"))
        if not hubs or c in used or here not in commandable or here in gather or fl.stationed(d.get("_fleet") or {}):
            continue   # a stationed logistics fleet is kept at its own home by the loadout pass: it stays there
        to_star = min(hubs, key=lambda h: (_dist(here, h, pos), h))
        to = gather[to_star]
        label = f"{c} idle: gathers at the printing hub in {to_star}"
        if can_surge(d) and "travel" in (d.get("available_commands") or ["travel"]):
            used.add(c)
            runs.append({"req": None, "kind": "reposition", "cargos": [], "escort": c, "legs": [], "to": to, "carry": {},
                         "fulfil": None, "replicant": None, "back": None, "label": label})
            continue
        cands = []
        for k, e in free.items():
            there = star_of(e.get("location"))
            if k == c or k in used or not can_surge(e) or there not in commandable \
                    or not (there == here or _dist(there, here, pos) <= reach):
                continue
            mode = fl.take_seat(dict(fl.seats(e, devices)), d)
            if mode:
                cands.append((there != here, _dist(there, here, pos), k, mode))
        if not cands:
            continue   # nothing free to tow it: it waits where it is
        _, _, k, mode = min(cands)
        used |= {c, k}
        runs.append({"req": None, "kind": "rescue", "cargos": [], "ride": k, "escort": None, "rescued": c, "mode": mode,
                     "point": d["location"], "to": to, "carry": {}, "back": None, "label": label})
    for run in runs:
        run["direct"] = {c: direct[c] for c in run_devices(run) if c in direct}
    return {"requests": reqs, "runs": runs, "unmet": unmet, "reserve": reserve, "far": far,
            "fleet_devices": [{"code": d["device_code"], "type": d.get("device_type"), "fleet": d["_fleet"].get("name"),
                       "location": d.get("location"), "status": d.get("status"), "free": d["device_code"] in free,
                       "replicant": hosts.get(d["device_code"]), "covered": star_of(d.get("location")) in commandable,
                       "lane": worked.get(d["device_code"])}
                      for d in pool], "lanes": worked}


def fill_holds(runs: list[dict], spare: dict[str, dict[str, float]], caps: dict[str, dict] | None = None) -> None:
    """A print delivery from another system leaves with full holds (owner 2026-11-11; live 2026-11-10: five freighters
    flew SOLARES → FALQUORYX within 90 minutes with 120, 137, 240, 360 and 500 conductive, each pass sending only
    what the queue had grown by): each ship loads more of the resources it was sent for at the stockpiles it visits
    anyway, shared out like its load. Only from `spare` after every request of this pass has taken its part: what a
    home system keeps for its own prints, what another request asked for and what ships already under way are going
    to load is never touched. The extra counts in the run's `carry`, so it is known to be on its way. `caps`: a paced print
    queue's (_paced) still unclaimed rest per request id: its ships fill up only that far, so a queue the account can't
    pay for doesn't pile up the plentiful inputs (live 2026-12-26 NIO)."""
    caps = caps or {}
    for run in runs:
        if run.get("kind") != "print" or run.get("ami"):
            continue
        cap_ = caps.get(run.get("req"))
        dstar = star_of(run.get("to"))
        for c in run.get("cargos") or []:
            legs = [g for g in c.get("legs") or [] if star_of(g["pile"]) != dstar]
            left = math.floor(float(c.get("room") or 0) - sum(q for g in c.get("legs") or [] for q in g["take"].values()))
            if not legs or left < 1:
                continue
            total = sum(q for g in legs for q in g["take"].values())
            for share in (True, False):   # first in proportion to the load, then whatever room is left
                for g in legs:
                    for x, q0 in sorted(g["take"].items(), key=lambda kv: (-kv[1], kv[0])):
                        if left < 1 or not total:
                            break
                        cap = math.floor(left * q0 / total) if share else left
                        if cap_ is not None:
                            cap = min(cap, cap_.get(x, 0.0))
                        q = math.floor(min(cap, spare.get(g["pile"], {}).get(x, 0.0)))
                        if q >= 1:
                            if cap_ is not None:
                                cap_[x] = cap_.get(x, 0.0) - q
                            spare[g["pile"]][x] -= q
                            g["take"][x] += q
                            g["extra"] = g.get("extra", 0) + q
                            c["carry"][x] = c["carry"].get(x, 0) + q
                            run["carry"][x] = run["carry"].get(x, 0) + q
                            run["filled"] = run.get("filled", 0) + q
                            left -= q
                total = sum(q for g in legs for q in g["take"].values())


BACKHAUL_KINDS = ("print", "contract", "trade", "upkeep", "job")


def backhaul(runs: list[dict], spare: dict[str, dict[str, float]], gather: dict[str, str], reqs: list[dict],
             pool: list[dict], commandable: set[str], pos: dict[str, Any], bpl: list[dict]) -> None:
    """Sets run["backhaul"] = {"pile", "to", "takes": {code: {resource: qty}}} on delivery runs (ships flying
    themselves, no ride) that end outside a printing hub's system: after the drop-off they fly to a stray stockpile
    (not where any request or run of this pass delivers, not in a hub system, at least MIN_RETURN,
    in the drop-off's system or within a relay hop of it, no farther from the hub than the drop-off is plus a hop),
    load what they hold, and deposit it at the hub. What the hub's prints lack goes first, then the biggest amounts.
    Takes from `spare`, so the stockpile returns of this pass don't fetch it too."""
    from . import cargo as cg
    by = {d["device_code"]: d for d in pool}
    hubs = sorted(h for h in gather if h in commandable and gather[h])
    if not hubs:
        return
    lacks: dict[str, dict[str, float]] = defaultdict(dict)
    for r in reqs:
        if r["kind"] == "print" and r.get("to"):
            for x, q in (r.get("need") or {}).items():
                lacks[star_of(r["to"])][x] = lacks[star_of(r["to"])].get(x, 0.0) + q
    # a pile some request delivers to is no stray (live 2026-10-28: F10B1A2F dropped 200 silicates at RILXORAE-3 for
    # Dyson Swarm Seed and took the 500 conductive an earlier trip had left there back to FALQUORYX, again and again)
    kept = {r["to"] for r in reqs if r.get("to") and r["kind"] != "return"} | {r["to"] for r in runs if r.get("to")}
    # what each hub's prints still lack, by the spot that asks: a carrier that brought a load from one hub to another
    # takes back what the first one lacks and the second can spare (Joe 2026-12-28: freighters hauled ISOLITHOR's
    # conductive to FALQUORYX and NIO and flew back empty while ISOLITHOR's prints waited for NIO's rares)
    hub_lacks: dict[str, list[tuple[str, dict[str, float]]]] = defaultdict(list)
    for r in reqs:
        if r["kind"] == "print" and r.get("to") and not r.get("skipped") and star_of(r["to"]) in gather:
            hub_lacks[star_of(r["to"])].append((r["to"], {x: float(q) for x, q in (r.get("need") or {}).items() if q >= 1}))
    for run in runs:
        cargos = [c for c in run.get("cargos") or [] if not c.get("rides")]
        dstar = star_of(run.get("to"))
        if (run.get("kind") not in BACKHAUL_KINDS or run.get("ami") or not cargos or run.get("back") or run.get("ride")
                or (run.get("rewards") and run.get("home")) or dstar not in commandable):
            continue
        if dstar in gather:
            _hub_backhaul(run, cargos, dstar, spare, hub_lacks, by, bpl, commandable)
            continue
        hub = min(hubs, key=lambda h: (_dist(dstar, h, pos), h))
        home_d = _dist(dstar, hub, pos)
        piles = [l for l, s_ in spare.items() if l not in kept and star_of(l) not in gather and star_of(l) in commandable
                 and sum(q for q in s_.values() if q >= 1) >= MIN_RETURN
                 and (star_of(l) == dstar or _dist(dstar, star_of(l), pos) <= RELAY_HOP)
                 and _dist(star_of(l), hub, pos) <= home_d + RELAY_HOP]
        if not piles:
            continue
        want = lacks.get(hub, {})
        pile = min(piles, key=lambda l: (star_of(l) != dstar, -sum(min(q, want.get(x, 0.0)) for x, q in spare[l].items()),
                                         -sum(spare[l].values()), l))
        takes = {}
        for c in cargos:
            d = by.get(c["code"]) or {}
            room_ = float(cg.capacity_of(d, bpl, None) or c.get("room") or 0.0)
            take = {}
            for x, q in sorted(spare[pile].items(), key=lambda kv: (-min(kv[1], want.get(kv[0], 0.0)), -kv[1], kv[0])):
                n = math.floor(min(q, room_))
                if n >= 1:
                    take[x] = n
                    room_ -= n
                    spare[pile][x] -= n
            if take:
                takes[c["code"]] = take
        if takes:
            run["backhaul"] = {"pile": pile, "to": gather[hub], "takes": takes}


def back_meta(run: dict) -> dict:
    """{"back": {"to", "carry"}} for a run's load on the way back (job meta: counted as on its way there)."""
    bh = run.get("backhaul")
    if not bh:
        return {}
    tot: dict[str, int] = {}
    for take in bh["takes"].values():
        for x, q in take.items():
            tot[x] = tot.get(x, 0) + q
    return {"back": {"to": bh["to"], "carry": tot}}


def _hub_backhaul(run: dict, cargos: list[dict], dstar: str, spare: dict[str, dict[str, float]],
                  hub_lacks: dict[str, list[tuple[str, dict[str, float]]]], by: dict[str, dict], bpl: list[dict],
                  commandable: set[str]) -> None:
    """A run from one hub's system to another's: on the way back its ships load, at the drop-off system's piles, what
    the source hub's prints lack (only that, and no more than they lack), and deposit it at the print's spot."""
    from . import cargo as cg
    src = {star_of(g.get("pile")) for c in cargos for g in c.get("legs") or [] if g.get("pile")}
    if len(src) != 1:
        return
    home = next(iter(src))
    if home == dstar or home not in commandable or not hub_lacks.get(home):
        return
    # only a way back: ships that start from the source system (else it's a new trip, which a request plans better)
    if any(star_of((by.get(c["code"]) or {}).get("location")) != home for c in cargos):
        return
    to, want = hub_lacks[home][0]
    piles = sorted((l for l, s_ in spare.items() if star_of(l) == dstar
                    and any(s_.get(x, 0.0) >= 1 for x, q in want.items() if q >= 1)),
                   key=lambda l: (-sum(min(spare[l].get(x, 0.0), q) for x, q in want.items()), l))
    if not piles:
        return
    pile = piles[0]
    takes = {}
    for c in cargos:
        room_ = float(cg.capacity_of(by.get(c["code"]) or {}, bpl, None) or c.get("room") or 0.0)
        take = {}
        for x in sorted(want, key=lambda x: -want[x]):
            n = math.floor(min(want[x], spare[pile].get(x, 0.0), room_))
            if n >= 1:
                take[x] = n
                room_ -= n
                want[x] -= n
                spare[pile][x] -= n
        if take:
            takes[c["code"]] = take
    if takes:
        run["backhaul"] = {"pile": pile, "to": to, "takes": takes}


def holds_replicant(d: dict, devices: list[dict]) -> bool:
    """A replicant's vessel, a matrix (filled or empty), a matrix container (the `cradle` feature), or anything with a
    matrix inside it. The drop-off never lets these off: a replicant stays with its carrier (owner 2026-10-21)."""
    if d.get("hosting_replicant") or "matrix" in (d.get("device_type") or "") \
            or {"matrix", "cradle"} & set(d.get("features") or []):
        return True
    code = d.get("device_code")
    return bool(code) and code in matrix_holders(devices)


def _matrix_holders(devices: list[dict]) -> frozenset:
    return frozenset(c for x in devices if "matrix" in (x.get("device_type") or "")
                     for c in (x.get("stowed_in_device_code"), x.get("attached_to_device_code")) if c)


def matrix_holders(devices: list[dict]) -> frozenset:
    """Codes of the devices a matrix rides in or on (one look over the list, kept per shared device view)."""
    from .frozen import derived
    return derived(devices, "matrix_holders", _matrix_holders)


def stray_aboard(carrier: dict, devices: list[dict], own: set[str], busy: set[str]) -> list[dict]:
    """Devices riding a logistics carrier that have nothing to do with its work: not a replicant or its matrix (its
    escort), not a logistics device, not on its way somewhere (to: / at: / gather tags), not in a job.
    [{"code", "mode": "attach" | "stow"}]."""
    from .loadouts import GATHER
    out = []
    code = carrier.get("device_code")
    for d in devices:
        how = "attach" if d.get("attached_to_device_code") == code else "stow" if d.get("stowed_in_device_code") == code else None
        tags = d.get("tags") or []
        if not how or d.get("device_code") in own or d.get("device_code") in busy or holds_replicant(d, devices) \
                or GATHER in tags or any(str(t).startswith(("to:", "at:")) for t in tags):
            continue
        out.append({"code": d["device_code"], "mode": how})
    return out


def _deal(r: dict) -> dict | None:
    if r["kind"] == "contract":
        return {"kind": "contract", "designation": r["designation"], "location": r["to"], "label": r["label"]}
    if r["kind"] == "trade":
        n = r.get("times", 1)
        return {"kind": "trade", "controller": r["controller"], "trade_code": r["trade_code"], "location": r["to"],
                "label": r["label"] + (f" ×{n}" if n > 1 else ""), "times": n}
    return None


def keep_escorts(wanted: dict[str, int], fleets: list[dict], devices: list[dict], hosts: dict[str, str], busy: set[str],
                 bps: dict[str, dict], pos: dict[str, Any], reach: float) -> dict[str, str]:
    """Relays go first (owner 2026-10-19): for each system where relays or beacons wait for an escort beyond the network
    (loadouts.escort_wanted), the nearest free logistics vessel hosting a replicant within the loadouts' supply range
    stays out of this pass, so the loadout pass can take it. {device: star}."""
    from . import loadouts as lo
    from .fleets import members
    pool = [d for f in logistics_fleets(fleets) for d in members(f, devices)
            if d["device_code"] in hosts and d["device_code"] not in busy and lo.can_surge(d) and lo._carrier_cap(d, bps) > 0
            and d.get("location") and not d.get("controller_device_code")
            and not str(d.get("status") or "").startswith(("travel", "cruis", "surg", "stowed"))]
    kept: dict[str, str] = {}
    for star in sorted(wanted, key=lambda s: (-wanted[s], s)):
        near = [(lo._dist(lo.star_of(d.get("location")), star, pos), d["device_code"]) for d in pool
                if d["device_code"] not in kept]
        near = [x for x in near if x[0] <= (reach or 0)]
        if near:
            kept[min(near)[1]] = star
    return kept


def riding_hosts(devices: list[dict], hosts: dict[str, str], by: dict | None = None) -> dict[str, str]:
    """Replicant hosts plus the carriers they ride in: a fleet carrier with a matrix container aboard, itself holding the
    replicant's matrix, brings that replicant wherever it flies (each level up the attach / stow chain counts).
    `by`: the devices by code, when the caller has it."""
    by = by if by is not None else {d.get("device_code"): d for d in devices}
    out = dict(hosts)
    for code, rep in hosts.items():
        seen, c = {code}, code
        while True:
            up = (by.get(c) or {}).get("attached_to_device_code") or (by.get(c) or {}).get("stowed_in_device_code")
            if not up or up in seen:
                break
            out.setdefault(up, rep)
            seen.add(up)
            c = up
    return out


def ami_steps(run: dict) -> list[dict]:
    g = run["legs"][0]
    c = run["ami"]
    return [step(f"{c}: delivery {g['pile']} → {run['to']} (logistics request)", f"/devices/{c}",
                 {"command": "set_directive", "directive": "delivery",
                  "configuration": {"route": {"collect": g["pile"], "deliver": run["to"]}, "requirement": run.get("require") or g["take"]}},
                 critical=True),
            step(f"{c}: launch", f"/devices/{c}", {"command": "launch"})]


def run_devices(run: dict) -> list[str]:
    return [c["code"] for c in run.get("cargos") or []] + [c for c in (run.get("ride"), run.get("escort"), run.get("rescued"), run.get("repairer")) if c] \
        + [x["code"] for x in run.get("dump") or []] + [x["code"] for x in run.get("more") or []]


def stale_rescues(jobs: list[dict], devices: list[dict]) -> list[tuple[dict, str]]:
    """Rescue jobs whose device no longer needs them, before any step has commanded it: it's in command range again
    without the escort beside it (a replicant reached it some other way — DELTA 2026-10-22: a heaven vessel stranded
    there got a replicant by slingshot and flew on with its fleet while the rescue escort was still on its 800 h trip),
    or a bootstrap took it over. [(job, why)]"""
    by = {d.get("device_code"): d for d in devices}
    out = []
    for j in jobs:
        req = str(((j.get("meta") or {}).get("logistics") or {}).get("req") or "")
        if j.get("status") not in ("running", "waiting") or not req.startswith("rescue:"):
            continue
        code = req.split(":", 1)[1]
        d = by.get(code)
        if not d:
            continue
        sent = j["steps"][:j.get("idx", 0)]
        if any(code in str(st.get("path") or "") or code in json.dumps(st.get("body") or {}) for st in sent):
            continue   # under way: the device itself is being moved
        if any(t.startswith("boot:") for t in d.get("tags") or []):
            out.append((j, f"{code} belongs to a bootstrap now"))
            continue
        esc_path = str((j["steps"][0] if j["steps"] else {}).get("path") or "")
        esc = by.get(esc_path.split("/")[2]) if esc_path.startswith("/devices/") else None
        if d.get("in_control_range") is True and star_of((esc or {}).get("location")) != star_of(d.get("location")):
            out.append((j, f"{code} is in command range again at {d.get('location')}"))
    return out


def run_steps(run: dict, by_code: dict[str, dict], template: str | None = None) -> list[dict]:
    """A convoy: each cargo device loads at its stockpiles; those riding attach to the carrier (`ride`), which flies them
    with the others flying alongside; one escort for all. At every hop the trips are sent cargo first, the escort last
    (so everyone is still in its company when theirs goes out), and every arrival is awaited, the escort's first, before
    anyone loads, unloads or detaches there."""
    from . import fleets as fl
    if run.get("ami"):
        return ami_steps(run)
    steps: list[dict] = []
    cargos, ride, esc = run.get("cargos") or [], run.get("ride"), run.get("escort")
    at = {c: (by_code.get(c) or {}).get("location") for c in run_devices(run)}

    def hops(trips: list[tuple[str, list[str]]], why: str = "") -> None:
        """Every trip is sent before any arrival is awaited: the ships fly at the same time."""
        sent = []
        for loc, who in trips:
            for c in who:
                if c and at.get(c) != loc:
                    rep = (run.get("direct") or {}).get(c)   # a replicant's own vessel moves by the replicant's travel
                    steps.append(step(f"{c} → {loc}{why}", f"/replicants/{rep}/travel" if rep else f"/devices/{c}",
                                      {"destination": loc} if rep else {"command": "travel", "destination": loc}))
                    sent.append((c, len(steps) - 1, loc))
                    at[c] = loc
        for c, i, loc in sorted(sent, key=lambda x: x[0] != esc):   # the escort's arrival first
            w = step(f"wait for {c} at {loc}", "", None, method="WAIT", wait=["travel.arrived"], match={"destination": loc},
                     timeout=STEP_TIMEOUT)
            w["wait_device"], w["seq0_from"] = c, i
            steps.append(w)

    def hop(loc: str, who: list[str], why: str = "") -> None:
        hops([(loc, who)], why)
    if run.get("kind") == "dump":
        hop(run["to"], [esc], " (drop-off)")
        if run.get("carry"):
            steps.append(step(f"{esc}: deposit {', '.join(f'{q:g} {r}' for r, q in sorted(run['carry'].items()))} at {run['to']}",
                              f"/devices/{esc}", {"command": "deposit_resources"}))
        for x in run.get("dump") or []:
            if x["mode"] == "attach":
                steps.append(step(f"{esc}: detach {x['code']}", f"/devices/{esc}", {"command": "detach", "device": x["code"]}))
            else:
                st = step(f"deploy {x['code']} from {esc}", f"/devices/{x['code']}", {"command": "deploy"},
                          wait=["device.deployed"], timeout=STEP_TIMEOUT)
                st["wait_device"] = x["code"]
                steps.append(st)
        return steps
    if run.get("kind") == "listing":   # the engine reads the shop's trades once the replicant is in its system
        hop(run["point"], [esc], " (to read the shop's trades)")
        return steps
    if run.get("kind") == "repair":   # repair_runs: to the worst worn device's spot, then the patrol directive
        code, point = run["repairer"], run["point"]
        patrol = step(f"{code}: set_directive patrol", f"/devices/{code}", {"command": "set_directive", "directive": "patrol"})
        if run["mode"] == "stay":
            return [patrol]
        if run.get("patrolling"):   # a patrolling device cruises off to its next job: stop it where it is first
            steps.append(step(f"{code}: clear_directive (leaves for {star_of(point)})", f"/devices/{code}",
                              {"command": "clear_directive"}))
        if run["mode"] == "self":
            hop(point, [code], " (repair patrol)")
            return steps + [patrol]
        ride = run["ride"]
        hop(at[code], [ride], " (pick up)")
        steps.append(fl.board_step(ride, code, run["mode"]))
        hop(point, [ride], " (repair patrol)")
        if run["mode"] == "attach":
            steps.append(step(f"{ride}: detach {code}", f"/devices/{ride}", {"command": "detach", "device": code}))
        else:
            st = step(f"deploy {code} from {ride}", f"/devices/{code}", {"command": "deploy"}, wait=["device.deployed"],
                      timeout=STEP_TIMEOUT)
            st["wait_device"] = code
            steps.append(st)
        return steps + [patrol]
    if run.get("kind") == "rescue":
        code, home, point = run["rescued"], run["to"], run["point"]
        if run["mode"] == "self":   # a replicant where the device can hear it, then the device flies itself home
            hop(point, [esc], " (to command the stranded device)")
            hop(home, [code], " (home)")
            if run.get("back"):
                hop(run["back"], [esc], " (waits in the relay network)")
            return steps
        hop(point, [ride] + ([esc] if esc else []), " (pick up)")   # the carrier fetches it, a replicant along
        aboard = [{"code": code, "mode": run["mode"]}, *(run.get("more") or [])]   # others stranded there ride along
        for x in aboard:
            there = at.get(x["code"]) or point
            if star_of(there) != star_of(at.get(ride)):   # stranded in a nearby system: there with the replicant
                hop(there, [ride] + ([esc] if esc else []), " (pick up)")
            if star_of(there) != there:
                hop(there, [ride], " (pick up)")
            else:   # known only by its star: once there, the carrier goes to its own spot
                st = step(f"{ride} → {x['code']} in {there}", f"/devices/{ride}", {"command": "travel", "destination": there})
                w = step(f"wait for {ride} at {x['code']}", "", None, method="WAIT", wait=["travel.arrived"],
                         match={"destination": there}, timeout=STEP_TIMEOUT)
                st["meet"] = w["meet"] = x["code"]
                w["wait_device"], w["seq0_from"] = ride, len(steps)
                steps += [st, w]
            steps.append(fl.board_step(ride, x["code"], x["mode"]))
        hop(home, [ride] + ([esc] if esc else []), " (home)")
        for x in aboard:
            if x["mode"] == "attach":
                steps.append(step(f"{ride}: detach {x['code']}", f"/devices/{ride}", {"command": "detach", "device": x["code"]}))
            else:
                st = step(f"deploy {x['code']} from {ride}", f"/devices/{x['code']}", {"command": "deploy"},
                          wait=["device.deployed"], timeout=STEP_TIMEOUT)
                st["wait_device"] = x["code"]
                steps.append(st)
        return steps
    riders = [c["code"] for c in cargos if c.get("rides")]
    flyers = [c["code"] for c in cargos if not c.get("rides")]

    def fetch(c: str, loc: str) -> None:
        """A rider in another system than `loc` is fetched there by the carrier (it can't surge)."""
        if ride and at.get(c) and star_of(at[c]) != star_of(loc):
            hop(at[c], [ride] + ([esc] if esc else []), " (fetch)")
            steps.append(fl.board_step(ride, c, "attach"))
            hop(loc, [ride] + ([esc] if esc else []), " (pick up)")
            steps.append(step(f"{ride}: detach {c}", f"/devices/{ride}", {"command": "detach", "device": c}))
            at[c] = loc

    def go(loc: str, why: str = "") -> None:
        """Everyone to `loc`: riders attach at one meeting point first, then the carrier, the flyers and the escort go."""
        if ride and riders:
            meet = at[riders[0]]
            for c in riders[1:]:
                fetch(c, meet)
            hop(meet, riders)
            hop(meet, [ride])
            for c in riders:
                steps.append(fl.board_step(ride, c, "attach"))
        hop(loc, flyers + ([ride] if ride else []) + ([esc] if esc else []), why)
        if ride and riders:
            for c in riders:
                steps.append(step(f"{ride}: detach {c}", f"/devices/{ride}", {"command": "detach", "device": c}))
                at[c] = loc
    outside_pickup = bool(esc and run.get("escort_pickup"))   # stockpiles beyond the network: the escort is there first
    # the ships that fly themselves all leave for their first stockpile at once (live 2026-11-08: one after the other,
    # five loaded freighters sat at SOLARES-BELT-1 for hours until the sixth had flown in); beyond the network only
    # when they share that stockpile, so the one escort is there for all of them
    firsts = [(c["legs"][0]["pile"], [c["code"]]) for c in cargos if c.get("legs") and not c.get("rides")]
    if len(firsts) > 1 and (not outside_pickup or len({p_ for p_, _ in firsts}) == 1):
        hops(firsts + ([(firsts[0][0], [esc])] if outside_pickup else []), " (pick up)")
    # riders waiting together in another system are fetched in one stop, not one round trip each (live 2026-12-18:
    # four haulers at ISOLITHOR, four ISOLITHOR ↔ URURUS round trips of hours each planned for 320 units)
    if ride:
        away: dict[str, list[dict]] = defaultdict(list)
        for c in cargos:
            if c.get("rides") and c.get("legs") and at.get(c["code"]) \
                    and star_of(at[c["code"]]) != star_of(c["legs"][0]["pile"]):
                away[at[c["code"]]].append(c)
        for loc, grp in away.items():
            if len(grp) < 2:
                continue
            hop(loc, [ride] + ([esc] if esc else []), " (fetch)")
            for c in grp:
                steps.append(fl.board_step(ride, c["code"], "attach"))
            for pile in dict.fromkeys(c["legs"][0]["pile"] for c in grp):
                hop(pile, [ride] + ([esc] if esc else []), " (pick up)")
                for c in grp:
                    if c["legs"][0]["pile"] == pile:
                        steps.append(step(f"{ride}: detach {c['code']}", f"/devices/{ride}",
                                          {"command": "detach", "device": c["code"]}))
                        at[c["code"]] = pile
    for c in cargos:
        for g in c["legs"]:
            if c.get("rides"):
                fetch(c["code"], g["pile"])
            hop(g["pile"], [c["code"]] + ([esc] if esc and outside_pickup else []), " (pick up)")
            at[c["code"]] = g["pile"]
            steps.append(step(f"{c['code']}: load {', '.join(f'{q:g} {r}' for r, q in g['take'].items())} at {g['pile']}",
                              f"/devices/{c['code']}", {"command": "collect_resources", "resources": g["take"]}, critical=True))
    n0 = len(steps)
    go(run["to"])
    if run.get("fulfil"):   # a trip to the deal refused: no one will get there, stop now (live 2027-01-01: a matrix that
        for st in steps[n0:]:   # can't cruise waited an hour for its own arrival each time, then the fulfill failed)
            if st.get("method") != "WAIT" and (st.get("body") or {}).get("destination") == run["to"]:
                st["critical"] = True
    if not esc:   # planned inside comms coverage: check again before leaving (automations._dark_destination)
        for st in steps[n0:]:
            if (st.get("body") or {}).get("command") == "travel" and st["body"].get("destination") == run["to"]:
                st["need_comms"] = star_of(run["to"])
    for c in cargos:
        if c.get("carry"):
            steps.append(step(f"{c['code']}: deposit at {run['to']}", f"/devices/{c['code']}", {"command": "deposit_resources"},
                              critical=True))
    if run.get("fulfil"):
        for dl in [run["fulfil"]] + (run.get("also") or []):   # and the other deals at the same location it paid for
            for i in range(dl.get("times") or 1):   # a later unit refused leaves the rest approved (settle_trades)
                st = fl.fulfil_step(dl, run.get("replicant"), template)
                st["critical"] = i == 0
                if i:
                    st["extra_unit"] = True   # refused: the rest of this deal's units are skipped quietly (automations)
                steps.append(st)
    if run.get("rewards") and run.get("home") and cargos:
        # load what the deal paid out (each ship up to its hold; not critical: the payout can differ from what was listed)
        left, loaded = dict(run["rewards"]), []
        for c in cargos:
            room_ = float(c.get("room") or 0)
            take = {}
            for r_, q in sorted(left.items(), key=lambda kv: -kv[1]):
                n = math.floor(min(q, room_))
                if n >= 1:
                    take[r_] = n
                    room_ -= n
                    left[r_] -= n
            left = {r_: q for r_, q in left.items() if q >= 1}
            if take:
                steps.append(step(f"{c['code']}: load {', '.join(f'{q:g} {r_}' for r_, q in take.items())} (the payout) at {run['to']}",
                                  f"/devices/{c['code']}", {"command": "collect_resources", "resources": take}))
                loaded.append(c["code"])
        go(run["home"], " (with the payout)")
        for c in loaded:
            steps.append(step(f"{c}: deposit the payout at {run['home']}", f"/devices/{c}", {"command": "deposit_resources"}))
        return steps
    bh = run.get("backhaul")
    if bh:   # the way back: a stray stockpile to the printing hub instead of an empty trip (not critical: extra)
        hop(bh["pile"], list(bh["takes"]), " (on the way back: pick up)")
        for c, take in bh["takes"].items():
            steps.append(step(f"{c}: load {', '.join(f'{q:g} {r_}' for r_, q in take.items())} at {bh['pile']} (on the way back)",
                              f"/devices/{c}", {"command": "collect_resources", "resources": take}))
        hop(bh["to"], list(bh["takes"]), " (on the way back)")
        for c in bh["takes"]:
            steps.append(step(f"{c}: deposit at {bh['to']}", f"/devices/{c}", {"command": "deposit_resources"}))
    if run.get("back"):
        go(run["back"], " (waits in the relay network)")
    return steps


def describe(run: dict) -> str:
    what = ", ".join(f"{q:g} {r}" for r, q in sorted((run.get("carry") or {}).items()))
    if run.get("kind") == "rescue":
        how = (f"{run['escort']} goes to {run['point']} to command it, it flies home to {run['to']}" if run["mode"] == "self"
               else f"{run['ride']} picks it up ({run['mode']})"
               + (f" with {', '.join(x['code'] for x in run['more'])}" if run.get("more") else "") + f" and brings it to {run['to']}"
               + (f", {run['escort']} alongside" if run.get("escort") else ""))
        return f"{run['label']}: {how}"
    if run.get("kind") == "repair":
        if run["mode"] == "stay":
            return run["label"]
        how = f"{run['repairer']} flies" if run["mode"] == "self" else f"{run['ride']} carries {run['repairer']} ({run['mode']})"
        return f"{run['label']}: {how} to {run['point']} and patrols there"
    if run.get("kind") == "listing":
        return f"{run['label']}: {run['escort']} → {run['point']}"
    if run.get("kind") == "dump":
        what_ = [what] if what else []
        if run.get("dump"):
            what_.append(", ".join(x["code"] for x in run["dump"]))
        return f"{run['label']}: {run['escort']} → {run['to']}, leaves {' and '.join(what_)}"
    codes = [c["code"] for c in run.get("cargos") or []]
    who = ", ".join(codes) or run.get("escort") or (f"AMI transport {run['ami']}" if run.get("ami") else "?")
    s = f"{run['label']}: {who}" + (f" carry {what}" if what and len(codes) > 1 else f" carries {what}" if what else "") + f" → {run['to']}"
    riders = [c["code"] for c in run.get("cargos") or [] if c.get("rides")]
    if run.get("ride") and riders:
        s += f", {', '.join(riders)} riding {run['ride']}"
    if run.get("escort") and codes:
        s += f", {run['escort']} alongside"
    if run.get("fulfil"):
        s += ", then fulfills" + (f" all {len(run['also']) + 1}" if run.get("also") else "")
    if run.get("rewards") and run.get("home"):
        s += f" and brings the payout to {run['home']}"
    if run.get("filled"):
        s += f" (holds filled: {run['filled']:g} more than asked)"
    if run.get("backhaul"):
        bh = run["backhaul"]
        tot = {}
        for take in bh["takes"].values():
            for x, q in take.items():
                tot[x] = tot.get(x, 0) + q
        s += f"; on the way back {', '.join(f'{q:g} {x}' for x, q in sorted(tot.items()))} from {bh['pile']} → {bh['to']}"
    return s
