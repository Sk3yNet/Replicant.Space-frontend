"""A stationed mining fleet's path forward: a heading it keeps, its observatory prospecting along it, and choosing its
own next home when the current one runs dry.

Per fleet (Fleets page, stationed mining fleets):
    heading        {"vector": [x, y, z] (unit), "label": "..."} — fixed when set ("outward from Sol through FALQUORYX",
                   "toward KELMORNEA", or typed), so the fleet keeps going the same way after every move
    cone           degrees either side of the heading that still count as "ahead" (default 60)
    auto_prospect  its galactic observatory prospects along the heading when it's idle and few systems lie ahead
    auto_relocate  when its home runs dry, it picks the best-ranked system ahead (Systems › Mining prospects) and,
                   after a short grace period (cancel or go now on the card), makes that its home — the loadout pass
                   then moves the fleet there, as when the home is changed by hand
    next_home, next_home_at, depleted_since, path_note — state

A system is never chosen when it is: unscanned (no score), outside our relay coverage (not commandable: no relay or hub
of an active network there — one with a replicant in it — and no replicant; owner 2026-10-19: no automatic
assignments outside the network), another fleet's home, another mining fleet's planned next home or mission target,
warded by another player, or the fleet's own home.
"""
from __future__ import annotations

import math
from typing import Any

RELAY_LY, HUB_LY = 7.5, 15.0
DEFAULT_CONE = 60
DRY_FOR_HOURS = 2.0           # dry this long before choosing (sites come and go)
GRACE_MINUTES = 30            # planned → moving: time to cancel
LEFT_DRY_HOURS = 24.0        # a home a fleet left as dry isn't picked again (by any fleet) for this long
DRY_KV = "homes_left_dry"     # {star: when a fleet left it as dry}
STAY_HOURS = 12.0             # a fleet keeps a home this long after arriving (wards and stay-within excepted)
MIN_GAIN = 1.2                # a dry home is left only for one scoring at least 20 % higher
IDLE_HOURS = 6.0              # no miner of the fleet mining this long at home: the home counts as dry
MINER_TYPES = ("mining_drone", "mining_rig")
PROSPECT_EVERY_HOURS = 4.0
AHEAD_WANTED = 3              # prospect while fewer candidate systems than this lie ahead


def stay_check(fleet: dict, pos: dict) -> Any:
    """`near(star)` for choose(): within fleet["stay_near"] = {"star", "ly"} (1.571.0, Joe 2026-11-28: mining fleets
    that supply a hub stay near it), or None when the fleet has no such limit. A star without a position never counts."""
    sn = fleet.get("stay_near") or {}
    star, ly = str(sn.get("star") or "").upper(), sn.get("ly")
    c = xyz(pos.get(star)) if star else None
    if not star or not ly or c is None:
        return None

    def near(s: str) -> bool:
        p = xyz(pos.get(s))
        return p is not None and math.dist(c, p) <= float(ly)
    return near


def unit(v: Any) -> list[float] | None:
    try:
        x = [float(a) for a in v]
    except (TypeError, ValueError):
        return None
    n = math.sqrt(sum(a * a for a in x))
    return [round(a / n, 4) for a in x] if len(x) == 3 and n else None


def xyz(p: Any) -> tuple[float, float, float] | None:
    if not isinstance(p, dict):
        return None
    try:
        return (float(p.get("x") or 0), float(p.get("y") or 0), float(p.get("z") or 0))
    except (TypeError, ValueError):
        return None


def angle(origin: tuple | None, star: tuple | None, heading: list[float] | None) -> float | None:
    """Degrees between the heading and the direction origin → star (None when unknown)."""
    if not origin or not star or not heading:
        return None
    d = [b - a for a, b in zip(origin, star)]
    n = math.sqrt(sum(a * a for a in d))
    if not n:
        return None
    c = sum(a * b for a, b in zip(d, heading)) / n
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _off(origin, star, heading) -> float:
    a = angle(origin, star, heading)
    return 180.0 if a is None else a   # unknown position: not counted as ahead


