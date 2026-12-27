"""Beacon traffic audit and civilization contact.

Traffic: every FTL beacon logs "the comings and goings of every device in the system, including other players"
(GET /devices/{beacon}/audit → {audit: [{id, device_code, device_type, replicant_code, travel_type: arrival|departure,
location, logged_at, vector}]}). The app reads each deployed beacon every few minutes, keeps the log, and raises a
"visitor" notification when another replicant's devices arrive in one of your systems.

Civilization contact (why civilization alerts don't arrive): the game only sends a civilization's follow-up requests
("daily messages about new requests") when an FTL beacon is deployed AT the location of an event you completed there —
the planet or moon itself, not the system's Kuiper belt / Oort cloud. Without one you only see new requests by
re-scanning the body. `coverage()` lists inhabited bodies and event locations and whether a beacon sits there;
`placement()` works out how to put one there (beacons can't fly: deploy one a vessel carries, print one on a
vessel at the spot, or carry one there in a vessel).
"""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

MAX_ENTRIES = 3000
CIV_STAGES = ("intelligent", "spacefaring")
LIFE_STAGES = ("prebiotic", "microbial", "complex", "intelligent", "spacefaring")


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def _ts(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def beacon_type(t) -> bool:
    """An FTL beacon type (logs traffic). Information beacons only broadcast a text the owner placed by hand (Joe
    2026-11-25: one was pinned to a civilization's body and nearly moved off its Oort spot), so they never count."""
    t = str(t or "")
    return "beacon" in t and t != "information_beacon"


def is_beacon(d: dict) -> bool:
    return beacon_type(d.get("device_type")) or ("audit" in (d.get("features") or []) and d.get("device_type") != "information_beacon")


def deployed(d: dict) -> bool:
    return bool(d.get("location")) and not str(d.get("status") or "").startswith("stowed") and not d.get("stowed_in_device_code")


def beacons(devices: list[dict]) -> list[dict]:
    """Your deployed beacons (the ones that can be audited)."""
    return sorted((d for d in devices if is_beacon(d) and beacon_type(d.get("device_type")) and deployed(d)),
                  key=lambda d: d.get("device_code") or "")


def my_codes(account: dict, replicants: dict, devices: list[dict]) -> set[str]:
    out = set(replicants or {})
    out |= {r.get("replicant_code") for r in (account or {}).get("replicants") or [] if isinstance(r, dict)}
    out |= {d.get("replicant_code") for d in devices or []}
    return {c for c in out if c}


# --- reading --------------------------------------------------------------------------------------------------
def merge(state: dict, beacon: dict, rows: list[dict], now: datetime | None = None) -> list[dict]:
    """Add a beacon's audit rows to the stored log; returns the rows that are new (not seen before).
    The first read of a beacon only sets a baseline: nothing in it counts as new."""
    now = now or datetime.now(timezone.utc)
    code = beacon["device_code"]
    seen = state.setdefault("seen", {})
    # ids compared as text: game v4.3.0 (2026-12-27) sends audit ids as strings, the log kept before holds integers,
    # and an int never equals its string (every beacon's last rows would come back as new once)
    known = {(e.get("beacon"), str(e.get("id"))) for e in state.setdefault("entries", [])}
    first = code not in seen
    new = []
    try:
        top = int(seen.get(code) or 0)
    except (TypeError, ValueError):
        top = 0
    for r in rows:
        if not isinstance(r, dict) or r.get("id") is None:
            continue
        rid = str(r.get("id"))
        if (code, rid) in known:
            continue
        e = {**r, "id": rid, "beacon": code, "star": star_of(r.get("location") or beacon.get("location")),
             "beacon_location": beacon.get("location")}
        state["entries"].append(e)
        known.add((code, rid))
        try:
            top = max(top, int(rid))
        except (TypeError, ValueError):
            pass
        if not first:
            new.append(e)
    seen[code] = top
    state["entries"].sort(key=lambda e: (e.get("logged_at") or "", str(e.get("id"))))
    state["entries"] = state["entries"][-MAX_ENTRIES:]
    return new


def visitors(new: list[dict], mine: set[str], include_npcs: bool, profiles: dict[str, dict]) -> dict[tuple[str, str], list[dict]]:
    """New arrivals of other replicants' devices, grouped by (replicant, system)."""
    out: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in new:
        rep = e.get("replicant_code")
        if not rep or rep in mine or e.get("travel_type") != "arrival":
            continue
        if not include_npcs and (profiles.get(rep) or {}).get("is_npc"):
            continue
        out[(rep, e.get("star") or "")].append(e)
    return dict(out)


def visitor_text(rep: str, star: str, rows: list[dict], profiles: dict[str, dict]) -> str:
    p = profiles.get(rep) or {}
    who = p.get("name") or rep
    kinds = defaultdict(int)
    for r in rows:
        kinds[(r.get("device_type") or "device").replace("_", " ")] += 1
    what = ", ".join(f"{n}× {k}" for k, n in sorted(kinds.items(), key=lambda kv: -kv[1]))
    npc = " (NPC)" if p.get("is_npc") else ""
    return f"Visitor in {star}: {who}{npc} — {what} arrived"


def summary(entries: list[dict], mine: set[str], profiles: dict[str, dict]) -> list[dict]:
    """Per other replicant: systems seen in, last seen, device types."""
    by: dict[str, dict] = {}
    for e in entries:
        rep = e.get("replicant_code")
        if not rep or rep in mine:
            continue
        s = by.setdefault(rep, {"replicant_code": rep, "name": (profiles.get(rep) or {}).get("name"),
                                "is_npc": (profiles.get(rep) or {}).get("is_npc"), "stars": set(), "types": defaultdict(int),
                                "arrivals": 0, "departures": 0, "last_seen": "", "devices": set()})
        s["stars"].add(e.get("star"))
        s["devices"].add(e.get("device_code"))
        s["types"][e.get("device_type") or "?"] += 1
        s["arrivals" if e.get("travel_type") == "arrival" else "departures"] += 1
        s["last_seen"] = max(s["last_seen"], e.get("logged_at") or "")
    out = []
    for s in by.values():
        out.append({**s, "stars": sorted(x for x in s["stars"] if x), "types": dict(s["types"]), "devices": len(s["devices"])})
    return sorted(out, key=lambda s: s["last_seen"], reverse=True)


def filtered(entries: list[dict], mine: set[str], star: str = "", others_only: bool = False, limit: int = 300) -> list[dict]:
    rows = [e for e in entries if (not star or e.get("star") == star) and (not others_only or e.get("replicant_code") not in mine)]
    return list(reversed(rows))[:limit]


# --- civilization contact ---------------------------------------------------------------------------------------
_inh_memo: list = [None, None, None]   # [systems, bodies, answer]: inhabited() of the shared life_sources


def inhabited(systems: dict[str, dict], bodies: list[dict] | None = None) -> dict[str, dict]:
    """Bodies with life, from stored system scans and then survey scans of single bodies (`bodies`, oldest first, so
    the latest word wins): {designation: {life_stage, species, star}}. For the shared life_sources the answer is
    shared too (2.2.9: worked out again at every caller, several times a pass): don't change it."""
    if systems is not None and systems is _inh_memo[0] and bodies is _inh_memo[1]:
        return _inh_memo[2]
    out = _inhabited(systems, bodies)
    if systems is _life_memo.get("systems", (None, None, None))[2]:
        from .frozen import freeze
        out = freeze(out)
        _inh_memo[:] = [systems, bodies, out]
    return out


def _inhabited(systems: dict[str, dict], bodies: list[dict] | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for star, scan in (systems or {}).items():
        for p in (scan or {}).get("planets") or []:
            for body in [p, *((p.get("moons") or []) if isinstance(p.get("moons"), list) else [])]:
                if not isinstance(body, dict):
                    continue
                stage = str(body.get("life_stage") or "").lower()
                if stage and stage != "none":
                    des = body.get("designation")
                    if des:
                        out[des] = {"life_stage": stage, "species": body.get("species") or body.get("species_name"),
                                    "star": star, "name": body.get("name")}
    for body in bodies or []:
        des, stage = body.get("designation"), str(body.get("life_stage") or "").lower()
        if not des or not stage:
            continue
        if stage == "none":
            out.pop(des, None)
        else:
            out[des] = {"life_stage": stage, "species": body.get("species") or body.get("species_name"),
                        "star": star_of(des), "name": body.get("name")}
    return out


def scanned_bodies(rows: list[Any]) -> list[dict]:
    """The planet or moon each stored survey scan describes (scan.completed, its report's `planet` / `moon`; AMI
    digests' scans are stored the same way). ETHIREL-2's spacefaring Drafel (2026-10-31) came only from such a scan:
    the system scan stored before it said nothing of life there."""
    out = []
    for r in rows:
        try:
            p = json.loads(r["payload"] or "{}")
        except (TypeError, ValueError, KeyError):
            continue
        rep = p.get("report") if isinstance(p.get("report"), dict) else p
        for k in ("planet", "moon"):
            if isinstance(rep.get(k), dict):
                out.append(rep[k])
    return out


_life_memo: dict = {}   # "systems" -> (db, key, scans), "bodies" -> [db, reset, last seq, {designation: body}, list]
LIFE_KV = "life_bodies_state"   # {"reset", "seq"}: the season the life_bodies table is for, and the last scan it took
LIFE_CHUNK = 5000
_life_locks: dict[int, asyncio.Lock] = {}


def _life_rows(rows: list[Any], reset: Any) -> list[tuple]:
    """(designation, stage, species, name, seq) for each planet or moon a scan reports a life stage for, oldest first.
    Simulated bodies (VIRT…) never count."""
    from . import season
    out = []
    for r in rows:
        if season.before(r["created_at"] or r["received_at"], reset):
            continue
        for b in scanned_bodies([r]):
            des, stage = b.get("designation"), str(b.get("life_stage") or "").lower()
            if des and stage and not str(des).upper().startswith("VIRT"):
                out.append((des, stage, b.get("species") or b.get("species_name"), b.get("name"), r["seq"]))
    return out


async def life_bodies(db, reset: Any) -> list[dict]:
    """The latest life stage each scanned planet or moon was reported with, for inhabited(). Shared: don't change it.

    Kept in the life_bodies table as scans arrive, so each call reads only the scans stored since the last one. Before
    1.618.0 the list lived only in memory and was rebuilt from every stored scan (about 470,000 payloads across the
    2 GB file) after each restart and each events delete, including every chunk of the daily clean-up, which never
    deletes scans: on 2026-12-21 the engine sat 20+ minutes in contract_supply_pass with the CPU idle."""
    lock = _life_locks.setdefault(id(db), asyncio.Lock())
    async with lock:
        memo = _life_memo.get("bodies")
        st = await db.kv_get(LIFE_KV, {}) or {}
        if getattr(db, "role", "") == "web":   # the core keeps the table; the page process reads what it saved
            mark = (db, str(reset), int(st.get("seq") or 0))
            if not memo or tuple(memo[:3]) != mark:
                known = {r["designation"]: r for r in await db.fetchall("SELECT designation, stage, species, name, seq FROM life_bodies")}
                memo = [*mark, known, [{"designation": b["designation"], "life_stage": b["stage"], "species": b["species"],
                                        "name": b["name"]} for b in sorted(known.values(), key=lambda b: b["seq"])]]
                _life_memo["bodies"] = memo
            return memo[4]
        if st.get("reset") != str(reset):   # first use, or a new season: its scans start over
            await db.execute("DELETE FROM life_bodies")
            st, memo = {"reset": str(reset), "seq": 0}, None
            await db.kv_set(LIFE_KV, st)
        if not memo or memo[0] is not db or memo[1] != str(reset):
            known = {r["designation"]: r for r in await db.fetchall("SELECT designation, stage, species, name, seq FROM life_bodies")}
            memo = [db, str(reset), int(st.get("seq") or 0), known, None]
        while True:
            rows = await db.fetchall("SELECT seq, payload, created_at, received_at FROM events WHERE event='scan.completed' "
                                     "AND seq > ? AND payload LIKE '%life_stage%' ORDER BY seq LIMIT ?", (memo[2], LIFE_CHUNK))
            if not rows:
                break
            new = _life_rows(rows, reset)
            if new:
                await db.executemany(
                    "INSERT INTO life_bodies(designation, stage, species, name, seq) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(designation) DO UPDATE SET stage=excluded.stage, species=excluded.species, "
                    "name=excluded.name, seq=excluded.seq WHERE excluded.seq >= life_bodies.seq", new)
                for des, stage, species, name, seq in new:
                    memo[3][des] = {"designation": des, "stage": stage, "species": species, "name": name, "seq": seq}
                memo[4] = None
            memo[2] = rows[-1]["seq"]
            await db.kv_set(LIFE_KV, {"reset": str(reset), "seq": memo[2]})
            if len(rows) < LIFE_CHUNK:
                break
            await asyncio.sleep(0)
        _life_memo["bodies"] = memo
        if memo[4] is None:
            memo[4] = [{"designation": b["designation"], "life_stage": b["stage"], "species": b["species"], "name": b["name"]}
                       for b in sorted(memo[3].values(), key=lambda b: b["seq"])]
        return memo[4]


async def life_sources(db) -> tuple[dict[str, dict], list[dict]]:
    """(stored system scans, scanned bodies) for inhabited(). Shared: don't change them. The system scans are decoded
    again only when one is stored; the scanned bodies come from the life_bodies table (life_bodies)."""
    from . import season
    reset = await season.reset_at(db)   # a season reset makes every system unexplored: older finds start over
    gen = getattr(db, "gen", None)
    skey = (gen["systems"], str(reset)) if gen else None
    hit = _life_memo.get("systems")
    if skey and hit and hit[0] is db and hit[1] == skey:
        systems = hit[2]
    else:
        systems = systems_from_rows([r for r in await db.fetchall("SELECT star, data, updated_at FROM systems")
                                     if not season.before(r["updated_at"], reset)])
        if skey and skey[0] == gen["systems"]:
            _life_memo["systems"] = (db, skey, systems)
    return systems, await life_bodies(db, reset)


def coverage(events: dict[str, dict], devices: list[dict], systems: dict[str, dict],
             bodies: list[dict] | None = None) -> list[dict]:
    """One row per location that matters for civilization contact: event locations (open or completed) and bodies
    with intelligent / spacefaring life. `beacon` = your deployed beacon there; `needs_beacon` = an event was
    discovered or completed there and no beacon sits at that exact location — placing it as soon as a survey finds
    the event means it's already there when you complete it, so the follow-up requests reach you from day one."""
    life = inhabited(systems, bodies)
    beacons_at: dict[str, list[str]] = defaultdict(list)
    in_system: dict[str, list[dict]] = defaultdict(list)
    for d in beacons(devices):
        beacons_at[d["location"]].append(d["device_code"])
        in_system[star_of(d["location"])].append({"code": d["device_code"], "location": d["location"]})
    rows: dict[str, dict] = {}

    def row(loc: str) -> dict:
        return rows.setdefault(loc, {"location": loc, "star": star_of(loc), "completed": [], "open": [],
                                     "life": life.get(loc), "beacon": beacons_at.get(loc, []),
                                     "system_beacons": [b for b in in_system.get(star_of(loc), []) if b["location"] != loc]})
    for e in events.values():
        loc = e.get("location")
        if not loc:
            continue
        r = row(loc)
        item = {"designation": e.get("designation"), "title": e.get("title"), "tier": e.get("tier"),
                "at": e.get("closed_at") or e.get("discovered_at")}
        if e.get("status") == "completed":
            r["completed"].append(item)
        elif e.get("status") == "open":
            r["open"].append(item)
    for loc, info in life.items():
        if info["life_stage"] in CIV_STAGES:
            row(loc)
    out = []
    for r in rows.values():
        r["needs_beacon"] = bool(r["completed"] or r["open"]) and not r["beacon"]
        r["state"] = "covered" if r["beacon"] else "needs beacon" if r["needs_beacon"] else "no event yet"
        out.append(r)
    order = {"needs beacon": 0, "no event yet": 1, "covered": 2}
    return sorted(out, key=lambda r: (order[r["state"]], r["location"]))


def redundant_beacons(devices: list[dict], rows: list[dict], busy: set[str] | None = None) -> list[dict]:
    """Beacons a system doesn't need: any beacon logs the whole system's traffic, so once a system has a beacon at a
    civilization's body (an event location or a body with intelligent/spacefaring life), its other beacons are
    redundant; without one, one beacon is kept and the rest are redundant. Each civilization body keeps one beacon:
    more at the same spot are redundant too (live 2026-11-01: 15 at ANOAAIEON-3, 239 beacons in all, every one pinned
    `at:` its own body). Beacons with a job of their own are skipped: busy, in a fleet or a contract, on their way
    (`to:`) or pinned (`at:`) somewhere they haven't reached yet (live 2026-10-22: 17 printed beacons tagged to:<civ
    star> flapped). A pin at the spot the beacon sits on is no job. Beacons already spare are done. A beacon has no off
    switch: the game answers deactivate on a monitoring beacon "Nothing to deactivate" (live 2026-11-01, all 40), so
    a redundant one is only tagged spare and the loadout pass may carry it off."""
    from .loadouts import pinned_at, to_tag
    from .wardhub import active
    busy = busy or set()
    civ_locs = {r["location"] for r in rows if r.get("completed") or r.get("open")
                or (r.get("life") or {}).get("life_stage") in CIV_STAGES}
    by_star: dict[str, list[dict]] = defaultdict(list)
    for d in beacons(devices):
        tags = d.get("tags") or []
        pin = pinned_at(d)
        here = pin == d["location"]   # a to: for its own system, pinned where it sits: it has arrived
        if (d.get("device_code") in busy or "spare" in tags or (pin and not here)
                or any(t.startswith(("fleet:", "contract:")) for t in tags)
                or any(t.startswith("to:") and not (here and t == to_tag(star_of(pin))) for t in tags)):
            continue
        by_star[star_of(d["location"])].append(d)

    def best(bs: list[dict]) -> dict:   # the one to keep: working, pinned there
        return min(bs, key=lambda b: (not active(b),
                                      pinned_at(b) != b["location"], b["device_code"]))
    out = []
    for star, bs in sorted(by_star.items()):
        why: dict[str, str] = {}
        at_civ: dict[str, list[dict]] = defaultdict(list)
        for b in bs:
            if b["location"] in civ_locs:
                at_civ[b["location"]].append(b)
        if at_civ:
            keep = {best(x)["device_code"] for x in at_civ.values()}
            for loc, x in at_civ.items():
                k = best(x)["device_code"]
                why.update({b["device_code"]: f"{loc} already has beacon {k}" for b in x if b["device_code"] != k})
            civ_why = f"{star} has a beacon at a civilization's body ({', '.join(sorted(at_civ))})"
        else:
            keep = {best(bs)["device_code"]}
            civ_why = f"{star} already has beacon {next(iter(keep))}"
        out += [{"code": b["device_code"], "location": b["location"], "star": star,
                 "why": why.get(b["device_code"], civ_why)}
                for b in bs if b["device_code"] not in keep]
    return out


def stale_pins(devices: list[dict], busy: set[str] | None = None) -> list[dict]:
    """Beacons pinned (`at:`) to a body in another system that already has a working beacon of yours (live 2026-11-12:
    BADU-3-L4 pinned to RASTUBAN-3, OXETH-BELT-1 to KOMOND-4, XERLARNIS-5-L4 to ZELIONUM-4 since October, left there
    by relay runs while their bodies got beacons of their own). The pin is dropped: the beacon stays where it sits."""
    from .loadouts import pinned_at
    from .wardhub import active
    busy = busy or set()
    up = {d.get("location") for d in beacons(devices) if active(d)}
    out = []
    for d in beacons(devices):
        pin, loc, tags = pinned_at(d), d.get("location"), d.get("tags") or []
        if (not pin or not loc or pin == loc or star_of(pin) == star_of(loc) or pin not in up
                or d.get("device_code") in busy
                or any(t.startswith(("fleet:", "contract:", "to:")) for t in tags)):
            continue
        out.append({"code": d["device_code"], "location": loc, "pin": pin})
    return out


def pinned_for(devices: list[dict], locs: list[str] | set[str]) -> dict | None:
    """A beacon pinned (`at:`) to one of `locs` that isn't there yet: a carrier of the loadout pass brings it."""
    from .loadouts import pinned_at
    return next((d for d in beacons_all(devices) if pinned_at(d) in locs and d.get("location") != pinned_at(d)), None)


def beacons_all(devices: list[dict]) -> list[dict]:
    """Every beacon of yours, deployed or aboard a carrier."""
    return [d for d in devices if beacon_type(d.get("device_type"))]


def is_vessel(d: dict) -> bool:
    """Can carry a beacon around a system: cruises and has a hold or attach points (fleets.cargo_carrier says where)."""
    from . import fleets as fl
    t = d.get("device_type") or ""
    return "cruise" in (d.get("features") or []) and ("vessel" in t or bool(d.get("stow_capacity")) or fl.capacity(d) > 0)


def ride_for(v: dict, devices: list[dict], beacon: dict | None = None) -> dict | None:
    """Where a beacon handed to `v` rides (fleets.cargo_carrier): its hold, its attach points, or those of what it is
    attached to (live 2026-10-23: matrix container 10D7491E, its only slot the cradle with Sk3y-17's matrix, rides on
    surge platform D947853D — every stow failed "No storage space" until the platform's attach points were used)."""
    from . import fleets as fl
    stowable = "stow" in ((beacon or {}).get("available_commands") or ["stow"])
    return fl.cargo_carrier(v, devices, stowable)


def _placement_index(devices: list[dict]) -> tuple[dict, dict, set, dict]:
    """(by code, {carrier: codes aboard}, codes towed, {star: its devices by code}) for placement."""
    by = {d.get("device_code"): d for d in devices}
    holds: dict[str, list[str]] = defaultdict(list)
    attached: set[str] = set()
    per_star: dict[str, list[dict]] = defaultdict(list)
    for d in sorted(devices, key=lambda d: d.get("device_code") or ""):
        per_star[star_of(d.get("location"))].append(d)
        if d.get("stowed_in_device_code"):
            holds[d["stowed_in_device_code"]].append(d["device_code"])
        elif d.get("attached_to_device_code"):   # towed on a carrier's attach points: dropped with a detach
            holds[d["attached_to_device_code"]].append(d["device_code"])
            attached.add(d["device_code"])
    return by, dict(holds), attached, dict(per_star)


def placement(loc: str, devices: list[dict], replicants: dict, stowed_map: dict[str, list[str]],
              busy: set[str] | None = None, use_replicant_vessel: bool = True, keep: set[str] | None = None,
              bps: dict[str, dict] | None = None, vessel_print: bool = True, logistics: set[str] | None = None) -> dict:
    """How to get a beacon deployed at `loc` (beacons can't fly). Cheapest first:
      deploy — a replicant is at loc and its vessel carries one
      carry  — a vessel in the system carries one: fly it there, deploy
      fetch  — (stowing a beacon into a vessel at the same location is confirmed by the player)
               a vessel in the system picks up a loose beacon (tagged `civ` or `spare`, e.g. one just printed on the
               autofactory), flies it there, deploys it
      print  — a replicant is at loc: print one on its vessel (≈100 s), deploy it
      factory — nothing to carry yet: print one on the system's autofactory (tagged `civ`); a later pass fetches it
      none
    Vessels hosting a replicant are only used when use_replicant_vessel is True, or when they're in `logistics` (members
    of a logistics fleet: there for automation, owner 2026-10-20). `print` only when vessel_print is
    True (the automatic pass passes False: a replicant's print lands in its vessel's queue). `keep` = locations whose
    beacon must stay (other event bodies)."""
    from .frozen import derived
    busy, keep, logistics = busy or set(), keep or set(), logistics or set()
    # 2.2.5: the lookups over the whole device list are built once per shared device list, not per body asked about
    # (civ_beacon_pass asks for every civilization body: 2 minutes a pass live 2026-12-25)
    by, holds, attached, per_star = derived(devices, "placement", _placement_index)
    if stowed_map:
        holds = dict(holds)
        for carrier, kids in stowed_map.items():
            have = holds.get(carrier) or []
            holds[carrier] = have + [k for k in kids if k not in have]

    def beacon_in(vessel: str) -> str | None:
        return next((k for k in holds.get(vessel, []) if beacon_type((by.get(k) or {}).get("device_type"))
                     and k not in busy), None)

    hosts = {}
    for code, r in (replicants or {}).items():
        h = r.get("hosted_device_code")
        if h:
            hosts[h] = (code, r)
    from .logistics import riding_hosts
    riders = riding_hosts(devices, {h: rep for h, (rep, _) in hosts.items()}, by)   # + what tows or holds a replicant's host
    star = star_of(loc)
    local = per_star.get(star, [])   # the system's own devices, by code
    rep_here = None
    for host, (rep, r) in hosts.items():
        rloc = r.get("location") or r.get("current_location") or (by.get(host) or {}).get("location")
        if rloc == loc:
            rep_here = (host, rep, r)
            b = beacon_in(host)
            if b:
                return {"kind": "deploy", "beacon": b, "vessel": host, "replicant": rep,
                        "text": f"deploy beacon {b} from {r.get('name') or rep}'s vessel {host} (already at {loc})"}
    if not vessel_print:
        rep_here = None
    def free_to_fly(v: dict) -> bool:
        code = v.get("device_code")
        return (star_of(v.get("location")) == star and code not in busy
                and not str(v.get("status") or "").startswith(("stowed", "travel", "cruis", "surg"))
                and (use_replicant_vessel or code not in riders or code in logistics))
    vessels = [v for v in sorted(local, key=lambda d: d.get("device_code") in riders)
               if is_vessel(v) and free_to_fly(v) and not v.get("attached_to_device_code") and not v.get("stowed_in_device_code")]

    def moves(code: str) -> str:
        rep = riders.get(code)
        return f" (moves your replicant {((replicants or {}).get(rep) or {}).get('name') or rep})" if rep else ""
    for v in vessels:
        b = beacon_in(v["device_code"])
        if b:
            code = v["device_code"]
            return {"kind": "carry", "beacon": b, "vessel": code, "from": v.get("location"),
                    "mode": "attach" if b in attached else "stow", "replicant": riders.get(code),
                    "text": f"fly {v.get('device_type', 'vessel').replace('_', ' ')} {code} {v.get('location')} → {loc} "
                            f"and {'detach' if b in attached else 'deploy'} beacon {b}" + moves(code)}
    # any beacon of yours in this system that isn't at a civilization's body can be moved there — it logs the whole
    # system's traffic wherever it sits, so nothing is lost. Spare / civ-tagged ones first, then e.g. the Kuiper beacon.
    loose = sorted((d for d in local if beacon_type(d.get("device_type")) and star_of(d.get("location")) == star
                    and deployed(d) and d.get("device_code") not in busy and d.get("location") not in keep
                    and d.get("location") != loc and "stow" in (d.get("available_commands") or ["stow"])),
                   key=lambda d: (not ({"civ", "spare"} & set(d.get("tags") or [])), d.get("device_code") or ""))
    rides, seen = [], set()
    for v in sorted(local, key=lambda d: d.get("device_code") in riders):
        if not loose or not is_vessel(v) or star_of(v.get("location")) != star or v.get("device_code") in busy:
            continue
        r = ride_for(v, devices, loose[0])
        if r and r["carrier"]["device_code"] not in seen and free_to_fly(r["flies"]) and r["carrier"]["device_code"] not in busy:
            seen.add(r["carrier"]["device_code"])
            rides.append(r)
    rides.sort(key=lambda r: (r["flies"].get("device_code") in riders, r["mode"] != "stow", r["flies"].get("device_code") or ""))
    if loose and rides:
        b, r = loose[0], rides[0]
        v, code, carrier = r["flies"], r["flies"]["device_code"], r["carrier"]["device_code"]
        on = f" on {carrier}'s attach points" if r["mode"] == "attach" else (f" in {carrier}'s hold" if carrier != code else "")
        return {"kind": "fetch", "beacon": b["device_code"], "beacon_at": b["location"], "vessel": code, "from": v.get("location"),
                "carrier": carrier, "mode": r["mode"], "replicant": riders.get(code), "moves_existing": True,
                "text": f"{v.get('device_type', 'vessel').replace('_', ' ')} {code} picks up beacon {b['device_code']} at "
                        f"{b['location']}{on}, flies it to {loc} and "
                        + ("detaches it" if r["mode"] == "attach" else "deploys it") + moves(code)}
    if loose and not rep_here:
        # there's a beacon to move but no free vessel with a hold right now: wait rather than print another
        held = [v for v in local if is_vessel(v) and star_of(v.get("location")) == star and ride_for(v, devices, loose[0])
                and (use_replicant_vessel or v.get("device_code") not in riders or v.get("device_code") in logistics)]
        b = loose[0]
        return {"kind": "wait", "beacon": b["device_code"], "beacon_at": b["location"], "vessels": [v["device_code"] for v in held],
                "text": f"beacon {b['device_code']} at {b['location']} can be moved there — "
                        + (f"waiting for a vessel ({', '.join(v['device_code'] for v in held)} busy)" if held else
                           f"needs a vessel with a hold in {star} to carry it")}
    if rep_here:
        host, rep, r = rep_here
        return {"kind": "print", "replicant": rep, "vessel": host,
                "text": f"{r.get('name') or rep} is at {loc}: print an FTL beacon on the vessel (≈100 s), then deploy it"}
    from . import printqueue as pq
    # the system's autofactory — never a vessel, least of all one hosting a replicant (they take print orders too;
    # owner, 2026-10-15: civ beacons were landing on replicant vessels)
    fac = pq.least_loaded([f for f in local if "enqueue_print" in (f.get("available_commands") or [])
                           and star_of(f.get("location")) == star and not is_vessel(f)
                           and f.get("device_code") not in hosts], bps or {})
    if fac:
        return {"kind": "factory", "factory": fac["device_code"], "factory_at": fac.get("location"),
                "has_vessel": bool(vessels),
                "text": f"print an FTL beacon on autofactory {fac['device_code']} ({fac.get('location')}); "
                        + ("a vessel then carries it to " + loc if vessels else
                           "then a vessel with a hold is needed in " + star + " to carry it to " + loc)}
    return {"kind": "none", "text": f"no beacon, vessel or autofactory to use in {star} — beacons can't fly: bring a vessel "
                                    "with a beacon stowed, or send a replicant there (it can print one)"}


def placement_steps(p: dict, loc: str) -> list[dict]:
    from .automations import step

    def travel(vessel: str, frm: str | None, to: str) -> dict:
        st = step(f"{vessel}: travel {frm or '?'} → {to}", f"/devices/{vessel}", {"command": "travel", "destination": to},
                  wait=["travel.arrived"], critical=True, match={"destination": to})
        st["wait_device"] = vessel
        return st

    def deploy(b: str) -> dict:
        if p.get("mode") == "attach":   # towed: the carrier lets it go (deploy on an attached device does nothing)
            c = p.get("carrier") or p["vessel"]
            return step(f"{c}: detach beacon {b} at {loc}", f"/devices/{c}", {"command": "detach", "device": b}, critical=True)
        return step(f"deploy beacon {b} at {loc}", f"/devices/{b}", {"command": "deploy"}, critical=True)
    if p["kind"] == "deploy":
        return [deploy(p["beacon"])]
    if p["kind"] == "print":
        return [step(f"{p['replicant']}: print ftl_beacon at {loc}", f"/replicants/{p['replicant']}/print",
                     {"device_type": "ftl_beacon"}, critical=True)]
    if p["kind"] == "carry":
        return [travel(p["vessel"], p["from"], loc), deploy(p["beacon"])]
    if p["kind"] == "fetch":
        steps = [] if p["from"] == p["beacon_at"] else [travel(p["vessel"], p["from"], p["beacon_at"])]
        from .fleets import board_step
        st = board_step(p.get("carrier") or p["vessel"], p["beacon"], p.get("mode") or "stow")
        tag = step(f"{p['beacon']}: drop the civ/spare tag", f"/devices/{p['beacon']}",
                   {"configuration": {"remove_tags": ["civ", "spare"]}}, method="PATCH")
        return steps + [st, tag, travel(p["vessel"], p["beacon_at"], loc), deploy(p["beacon"])]
    if p["kind"] == "factory":
        return [step(f"{p['factory']}: print ftl_beacon for {loc}", f"/devices/{p['factory']}",
                     {"command": "enqueue_print", "device_type": "ftl_beacon", "quantity": 1, "tags": ["civ"]}, critical=True)]
    return []


# --- notifications ----------------------------------------------------------------------------------------------
async def notify(db, hub, title: str, level: str = "alert", link: str = "/traffic") -> None:
    from .db import now_iso
    cur = await db.execute("INSERT INTO notifications(event_id, level, title, body, link, created_at) VALUES(?,?,?,?,?,?)",
                           (None, level, title, None, link, now_iso()))
    if hub:
        hub.publish("notify", {"id": cur.lastrowid, "level": level, "title": title, "link": link})


async def sync(db, api, hub, rule_cfg: dict | None, max_beacons: int = 20, profile_lookups: int = 5) -> dict:
    """Read every deployed beacon's audit log; alert on new visitors (when the rule is on). Returns stats."""
    from .api import ApiError
    from .db import now_iso
    devices = await db.kv_get("devices", []) or []
    state = await db.kv_get("traffic", {}) or {}
    errors: dict[str, str] = {}
    new_all: list[dict] = []
    bs = beacons(devices)[:max_beacons]
    for b in bs:
        try:
            body = await api.request("GET", f"/devices/{b['device_code']}/audit", params={"latest": "true", "limit": 50},
                                     background=True)
        except ApiError as e:
            errors[b["device_code"]] = e.message
            continue
        rows = (body or {}).get("audit") or []
        new_all += merge(state, b, rows)
    state["read_at"] = now_iso()
    state["errors"] = errors
    state["beacons"] = [{"code": b["device_code"], "location": b.get("location")} for b in bs]
    # names and profiles of the replicants we've seen (Activity › Contacts; kv replicant_profiles follows it)
    from . import contacts
    mine = my_codes(await db.kv_get("account", {}) or {}, await db.kv_get("replicants", {}) or {}, devices)
    try:
        await contacts.update(db, api, mine, profile_lookups, state)
    except Exception:   # never let contacts break the beacon read
        import logging
        logging.getLogger(__name__).exception("contacts update failed")
    from . import missingbp   # sightings of device types we have no blueprint for (Missing blueprints page)
    try:
        await missingbp.refresh(db, max_age_min=missingbp.REFRESH_MIN)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("missing blueprints refresh failed")
    profiles = await db.kv_get("replicant_profiles", {}) or {}
    alerts = []
    if rule_cfg:
        rh = rule_cfg.get("repeat_hours")
        try:
            repeat = timedelta(hours=max(0, int(rh if rh not in (None, "") else 6)))   # 0 is a valid choice: every time
        except (TypeError, ValueError):
            repeat = timedelta(hours=6)
        alerted = state.setdefault("alerted", {})
        now = datetime.now(timezone.utc)
        recent = [e for e in new_all if (_ts(e.get("logged_at")) or now) > now - timedelta(hours=24)]
        for (rep, star), rows in visitors(recent, mine, bool(rule_cfg.get("include_npcs", True)), profiles).items():
            key = f"{rep}|{star}"
            last = _ts(alerted.get(key))
            if last and now - last < repeat:
                continue
            alerted[key] = now.isoformat(timespec="seconds")
            text = visitor_text(rep, star, rows, profiles)
            alerts.append(text)
            await notify(db, hub, text, "alert", f"/traffic?star={star}")
    await db.kv_set("traffic", state)
    return {"beacons": len(bs), "new": len(new_all), "alerts": alerts, "errors": errors}


def systems_from_rows(rows: list[Any]) -> dict[str, dict]:
    out = {}
    for r in rows:
        try:
            out[r["star"]] = json.loads(r["data"])
        except (TypeError, ValueError, KeyError):
            continue
    return out
