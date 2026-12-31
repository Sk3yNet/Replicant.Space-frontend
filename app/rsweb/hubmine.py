"""Hub-anchored mining homes (Joe 2026-12-30): a mining fleet's home is only where it works now. Its output goes to the
nearest hub (a fleet that takes materials in: `supply_to`), so any scanned system in a populated relay network can be
its next home, scored for the hub nearest to it:

    score = prospects.score with that hub's wants (what its own waiting prints lack beyond its own stockpile, and
            resources well below its other stocks) and the distance to that hub as the access part (the haul)

Before this, a fleet's next home was scored with the account-wide wants and the distance from its current home, so
fleets drifted away from the hubs (Miner_1 and Miner_7 ~43 ly from FALQUORYX on 12-30) while only conductive was short.

The preview (kv `hub_mining_preview`, Mining prospects page) lists the best systems per hub and what each fleet would
do. With the switch on (kv `hub_mining` {"on": true}):
  - a dry home's next home is picked from these scores, with no heading cone and no stay-within radius;
  - a candidate's score drops TRIP_COST per hour of the move from the fleet's home (LY_PER_HOUR), so a far system
    must gain more than a near one;
  - a fleet that has been home STAY_HOURS and isn't dry moves when a free system scores at least BETTER × its home
    (the margin pays for the trip: about half a day's output), one such move at a time across all fleets: the fleets
    claim systems in turn, biggest gain first, and the first one in that order moves.
"""
from __future__ import annotations

import math
from typing import Any

from . import prospects as pr

KV = "hub_mining"
KV_PREVIEW = "hub_mining_preview"
BETTER = 1.5          # a working home is left only for a system scoring this many times more
STAY_HOURS = 24.0     # ... and only after this long there
TOP = 6               # systems listed per hub in the preview
TRIP_COST = 1.0       # score points per hour of the move (Joe 2026-12-31: free movement, but a far pick must gain
                      # more; Miner_1 would have flown 410 ly to WOAMAOMOI, 49, past ITHVALAI, 48, 13 ly away)
LY_PER_HOUR = 72.0    # surge at 50 s/ly (logistics.SECTOR_RANGE_LY / SECTOR_RANGE_H)


def with_trip(rows: list[dict], home: str, pos: dict) -> list[dict]:
    """`rows` with each score less TRIP_COST per hour of the trip from `home` (through a gate when shorter); the score
    before that goes in `raw`, the hours in `trip_h`. A star without a position keeps its score (pathing.choose's
    sector check decides about it)."""
    from .wormhole import route_ly
    out = []
    for r in rows:
        ly = route_ly(home, r["star"], pos) if pos.get(home) and pos.get(r["star"]) else None
        if r.get("score") is None or ly is None:
            out.append(r)
            continue
        h = ly / LY_PER_HOUR
        out.append({**r, "raw": r["score"], "trip_h": round(h, 1), "score": round(r["score"] - TRIP_COST * h, 1)})
    return out


def hubs(fleets: list[dict]) -> dict[str, str]:
    """{hub star: receiving fleet's name}."""
    from .fleets import destinations
    return {f["home"]: f.get("name") or f["id"] for f in destinations(fleets)}


def nearest(star: str, hub_stars: list[str], xyz: dict[str, tuple]) -> tuple[str | None, float | None]:
    p = xyz.get(star)
    best: tuple[str | None, float | None] = (None, None)
    for h in hub_stars:
        q = xyz.get(h)
        if p and q:
            d = math.dist(p, q)
            if best[1] is None or d < best[1]:
                best = (h, d)
    return best


def hub_wants(hub_stars: list[str], hub_totals: dict[str, dict], waiting_at: list[tuple[str, dict]],
              xyz: dict[str, tuple]) -> dict[str, dict[str, float]]:
    """Per hub, how much it wants each resource (0–1): what the waiting prints in its area (each factory counts for its
    nearest hub) need beyond the hub's own stockpile, and a resource well under the hub's other stocks."""
    costs: dict[str, list[dict]] = {h: [] for h in hub_stars}
    for star, cost in waiting_at:
        h = star if star in costs else nearest(star, hub_stars, xyz)[0]
        if h:
            costs[h].append(cost)
    out = {}
    for h in hub_stars:
        tot = {r: float(v or 0) for r, v in (hub_totals.get(h) or {}).items()}
        want = pr.print_short(tot, costs[h])
        vals = sorted(tot.get(r, 0.0) for r in pr.RESOURCES)
        mid = vals[len(vals) // 2]
        for r in pr.RESOURCES:
            low = mid / 3
            if low and tot.get(r, 0.0) < low:   # 0.4 just under a third of the median stock, 1.0 when none is left
                want[r] = max(want[r], 0.4 + 0.6 * (1 - tot.get(r, 0.0) / low))
        out[h] = {r: round(v, 2) for r, v in want.items()}
    return out


def score_all(inp: dict, devices: list[dict], hub_stars: list[str], wants: dict[str, dict], reach: set[str] | None,
              relay_of: Any = None) -> list[dict]:
    """Every scanned system (in `reach` when given) scored for its nearest hub, best first. Homes of other fleets are
    scored too (status "ok"): pathing.choose skips them through pathing.taken, and a fleet's own home needs its score."""
    from . import outposts
    rows = []
    for star, scan in inp["scanned"].items():
        if reach is not None and star not in reach:
            continue
        h, d = nearest(star, hub_stars, inp["xyz"])
        if not h:
            continue
        relay = relay_of(star) if relay_of else bool(outposts.deployed_in(devices, star, "relay"))
        r = pr.score(star, scan, inp["resources"].get(star), inp["viability"], d, relay, wants.get(h),
                     star in inp["warded"])
        r["hub"] = h
        rows.append(r)
    rows.sort(key=lambda r: (r["status"] != "ok", -(r["score"] or 0), r["distance"] if r["distance"] is not None else 1e9))
    return rows


def preview(fleets: list[dict], rows: list[dict], hub_names: dict[str, str], wants: dict[str, dict], on: bool,
            verdicts: dict[str, dict], at: str) -> dict:
    """What the Mining prospects page shows: the best free systems per hub and each fleet's verdict."""
    from . import pathing as pa
    held = pa.taken({"id": None}, fleets)
    per: dict[str, dict] = {h: {"fleet": n, "wants": {r: v for r, v in (wants.get(h) or {}).items() if v > 0}, "top": []}
                            for h, n in hub_names.items()}
    for r in rows:
        if r["status"] != "ok" or r.get("barren") or not r.get("score") or r["hub"] not in per:
            continue
        top = per[r["hub"]]["top"]
        if len(top) < TOP:
            top.append({"star": r["star"], "score": r["score"], "ly": r["distance"], "held": held.get(r["star"]),
                        "why": [x for x in r.get("reasons") or [] if not x.endswith(" ly")][:3]})
    return {"at": at, "on": on, "better": BETTER, "stay_hours": STAY_HOURS, "hubs": per,
            "fleets": sorted(verdicts.values(), key=lambda v: v.get("rank") or 0)}
