"""Your FTL relay network (Map › Relays, and the galaxy map's relay-network overlay).

Nodes are your working relays (status relaying) and active system hubs, one per system (the longest reach there). Two
nodes link when they're within reach of each other: 7.5 ly for a relay, 15 ly for a hub — or the range the device
itself reports (`range_ly` / `relay_range_ly`: upgraded relays may reach further). Other players' relays don't join
your network (confirmed by the owner 2026-10-12). Hubs link by distance like relays (15 ly): the docs' "mesh across the
galaxy" isn't what the game does — live 2026-10-15, the SOLARES hub's network listed only nodes within 15 ly, not the
FALQUORYX hub. Linked nodes form a network; each network gets its own color.

Commands: that range is only for relays talking to each other. A relay or hub delivers commands to its own system only
(owner, 2026-10-18), so a network commands the systems its nodes are in, and only while one of your replicants is in
one of them.

Bridges: for each network, the fewest new relays (each a 7.5 ly hop, any system — relays are allowed in warded systems)
that link it to another of your networks, at most MAX_BRIDGE new relays. One suggestion per pair of networks.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import Any

RELAY_LY = 7.5
HUB_LY = 15.0
STATION = "deep_space_relay_station"   # the long-range relay: 10 ly once activated (game v2.3.6 changelog)
STATION_LY = 10.0
RANGES = {"ftl_relay": RELAY_LY, STATION: STATION_LY, "system_hub": HUB_LY}   # when neither device nor blueprint says
RELAY_TYPES = ("ftl_relay", STATION)   # what the relay orders and the rollout put up
MAX_BRIDGE = 10
# a deep space relay station costs about five relays' worth of resources (owner 2026-11-19): a route takes one only
# where it saves STATION_COST relays or more; fewer saved, the all-relay route wins
STATION_COST = 5
# one color per network, clear of the map's hazard red, resource orange, anomaly magenta and supply amber
PALETTE = ["#4fc3f7", "#fff176", "#69f0ae", "#b39ddb", "#d4e157", "#80cbc4", "#e0e0e0", "#90a4ff", "#c5a880", "#a5d6a7"]


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def _xyz(p: Any) -> tuple[float, float, float] | None:
    if isinstance(p, dict) and any(k in p for k in "xyz"):
        return (float(p.get("x") or 0), float(p.get("y") or 0), float(p.get("z") or 0))
    return None


RANGE_KEYS = ("relay_range_ly", "relay_range", "range_ly", "comm_range_ly")   # blueprints carry it since 2026-10-12


def own_range(x: dict | None) -> float | None:
    """A relay range a device or blueprint reports (the field name isn't confirmed yet: the likely ones are tried)."""
    for k in RANGE_KEYS:
        try:
            v = float((x or {}).get(k) or 0)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return None


def reach(d: dict, bps: dict[str, dict] | None = None) -> float | None:
    """How far a working relay / hub of yours links, else None: its own reported range, else its blueprint's, else the
    known default."""
    t = d.get("device_type") or ""
    st = str(d.get("status") or "")
    if not d.get("location") or d.get("location_stale") or d.get("stowed_in_device_code") or d.get("attached_to_device_code"):
        return None
    own = own_range(d) or own_range((bps or {}).get(t))
    if "relay" in t and (st.startswith("relaying") or (st.startswith("out_of_range") and d.get("_on"))):
        # out of range and switched on (the status doesn't say which: d["_on"], from the activation history — see
        # web.relays_on): linked to nothing, a network of its own
        return float(own or RANGES.get(t, RELAY_LY))
    if "hub" in t and st and not st.startswith(("inactive", "idle", "stowed", "compact", "travel", "cruis", "surg", "unfurl")):
        return float(own or HUB_LY)
    return None


def nodes(devices: list[dict], pos: dict[str, Any], bps: dict[str, dict] | None = None) -> dict[str, dict]:
    """{star: {star, xyz, range, devices: [codes], kinds}} — one node per system with a working relay / hub of yours."""
    out: dict[str, dict] = {}
    for d in devices:
        r = reach(d, bps)
        s = star_of(d.get("location"))
        xyz = _xyz(pos.get(s))
        if r is None or not xyz:
            continue
        n = out.setdefault(s, {"star": s, "xyz": xyz, "range": 0.0, "devices": [], "kinds": set()})
        n["range"] = max(n["range"], r)
        n["devices"].append(d.get("device_code"))
        n["kinds"].add("hub" if "hub" in (d.get("device_type") or "") else "relay")
    for n in out.values():
        n["kinds"] = sorted(n["kinds"])
    return out


def links(ly: float, ra: float, rb: float) -> bool:
    """Two nodes link when either reaches the other (owner 2026-10-29: relays link to hubs further than 7.5 ly), so a
    long-range station bridges a gap of up to 10 ly to any relay or hub."""
    return ly <= max(ra, rb) + 1e-9


def hops(bps: dict[str, dict] | None = None) -> dict[str, float]:
    """A new relay's reach and a new long-range station's: {"hop", "long_hop"} (blueprint range, else the default)."""
    return {"hop": own_range((bps or {}).get("ftl_relay")) or RELAY_LY,
            "long_hop": own_range((bps or {}).get(STATION)) or STATION_LY}


_net_memo: dict = {}   # node signature -> (links found, groups): the pair search, shared by every caller in a tick


def _linked(ns: dict[str, dict]) -> tuple[list[dict], list[list[str]]]:
    """Every linked pair of nodes and the networks they form. Nodes are binned in cells one longest range wide, so each
    is only compared with its neighbors (500 relays: every pair is 125,000 distances, and the passes ask many times a
    tick). The answer is kept for the same nodes; callers get their own copies of the link records."""
    stars = sorted(ns)
    key = tuple((s, ns[s]["xyz"], ns[s]["range"], "hub" in ns[s]["kinds"]) for s in stars)
    hit = _net_memo.get(key)
    if hit is not None:
        return hit
    parent = {s: s for s in stars}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    size = max((ns[s]["range"] for s in stars), default=1.0) + 1e-6
    cells: dict[tuple, list[str]] = defaultdict(list)
    for s in stars:
        x = ns[s]["xyz"]
        cells[(math.floor(x[0] / size), math.floor(x[1] / size), math.floor(x[2] / size))].append(s)
    found = []
    for a in stars:
        xa, ra, ha = ns[a]["xyz"], ns[a]["range"], "hub" in ns[a]["kinds"]
        ca = (math.floor(xa[0] / size), math.floor(xa[1] / size), math.floor(xa[2] / size))
        near = [b for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)
                for b in cells.get((ca[0] + i, ca[1] + j, ca[2] + k), ()) if b > a]
        for b in sorted(near):
            ly = math.dist(xa, ns[b]["xyz"])
            if links(ly, ra, ns[b]["range"]):
                found.append({"a": a, "b": b, "ly": round(ly, 2), "hub": ha or "hub" in ns[b]["kinds"]})
                parent[find(a)] = find(b)
    groups: dict[str, list[str]] = defaultdict(list)
    for s in stars:
        groups[find(s)].append(s)
    if len(_net_memo) >= 64:
        _net_memo.clear()
    _net_memo[key] = (found, list(groups.values()))
    return _net_memo[key]


