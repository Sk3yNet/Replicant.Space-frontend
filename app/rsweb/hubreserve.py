"""Two-day reserve at each printing hub (Joe 2026-12-21, after SOLARES fell to 11.9k volatiles, -11k in a day, while
FALQUORYX held 328k): logistics keeps each hub's printing spot stocked with about two days of what the hub uses, the way
it stocks hub upkeep and the pile at Riker's shop (logistics.requests `upkeep` rows: the pile is reserved, never a source
for other deliveries, topped up when it runs low).

A hub's use of a resource is what its printing spots lost over the last two days (Dashboard › Hub stockpiles,
hub_inventory_history: every drop counts, deliveries in don't offset it), so prints and charges count. What carriers
loaded there (transport.collected at the spot) is no use of the hub's: it only moved elsewhere (1.620.0; live 2026-12-22
ten freighters loading 5,000 volatiles at SOLARES-BELT-1 made SOLARES's target 46k). The target is DAYS of that use, capped at MAX_QTY; a request is made only once the hub holds less than
LOW_DAYS of it (no 500-unit trickle the moment a print is paid), and it is urgent below URGENT_DAYS."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from .shapes import as_amounts

DAYS = 2.0            # the reserve: two days of use
WINDOW_DAYS = 2.0     # how far back use is measured
LOW_DAYS = 1.5        # topped up once the hub holds less than this many days of use
URGENT_DAYS = 0.5     # below this: an urgent request (tier 1, like hub upkeep)
MIN_DAILY = 200.0     # a resource used less than this a day keeps no reserve (nothing to run dry)
MAX_QTY = 60_000      # cap per resource


def daily_use(hist: dict[str, list[tuple[str, float]]], days: float = WINDOW_DAYS,
              loaded: dict[str, float] | None = None) -> dict[str, float]:
    """{resource: units a day}: the sum of every drop in the window, less what carriers `loaded` there, per day."""
    out: dict[str, float] = {}
    for res, pts in (hist or {}).items():
        lost = sum(max(0.0, float(a[1]) - float(b[1])) for a, b in zip(pts, pts[1:])) - float((loaded or {}).get(res, 0))
        if lost > 0:
            out[res] = lost / days
    return out


def rows(spots: dict[str, list[str]], hist: dict[str, dict[str, list[tuple[str, float]]]],
         inventory: dict[str, dict], loaded: dict[str, dict[str, float]] | None = None) -> list[dict]:
    """Upkeep-shaped rows {code, location, target, urgent, label} for the hubs running low. The reserve is kept at
    the hub's printing spot that holds the most."""
    out = []
    for hub, locs in sorted((spots or {}).items()):
        locs = [l for l in locs or [] if l]
        if not locs:
            continue
        piles = {l: as_amounts(inventory.get(l) or {}) for l in locs}
        loc = max(locs, key=lambda l: (sum(piles[l].values()), l))
        have = {}
        for p in piles.values():
            for r, q in p.items():
                have[r] = have.get(r, 0.0) + q
        use = {r: q for r, q in daily_use(hist.get(hub) or {}, loaded=(loaded or {}).get(hub)).items() if q >= MIN_DAILY}
        low = {r: q for r, q in use.items() if have.get(r, 0.0) < LOW_DAYS * q}
        if not low:
            continue
        # the pile at `loc` is what logistics tops up: the hub's other spots count toward the target
        target = {r: round(min(MAX_QTY, DAYS * q) - (have.get(r, 0.0) - piles[loc].get(r, 0.0)))
                  for r, q in low.items()}
        target = {r: q for r, q in target.items() if q > piles[loc].get(r, 0.0)}
        if not target:
            continue
        days = min(have.get(r, 0.0) / use[r] for r in low)
        out.append({"code": f"reserve:{hub}", "location": loc, "target": target, "urgent": days < URGENT_DAYS,
                    "label": f"2-day reserve at {hub} ({', '.join(sorted(low))} left for {days:.1f} days)"})
    return out


async def loaded(db, spots: dict[str, list[str]], since: str) -> dict[str, dict[str, float]]:
    """{hub: {resource: units}} carriers loaded at the hub's printing spots since `since` (transport.collected)."""
    out: dict[str, dict[str, float]] = {}
    first = await db.seq_since(since) if spots else 0
    for hub, locs in (spots or {}).items():
        for loc in [l for l in locs or [] if l]:
            for r in await db.fetchall("SELECT payload FROM events WHERE location = ? AND event = 'transport.collected' "
                                       "AND seq > ? AND received_at >= ?", (loc, first, since)):
                try:
                    got = (json.loads(r["payload"] or "{}") or {}).get("resources") or {}
                except (TypeError, ValueError):
                    continue
                tot = out.setdefault(hub, {})
                for res, q in as_amounts(got).items():
                    tot[res] = tot.get(res, 0.0) + q
    return out


def since_iso(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=WINDOW_DAYS)).isoformat(timespec="seconds")