def heading_from(kind: str, home: tuple | None, target: tuple | None = None, custom: Any = None) -> list[float]:
    """The heading vector for a preset. Raises ValueError when it can't be worked out."""
    if kind == "outward":
        if not home or not any(home):
            raise ValueError("outward from Sol needs the home system's position, away from Sol")
        return unit(home)
    if kind == "star":
        if not home or not target:
            raise ValueError("both systems need positions in the star catalog")
        v = unit([b - a for a, b in zip(home, target)])
        if not v:
            raise ValueError("that's the fleet's own system")
        return v
    if kind == "custom":
        v = unit(custom)
        if not v:
            raise ValueError("type three numbers, e.g. 0.6, -0.2, 0.77")
        return v
    raise ValueError(f"unknown heading {kind!r}")


def served(star: str, xyz_of: dict[str, tuple], devices: list[dict]) -> bool:
    """Inside our relay coverage: a deployed relay or hub of ours in the system itself (their range only links them to
    each other; commands reach their own system alone)."""
    for d in devices:
        t = d.get("device_type") or ""
        rng = HUB_LY if t == "system_hub" else RELAY_LY if "relay" in t else None
        if rng is None or not d.get("location") or d.get("stowed_in_device_code") \
                or str(d.get("status") or "").startswith(("stowed", "compact", "travel", "cruis", "surg")):
            continue
        if d["location"].split("-")[0] == star:
            return True
    return False


def taken(fleet: dict, fleets: list[dict]) -> dict[str, str]:
    """Systems other fleets hold: their homes, mining fleets' planned next homes and mining mission targets."""
    out: dict[str, str] = {}
    for f in fleets:
        if f.get("id") == fleet.get("id"):
            continue
        name = f.get("name") or f.get("id")
        if f.get("home"):
            out.setdefault(f["home"], f"home of {name}")
        if f.get("role") == "mining":
            if f.get("next_home"):
                out.setdefault(f["next_home"], f"{name}'s next home")
            m = f.get("mission") or {}
            if isinstance(m, dict) and m.get("status") in ("running", "stalled", "stopped"):
                for t in m.get("targets") or []:
                    out.setdefault(str(t).split("-")[0], f"{name}'s mission target")
    return out


def dry(home: str, devices: list[dict], viability: list[dict], nothing: dict, warded: set[str],
        belts: list[str]) -> str | None:
    """Why the home has run dry, or None: another player's ward came up; no belt and no salvage left; or every belt
    there is 'consider moving' (its searches have slowed to twice their first ones, viability.SLOW_MOVE). A short
    site life against the search time is not dryness (2.10.3): it only means the rigs clear sites fast, which every
    belt does alike, so moving loses hours of mining for nothing."""
    if home in warded:
        return "another player's ward or hub is in it now"
    if home in (nothing or {}):
        return "no asteroid belt and no salvage left"
    verdicts = [v.get("verdict") for v in viability if v.get("star") == home]
    if belts and verdicts and len(verdicts) >= len(belts) and all(v == "consider moving" for v in verdicts):
        return "every belt is 'consider moving' (its searches have slowed down: a fresh belt finds sites faster)"
    return None


def still_mining(tag: str, home: str, devices: list[dict]) -> str | None:
    """Half or more of the fleet's miners are mining at home: what to say, else None. Such a home isn't dry, whatever
    the belt history says (health check 2026-12-20: Miner_1 was called dry at DALJORAX while 9 of its rigs mined)."""
    miners = [d for d in devices if tag in (d.get("tags") or []) and d.get("device_type") in MINER_TYPES]
    busy = [d for d in miners if str(d.get("status") or "").startswith("mining")
            and (d.get("location") or "").split("-")[0] == home]
    if miners and 2 * len(busy) >= len(miners):
        return f"{len(busy)} of {len(miners)} miners are mining"
    return None


def searched_since(state: dict, home: str, since: float | None) -> bool:
    """A belt search ran in the home system since `since` (a timestamp; None: ever), from the viability tracker's
    kv `viability` state. A belt's 'consider moving' verdict may come from an older visit (health check 2026-12-20:
    Miner_7 at NERZOREA would have been judged dry without its surveyors ever searching there)."""
    from .shapes import game_time
    for b, rec in ((state or {}).get("belts") or {}).items():
        if str(b).split("-")[0] != home:
            continue
        for x in rec.get("searches") or []:
            t = game_time(x.get("start"))
            if t and (since is None or t.timestamp() >= since):
                return True
    return False


