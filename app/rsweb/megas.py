"""Where the megastructures are, for the galaxy map's megastructure symbol. A megastructure sits at a system object
location (STAR-OBJ-n, docs: locations / megastructures), and system objects show up in system scans; the scan's
field for them isn't documented, so any entry in a stored scan that says it's a megastructure counts. Also: the
megastructures you contributed to (megastructure.contributed) and the known datacenter (sim.DATACENTER).
{star: [designation, ...]}."""
from __future__ import annotations

import json
from typing import Any

_cache: dict[str, Any] = {"key": None, "val": {}}


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def in_scan(data: Any) -> dict[str, str]:
    """The megastructures a stored system scan mentions, wherever in it they are: {location: megastructure_type}.
    Keyed by the STAR-OBJ-n location, not the designation (SPACE-STATION-006, DERELICT-RING-001), which names no star:
    before 1.276.0 every scanned megastructure landed on a nonexistent star and never showed (Joe 2026-10-27)."""
    out: dict[str, str] = {}

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            code = x.get("location") or x.get("designation") or x.get("code")
            kind = str(x.get("location_type") or x.get("object_type") or x.get("type") or "").lower()
            if isinstance(code, str) and (kind == "megastructure" or isinstance(x.get("megastructure"), dict)):
                out[code] = str(x.get("megastructure_type") or (x.get("megastructure") or {}).get("type") or "")
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(data)
    return out


async def known(db) -> dict[str, list[str]]:
    from .sim import DATACENTER
    stamp = await db.fetchone("SELECT COUNT(*) AS n, MAX(updated_at) AS t FROM systems")
    ev = await db.fetchone("SELECT MAX(seq) AS s FROM events WHERE event = 'megastructure.contributed'")
    key = (stamp["n"], stamp["t"], ev["s"])
    if _cache["key"] == key:
        return _cache["val"]
    codes, stations, types = {DATACENTER}, set(), {DATACENTER: "datacenter"}
    for r in await db.fetchall("SELECT data FROM systems WHERE megas"):   # only scans naming a megastructure
        try:
            found = in_scan(json.loads(r["data"] or "{}"))
        except ValueError:
            continue
        codes |= set(found)
        types.update({c: t for c, t in found.items() if t})
        stations |= {c for c, t in found.items() if t == "space_station"}
    for r in await db.kept_rows("megas", "event = 'megastructure.contributed'"):   # read once, then only new ones
        p = json.loads(r["payload"] or "{}") or {}
        c = r["location"] or p.get("location") or p.get("megastructure_designation")   # the designation names no star
        if c:
            codes.add(c)
    out: dict[str, list[str]] = {}
    for c in sorted(codes):
        out.setdefault(star_of(c), []).append(c)
    _cache.update(key=key, val=out, stations=stations, types=types)
    return out


STATION_RE = ("space station",)


def stations_in(overview: Any) -> set[str]:
    """Systems with a colony space station, from GET /overview: a storyline or event whose summary says space station
    and lists systems (live 2026-10-27: "Terraforming the Colony Worlds" names the twelve where the Exodus Ark's
    replicants built one). Scans list a station as a megastructure (type space_station) only once the system is scanned."""
    out: set[str] = set()
    ov = overview if isinstance(overview, dict) else {}
    for x in (ov.get("storylines") or []) + (ov.get("events") or []):
        if isinstance(x, dict) and any(w in str(x.get("summary") or "").lower() for w in STATION_RE):
            out |= {star_of(c) for c in x.get("locations") or [] if isinstance(c, str) and c}
    return out


async def remember_stations(db, overview: Any) -> None:
    """Keep every station system the overview has named (kv colony_stations), so they stay once the storyline ends."""
    new = stations_in(overview)
    old = set(await db.kv_get("colony_stations", []) or [])
    if new - old:
        await db.kv_set("colony_stations", sorted(old | new))


async def stations(db) -> set[str]:
    """Systems with a space station: scanned (megastructure_type space_station) or named by the overview."""
    await known(db)
    return {star_of(c) for c in _cache.get("stations") or ()} | set(await db.kv_get("colony_stations", []) or []) \
        | stations_in(await db.kv_get("overview", {}))


def other_than_stations(codes: list[str]) -> list[str]:
    """The megastructures among codes that aren't space stations (those get the station wheel, not the hexagon)."""
    st = _cache.get("stations") or set()
    return [c for c in codes if c not in st]