def networks(devices: list[dict], pos: dict[str, Any], bps: dict[str, dict] | None = None) -> dict:
    """{"networks": [{id, color, stars, relays, hubs}], "links": [{a, b, ly, net}], "of": {star: net id}} — biggest first."""
    ns = nodes(devices, pos, bps)
    links_found, groups = _linked(ns)
    found = [dict(l) for l in links_found]
    ordered = sorted(groups, key=lambda g: (-len(g), g[0]))
    out, of = [], {}
    for i, g in enumerate(ordered):
        for s in g:
            of[s] = i
        out.append({"id": i, "color": PALETTE[i % len(PALETTE)], "stars": sorted(g),
                    "relays": sum(1 for s in g if "relay" in ns[s]["kinds"]),
                    "hubs": sum(1 for s in g if "hub" in ns[s]["kinds"]),
                    "devices": sorted(c for s in g for c in ns[s]["devices"])})
    for l in found:
        l["net"] = of[l["a"]]
    return {"networks": out, "links": found, "of": of, "nodes": ns, **hops(bps)}


def _grid(pos: dict[str, Any]) -> tuple[dict, dict]:
    xyz_all = {s: x for s, x in ((s, _xyz(p)) for s, p in pos.items()) if x}
    cells: dict[tuple, list[tuple[str, tuple]]] = defaultdict(list)
    for s, x in xyz_all.items():
        cells[tuple(int(math.floor(c / RELAY_LY)) for c in x)].append((s, x))
    return xyz_all, cells