def arriving(tag: str, home: str, devices: list[dict]) -> str | None:
    """Fewer than half of the fleet's miners have reached the home yet (on the way, or still elsewhere): what to say,
    else None. A home isn't judged dry before then (Joe 2026-11-17: Delta Miner 2 moved home four times in a day, each
    new home marked dry before its devices got there, leaving them strewn behind)."""
    miners = [d for d in devices if tag in (d.get("tags") or []) and d.get("device_type") in MINER_TYPES]
    if not miners:
        return None
    here = [d for d in miners if (d.get("location") or "").split("-")[0] == home
            and str(d.get("status") or "") not in ("travelling", "cruising", "surging")]
    if 2 * len(here) >= len(miners):
        return None
    return f"{len(here)} of {len(miners)} miners at {home} so far"


NONOP_CAP = 20.0              # the game refuses a device's commands at this capacity or below (chase_engine.NONOP_CAP)


def broken_crew(tag: str, devices: list[dict], known: dict | None = None) -> str | None:
    """Why the fleet can't mine until it's repaired, or None: every mining controller of it, or half or more of its
    miners, is non-operational (at or below NONOP_CAP, or in kv `broken`). Such a fleet keeps its home: idle miners
    don't make it dry, and moving would strand the broken members, which the game won't move (health check
    2026-12-17: Miner_7 moved 9 times in 2 days, Miner_4's 8 rigs stayed at OTOENOS while the rest went to DELLALIS)."""
    known = known or {}

    def down(d: dict) -> bool:
        from .upkeep import cap
        c = cap(d.get("operational_capacity"))
        return (c is not None and c <= NONOP_CAP) or d.get("device_code") in known

    mine = [d for d in devices if tag in (d.get("tags") or [])]
    ctl = [d for d in mine if d.get("device_type") == "ami_mining_controller"]
    miners = [d for d in mine if d.get("device_type") in MINER_TYPES]
    if ctl and all(down(d) for d in ctl):
        return "its mining controller" + ("s are" if len(ctl) > 1 else " is") + " non-operational"
    bad = [d for d in miners if down(d)]
    if miners and 2 * len(bad) >= len(miners):
        return f"{len(bad)} of {len(miners)} miners are non-operational"
    return None


def idle_miners(tag: str, home: str, devices: list[dict]) -> str | None:
    """The fleet's miners are all at home and none is mining: what its mining controllers report (for the log), else
    None (one is mining, or some are still away or on the way, e.g. a move trickling in). Live 2026-11-12: Miner_7 at
    DOMBTAIRE and Delta Miner 2 at XANSELEN sat 28 and 37 h on a finished salvage with nothing marking the home dry."""
    mine = [d for d in devices if tag in (d.get("tags") or [])]
    miners = [d for d in mine if d.get("device_type") in MINER_TYPES]
    if not miners:
        return None
    for d in miners:
        st = str(d.get("status") or "")
        loc = d.get("location") or ""
        if st.startswith("mining") or not loc or loc.split("-")[0] != home or st in ("travelling", "cruising", "surging"):
            return None
    states = []
    for c in mine:
        if c.get("device_type") == "ami_mining_controller":
            dv = c.get("ami_directive") if isinstance(c.get("ami_directive"), dict) else {}
            states.append(f"{c.get('device_code')} at {c.get('location')}: "
                          + (f"{dv.get('name')} {dv.get('_eval_state') or ''}".strip() if dv.get("name") else "no directive"))
    return "; ".join(states) or "no mining controller"