async def dashboard_rows(db) -> list[dict]:
    """Dashboard › Stations & megastructures: one row per system with a colony station or another megastructure,
    {star, items: [label, ...], station}. Station names come from GET /stations (kv stations), other megastructures
    from system scans and contributions, typed by the scan (Joe 2026-11-12)."""
    by_star = await known(db)
    types = _cache.get("types") or {}
    rows: dict[str, dict] = {}
    for st in ((await db.kv_get("stations", {})) or {}).get("stations") or []:
        if isinstance(st, dict) and st.get("location"):
            r = rows.setdefault(star_of(st["location"]), {"items": [], "station": True})
            r["items"].append(str(st.get("name") or st.get("slug") or st["location"]))
    for star in await stations(db):
        rows.setdefault(star, {"items": ["space station"], "station": True})
    for star, codes in by_star.items():
        for c in codes:
            t = (types.get(c) or "megastructure").replace("_", " ")
            if t == "space station" and rows.get(star, {}).get("station"):
                continue
            r = rows.setdefault(star, {"items": [], "station": False})
            if t not in r["items"]:
                r["items"].append(t)
    return [{"star": k, **v} for k, v in sorted(rows.items()) if k]


_tour_memo: dict = {}


def shortest_path(stars: list[str], xyz: dict[str, tuple], near: tuple | None = None) -> list[str]:
    """The shortest open path through every star (Held-Karp, exact; 12 stations take well under a second), turned so it
    starts at the end nearer `near` (SOLARES, the Sol-zone hub)."""
    import math
    st = [s for s in stars if s in xyz]
    n = len(st)
    if n < 3:
        return st
    d = [[math.dist(xyz[a], xyz[b]) for b in st] for a in st]
    inf = float("inf")
    cost = [[inf] * n for _ in range(1 << n)]
    back = [[-1] * n for _ in range(1 << n)]
    for i in range(n):
        cost[1 << i][i] = 0.0
    for m in range(1, 1 << n):
        cm = cost[m]
        for j in range(n):
            c = cm[j]
            if c == inf:
                continue
            dj = d[j]
            for k in range(n):
                if not m >> k & 1:
                    nm = m | 1 << k
                    v = c + dj[k]
                    if v < cost[nm][k]:
                        cost[nm][k], back[nm][k] = v, j
    m = (1 << n) - 1
    j = min(range(n), key=lambda i: cost[m][i])
    path = []
    while j >= 0:
        path.append(st[j])
        m, j = m ^ (1 << j), back[m][j]
    if near in xyz and math.dist(xyz[near], xyz[path[0]]) > math.dist(xyz[near], xyz[path[-1]]):
        path.reverse()
    return path


async def station_tour(db, stars: list[str], start: str = "SOLARES") -> list[dict]:
    """Dashboard › Stations: the station systems in the shortest travel order (Joe 2026-11-12), each with the leg's
    light years from the one before (the first from `start`). Straight-line distances; surges take about 50 s/ly."""
    import asyncio, math
    from .relaynet import star_pos, _xyz
    pos = await star_pos(db)
    xyz = {s: _xyz(pos[s]) for s in set(stars) | {start} if pos.get(s) and _xyz(pos[s])}
    key = (tuple(sorted(stars)), start, tuple(sorted(xyz.items())))
    if _tour_memo.get("key") != key:
        path = await asyncio.to_thread(shortest_path, stars, xyz, start)
        out, prev = [], start if start in xyz else None
        for s in path:
            out.append({"star": s, "ly": round(math.dist(xyz[prev], xyz[s]), 1) if prev else None})
            prev = s
        _tour_memo.update(key=key, val=out)
    return _tour_memo["val"]


async def nearest_hubs(db, stars: list[str]) -> dict[str, dict]:
    """Dashboard › Stations: each star's nearest printing hub (home of a stationed fleet that takes materials in, as
    balance.hubs counts them) and its straight-line light years, {star: {hub, ly}} (Joe 2026-11-15)."""
    from . import balance
    from .relaynet import star_pos
    pos = await star_pos(db)
    hubs = sorted({f["home"] for f in await db.kv_get("fleets", []) or [] if isinstance(f, dict) and f.get("home")
                   and f.get("station") and f.get("materials") == "self" and f.get("role") != "logistics"})
    out = {}
    for s in stars:
        h = balance.nearest(s, hubs, pos)
        if h:
            out[s] = {"hub": h, "ly": round(balance._dist(s, h, pos), 1)}
    return out
