"""Relay rollout (Map › Relays): a relay in every system, nearest the designated seed systems first.

The engine stage relay_rollout_pass keeps as many relay orders open as the logistics vessels with a replicant aboard
have free hold slots (capacity; at least one), with no other cap (owner 2026-10-20). ward_orders.py does the work:
activate an idle one there, else send a spare, else print one in range; the loadout pass then fills a carrier's hold
with relays bound for several systems and drops them nearest first. When one finishes or fails it orders the next system in
line. Chained (the default), only a system within 7.5 ly of a working relay or hub of yours, a relay on order or a seed
is next in line, so the network grows outward in one piece. A system whose order fails (no spare and no factory in
range, or nothing got there before the order expired) is skipped until you retry it; after MAX_STREAK failures in a row the rollout pauses (nothing can get a relay
anywhere).

Each seed has its own radius (radii: {seed: ly}, owner 2026-10-24: SOLARES needs far less than FALQUORYX); a seed without
one uses radius, the default. A system is in line when it lies within some seed's radius, and counts for the nearest such seed.

State in kv "relay_rollout": {on, seeds: [star], radius, radii, chained, capacity (last seen), ordered: {star: at}, skipped: {star: why},
done: int, streak: failures in a row, by, paused: relay prints stopped (owner 2026-10-25: Pause cancels every relay print not
started yet and no ward order prints a relay until Start), long: use deep space relay stations (10 ly) where no relay
chain reaches (owner 2026-10-29), also for the bridges on Map › Relays}.
"""
from __future__ import annotations

import math
from typing import Any

from .relaynet import RELAY_LY, _grid, _near

KV = "relay_rollout"
# Relay targets (Map › Relays, owner 2026-11-19): systems you visit often get the chain of relays that links them to a
# relay network with a hub of yours (relaynet.chain_to_hub), so commands reach them with no replicant there. kv
# "relay_targets": {star: {at, by, status (planning | building | linked | no_route), chain, long, via, hub, waiting,
# failed: {star: why}, checked, linked_at}}. Kept until removed: a chain that breaks later is ordered again.
TARGETS_KV = "relay_targets"
MAX_STREAK = 5
BATCH = 25        # most relay orders one pass places: a jump in free hold slots fills over a few ticks, the lock
                  # released between (2026-12-29: 145 orders in one pass held the engine 12 min)
DEFAULTS = {"on": False, "seeds": [], "radius": 50.0, "radii": {}, "chained": True, "capacity": 0, "ordered": {}, "skipped": {},
            "done": 0, "streak": 0, "by": "", "paused": False, "long": False}


def state(raw: dict | None) -> dict:
    out = {**DEFAULTS, **(raw or {})}
    out["ordered"] = dict(out.get("ordered") or {})
    out["skipped"] = dict(out.get("skipped") or {})
    out["radii"] = {k: float(v) for k, v in (out.get("radii") or {}).items() if k in out["seeds"]}
    return out


def queue(seeds: list[str], pos: dict[str, Any], have: set[str], ordered: set[str], skipped: set[str],
          radius: float, chained: bool, limit: int | None = None, radii: dict[str, float] | None = None,
          ranges: dict[str, float] | None = None, hop: float = RELAY_LY, long_hop: float = 0.0,
          grid: tuple[dict, dict] | None = None) -> list[dict]:
    """Systems still without a relay, in rollout order: [{star, ly (to the nearest seed), seed, kind}], nearest first.
    A seed's reach is radii[seed], else radius; a system counts for the nearest seed whose reach it lies in.
    Chained: only those within a relay's hop of a system that has one, has one on order, or is a seed, growing outward
    as each is reached (the order the rollout would go in if every order succeeded). `ranges`: how far what's there (or
    on order) reaches, {star: ly}, else `hop` (a link needs either end in reach: relaynet.links). With `long_hop` (the
    long-range station's reach), a system no relay chain reaches but a station's hop does comes after every relay one:
    kind "station". `grid`: _grid(pos) worked out already (relaynet.star_grid), so a caller in a thread only reads."""
    xyz_all, cells = grid or _grid(pos)
    seed_xyz = [(s, xyz_all[s]) for s in seeds if s in xyz_all]
    if not seed_xyz:
        return []

    reach = {s: float((radii or {}).get(s, radius)) for s, _ in seed_xyz}

    def nearest_seed(x: tuple) -> tuple[str, float] | None:
        inside = [(s, d) for s, y in seed_xyz if (d := math.dist(x, y)) <= reach[s] + 1e-9]
        return min(inside, key=lambda t: t[1]) if inside else None

    todo: dict[str, tuple[str, float]] = {}
    for s, x in xyz_all.items():
        if s in have or s in ordered or s in skipped:
            continue
        if (hit := nearest_seed(x)):
            todo[s] = hit
    rank = lambda s: (todo[s][1], s)  # noqa: E731
    kind: dict[str, str] = {}
    if not chained:
        out = sorted(todo, key=rank)
    else:   # a frontier search: always the nearest-to-a-seed system that touches what's already there or planned
        import heapq
        rng = {s: float((ranges or {}).get(s) or hop) for s in have | ordered if s in xyz_all}
        reached = set(rng) | {s for s, _ in seed_xyz}
        for s, _ in seed_xyz:
            rng.setdefault(s, hop)
        long_hop = long_hop if long_hop > hop else 0.0
        heap: list[tuple] = []
        best: dict[str, tuple] = {}   # the best way found to each system: (0 relay | 1 station, ly, star)

        def offer(t: str, item: tuple) -> None:
            if t in todo and t not in kind and (t not in best or item < best[t]):
                best[t] = item
                heapq.heappush(heap, item)

        def push_near(s: str) -> None:
            x, r = xyz_all[s], rng[s]
            for t in _near(cells, x, max(r, hop, long_hop)):
                if t not in todo:
                    continue
                d = math.dist(x, xyz_all[t])
                if d <= max(r, hop) + 1e-9:
                    offer(t, (0, *rank(t)))
                elif long_hop and d <= long_hop + 1e-9:
                    offer(t, (1, *rank(t)))
        for s in [s for s, _ in seed_xyz if s in todo]:   # a seed without a relay goes first
            offer(s, (0, *rank(s)))
        for s in reached:
            push_near(s)
        out = []
        while heap and (limit is None or len(out) < limit):
            item = heapq.heappop(heap)
            s = item[2]
            if s in kind or best.get(s) != item:
                continue
            station = item[0] == 1
            kind[s] = "station" if station else "relay"
            out.append(s)
            rng[s] = long_hop if station else hop
            push_near(s)
    if limit is not None:
        out = out[:limit]
    return [{"star": s, "ly": round(todo[s][1], 2), "seed": todo[s][0], "kind": kind.get(s, "relay")} for s in out]


def capacity(devices: list[dict], logistics_tags: set[str], free) -> int:
    """Free hold slots on logistics vessels with a replicant aboard (hosted, or its matrix riding in them): the relays
    that can be on their way at once. `free(device)` gives a carrier's free slots (loadouts._free)."""
    from .logistics import riding_hosts
    hosts = {d["device_code"]: (d.get("hosting_replicant") or {}).get("replicant_code") or "?" for d in devices
             if d.get("hosting_replicant")}
    escorts = riding_hosts(devices, hosts)
    return sum(max(0, int(free(d))) for d in devices
               if d.get("device_code") in escorts and logistics_tags & set(d.get("tags") or [])
               and "surge" in (d.get("features") or []))