async def star_pos(db) -> dict[str, Any]:
    """{star: position} for every catalog star with one, built once per catalog update and shared (same as the
    engine's star_lookup("pos")): callers only read it, and star_grid / bridges memoize on it."""
    return await db.kv_derived("stars", "pos", lambda c: {x.get("designation"): x["position"] for x in (c or {}).get("stars") or []
                                                          if isinstance(x, dict) and x.get("position")}, {})


_grid_memo: list = [None, None]   # [pos it was built from, (xyz_all, cells)]


def star_grid(pos: dict[str, Any]) -> tuple[dict, dict]:
    """_grid(pos), kept while the same pos dict comes back (star_pos): building it walks the whole catalog (~30k stars),
    and the device sync and the map asked for it every time (sampled live 2026-10-27)."""
    if _grid_memo[0] is not pos:
        _grid_memo[0], _grid_memo[1] = pos, _grid(pos)
    return _grid_memo[1]


def _near(cells: dict, x: tuple, r: float) -> list[str]:
    k = int(math.ceil(r / RELAY_LY))
    cx = [int(math.floor(c / RELAY_LY)) for c in x]
    out = []
    for dx in range(-k, k + 1):
        for dy in range(-k, k + 1):
            for dz in range(-k, k + 1):
                for s, y in cells.get((cx[0] + dx, cx[1] + dy, cx[2] + dz), ()):
                    if math.dist(x, y) <= r + 1e-9:
                        out.append(s)
    return out


def replicant_stars(replicants: dict[str, dict], devices: list[dict]) -> set[str]:
    """Systems your replicants are in. A matrix stowed in a container that rides a fleet carrier reports no location of
    its own: it's where the outermost carrier is."""
    by = {d.get("device_code"): d for d in devices}
    out = set()
    for r in (replicants or {}).values():
        loc = r.get("location") or r.get("current_location")
        c, seen = r.get("hosted_device_code"), set()
        while not loc and c and c not in seen:
            seen.add(c)
            d = by.get(c) or {}
            loc = d.get("location")
            c = d.get("attached_to_device_code") or d.get("stowed_in_device_code")
        if star_of(loc):
            out.add(star_of(loc))
    return out


