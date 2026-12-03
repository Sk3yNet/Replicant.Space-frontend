"""Stockpile at Riker's shop (Joe 2026-12-03): resources kept at his shop's location so that buying only takes a
replicant sent there. Riker's shop (043CA0A9, Riker's Lunar Supplies at SOL-3-1) prices every listing in resources
(e.g. 100 structural + 100 volatiles for a belt surveyor) and restocks daily with new prices.

kv "shop_stockpile" {on, floor: {resource: qty}, units}. The target per resource is the larger of its floor and what
buying `units` of each of today's listings would cost (summed over listings). Logistics keeps the pile there at the
target like hub upkeep (logistics.requests `upkeep` rows): the pile is reserved, never a source for other deliveries,
never returned, and consolidation leaves it alone. Approved trades there pay from it and it is topped up again."""
from __future__ import annotations

import math
from typing import Any

from .autobuy import rikers_shops
from .shapes import as_amounts

KV = "shop_stockpile"
FALLBACK_LOCATION = "SOL-3-1"
RESOURCES = ["structural", "conductive", "silicates", "carbon", "volatiles", "rares"]
DEFAULT_FLOOR = {"structural": 500, "conductive": 500, "silicates": 500, "carbon": 500, "volatiles": 500, "rares": 0}
DEFAULT_UNITS = 3
MAX_QTY = 100_000


def _num(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) and x >= 0 else default


def settings(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    floor = raw.get("floor") if isinstance(raw.get("floor"), dict) else DEFAULT_FLOOR
    return {"on": bool(raw.get("on", True)),
            "floor": {r: min(MAX_QTY, int(_num(floor.get(r)))) for r in RESOURCES if _num(floor.get(r)) >= 1},
            "units": min(50, int(_num(raw.get("units"), DEFAULT_UNITS)))}


def location(shops: dict[str, dict]) -> str:
    """Riker's shop location (the first of his shops you know), else SOL-3-1."""
    return next((t.get("location") for _, t in sorted(shops.items()) if t.get("location")), None) or FALLBACK_LOCATION


def listing_cost(shops: dict[str, dict], units: int) -> dict[str, float]:
    """What buying up to `units` of each listing with stock left would cost, per resource."""
    out: dict[str, float] = {}
    for t in shops.values():
        for tr in t.get("trades") or []:
            if not isinstance(tr, dict):
                continue
            stock = tr.get("current_stock")
            n = units if stock is None else min(units, int(_num(stock)))
            for r, q in (((tr.get("criteria") or {}).get("resources")) or {}).items():
                if n > 0 and _num(q) > 0:
                    out[r] = out.get(r, 0.0) + _num(q) * n
    return out


def targets(cfg: dict, shops: dict[str, dict]) -> dict[str, float]:
    cost = listing_cost(shops, cfg["units"])
    out = {r: max(float(cfg["floor"].get(r) or 0), cost.get(r, 0.0)) for r in set(cfg["floor"]) | set(cost)}
    return {r: q for r, q in sorted(out.items()) if q >= 1}


def rows(cfg: dict, traders: dict[str, dict]) -> list[dict]:
    """The logistics row (shaped like wardhub.upkeep_rows) for the stockpile, or none when it's off."""
    if not cfg["on"]:
        return []
    shops = rikers_shops(traders)
    t = targets(cfg, shops)
    if not t:
        return []
    loc = location(shops)
    return [{"code": "riker-stock", "location": loc, "target": t, "urgent": False,
             "label": f"stockpile at Riker's shop ({loc})"}]


def view(cfg: dict, traders: dict[str, dict], inventory: dict[str, dict]) -> dict:
    """For the Shop page card: location, rows of resource / floor / listings / target / here."""
    shops = rikers_shops(traders)
    loc = location(shops)
    cost = listing_cost(shops, cfg["units"])
    t = targets(cfg, shops)
    here = as_amounts(inventory.get(loc) or {})
    return {"location": loc, "cfg": cfg, "known": bool(shops),
            "read_at": max((s.get("read_at") or s.get("seen_at") or "" for s in shops.values()), default=""),
            "rows": [{"resource": r, "floor": cfg["floor"].get(r, 0), "listings": round(cost.get(r, 0)),
                      "target": round(t.get(r, 0)), "here": round(_num(here.get(r)))} for r in RESOURCES]
                    + [{"resource": r, "floor": 0, "listings": round(cost[r]), "target": round(t.get(r, 0)),
                        "here": round(_num(here.get(r)))} for r in sorted(cost) if r not in RESOURCES]}
