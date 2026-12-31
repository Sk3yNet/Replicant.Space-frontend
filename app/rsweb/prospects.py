"""Mining prospects: how good a system would be to send a mining fleet to, from what the app already knows.

score (0–100) = richness (≤40)  the best belt's mining rate: each resource's yield (scarce 1 … rich 10, the game's "up
                                 to 10× more") × the belt's density (fewer gaps between mining cycles), weighted by how
                                 scarce the resource usually is (rares 3, volatiles 2.5 … structural 1: rare-rich belts
                                 rate high); a resource waiting prints need (or you're short of) weighs up to 4× (WANT_WEIGHT)
              + proven (≤25)    known site quantities, open sites, salvage
              + staying (≤15)   belt viability: can survey drones re-open sites as fast as they close
              + access (≤20)    distance from where the fleet starts; −5 without a relay of yours there (a replicant
                                 has to ride with the fleet)
Not scored (with a reason instead): another player's ward or hub there (nothing of ours can mine it), a stationed fleet's home
with miners (only that fleet works it; its score goes in review_score for the Prospects page), and systems with no scan yet ("survey first").
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Any

from .targets import GOOD_LEVELS, LEVELS

log = logging.getLogger("rsweb.prospects")

DENSITY = {"dense": 1.0, "moderate": 0.85, "sparse": 0.65}   # guesses: the game doesn't say how long the gaps are
YIELD = {"scarce": 1, "low": 2, "moderate": 4, "high": 7, "abundant": 8.5, "rich": 10}   # per mining tick, relative ("up to 10×")
RARITY = {"structural": 1.0, "silicates": 1.2, "carbon": 1.2, "conductive": 1.5, "volatiles": 2.5, "rares": 3.0}
VERDICT = {"ok": 15, "watch": 8, "consider moving": 3}   # anything else (learning, untracked…) is unknown: 8
# how much more a wanted resource weighs at full want (owner 2026-10-22: fleets should go where the materials the
# waiting prints lack are; it was 0.35)
WANT_WEIGHT = 3.0
RESOURCES = ["structural", "conductive", "silicates", "carbon", "volatiles", "rares"]


# this much salvage counts like a middling belt (richness 20 of 40). Joe 2026-12-18: salvage-only homes ran dry in 3-6 h
# (5,000 salvage) and fleets kept moving; a move is only worth it for about a day of work (~1,000 an hour per fleet)
SALVAGE_FULL = 25000
SALVAGE_ONLY_STAYING = 3.0   # a salvage-only home doesn't last: staying power as "consider moving"

def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def _dist(a: dict | None, b: dict | None) -> float | None:
    if not a or not b:
        return None
    return math.sqrt(sum((float(a.get(k) or 0) - float(b.get(k) or 0)) ** 2 for k in ("x", "y", "z")))


def score(star: str, scan: dict | None, res: dict | None, viability: list[dict], distance: float | None, relay: bool,
          wanted: dict[str, float] | None = None, warded: bool = False, stationed: str | None = None) -> dict:
    """One system's prospect: {star, score (None when not scored), parts, reasons, status, best (resources)}."""
    out: dict[str, Any] = {"star": star, "score": None, "parts": {}, "reasons": [], "status": "ok", "best": [],
                           "distance": None if distance is None else round(distance, 1)}
    if warded:
        out.update(status="warded", reasons=["another player's ward or hub — nothing of ours can mine here"])
        return out
    if stationed:
        # scored for review only (Prospects page: review_score); score stays None so no mission or path picks it
        r = score(star, scan, res, viability, distance, relay, wanted)
        out.update(status="stationed", review_score=r["score"], parts=r["parts"], best=r["best"],
                   reasons=[f"home of {stationed} — only that fleet works it"] + r["reasons"])
        return out
    belts = ((scan or {}).get("asteroid_belt") or {}).get("belts") or []
    if not scan:
        out.update(status="unscanned", reasons=["no scan yet — survey first"])
        return out
    wanted = wanted or {}
    # richness: the best belt's rate, every resource's yield weighted by its rarity × (1 + WANT_WEIGHT × how much you want it)
    rich, best_belt = 0.0, None
    for b in belts:
        lv = {r: YIELD[l] for r, l in (b.get("resources") or {}).items() if l in YIELD}
        if not lv:
            continue
        w = {r: RARITY.get(r, 1.0) * (1 + WANT_WEIGHT * min(1.0, max(0.0, wanted.get(r, 0.0)))) for r in set(RARITY) | set(lv)}
        val = sum(lv.get(r, 0) * w[r] for r in w) / (10 * sum(w.values())) * DENSITY.get(str(b.get("density") or ""), 0.85)
        if val > rich:
            rich, best_belt = val, b
    parts = {"richness": round(40 * rich, 1)}
    if best_belt:
        top = sorted(((r, l) for r, l in (best_belt.get("resources") or {}).items() if l in GOOD_LEVELS),
                     key=lambda x: -LEVELS.index(x[1]))
        out["best"] = [r for r, _ in top]
        if top:
            out["reasons"].append(", ".join(f"{l} {r}" for r, l in top[:3]))
        if best_belt.get("density"):
            out["reasons"].append(f"{best_belt['density']} belt")
        if (best_belt.get("resources") or {}).get("rares") in GOOD_LEVELS:
            out["reasons"].append("good rares")
        hit = [r for r, _ in top if wanted.get(r, 0) > 0.3]
        if hit:
            out["reasons"].append(f"has what you're short of ({', '.join(hit)})")
    elif belts:
        out["reasons"].append("belt resources not read yet")
    else:
        out["reasons"].append("no asteroid belt" + (" — salvage only" if (res or {}).get("salvageable") else ""))
    # proven: what's been measured
    res = res or {}
    mineable, salvageable = float(res.get("mineable") or 0), float(res.get("salvageable") or 0)
    open_sites = sum(1 for s in res.get("sites") or [] if not s.get("depleted"))
    parts["proven"] = round(15 * min(1.0, mineable / 5000) + 5 * min(1.0, open_sites / 5) + 5 * min(1.0, salvageable / 2000), 1)
    if mineable or open_sites:
        out["reasons"].append(f"{open_sites} open site(s)" + (f", {int(mineable):,} known" if mineable else ""))
    if salvageable:
        out["reasons"].append(f"{int(salvageable):,} salvage")
        # salvage is mining work too (owner 2026-10-19): a system with plenty of it ranks like a middling belt, so a
        # salvage-only system can be a fleet's next home
        parts["richness"] = max(parts["richness"], round(40 * 0.5 * min(1.0, salvageable / SALVAGE_FULL), 1))
    # staying power: belt viability verdicts (unknown counts as middling)
    verdicts = [v.get("verdict") for v in viability if star_of(v.get("belt")) == star]
    parts["staying"] = float(max((VERDICT.get(v, 8) for v in verdicts), default=8))
    if not belts and salvageable:
        parts["staying"] = SALVAGE_ONLY_STAYING
    if not belts and not salvageable:
        out["barren"] = True   # nothing a mining fleet can work: no belt, no salvage (pathing.choose skips it)
    if verdicts and all(v == "consider moving" for v in verdicts):
        out["reasons"].append("its searches have slowed down")
    # access
    acc = 20 * max(0.0, 1 - distance / 30) if distance is not None else 8.0
    if not relay:
        acc -= 5
        out["reasons"].append("no relay of yours — a replicant must ride along")
    parts["access"] = round(max(0.0, acc), 1)
    if distance is not None:
        out["reasons"].append(f"{distance:.1f} ly")
    out["parts"] = parts
    out["score"] = round(sum(parts.values()))
    return out