def roaming_replicants(replicants: dict[str, dict], devices: list[dict], fleets: list[dict], busy: set[str]) -> set[str]:
    """Replicants that may leave their system any moment, so it isn't covered for a carrier without a replicant of its
    own (live 2026-11-18: empty heaven vessels flew relays after Surveyor 2's vessel into ALIFMBES, KELAANEL, ZALBOTH …
    and were stranded out_of_range there once it moved on). Roaming: a device it rides is in a job or in motion, in a
    logistics fleet, in a fleet that isn't stationed, on a running mission, or away from its fleet's home."""
    by = {d.get("device_code"): d for d in devices}
    by_fleet = {f.get("id"): f for f in fleets or []}
    out = set()
    for code, r in (replicants or {}).items():
        c, seen, chain = r.get("hosted_device_code"), set(), []
        while c and c not in seen and c in by:
            seen.add(c)
            chain.append(by[c])
            c = by[c].get("attached_to_device_code") or by[c].get("stowed_in_device_code")
        star = star_of(r.get("location") or r.get("current_location") or (chain[-1].get("location") if chain else None))
        for d in chain:
            fid = next((t[6:] for t in d.get("tags") or [] if t.startswith("fleet:")), None)
            f = by_fleet.get(fid) if fid else None
            status = str(d.get("status") or "").lower()
            if (d.get("device_code") in busy or status.startswith(("travel", "cruis", "surg", "moving", "recall", "returning"))
                    or (f and (f.get("role") == "logistics" or not f.get("station") or f.get("home") != star
                               or (f.get("mission") or {}).get("status") == "running"))):
                out.add(code)
                break
    return out


def dark_stars(devices: list[dict]) -> set[str]:
    """Systems the game says are out of comms range: a device of yours there reports in_control_range false and none
    there reports true. The game's word beats the distance model (live 2026-10-18: 18 logistics devices sent to
    RHYBRENEUS, which the model counted as covered, all out_of_range there)."""
    dark, lit = set(), set()
    for d in devices:
        s = star_of(d.get("location"))
        if not s or d.get("location_stale") or d.get("stowed_in_device_code") or d.get("attached_to_device_code"):
            continue
        if d.get("in_control_range") is False:
            dark.add(s)
        elif d.get("in_control_range") is True:
            lit.add(s)
    return dark - lit


def partition(net: dict) -> set[frozenset]:
    return {frozenset(g["stars"]) for g in net["networks"]}


def swappable_stations(devices: list[dict], pos: dict[str, Any], bps: dict[str, dict] | None = None) -> list[str]:
    """Systems whose working long-range station a plain FTL relay could replace (owner 2026-10-29: once a cheaper relay
    connects the system through another path, the station is replaced and goes spare): with the station's range cut to
    a relay's, every network keeps the same systems. Fewest-first by system name; check again after each swap, since
    two stations may each be redundant only while the other stays."""
    # 2.2.8: from the links already found, not a fresh network search per station (each search binned and paired every
    # node again: 17 s a pass live 2026-12-25). Cutting a station's range only takes links away, so it is enough to
    # drop those of its system that the shorter range no longer makes and see whether the networks stay the same.
    ns = nodes(devices, pos, bps)
    found, groups = _linked(ns)
    base = {frozenset(g) for g in groups}
    by = {x.get("device_code"): x for x in devices}
    out = []
    for d in devices:
        if d.get("device_type") != STATION or reach(d, bps) is None or any(
                str(t).startswith(("contract:", "at:")) for t in d.get("tags") or []):
            continue
        s = star_of(d.get("location"))
        if s in out or s not in ns:
            continue
        relay = {k: v for k, v in d.items() if k not in RANGE_KEYS}
        relay["device_type"] = "ftl_relay"
        rs = [r for r in [reach(relay, bps)] + [reach(by[c], bps) for c in ns[s]["devices"]
                                                if c in by and by[c] is not d] if r is not None]
        if _same_networks(ns, found, base, s, max(rs) if rs else None):
            out.append(s)
    return sorted(out)


def _same_networks(ns: dict, found: list[dict], base: set, s: str, new_r: float | None) -> bool:
    """Whether the networks keep the same systems with node `s`'s range cut to new_r (None: the node goes)."""
    stars = [x for x in ns if not (new_r is None and x == s)]
    parent = {x: x for x in stars}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for e in found:
        a, b = e["a"], e["b"]
        if s in (a, b):
            if new_r is None:
                continue
            o = b if a == s else a
            if not links(math.dist(ns[s]["xyz"], ns[o]["xyz"]), new_r, ns[o]["range"]):
                continue
        parent[find(a)] = find(b)
    groups: dict[str, set] = defaultdict(set)
    for x in stars:
        groups[find(x)].add(x)
    return {frozenset(g) for g in groups.values()} == base


