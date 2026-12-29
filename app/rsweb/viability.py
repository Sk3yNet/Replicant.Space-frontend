"""Belt viability: is it still worth searching this belt for new sites?

Each open site is held by one tracking survey drone; a drone can only search again once its site is used up. So per
miner kept busy you need about (1 + search time / site life) survey drones (`ratio`, `survey_needed`). That ratio says
how the fleet is staffed, not whether the belt is worth staying at: with rigs a site lasts 10-40 min against a 133-min
search on every belt, so it is always high (2.10.3, Joe 2026-12-29: twelve fleets left healthy belts as "dry" in two
days). A belt only gives less when its searches slow down (game docs: diminishing returns), so the verdict compares
the latest searches with the belt's first ones (`slow`): a fresh belt would find sites that much faster. Live
2026-12-29 every belt searched in a flat 133.3 min (AELTHERAL sites 65-90, ARAULOR 201-217): no belt has slowed yet.

Observations (no extra API calls — the device list and belt details the app already reads):
  • searches: a survey drone with status `searching` carries `scan {target, started_at, completes_at}` → duration
  • sites: belt details list `resource_sites [{designation, site_index, resources_remaining_pct}]`; first seen → open,
    gone from the list (or 0 % everywhere) → closed. Life = closed − first seen.
  • miners: mining drones at the belt (and how many are mining) each pass.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from statistics import median
from typing import Any

from .devkinds import is_survey_drone

BELT_RE = re.compile(r"^([A-Z0-9]+-BELT-\d+)")
WATCH, MOVE = 1.0, 2.5      # ratio thresholds: search time ÷ site life (staffing only, since 2.10.3)
SLOW_WATCH, SLOW_MOVE = 1.5, 2.0   # verdict: latest searches ÷ the belt's first ones (2.10.3)
TYPICAL_DAYS = 3.0          # belts searched within this long set the typical search time
BASE_SEARCHES = 3           # the belt's first this many searches set its baseline (base_min, kept for good)
MAX_SEARCHES, MAX_CLOSED = 20, 30
SITE_CAP = 5                # open sites per belt (one tracking survey device each)


def belt_of(loc: str | None) -> str | None:
    m = BELT_RE.match((loc or "").upper())
    return m.group(1) if m else None


def star_of(code: str | None) -> str:
    return (code or "").split("-")[0]


def _ts(v: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def _minutes(a: Any, b: Any) -> float | None:
    ta, tb = _ts(a), _ts(b)
    return round((tb - ta).total_seconds() / 60, 1) if ta and tb and tb > ta else None


def _live_sites(detail: dict | None) -> dict[str, dict]:
    out = {}
    for s in (detail or {}).get("resource_sites") or []:
        if not isinstance(s, dict) or s.get("site_type") == "salvage":
            continue
        code = s.get("designation") or s.get("site")
        if not code or "-SAL-" in code:
            continue
        pct = s.get("resources_remaining_pct") or {}
        if isinstance(pct, dict) and pct and all((v or 0) <= 0 for v in pct.values()):
            continue  # 0 % everywhere: used up
        idx = s.get("site_index")
        if idx is None:
            m = re.search(r"-SITE-(\d+)$", code)
            idx = int(m.group(1)) if m else None
        out[code] = {"index": idx, "pct": pct}
    return out


def observe(state: dict, devices: list[dict], details: dict[str, dict], now: str) -> tuple[dict, list[str]]:
    """Fold one pass of observations into `state`. `details`: belt → its latest detail (only belts read recently).
    Returns (state, notes about what changed)."""
    belts = state.setdefault("belts", {})
    notes: list[str] = []
    # searches in progress (recorded once per drone+start; duration from the game's own completes_at)
    for d in devices:
        if not str(d.get("status") or "").startswith("searching"):
            continue
        sc = d.get("scan") or {}
        b = belt_of(sc.get("target")) or belt_of(d.get("location"))
        if not b or not sc.get("started_at"):
            continue
        rec = belts.setdefault(b, {})
        ss = rec.setdefault("searches", [])
        key = (d.get("device_code"), sc.get("started_at"))
        if any((x.get("drone"), x.get("start")) == key for x in ss):
            continue
        mins = _minutes(sc.get("started_at"), sc.get("completes_at"))
        ss.append({"drone": d.get("device_code"), "start": sc.get("started_at"), "end": sc.get("completes_at"), "minutes": mins,
                   "after_index": rec.get("max_index")})
        rec["searches"] = ss[-MAX_SEARCHES:]
        if mins and (rec.get("base_n") or 0) < BASE_SEARCHES:   # the belt's first searches: its speed when fresh
            rec["base_min"] = min(rec.get("base_min") or mins, mins)
            rec["base_n"] = (rec.get("base_n") or 0) + 1
        if mins:
            notes.append(f"{b}: search by {d.get('device_code')} takes {mins:.0f} min")
    # sites opening and closing
    for b, detail in details.items():
        b = belt_of(b)
        if not b or detail is None:
            continue
        rec = belts.setdefault(b, {})
        sites = rec.setdefault("sites", {})
        live = _live_sites(detail)
        for code, info in live.items():
            s = sites.setdefault(code, {"index": info["index"], "first": now})
            s["last"] = now
            s.pop("closed", None)
            if info["index"] is not None:
                rec["max_index"] = max(rec.get("max_index") or 0, info["index"])
        for code, s in sites.items():
            if code not in live and not s.get("closed"):
                s["closed"] = now
                life = _minutes(s.get("first"), now)
                notes.append(f"{b}: {code} closed after ~{life:.0f} min" if life else f"{b}: {code} closed")
        # keep open sites + the most recent closed ones
        closed = sorted((c for c, s in sites.items() if s.get("closed")), key=lambda c: sites[c]["closed"])
        for c in closed[:-MAX_CLOSED]:
            sites.pop(c, None)
        rec["open"] = len(live)
        rec["read_at"] = now
    # miners at each belt this pass
    for b, rec in belts.items():
        here = [d for d in devices if belt_of(d.get("location")) == b and d.get("device_type") in ("mining_drone", "mining_rig")]
        rec["miners"] = len(here)
        rec["mining"] = sum(1 for d in here if str(d.get("status") or "").startswith("mining"))
        rec["survey"] = sum(1 for d in devices if belt_of(d.get("location")) == b and (d.get("device_type") == "belt_surveyor" or is_survey_drone(d)))
        rec["seen_at"] = now
    return state, notes


def assess(b: str, rec: dict, move_at: float = SLOW_MOVE, typical: float | None = None) -> dict:
    """Ratio, survey drones needed and a verdict for one belt. The verdict goes by `slow` (latest searches ÷ the
    belt's first ones; `move_at` is its 'consider moving' threshold), never by the ratio. `typical`: what a search
    takes on other belts searched lately (report()); a belt is never slower than that by its own older, faster searches,
    since moving would only find typical searches (a game-wide change of search time, or history from long ago)."""
    searches = [x["minutes"] for x in rec.get("searches") or [] if x.get("minutes")]
    lives = sorted(((s["closed"], _minutes(s.get("first"), s.get("closed")))
                    for s in (rec.get("sites") or {}).values() if s.get("closed")), key=lambda x: x[0])
    lives = [m for _, m in lives if m]
    search = median(searches[-4:]) if searches else None
    life = median(lives[-6:]) if lives else None
    ratio = round(search / life, 2) if search and life else None
    miners = rec.get("miners") or 0
    # at most SITE_CAP survey devices work a belt at once (miner-surveyor-ratio), so more is never "needed"
    need = min(SITE_CAP, math.ceil(miners * (1 + ratio))) if ratio is not None and miners else None
    trend = None
    if len(searches) >= 4:
        a, z = median(searches[:2]), median(searches[-2:])
        trend = round(z / a, 2) if a else None
    base = rec.get("base_min") or (min(searches[:BASE_SEARCHES]) if searches else None)
    if base and typical:
        base = max(base, typical)
    slow = round(search / base, 2) if search and base else None
    if slow is None:
        verdict = "learning"
    elif slow >= move_at:
        verdict = "consider moving"
    elif slow >= SLOW_WATCH:
        verdict = "watch"
    else:
        verdict = "ok"
    return {"belt": b, "star": star_of(b), "search_min": search, "base_min": base, "slow": slow, "site_life_min": life, "ratio": ratio, "miners": miners,
            "mining": rec.get("mining") or 0, "survey": rec.get("survey") or 0, "survey_needed": need,
            "survey_short": max(0, (need or 0) - (rec.get("survey") or 0)) if need else None,
            "max_index": rec.get("max_index"), "open": rec.get("open"), "searches": len(searches), "sites_closed": len(lives),
            "trend": trend, "verdict": verdict}


def _dist(a: str, b: str, pos: dict) -> float:
    pa, pb = pos.get(a) or {}, pos.get(b) or {}
    if not pa or not pb:
        return 1e9
    return math.dist([pa.get(k, 0) for k in "xyz"], [pb.get(k, 0) for k in "xyz"])


def recent_searches(belts: dict[str, dict], now: datetime | None = None, days: float = TYPICAL_DAYS) -> dict[str, float]:
    """Belt → its latest search time, for every belt searched within `days`."""
    now = now or datetime.now(timezone.utc)
    out = {}
    for b, rec in belts.items():
        ss = [x for x in rec.get("searches") or [] if x.get("minutes")]
        t = _ts(ss[-1].get("start")) if ss else None
        if t and (now - t).total_seconds() <= days * 86400:
            out[b] = float(ss[-1]["minutes"])
    return out


def typical_search(recent: dict[str, float], skip: str | None = None) -> float | None:
    """What a search takes now on other belts than `skip`: the median of their latest searches."""
    vals = [m for b, m in recent.items() if b != skip]
    return median(vals) if vals else None


def report(state: dict, stars: dict[str, dict] | None = None, move_at: float = SLOW_MOVE,
           known_belts: dict[str, int] | None = None, now: datetime | None = None) -> list[dict]:
    """One row per tracked belt, worst first, each 'consider moving' row with the best alternative: the nearest belt
    (tracked or merely known) whose searches haven't slowed, or a low site index if nothing has been timed there yet.
    `known_belts`: belt → highest site index seen (e.g. from belt details of systems not tracked yet)."""
    pos = {k: (v or {}).get("position") or {} for k, v in (stars or {}).items()}
    belts = {b: rec for b, rec in (state.get("belts") or {}).items()
             if rec.get("searches") or rec.get("sites") or rec.get("miners")}
    recent = recent_searches(belts, now)
    rows = [assess(b, rec, move_at, typical_search(recent, b)) for b, rec in belts.items()]
    cands = {r["belt"]: r for r in rows}
    for b, idx in (known_belts or {}).items():
        cands.setdefault(b, {"belt": b, "star": star_of(b), "ratio": None, "max_index": idx, "verdict": "untracked"})
    for r in rows:
        if r["verdict"] != "consider moving":
            continue
        def better(c: dict) -> bool:
            if c["belt"] == r["belt"]:
                return False
            if c.get("slow") is not None:
                return c["slow"] < SLOW_WATCH and (c.get("search_min") or 0) < (r.get("search_min") or 0)
            return (c.get("max_index") or 0) < (r.get("max_index") or 0) / 4
        opts = sorted((c for c in cands.values() if better(c)),
                      key=lambda c: (_dist(r["star"], c["star"], pos), c.get("ratio") or 0, c["belt"]))
        if opts:
            o = opts[0]
            d = _dist(r["star"], o["star"], pos)
            r["move_to"] = {"belt": o["belt"], "search_min": o.get("search_min"), "max_index": o.get("max_index"),
                            "ly": None if d >= 1e9 else round(d, 2), "same_system": o["star"] == r["star"]}
    order = {"consider moving": 0, "watch": 1, "ok": 2, "learning": 4}
    return sorted(rows, key=lambda r: (order.get(r["verdict"], 5), -(r["slow"] or 0), r["belt"]))


def alert_text(r: dict) -> str:
    t = (f"{r['belt']}: searches take {r['slow']}× as long as its first ones ({r['search_min']:.0f} vs "
         f"{r['base_min']:.0f} min), so it finds sites that much slower than a fresh belt")
    mv = r.get("move_to")
    if mv:
        where = mv["belt"] + (f" ({mv['ly']} ly)" if mv.get("ly") is not None and not mv["same_system"] else "")
        why = f"searches {mv['search_min']:.0f} min" if mv.get("search_min") else f"site index {mv.get('max_index') or 0}"
        t += f". Consider moving the miners to {where}, {why}."
    else:
        t += ". Consider moving the miners to a fresh belt."
    return t
