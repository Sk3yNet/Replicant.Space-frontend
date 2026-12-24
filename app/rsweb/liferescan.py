"""Life rescans: planets surveyed before a game release that revealed a species' hidden worlds are surveyed again.

Game v4.2.0 (2026-12-23, "Gamma Expedition"): "the Waiolani have revealed their presence across the Gamma region. Over
a thousand of their communities are now detectable on planetary scans." Our survey marks from before the release say
those planets are done, so neither the survey fleets nor the auto survey would ever look again (Joe 2026-12-23).

Which planets: every planet of the region (moons left out). The first campaign took only habitable-zone terrestrial
and super earth planets (all 49 Waiolani worlds scanned before the release were such), but its trial found none, and
4 of the first 5 worlds found after the release were outside the zone, one an ice giant (Joe 2026-12-24: widen it).
A campaign saved under an older filter starts over with a new trial (FILTER).

How: the campaign (kv KV) starts with a trial of a few systems nearest the region's survey fleets. Explore fleets count
a system with planets left to rescan as not surveyed: auto-scout picks it, the deploy phase unloads there, and the work
phase sends each drone to its planets to `scan` them (an AMI survey_system skips bodies the game says are scanned). A
planet is done once a scan of it lands after the release (its `surveyed` mark moves past `before`). When the trial's
planets are done, a new find of the species there opens the run to the whole region; none found stops it and tells
Joe. Unverified live: whether the game lets a drone scan a planet it already scanned, and whether that shows them.
"""
from __future__ import annotations

from typing import Any

KV = "life_rescan"
FILTER = "planets"      # every planet; "hz_rocky" was 1.628.0's habitable-zone terrestrial / super earth planets
DEFAULT = {"region": "gamma", "before": "2026-12-23T09:00:00+00:00", "species": "waiolani",
           "why": "game v4.2.0: the Waiolani revealed over a thousand communities across Gamma"}
ROCKY = {"terrestrial", "super earth"}
TRIAL_SYSTEMS = 3      # the trial: this many systems nearest the region's survey fleets...
TRIAL_BODIES = 6       # ...or fewer, once they hold this many planets
STUCK_HOURS = 24       # a trial with planets still not rescanned after this long is reported once


def _norm(s: Any) -> str:
    return " ".join(str(s or "").lower().replace("_", " ").split())


def qualifies(p: dict, filt: str = FILTER) -> bool:
    """A planet of the system scan (FILTER "planets"), or ("hz_rocky") a terrestrial or super earth planet in its
    star's habitable zone."""
    if not (isinstance(p, dict) and p.get("designation")):
        return False
    if filt == "hz_rocky":
        return p.get("in_habitable_zone") is True and _norm(p.get("type")) in ROCKY
    return True


def candidates(scans: dict[str, dict], region_of: dict[str, Any], region: str, filt: str = FILTER) -> dict[str, list[str]]:
    """{star: [planet designations that qualify]} for the scanned systems of `region`."""
    out: dict[str, list[str]] = {}
    for star, scan in scans.items():
        if _norm(region_of.get(star)) != _norm(region) or not isinstance(scan, dict):
            continue
        bodies = [p["designation"] for p in scan.get("planets") or [] if qualifies(p, filt)]
        if bodies:
            out[star] = bodies
    return out


def _before(ts: Any, cut: str) -> bool:
    from .season import stale
    return stale(str(ts) if ts else None, cut) if ts else False


def pending(cands: dict[str, list[str]], surveyed: dict, known: set[str], before: str,
            only: set[str] | None = None) -> dict[str, list[str]]:
    """{star: [planets still to rescan]}: surveyed before `before` (never surveyed is the ordinary survey's work), not
    already known for the species. `only`: the trial's systems."""
    out: dict[str, list[str]] = {}
    for star, bodies in cands.items():
        if only is not None and star not in only:
            continue
        left = [b for b in bodies if b not in known and _before(surveyed.get(b), before)]
        if left:
            out[star] = left
    return out


def pick_trial(pend: dict[str, list[str]], dist: Any) -> list[str]:
    """The trial's systems: nearest first (`dist(star)` in ly, None when unknown), up to TRIAL_SYSTEMS, stopping once
    they hold TRIAL_BODIES planets."""
    order = sorted((d, s) for s in pend for d in [dist(s)] if d is not None)
    out, n = [], 0
    for _, s in order:
        if len(out) >= TRIAL_SYSTEMS or n >= TRIAL_BODIES:
            break
        out.append(s)
        n += len(pend[s])
    return out


def state(raw: Any) -> dict:
    st = dict(raw) if isinstance(raw, dict) else {}
    for k, v in DEFAULT.items():
        st.setdefault(k, v)
    st.setdefault("filter", "hz_rocky" if st.get("phase") else FILTER)   # saved before filters had a name: 1.628.0's
    st.setdefault("phase", "new")   # new → trial → run → done; stopped (no finds, or by hand)
    return st


def restart(st: dict) -> dict:
    """The campaign under the current FILTER: a new trial, what it already found kept in the log."""
    keep = {k: st[k] for k in ("region", "before", "species", "why") if k in st}
    return {**keep, "filter": FILTER, "phase": "new", "earlier": {k: st.get(k) for k in
            ("filter", "phase", "trial", "trial_found", "judged", "found") if st.get(k) is not None}}


def active(st: dict) -> bool:
    return st.get("phase") in ("trial", "run") and not st.get("paused")


def species_match(name: Any, species: str) -> bool:
    return bool(name) and _norm(species) in _norm(name)