def coverage(net: dict, pos: dict[str, Any], replicant_stars: set[str]) -> dict:
    """Where you can give commands: {"covered": {net id: the systems its nodes are in}, "active": {net ids with one of
    your replicants in one of those systems}, "commandable": systems an active network covers, or where a replicant is}.
    A relay's range only links it to other relays: it delivers commands to its own system alone."""
    covered: dict[int, set[str]] = defaultdict(set)
    for s in net["nodes"]:
        covered[net["of"][s]].add(s)
    active = {i for i, c in covered.items() if c & replicant_stars}
    commandable = set(replicant_stars)
    for i in active:
        commandable |= covered[i]
    for g in net["networks"]:
        g["active"] = g["id"] in active
    return {"covered": dict(covered), "active": active, "commandable": commandable}


def bridges(net: dict, pos: dict[str, Any], max_new: int = MAX_BRIDGE, long: bool = False) -> list[dict]:
    """The fewest new relays linking each pair of your networks (≤ max_new). [{a, b, stars: [new relay systems in order],
    n, long: [those of them that get a long-range station]}] — one per pair, cheapest first. A search from each network
    over catalog stars, 7.5 ly a hop; with `long`, a deep space relay station (10 ly) may go where it saves devices (an
    existing system of yours may get one beside its relay) only where it saves STATION_COST relays or more (a station
    counts as that many relays; owner 2026-11-19); fewest stations among equally cheap routes."""
    ns, of = net["nodes"], net["of"]
    if len(net["networks"]) < 2:
        return []
    key = (frozenset((n, of[n], ns[n]["range"]) for n in ns), net.get("hop"), net.get("long_hop"), long, max_new,
           id(pos), len(pos))
    if _bridge_memo.get("key") == key and _bridge_memo.get("pos") is pos:   # the map asks on every refresh
        return [dict(b, stars=list(b["stars"]), long=list(b["long"])) for b in _bridge_memo["out"]]
    out = _bridges(net, pos, max_new, long)
    _bridge_memo.update(key=key, pos=pos, out=out)
    return [dict(b, stars=list(b["stars"]), long=list(b["long"])) for b in out]


_bridge_memo: dict = {}
_bridge_running: dict = {}   # key → the thread computing it, so a second map refresh waits for it instead of starting over


async def bridges_async(net: dict, pos: dict[str, Any], max_new: int = MAX_BRIDGE, long: bool = False) -> list[dict]:
    """bridges() for pages, worked out in a thread: the search took 18-21 s of CPU per map refresh (live 2026-10-29,
    swoop runs), and on the event loop that froze every page and the event stream meanwhile. In a thread the loop keeps
    getting its turn (the GIL switches every few ms), so the map waits and nothing else does."""
    import asyncio
    ns, of = net["nodes"], net["of"]
    if len(net["networks"]) < 2:
        return []
    key = (frozenset((n, of[n], ns[n]["range"]) for n in ns), net.get("hop"), net.get("long_hop"), long, max_new,
           id(pos), len(pos))
    out = _bridge_memo.get("out") if _bridge_memo.get("key") == key and _bridge_memo.get("pos") is pos else None
    if out is None:
        star_grid(pos)   # build (or reuse) the shared grid here, so the thread only reads it
        task = _bridge_running.get(key)
        if task is None:
            task = _bridge_running[key] = asyncio.ensure_future(asyncio.to_thread(_bridges, net, pos, max_new, long))
            task.add_done_callback(lambda _t: _bridge_running.pop(key, None))
        out = await asyncio.shield(task)
        _bridge_memo.update(key=key, pos=pos, out=out)
    return [dict(b, stars=list(b["stars"]), long=list(b["long"])) for b in out]