def choose(fleet: dict, fleets: list[dict], rows: list[dict], xyz_of: dict[str, tuple], devices: list[dict],
           heading: list[float] | None, cone: float, reach: set[str] | None = None,
           far: Any = None, dry_now: set[str] | None = None, near: Any = None,
           gain: float | None = None) -> tuple[str | None, list[str]]:
    """The best next home for the fleet: (star, why) or (None, reasons nothing qualified). `rows` are prospects.rank()
    rows from the fleet's home (best first). `reach`: the systems that can be commanded (an active relay network or a
    replicant there); without it, any system with a relay or hub of ours counts. `far(star)`: true when the trip there
    is beyond the sector range (live 2026-11-14: Delta Miner 2 picked ASELOLUSP, 180 h of surge from ANSYRA, and could
    never get there). `dry_now`: homes a fleet left as dry within LEFT_DRY_HOURS, or marked as having nothing to mine
    (live 2026-11-17: Miner_3 went GYREPHIX → ANOAAIEON → GYREPHIX, each judged dry, its members strewn over both;
    Miner_6 took ALPHARDAN hours after Miner_5 left it dry). `near(star)`: false when the star is beyond the fleet's
    stay-within radius (stay_near, 1.571.0: Miner_9 and Miner_10, based at NIO for the Gamma hub, wandered 300 ly off).
    `gain`: the best must score at least this many times the home's own score (health check 2026-12-19: 24 dry moves in
    a day between homes scoring 21-26). Systems with no belt and no salvage are never picked (health check 2026-12-20:
    Miner_10 went MENIOLEI → EEIOEA → LAOWAO → EIOWWOO, each with no asteroid belt, scored on access alone)."""
    home = fleet.get("home") or ""
    hold = taken(fleet, fleets)
    skipped: dict[str, int] = {}
    best = None
    for r in rows:
        star = r.get("star")
        why = ("its own home" if star == home else
               "unscanned" if r.get("status") == "unscanned" or r.get("score") is None else
               "no belt or salvage" if r.get("barren") else
               "warded" if r.get("status") == "warded" else
               "held by another fleet" if star in hold else
               "left dry lately" if dry_now and star in dry_now else
               "beyond the sector range" if far and far(star) else
               "too far from where it stays" if near and not near(star) else
               "behind the heading" if heading and _off(xyz_of.get(home), xyz_of.get(star), heading) > cone else
               "outside relay coverage" if not (star in reach if reach is not None else served(star, xyz_of, devices))
               else None)
        if why:
            skipped[why] = skipped.get(why, 0) + 1
            continue
        best = r if best is None or (r["score"] or 0) > (best["score"] or 0) else best
    own = next((r.get("score") for r in rows if r.get("star") == home), None)
    if best and gain and own and own > 0 and (best["score"] or 0) < own * gain:
        return None, [f"the best, {best['star']}, scores {best['score']}, under {gain:g}× {home}'s {own}: staying"]
    if best:
        a = angle(xyz_of.get(home), xyz_of.get(best["star"]), heading)
        note = [f"score {best['score']}"] + (best.get("reasons") or [])[:2] + \
            ([f"{a:.0f}° off the heading"] if a is not None else []) + \
            ([f"{best['distance']} ly"] if best.get("distance") is not None else [])
        return best["star"], note
    return None, [f"{n} {k}" for k, n in sorted(skipped.items())] or ["no scored systems"]


def ahead(home: str, xyz_of: dict[str, tuple], heading: list[float] | None, cone: float, stars: set[str],
          max_ly: float = 30.0) -> list[str]:
    """Stars among `stars` ahead of the home along the heading (inside the cone, within max_ly), nearest first."""
    o = xyz_of.get(home)
    if not o or not heading:
        return []
    out = []
    for s in stars:
        p = xyz_of.get(s)
        if not p or s == home:
            continue
        a = angle(o, p, heading)
        d = math.dist(o, p)
        if a is not None and a <= cone and d <= max_ly:
            out.append((d, s))
    return [s for _, s in sorted(out)]


def advance_target(home: str, xyz_of: dict[str, tuple], heading: list[float], cone: float, hop_ly: float,
                   skip: set[str], ok=lambda s: True) -> str | None:
    """An advancing explore fleet's next home: the farthest star within hop_ly inside the cone around the heading,
    not in `skip` (other fleets' homes, systems already advanced from) and passing `ok` (e.g. relay coverage)."""
    o = xyz_of.get(home)
    if not o or not heading:
        return None
    best = None
    for s, p in xyz_of.items():
        if s == home or s in skip or not p:
            continue
        d = math.dist(o, p)
        a = angle(o, p, heading)
        if a is None or a > cone or d > hop_ly or not ok(s):
            continue
        if best is None or d > best[0]:
            best = (d, s)
    return best[1] if best else None
