"""Wormhole gates (game story, 2026-11-17 07:08 UTC, Kepler: "The corridor is open"). A vessel entering the DELTA gate
(the aperture at DELTA-OBJ-2, where the crystal seeds went) emerges at TWAFFY with no transit time. One way only: DELTA to
TWAFFY. The game takes the gate when the trip's `via` names the gate location (owner 2026-11-17).
Since 2026-12-03 08:25 UTC (Kepler, "Bidirectional corridor established") it works both ways: TWAFFY to DELTA as well.

Any trip between the Delta sector (DELTA is ~28,900 ly from the home sector, TWAFFY ~270 ly from Sol) and the rest is
offered the gate when the catalog says the route through it is much shorter than the straight line; the game's previews
then decide (Engine._gate_via), like hub routes (hubroute.py). Automated trips take it too since the way back opened
(they never did while it was one way, owner 2026-11-19).

route_ly is the distance every planner ranks and limits by (logistics reach, carrier choice, hub balance, supply range):
the gate route when it's shorter, plus GATE_PENALTY_LY, so carriers in a request's own region come first (Joe
2026-12-03: "weighted preference to use ships in their own region because TWAFFY is quite out of the way")."""
from __future__ import annotations

import math
from typing import Any

from .pathing import xyz

# (gate star, gate location, the star it leads to). The TWAFFY end's location is a guess (TWAFFY-OBJ-1, unverified
# live 2026-12-03): the game's preview decides, so a wrong one only means the gate isn't used from that side.
GATES: tuple[tuple[str, str, str], ...] = (("DELTA", "DELTA-OBJ-2", "TWAFFY"), ("TWAFFY", "TWAFFY-OBJ-1", "DELTA"))
# when each gate opened: sector-range refusals before this were measured without it
OPENED = {"DELTA-OBJ-2": "2026-11-17T07:08:42+00:00", "TWAFFY-OBJ-1": "2026-12-03T08:25:26+00:00"}
GATE_PENALTY_LY = 300.0                # what crossing a gate counts for in route_ly (same-region carriers first)
LONG_LY = 1000.0                       # only trips longer than this straight line can gain from a gate
MIN_SAVING_LY = 100.0                  # a route through a gate must save this much
MIN_SAVING_PART = 0.25                 # and this part of the straight line


def _d(a: str, b: str, pos: dict[str, Any]) -> float | None:
    if a == b:
        return 0.0
    pa, pb = xyz(pos.get(a)), xyz(pos.get(b))
    return math.dist(pa, pb) if pa and pb else None


def gate_for(origin: str, dest: str, pos: dict[str, Any]) -> tuple[str, str, str] | None:
    """The gate a trip between two systems should take (the best estimate), or None: when no gate route is shorter by
    MIN_SAVING_LY and MIN_SAVING_PART, or positions are missing."""
    if not origin or not dest or origin == dest:
        return None
    direct = _d(origin, dest, pos)
    if direct is None:
        return None
    best = None
    for g in GATES:
        a, b = _d(origin, g[0], pos), _d(g[2], dest, pos)
        if a is None or b is None or dest == g[0]:
            continue
        ly = a + b
        if direct - ly >= max(MIN_SAVING_LY, MIN_SAVING_PART * direct) and (best is None or ly < best[0]):
            best = (ly, g)
    return best[1] if best else None


def route_ly(a: str, b: str, pos: dict[str, Any]) -> float:
    """The distance planners rank and limit by: the straight line, or the route through a gate plus GATE_PENALTY_LY when
    that's shorter. 1e9 when a star has no position (as the planners' own distance helpers had it)."""
    if a == b:
        return 0.0
    pa, pb = xyz(pos.get(a) or None), xyz(pos.get(b) or None)
    if not pa or not pb:
        return 1e9
    d = math.dist(pa, pb)
    if d <= LONG_LY:
        return d
    for g in GATES:
        if b == g[0]:
            continue
        p0, p2 = xyz(pos.get(g[0]) or None), xyz(pos.get(g[2]) or None)
        if p0 and p2:
            d = min(d, math.dist(pa, p0) + math.dist(p2, pb) + GATE_PENALTY_LY)
    return d


def ly(origin: str, dest: str, pos: dict[str, Any]) -> float | None:
    """The distance a trip origin → dest covers at the surge pace: the straight line, or through a gate when that's
    shorter (one way: dest → origin may be far longer)."""
    direct = _d(origin, dest, pos)
    g = gate_for(origin, dest, pos)
    if g:
        return (_d(origin, g[0], pos) or 0.0) + (_d(g[2], dest, pos) or 0.0)
    return direct


def stale_far(leg: str, entry: Any, pos: dict[str, Any]) -> bool:
    """A remembered sector-range refusal (kv sector_far, "FROM>TO") from before the gate it would take opened, on a leg a
    gate now shortens: it no longer counts (the job runner measures the trip again, through the gate)."""
    at = entry.get("at") if isinstance(entry, dict) else entry
    a, _, b = str(leg).partition(">")
    g = gate_for(a, b, pos)
    return bool(at) and g is not None and str(at) < OPENED.get(g[1], "")