def _bridges(net: dict, pos: dict[str, Any], max_new: int, long: bool = False) -> list[dict]:
    import heapq
    ns, of = net["nodes"], net["of"]
    xyz_all, cells = star_grid(pos)   # a 7.5 ly grid for neighbor lookups
    hop = net.get("hop") or RELAY_LY
    lh = float(net.get("long_hop") or STATION_LY) if long else 0.0
    kinds = [hop] + ([lh] if lh > hop else [])
    far = max(kinds + [n["range"] for n in ns.values()])   # a link needs either end in reach: look this far
    best: dict[tuple[int, int], dict] = {}

    def path(state: tuple, prev: dict, placed: dict) -> tuple[list[str], list[str]]:
        stars, lng = [], []
        c = state
        while c:
            if placed.get(c):
                stars.append(c[0])
                if c[1] == lh:
                    lng.append(c[0])
            c = prev[c]
        return list(reversed(stars)), list(reversed(lng))

    for g in net["networks"]:
        start = g["id"]
        cost: dict[tuple, tuple[int, int]] = {}
        prev: dict[tuple, tuple | None] = {}
        placed: dict[tuple, bool] = {}
        heap: list = []

        def push(c: tuple[int, int], state: tuple, parent: tuple | None, new: bool) -> None:
            if state not in cost or c < cost[state]:
                cost[state], prev[state], placed[state] = c, parent, new
                heapq.heappush(heap, (c, state))
        for s in g["stars"]:
            push((0, 0, 0), (s, ns[s]["range"]), None, False)
            if lh > ns[s]["range"]:   # a station added beside what works there
                push((STATION_COST, 1, 1), (s, lh), None, True)
        while heap:
            c, state = heapq.heappop(heap)
            if cost.get(state) != c:
                continue
            s, r = state
            x = xyz_all.get(s) or ns[s]["xyz"]
            for t in _near(cells, x, max(r, far)):
                if t == s:
                    continue
                d = math.dist(x, xyz_all[t])
                if t in ns:
                    other = of[t]
                    if other == start:
                        continue
                    if links(d, r, ns[t]["range"]):
                        total, extra = c, None
                    elif lh and links(d, r, lh) and c[2] < max_new:
                        total, extra = (c[0] + STATION_COST, c[1] + 1, c[2] + 1), t   # a station added at the far end
                    else:
                        continue
                    k = tuple(sorted((start, other)))
                    if total[2] and (k not in best or best[k]["cost"] > total):
                        stars, lng = path(state, prev, placed)
                        if extra:
                            stars, lng = stars + [extra], lng + [extra]
                        best[k] = {"a": k[0], "b": k[1], "stars": stars, "n": total[2], "long": lng, "cost": total}
                    continue
                if c[2] >= max_new:
                    continue
                for rt in kinds:
                    if links(d, r, rt):
                        st = rt == lh
                        push((c[0] + (STATION_COST if st else 1), c[1] + st, c[2] + 1), (t, rt), state, True)
    for b in best.values():
        b.pop("cost")
    return sorted(best.values(), key=lambda b: (b["n"] + (STATION_COST - 1) * len(b["long"]), len(b["long"]), b["a"], b["b"]))


def planned_reach(orders: dict, stations: dict, targets: dict, hop: float = RELAY_LY,
                  long_hop: float = STATION_LY) -> dict[str, float]:
    """{star: ly} of every relay the plan will put up: relay and station orders, and the chains of relay targets still
    planning or building (a chain's system may not be ordered yet). Used to fold bridges the plan already makes."""
    out = {s: float(hop) for s in orders or {}}
    for s in stations or {}:
        out[s] = max(out.get(s, 0.0), float(long_hop))
    for t in (targets or {}).values():
        if not isinstance(t, dict) or t.get("status") not in ("planning", "building"):
            continue
        lng = set(t.get("long") or [])
        for s in t.get("chain") or []:
            out[s] = max(out.get(s, 0.0), float(long_hop if s in lng else hop))
    return out