def print_short(totals: dict[str, float], waiting_costs: list[dict[str, float]]) -> dict[str, float]:
    """What waiting prints need beyond your stock, 0.4–1 per resource short (0 when not short)."""
    want = {r: 0.0 for r in RESOURCES}
    need: dict[str, float] = {}
    for cost in waiting_costs:
        for r, q in cost.items():
            need[r] = need.get(r, 0.0) + float(q or 0)
    for r, q in need.items():
        have = float(totals.get(r) or 0)
        if q > have:
            want[r] = max(want.get(r, 0.0), min(1.0, (q - have) / max(q, 1)) * 0.6 + 0.4)
    return want


def belt_resources(scan: dict | None, belt: str | None = None) -> list[str]:
    """The resources a system's belt offers (any level), from its scan: `belt`'s own, else every belt's."""
    belts = ((scan or {}).get("asteroid_belt") or {}).get("belts") or []
    mine = [b for b in belts if b.get("designation") == belt] or belts
    return sorted({r for b in mine for r, lv in (b.get("resources") or {}).items() if lv in YIELD})


DRONE_TILT = 3.0   # a fully short resource gets this much more of a controller's maintain_ratios share than the rest


def print_ratios(offered: list[str], short: dict[str, float]) -> dict[str, float] | None:
    """maintain_ratios for a mining controller whose belt offers `offered`: every resource a share, the ones waiting
    prints lack (print_short) up to DRONE_TILT more (owner 2026-10-22). None when the belt has none of them."""
    if not any((short.get(r) or 0) > 0 for r in offered):
        return None
    w = {r: 1 + DRONE_TILT * float(short.get(r) or 0) for r in offered}
    tot = sum(w.values())
    return {r: round(v / tot, 2) for r, v in sorted(w.items())}