def plan_groups(net: dict, pos: dict[str, Any], planned: dict[str, float]) -> dict[int, int]:
    """{network id: group}: networks that the planned relays ({star: ly}, planned_reach) will join share a group."""
    ns, of = net["nodes"], net["of"]
    parent: dict[Any, Any] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)
    for g in net["networks"]:
        find(("n", g["id"]))
    xyz_all, _ = star_grid(pos)
    pts = []
    for s, r in (planned or {}).items():
        if s in ns:
            continue
        x = xyz_all.get(s) or _xyz(pos.get(s))
        if x is not None:
            pts.append((s, r, x))
    for i, (s, r, x) in enumerate(pts):
        find(("p", s))
        for t, n in ns.items():
            if n.get("xyz") is not None and links(math.dist(x, n["xyz"]), r, n["range"]):
                union(("p", s), ("n", of[t]))
        for s2, r2, x2 in pts[i + 1:]:
            if links(math.dist(x, x2), r, r2):
                union(("p", s), ("p", s2))
    return {g["id"]: find(("n", g["id"])) for g in net["networks"]}


def fold_planned(bridges_: list[dict], groups: dict[int, int]) -> tuple[list[dict], int]:
    """Bridges left once the plan is counted: none between networks the plan already joins, and one (the cheapest) per
    pair of planned groups (owner 2026-12-02: a relay deployed partway along a target's chain got many suggestions to
    link it to places the plan already reaches). (kept, number hidden); bridges_ come cheapest first."""
    seen, out = set(), []
    for b in bridges_:
        ga, gb = groups.get(b["a"], ("n", b["a"])), groups.get(b["b"], ("n", b["b"]))
        k = tuple(sorted((ga, gb), key=repr))
        if ga == gb or k in seen:
            continue
        seen.add(k)
        out.append(b)
    return out, len(bridges_) - len(out)


MAX_CHAIN = 25   # new relays a target's chain may need at most (a relay target, Map › Relays)
MAX_CHAIN_OVERRIDE = 150   # the most a target's own limit (Allow up to, owner 2026-12-01) may raise it to


def target_cap(t: dict | None) -> int:
    """The most new relays a relay target's chain may need: its own limit (`max`, set on Map › Relays) or MAX_CHAIN."""
    try:
        n = int((t or {}).get("max") or 0)
    except (TypeError, ValueError):
        n = 0
    return max(1, min(n, MAX_CHAIN_OVERRIDE)) if n > 0 else MAX_CHAIN


def nearest_hub_node(net: dict, pos: dict[str, Any], target: str) -> tuple[str, float] | None:
    """(system, ly) of the nearest system in a relay network with a hub, straight-line from `target`: why a target
    has no route (a chain needs about ly / 7.5 relays). None when there's no such network or no position."""
    hubs = hub_nets(net)
    xyz_all, _ = star_grid(pos)
    x = xyz_all.get(target.upper())
    if x is None or not hubs:
        return None
    best = None
    for s, n in net["nodes"].items():
        if net["of"].get(s) in hubs and n.get("xyz") is not None:
            d = math.dist(x, n["xyz"])
            if best is None or d < best[1]:
                best = (s, round(d, 1))
    return best


def hub_nets(net: dict) -> set[int]:
    """Ids of the networks with a system hub of yours in them."""
    return {g["id"] for g in net["networks"] if g.get("hubs")}


def chain_to_hub(net: dict, pos: dict[str, Any], target: str, planned: dict[str, float] | None = None,
                 long: bool = False, max_new: int = MAX_CHAIN, avoid: set[str] | frozenset = frozenset()) -> dict | None:
    """The fewest new relays that link `target` to a relay network with a hub in it (a relay target, owner
    2026-11-19: frequently visited systems shouldn't need a replicant there). {linked: True, hub_net} when its system
    already is in one; else {linked: False, stars: [systems needing a new relay, hub side first], long: [those that
    get a long-range station], via: [systems on order already that the chain uses], hub: the hub network's system it
    links to, hub_net, n}; None when no chain of max_new relays or fewer does. `planned` {star: ly}: systems with a
    relay or station on order, used as if up. Never a hub: relays, and a long-range station only where it saves
    STATION_COST relays or more (a station counts as that many). Fewest relays first, then fewest stations, then shortest.
    `avoid`: systems where no new relay can go (no L4/L5 point, ward_orders.no_lagrange)."""
    import heapq
    ns, of = net["nodes"], net["of"]
    hubs = hub_nets(net)
    target = target.upper()
    planned = {s: float(r) for s, r in (planned or {}).items() if s not in ns}
    if target in ns and of[target] in hubs:
        return {"linked": True, "hub_net": of[target], "stars": [], "long": [], "via": [], "n": 0}
    if not hubs:
        return None
    xyz_all, cells = star_grid(pos)
    if target not in xyz_all:
        return None
    hop = float(net.get("hop") or RELAY_LY)
    lh = float(net.get("long_hop") or STATION_LY) if long else 0.0
    kinds = [hop] + ([lh] if lh > hop else [])
    far = max(kinds + [n["range"] for n in ns.values()] + list(planned.values()))
    cost: dict[tuple, tuple] = {}
    prev: dict[tuple, tuple | None] = {}
    heap: list = []
    GOAL = ("", 0.0)
    goal_hub = [""]

    def push(c: tuple, state: tuple, parent: tuple | None) -> None:
        if state not in cost or c < cost[state]:
            cost[state], prev[state] = c, parent
            heapq.heappush(heap, (c, state))
    if target in ns:   # a network of yours without a hub: any of its systems may start the chain
        for s in net["networks"][of[target]]["stars"]:
            push((0, 0, 0.0, 0), (s, ns[s]["range"]), None)
    elif target in planned:
        push((0, 0, 0.0, 0), (target, planned[target]), None)
    elif target in avoid:
        return None
    else:
        for rt in kinds:
            push((STATION_COST if rt == lh else 1, int(rt == lh), 0.0, 1), (target, rt), None)
    end = None
    while heap:
        c, state = heapq.heappop(heap)
        if cost.get(state) != c:
            continue
        if state[0] == "":
            end = state
            break
        s, r = state
        x = xyz_all.get(s) or ns[s]["xyz"]
        for t in _near(cells, x, max(r, far)):
            if t == s:
                continue
            d = math.dist(x, xyz_all[t])
            ly = round(c[2] + d, 3)
            if t in ns:
                if not links(d, r, ns[t]["range"]):
                    continue
                if of[t] in hubs:
                    if GOAL not in cost or (c[0], c[1], ly, c[3]) < cost[GOAL]:
                        push((c[0], c[1], ly, c[3]), GOAL, state)
                        goal_hub[0] = t
                    continue
                push((c[0], c[1], ly, c[3]), (t, ns[t]["range"]), state)
            elif t in planned:
                if links(d, r, planned[t]):
                    push((c[0], c[1], ly, c[3]), (t, planned[t]), state)
            elif c[3] < max_new and t not in avoid:
                for rt in kinds:
                    if links(d, r, rt):
                        st = rt == lh
                        push((c[0] + (STATION_COST if st else 1), c[1] + st, ly, c[3] + 1), (t, rt), state)
    if end is None:
        return None
    walk, c = [], prev[GOAL]
    while c:
        walk.append(c)
        c = prev.get(c)
    stars = [s for s, _ in walk if s not in ns and s not in planned]   # walk runs hub side first
    lng = [s for s, r in walk if s in stars and lh and r == lh]
    via = [s for s, _ in walk if s in planned]
    path = [s for s, _ in walk if s not in ns]   # every system still without a working relay, ordered or not
    path_long = [s for s, r in walk if s in path and lh and r == lh]
    return {"linked": False, "stars": stars, "long": lng, "via": via, "hub": goal_hub[0], "hub_net": of[goal_hub[0]],
            "n": len(stars), "path": path, "path_long": path_long}