def wanted_from(totals: dict[str, float], series: dict[str, list[float]], waiting_costs: list[dict[str, float]]) -> dict[str, float]:
    """How much you want each resource, 0–1: what waiting prints need beyond your stock, then a falling or low stockpile."""
    want = print_short(totals, waiting_costs)
    vals = [float(totals.get(r) or 0) for r in RESOURCES]
    mid = sorted(vals)[len(vals) // 2] if vals else 0
    for r in RESOURCES:
        s = series.get(r) or []
        if len(s) > 1 and s[-1] < s[0]:
            want[r] = max(want[r], min(0.6, (s[0] - s[-1]) / max(s[0], 1) * 3))   # falling over 48 h
        if mid and float(totals.get(r) or 0) < mid / 3:
            want[r] = max(want[r], 0.4)                                            # well below your other stocks
    return want


_INPUTS: dict[int, tuple[float, Any, tuple, dict]] = {}   # id(db) -> (when, db, signature, inputs)
INPUTS_TTL = 60.0


async def rank_inputs(db, eng, devices: list[dict]) -> dict:
    """What every ranking needs whatever the origin: positions, warded systems, stationed homes, viability, what you
    want, and each scanned system's scan and resources. system_resources reads the events table per system (about
    0.15 s for a busy one with a few hundred thousand events), and the Fleets page ranks from each mining fleet's
    home, so this is worked out once and kept for a minute."""
    import time
    sig = (await db.kv_updated("stars"), await db.kv_updated("devices"), await db.kv_updated("fleets"),
           await db.kv_updated("loadouts"), await db.systems_ver(), len(devices))
    hit = _INPUTS.get(id(db))
    if hit and hit[1] is db and hit[2] == sig and time.monotonic() - hit[0] < INPUTS_TTL:
        return hit[3]
    if getattr(db, "role", "") != "web":
        return await _work_inputs(db, eng, devices, sig)
    # the page process: one refresh at a time, shared by every page, and the last answer served while it runs
    # (2026-12-31: two reloads of Mining prospects each worked it all out at once, minutes each, and every other page
    # waited behind their reads until one timed out)
    task = _RUNNING.get(id(db))
    if task is None or task.done():
        from .db import detached_task
        task = _RUNNING[id(db)] = detached_task(_work_inputs(db, eng, devices, sig), "prospect-inputs")
        task.add_done_callback(lambda t: t.cancelled() or t.exception() is None
                               or log.warning("prospect inputs failed: %s", t.exception()))
    if hit and hit[1] is db:
        return hit[3]
    return await asyncio.shield(task)


_RUNNING: dict[int, Any] = {}   # id(db) -> the page process's task working the inputs out


def inputs_pending(db) -> bool:
    """The page process has no inputs yet and is working them out (the first Mining prospects load after a restart)."""
    hit = _INPUTS.get(id(db))
    task = _RUNNING.get(id(db))
    return not (hit and hit[1] is db) and task is not None and not task.done()


async def _work_inputs(db, eng, devices: list[dict], sig: tuple) -> dict:
    import time
    from . import printqueue, wards
    from .shapes import normalize_blueprints
    from .targets import system_resources
    cat = await db.kv_view("stars", {}) or {}
    pos = {s.get("designation"): s.get("position") for s in cat.get("stars") or [] if isinstance(s, dict)}
    warded = wards.foreign(cat, devices)
    from . import fleets as fl
    homes = {f["home"]: f.get("name") or f["id"] for f in await eng.fleets()   # a hub without miners can be mined
             if f.get("home") in fl.worked_systems([f], devices)}
    viability = await eng.viability_report()
    # what you want: waiting prints' costs, falling / low stockpiles
    bps = {b["device_type"]: b for b in normalize_blueprints(await db.kv_get("blueprints", []))}
    waiting, waiting_at = [], []
    for d in devices:
        # a bootstrap's vessel prints from its own mining: its needs don't steer the others
        if str(d.get("status") or "").startswith("waiting_for_resources") \
                and not any(t.startswith("boot:") for t in d.get("tags") or []):
            cur = await printqueue.current(db, d)
            cost = (bps.get((cur or {}).get("device_type") or "") or {}).get("resources") or {}
            if cost:
                waiting.append(cost)
                waiting_at.append((star_of(d.get("location")), cost))
    totals = await db.kv_get("inventory_totals", {}) or {}
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat(timespec="seconds")
    series: dict[str, list[float]] = {}
    for r in await db.fetchall("SELECT resource, qty FROM inventory_history WHERE ts >= ? ORDER BY ts", (since,)):
        series.setdefault(r["resource"], []).append(r["qty"])
    scanned = await db.system_scans()
    xyz = {}
    for k, p in pos.items():
        if isinstance(p, dict):
            try:
                xyz[k] = (float(p.get("x") or 0), float(p.get("y") or 0), float(p.get("z") or 0))
            except (TypeError, ValueError):
                pass
    out = {"pos": pos, "xyz": xyz, "warded": warded, "homes": homes, "viability": viability, "wanted": wanted_from(totals, series, waiting),
           "short": print_short(totals, waiting), "waiting_at": waiting_at,
           "scanned": scanned, "resources": {star: await system_resources(db, star) for star in scanned}}
    _INPUTS[id(db)] = (time.monotonic(), db, sig, out)
    return out


def forget_inputs(db=None) -> None:
    """Drop the cached rank inputs (tests; or after something that changes them a lot)."""
    if db is None:
        _INPUTS.clear()
    else:
        _INPUTS.pop(id(db), None)


async def rank(db, eng, devices: list[dict], origin: str | None, limit_unscanned: int = 8, weigh: bool = False) -> dict:
    """Every scanned system scored (best first), plus the nearest unscanned catalog stars as "survey first". `weigh`:
    what waiting prints lack and low stocks count more (a mining fleet choosing where to go); without it the scores
    stay put (owner 2026-10-22: the Prospects page is where wards are chosen)."""
    from . import outposts
    inp = await rank_inputs(db, eng, devices)
    pos, warded, homes, viability, wanted, scanned = (inp["pos"], inp["warded"], inp["homes"], inp["viability"],
                                                      inp["wanted"], inp["scanned"])
    origin = star_of(origin)
    tilt = wanted if weigh else None
    rows = []
    for star, scan in scanned.items():
        rows.append(score(star, scan, inp["resources"][star], viability, _dist(pos.get(origin), pos.get(star)),
                          bool(outposts.deployed_in(devices, star, "relay")), tilt, star in warded, homes.get(star)))
    import heapq
    xyz, o = inp["xyz"], inp["xyz"].get(origin)
    unscanned = heapq.nsmallest(limit_unscanned, (s for s in pos if s not in scanned and pos.get(s)),
                                key=lambda s: math.dist(o, xyz[s]) if o and s in xyz else 0)
    for star in unscanned:
        rows.append(score(star, None, None, [], _dist(pos.get(origin), pos.get(star)), False, tilt, star in warded,
                          homes.get(star)))
    order = {"ok": 0, "unscanned": 1, "stationed": 2, "warded": 3}
    rows.sort(key=lambda r: (order[r["status"]], -(r["score"] or 0), r["distance"] if r["distance"] is not None else 1e9))
    return {"rows": rows, "wanted": {r: round(v, 2) for r, v in wanted.items() if v > 0}, "origin": origin}
