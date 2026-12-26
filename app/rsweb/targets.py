"""Everything we know is *in one star system*, gathered from the latest scan reports.

Sources, newest knowledge wins for notes:
  • the cached system scan (planets, belts, Kuiper/Oort, entry point)
  • cached location details (belt resource sites, planet/moon/object details)
  • any event that mentions a code in this system (scan/search reports, salvage, objects, arrivals …)
  • stockpiles (inventory) and where your devices are
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
from collections import defaultdict
from typing import Any

from datetime import datetime, timedelta, timezone

from .db import now_iso
from .commands import moon_numbers
from .shapes import as_amounts

# "abundant" is a game rating too (NIONOOO rares and volatiles, live 2026-12-26); it was missing here, so those
# resources scored nothing. Its place between high and rich is unverified live.
LEVELS = ["scarce", "low", "moderate", "high", "abundant", "rich"]
GOOD_LEVELS = ("high", "abundant", "rich")
CATEGORY_ORDER = ["belt", "site", "salvage", "stockpile", "planet", "moon", "lagrange", "object", "outer", "asteroid", "star",
                  "other"]
CATEGORY_LABEL = {"belt": "Asteroid belts", "site": "Resource sites", "salvage": "Salvage", "stockpile": "Stockpiles",
                  "planet": "Planets", "moon": "Moons", "lagrange": "Lagrange points", "object": "Objects",
                  "outer": "Outer system", "asteroid": "Kuiper/Oort asteroids", "star": "Star", "other": "Other"}


def category(code: str, star: str) -> str:
    rest = code[len(star):].lstrip("-")
    if not rest:
        return "star"
    if re.search(r"-SAL-\d+$", code):
        return "salvage"
    if re.fullmatch(r"BELT-\d+-SITE-\d+", rest):
        return "site"
    if re.fullmatch(r"BELT-\d+", rest):
        return "belt"
    if rest in ("KUIPER", "OORT"):
        return "outer"
    if re.fullmatch(r"(KUIPER|OORT)-\d+", rest):   # bodies a detect run found there (live 2026-11-15: RENGRELOR-KUIPER-3)
        return "asteroid"
    if re.fullmatch(r"OBJ-\d+", rest):
        return "object"
    if re.fullmatch(r"\d+-L[1-5]", rest):
        return "lagrange"
    if re.fullmatch(r"\d+", rest):
        return "planet"
    if re.fullmatch(r"\d+-\d+", rest):
        return "moon"
    return "other"


def _res_note(resources: Any) -> str:
    if not isinstance(resources, dict):
        return ""
    ranked = sorted(((r, lvl) for r, lvl in resources.items() if isinstance(lvl, str)),
                    key=lambda x: -(LEVELS.index(x[1]) if x[1] in LEVELS else -1))
    good = [f"{r} {lvl}" for r, lvl in ranked if lvl in GOOD_LEVELS]
    return ", ".join(good[:3]) or ", ".join(f"{r} {lvl}" for r, lvl in ranked[:2])


def _loc_range(star: str) -> tuple[str, str]:
    """Locations in a system as an index-friendly range: "STAR-" ≤ location < "STAR." ('.' follows '-'), the same
    as LIKE 'STAR-%' but able to use ix_events_loc_event."""
    return f"{star}-", f"{star}."


KUIPER_HOURS = 24.0   # a detected Kuiper object stays this long (docs; rockchase.KUIPER_HOURS)


def _iso(v: str | None) -> str | None:
    """A timestamp as UTC ISO text ('…+00:00'), comparable as a string with now_iso(); None when unreadable."""
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def in_star(code: str, star: str) -> bool:
    """`code` is the system `star` or somewhere in it (KEL-3 is in KEL; KELMORNEA-3 isn't)."""
    return code == star or code.startswith(star + "-")


def _codes_in(obj: Any, pattern: re.Pattern) -> set[str]:
    return set(pattern.findall(json.dumps(obj))) if obj else set()


async def system_targets(db, star: str) -> dict:
    """{"targets": [{code, category, note, stock}], "by_category": {...}, "resources": {res: {level, stock}}}."""
    star = (star or "").upper()
    if not star:
        return {"targets": [], "by_category": {}, "resources": {}, "scanned": None}
    pat = re.compile(r'"(' + re.escape(star) + r'(?:-[A-Z0-9]+)*)"')
    found: dict[str, dict] = {}

    def add(code: str | None, note: str = "", **extra) -> None:
        if not isinstance(code, str) or not (code == star or code.startswith(star + "-")):
            return
        t = found.setdefault(code, {"code": code, "category": category(code, star), "note": "", "stock": {}})
        if note and not t["note"]:
            t["note"] = note
        t.update({k: v for k, v in extra.items() if v})

    best_level: dict[str, int] = {}
    row = await db.fetchone("SELECT data, updated_at FROM systems WHERE star=?", (star,))
    scanned = row["updated_at"] if row else None
    scan = json.loads(row["data"]) if row else {}
    add(star, f"{(scan.get('star') or {}).get('spectral_type', '')} star".strip())
    for p in scan.get("planets") or []:
        des = p.get("designation")
        note = " · ".join(x for x in [p.get("type"), "habitable zone" if p.get("in_habitable_zone") else "",
                                        f"{p.get('moon_count')} moons" if p.get("moon_count") else ""] if x)
        add(des, note)
        for lp in ("L4", "L5"):
            add(f"{des}-{lp}", f"Lagrange point of {des}")
        for n in moon_numbers(p):
            add(f"{des}-{n}", f"moon of {des}")
    for b in ((scan.get("asteroid_belt") or {}).get("belts")) or []:
        add(b.get("designation"), " · ".join(x for x in [b.get("density"), _res_note(b.get("resources"))] if x))
        for r, lvl in (b.get("resources") or {}).items():
            if lvl in LEVELS:
                best_level[r] = max(best_level.get(r, -1), LEVELS.index(lvl))
    outer = scan.get("outer_system") or {}
    for k in ("kuiper", "oort"):
        o = outer.get(k) or {}
        add(o.get("designation"), f"{k.title()} · {o.get('distance_au', '?')} AU")
    if scan.get("entry_point"):
        add(scan["entry_point"], "entry point")
    for o in scan.get("system_objects") or []:   # megastructures etc. at STAR-OBJ-n (live 2026-10-18: TWAFFY's Derelict Ring)
        if isinstance(o, dict):
            add(o.get("location") or o.get("designation"),
                " · ".join(str(x) for x in [o.get("title"), (o.get("megastructure_type") or o.get("object_type") or "").replace("_", " ")] if x))

    # Kuiper / Oort objects (STAR-KUIPER-n) are tracked for KUIPER_HOURS after a detect run finds them: keep the
    # newest time each was reported, so the stale ones can be dropped below (Joe 2026-12-08: RENGRELOR's ring)
    seen: dict[str, str] = {}

    def saw(codes, at: str | None) -> None:
        for c in codes:
            if isinstance(c, str) and category(c, star) == "asteroid" and at and at > seen.get(c, ""):
                seen[c] = at

    # cached location details (resource sites etc.)
    for r in await db.fetchall("SELECT key, value, updated_at FROM kv WHERE key >= ? AND key < ?",
                                (f"loc:{star}", _after_prefix(f"loc:{star}"))):
        loc_code = r["key"][4:]
        if not (loc_code == star or loc_code.startswith(star + "-")):
            continue
        detail = json.loads(r["value"])
        saw(_codes_in(detail, pat), r["updated_at"])
        for site in detail.get("resource_sites") or []:
            if isinstance(site, str):
                add(site, "resource site")
            elif isinstance(site, dict):
                code = site.get("designation") or site.get("site") or site.get("code") or site.get("location")
                res = site.get("resource_type") or site.get("resource")
                lvl = site.get("availability") or site.get("abundance")
                add(code, " · ".join(str(x) for x in [res, lvl] if x) or "resource site")
        obj = detail.get("object") or {}
        if obj:
            add(obj.get("designation"), " · ".join(str(x) for x in [obj.get("object_type"), obj.get("composition")] if x))
        for c in _codes_in(detail, pat):
            add(c)

    # events: scan/search reports, salvage, mining sites, arrivals …
    rows = await db.fetchall("SELECT event, location, payload, created_at, received_at FROM events WHERE star=? OR "
                             "(location >= ? AND location < ?) ORDER BY seq DESC LIMIT 3000", (star, *_loc_range(star)))
    for r in rows:
        p = json.loads(r["payload"] or "{}")
        saw([r["location"], p.get("designation"), *_codes_in(p, pat)], _iso(r["created_at"] or r["received_at"]))
        name = r["event"]
        if name == "salvage.discovered":
            add(p.get("designation") or p.get("location"), " · ".join(str(x) for x in [p.get("name"), p.get("salvage_type")] if x) or "salvage")
        elif name in ("mining.started", "mining.retargeted"):
            add(p.get("site"), " · ".join(str(x) for x in [p.get("resource_type") or p.get("new_resource"), p.get("availability")] if x))
        elif name == "mining.relocated":   # v3.0.0: {location, resource_type, old_site, new_site}
            add(p.get("new_site"), str(p.get("resource_type") or ""))
        elif name == "system.object_detected":
            add(p.get("object_designation"), f"incoming · {p.get('size_class', '')}".strip(" ·"))
        elif name == "detect.completed":   # {designation, composition, mass_class} (live 2026-11-15)
            add(p.get("designation"), " · ".join(str(x) for x in [p.get("mass_class"), p.get("composition")] if x) or "detected")
        elif name in ("site.depleted", "salvage.depleted"):
            add(p.get("site"), "depleted")
        add(r["location"])
        for c in _codes_in(p, pat):
            add(c)

    # stockpiles & your devices
    stock_total: dict[str, float] = defaultdict(float)
    for inv in await db.kv_get("inventory", []) or []:
        loc = inv.get("location") or ""
        if loc == star or loc.startswith(star + "-"):
            items = as_amounts(inv.get("items"))
            add(loc)
            found[loc]["stock"] = items
            for k, v in items.items():
                stock_total[k] += v
    here_devices: dict[str, int] = defaultdict(int)
    for d in await db.kv_get("devices", []) or []:
        loc = d.get("location") or ""
        if loc == star or loc.startswith(star + "-"):
            here_devices[loc] += 1
            add(loc)
    # owner 2026-10-22: an object (STAR-OBJ-n) shows only while it exists: an incoming asteroid still open on the Defense
    # page, or a structure in the system's latest scan. Past encounters stay in the Defense page's Concluded list.
    tracked = await db.kv_get("objects", {}) or {}
    live = {c for o in scan.get("system_objects") or [] if isinstance(o, dict)
            and (c := o.get("location") or o.get("designation")) not in tracked
            and "asteroid" not in str(o.get("object_type") or "")}   # a scan can be older than the rock's end
    live |= {des for des, o in tracked.items() if in_star(des, star) and not o.get("closed")}
    for code in [c for c, t in found.items() if t["category"] == "object" and c not in live and not here_devices.get(c)]:
        found.pop(code)
    # a Kuiper / Oort object shows while the game still tracks it: reported within KUIPER_HOURS, an open rock, or
    # devices of yours there
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=KUIPER_HOURS)).isoformat(timespec="seconds")
    for code in [c for c, t in found.items() if t["category"] == "asteroid" and seen.get(c, "") < cutoff
                 and not here_devices.get(c) and not (c in tracked and not tracked[c].get("closed"))]:
        found.pop(code)
    for code, t in found.items():
        t["devices"] = here_devices.get(code, 0)
        bits = [t["note"]] if t["note"] else []
        if t["stock"]:
            top = sorted(t["stock"].items(), key=lambda kv: -kv[1])[:2]
            bits.append("stock " + ", ".join(f"{int(q)} {r}" for r, q in top))
        if t["devices"]:
            bits.append(f"{t['devices']} of your devices")
        t["label"] = " · ".join(bits)

    res = await system_resources(db, star)
    hidden = res["hidden"]
    # a site or salvage is shown only while the resource data counts it as live — codes picked up from old event
    # payloads (digests, logs) never went through the depleted / closed checks
    live = {x["code"] for x in res["sites_shown"]} | {x["code"] for x in res["salvage_shown"]}
    targets = sorted((t for t in found.values() if t["code"] not in hidden
                      and (t["category"] not in ("site", "salvage") or t["code"] in live)),
                     key=lambda t: (CATEGORY_ORDER.index(t["category"]), t["code"]))
    by_cat: dict[str, list] = defaultdict(list)
    for t in targets:
        by_cat[t["category"]].append(t)
        if t["stock"]:
            by_cat["stockpile"].append(t)
    resources = {r: {"level": LEVELS[best_level[r]] if r in best_level else None, "stock": stock_total.get(r, 0)}
                 for r in set(best_level) | set(stock_total)}
    return {"star": star, "targets": targets, "by_category": dict(by_cat), "resources": resources, "scanned": scanned}


def options_for(sys_t: dict, categories: list[str] | None) -> list[tuple[str, list[dict]]]:
    """Grouped options for a location <select>: [(group label, [targets])], limited to `categories` if given."""
    cats = categories or [c for c in CATEGORY_ORDER if c != "stockpile"]
    groups = []
    seen: set[str] = set()
    for c in cats:
        items = [t for t in sys_t.get("by_category", {}).get(c, []) if t["code"] not in seen]
        seen.update(t["code"] for t in items)
        if items:
            groups.append((CATEGORY_LABEL.get(c, c), items))
    return groups


# --- quantities: what can be mined or salvaged in a system ------------------------------------------
QTY_KEYS = ("quantity", "remaining", "remaining_quantity", "amount", "available", "reserve", "reserves", "total", "size")


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def site_quantity(site: dict) -> tuple[dict[str, float], float | None]:
    """({resource: qty}, total) from a resource-site or salvage record, whatever the field names are."""
    res = site.get("resources")
    if isinstance(res, (dict, list)):
        amounts = {k: v for k, v in as_amounts(res).items() if v}
        if amounts:
            return amounts, sum(amounts.values())
    for k in QTY_KEYS:
        q = _num(site.get(k))
        if q is not None:
            r = site.get("resource_type") or site.get("resource")
            return ({r: q} if r else {}), q
    return {}, None


def _site_code(site: dict) -> str | None:
    return site.get("designation") or site.get("site") or site.get("code") or site.get("location")


_res_memo: dict[str, tuple[tuple, dict]] = {}


def _after_prefix(p: str) -> str:
    """The first string after every string that starts with `p`: `key >= p AND key < _after_prefix(p)` is a prefix
    match on the primary key (LIKE is case-blind, so SQLite scanned the whole kv table for it: once per system)."""
    return p[:-1] + chr(ord(p[-1]) + 1)
_inv_memo: list = [None, [], {}]


async def _inventory(db) -> tuple[list, dict[str, str]]:
    """The stockpiles, decoded once per change, and each system's own part of them as text (system_resources runs for
    every system on /fleets and prospects; a stockpile changing in one system leaves the others' answers standing)."""
    stamp = db.kv_version("inventory")
    if _inv_memo[0] != stamp:
        inv = await db.kv_get("inventory", []) or []
        per: dict[str, list] = defaultdict(list)
        for x in inv:
            if isinstance(x, dict) and x.get("location"):
                per[str(x["location"]).split("-")[0].upper()].append(x)
        sig = {k: json.dumps(v, sort_keys=True, default=str) for k, v in per.items()}
        if db.kv_version("inventory") == stamp:
            _inv_memo[0], _inv_memo[1], _inv_memo[2] = stamp, inv, sig
        return inv, sig
    return _inv_memo[1], _inv_memo[2]


async def system_resources(db, star: str) -> dict:
    """Memoized _system_resources; the answer is shared, so callers only read it. It stands until the database stores
    an event, a location detail or a scan of this system (db.star_gen), deletes rows, or the system's stockpiles change:
    no query is needed to tell (a token query per system made the prospects page 2,000 queries, 2026-11-12)."""
    star = (star or "").upper()
    if not hasattr(db, "star_gen"):   # a stand-in database (tests): nothing to tell changes by, so no memo
        return await _system_resources(db, star, await db.kv_get("inventory", []) or [])
    inv, sig = await _inventory(db)
    tok = (id(db), db.star_gen.get(star, 0), db.gen["all"], sig.get(star))
    hit = _res_memo.get(star)
    if hit and hit[0] == tok:
        return hit[1]
    out = await _system_resources(db, star, inv)
    if tok[1:3] == (db.star_gen.get(star, 0), db.gen["all"]):   # nothing stored while it was worked out
        _res_memo[star] = (tok, out)
    return out


from .db import RES_KINDS   # noqa: E402  (db.gen["res"] moves when one of these is stored)


def _res_apply(acc: dict, r: dict, p: dict, star: str) -> None:
    """One mining / salvage event into a system's history {depleted: set, sites: {}, salvage: {}}."""
    if r["event"] in ("site.depleted", "salvage.depleted"):
        acc["depleted"].add(p.get("site") or "")
    elif r["event"] == "salvage.discovered":
        code = p.get("designation") or p.get("location")
        if code and in_star(code, star):
            amounts, total = site_quantity(p)
            acc["salvage"][code] = {"code": code, "name": p.get("name"), "type": p.get("salvage_type"), "amounts": amounts,
                                    "base": dict(amounts), "total": total, "at": r["created_at"], "source": "discovered"}
    else:
        code = p.get("new_site") if r["event"] == "mining.relocated" else p.get("site")
        if code and in_star(code, star) and code not in acc["sites"]:
            acc["sites"][code] = {"code": code, "belt": code.rsplit("-SITE-", 1)[0],
                                  "resource": p.get("resource_type") or p.get("new_resource"),
                                  "level": p.get("availability"), "amounts": {}, "total": None, "at": None, "source": "mining"}


async def _res_history(db, star: str, reset) -> tuple[set, dict, dict]:
    """A system's mining / salvage history read from its own events (before the fold is built, and in tests)."""
    from . import season
    # Each half on the index that holds both of its columns, so rows of other kinds (the system's thousands of scans)
    # are passed over inside the index without reading them: with `+event` the OR read every event of the system,
    # and pathing_pass, which asks for every scanned system, waited minutes on it after a restart (2026-12-25).
    marks = ",".join("?" * len(RES_KINDS))
    rows = await db.fetchall(
        f"SELECT seq, event, payload, created_at, received_at FROM events INDEXED BY ix_events_star_event "
        f"WHERE star = ? AND event IN ({marks}) UNION "
        f"SELECT seq, event, payload, created_at, received_at FROM events INDEXED BY ix_events_loc_event "
        f"WHERE location >= ? AND location < ? AND event IN ({marks}) ORDER BY seq",
        (star, *RES_KINDS, *_loc_range(star), *RES_KINDS))
    acc = {"depleted": set(), "sites": {}, "salvage": {}}
    for r in rows:
        if season.before(r["created_at"] or r["received_at"], reset):
            continue
        _res_apply(acc, r, json.loads(r["payload"] or "{}"), star)
    return acc["depleted"], acc["sites"], acc["salvage"]


# The fold: every system's mining / salvage history, built once in the background (outside the engine lock) and then
# kept up by reading only the new events of these kinds (db.gen["res"] moves when one is stored). Saved in the
# star_resources table, so a restart reads one small table instead of two index reads per scanned system: after each
# 2.x restart pathing_pass held the engine for minutes asking for every system's history on a cold 2.3 GB file.
RES_STATE_KV = "star_resources_state"
RES_CHUNK = 50_000   # seqs per background read (live 3.3 M events: about 70 reads)
RES_FIRST = 50_000   # read inline on the first call when the whole history is that short (a new account, tests)
_fold: dict = {"db": None, "seq": 0, "reset": None, "gen": None, "by": None, "task": None}


def _res_blank() -> dict:
    return {"depleted": set(), "sites": {}, "salvage": {}}


async def _res_read(db, fold: dict, window: int | None = None) -> bool:
    """Fold events of RES_KINDS after fold["seq"] (the next `window` seqs, else all) into fold["by"]; saves the
    systems it changed. True when caught up. A window, not a LIMIT: with ORDER BY seq over several kinds SQLite reads
    every later row of them before it sorts, so each chunk would have read the whole rest of the history."""
    from . import season
    marks = ",".join("?" * len(RES_KINDS))
    top = None
    if window:
        row = await db.fetchone("SELECT MAX(seq) AS m FROM events")
        top = int((row or {}).get("m") or 0)
    hi = fold["seq"] + window if window else None
    rows = await db.fetchall(
        f"SELECT seq, event, star, location, payload, created_at, received_at FROM events INDEXED BY ix_events_event "
        f"WHERE event IN ({marks}) AND seq > ?" + (" AND seq <= ?" if hi else "") + " ORDER BY seq",
        (*RES_KINDS, fold["seq"], *((hi,) if hi else ())))
    changed: set[str] = set()
    for r in rows:
        fold["seq"] = max(fold["seq"], r["seq"])
        if season.before(r["created_at"] or r["received_at"], fold["reset"]):
            continue
        try:
            p = json.loads(r["payload"] or "{}")
        except ValueError:
            continue
        for star in {str(x).split("-")[0].upper() for x in (r["star"], r["location"]) if x} - {""}:
            if star.startswith("VIRT"):
                continue   # simulated systems: their events are deleted with the run
            _res_apply(fold["by"].setdefault(star, _res_blank()), r, p, star)
            changed.add(star)
    if getattr(db, "role", "") == "web":
        return not hi or hi >= top   # the page process keeps its copy up to date in memory; the core saves it
    if changed:
        await db.executemany("INSERT INTO star_resources(star, data) VALUES(?, ?) ON CONFLICT(star) DO UPDATE SET data=excluded.data",
                             [(st, json.dumps({**fold["by"][st], "depleted": sorted(fold["by"][st]["depleted"])}))
                              for st in changed])
    if hi:
        fold["seq"] = max(fold["seq"], min(hi, top))
    await db.kv_set(RES_STATE_KV, {"seq": fold["seq"], "reset": fold["reset"], "ready": fold.get("ready", False)})
    return not hi or hi >= top


async def _res_build(db, fold: dict) -> None:
    """Catch the fold up in chunks, without the engine lock, then mark it ready."""
    try:
        while not await _res_read(db, fold, RES_CHUNK):
            await asyncio.sleep(0)
        fold["ready"] = True
        await db.kv_set(RES_STATE_KV, {"seq": fold["seq"], "reset": fold["reset"], "ready": True})
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("rsweb.targets").exception("system resources fold failed; it starts over on the next read")
        fold["db"] = None
    finally:
        fold["task"] = None


async def _res_fold(db) -> dict | None:
    """{star: history} once the fold is built and caught up; None until then (callers read the system's own events)."""
    from . import season
    if not hasattr(db, "gen") or not hasattr(db, "executemany"):
        return None
    reset = await season.reset_at(db)
    kept = db.gen.get("kept", 0)   # moves on deletes other than routine expiry (a simulation's cleanup): start over
    if _fold["db"] is not db or _fold["reset"] != reset or _fold.get("kept") != kept:
        if _fold.get("task"):
            return None   # a build for this database is running
        st = await db.kv_get(RES_STATE_KV, None) or {}
        if getattr(db, "role", "") == "web" and not (st.get("reset") == reset and st.get("ready")):
            return None   # the core builds it; until then the page process reads each system's own events
        known = _fold["db"] is db and getattr(db, "role", "") != "web"   # this process saw the fold start over: the saved one is stale too
        _fold.update(db=db, reset=reset, kept=kept, gen=None, ready=False, by={}, seq=0)
        if st.get("reset") == reset and int(st.get("seq") or 0) > 0 and not known:
            # saved: ready, or a fill a restart cut short (each deploy restarts): carry on from where it was
            for r in await db.fetchall("SELECT star, data FROM star_resources"):
                d = json.loads(r["data"])
                _fold["by"][r["star"]] = {"depleted": set(d.get("depleted") or ()), "sites": d.get("sites") or {},
                                          "salvage": d.get("salvage") or {}}
            _fold.update(seq=int(st.get("seq") or 0), ready=bool(st.get("ready")))
            if not _fold["ready"]:
                from .db import detached_task
                _fold["task"] = detached_task(_res_build(db, _fold), "star-resources-fold")
                return None
        else:
            await db.execute("DELETE FROM star_resources")
            if await _res_read(db, _fold, RES_FIRST):   # a small history (a new account, tests): built right here
                _fold["ready"] = True
                await db.kv_set(RES_STATE_KV, {"seq": _fold["seq"], "reset": reset, "ready": True})
            else:   # the rest outside the engine lock (a one-time fill under it held everything, 2026-12-21)
                from .db import detached_task
                _fold["task"] = detached_task(_res_build(db, _fold), "star-resources-fold")
                return None
    if not _fold.get("ready"):
        return None
    gen = db.gen.get("res", 0)
    if _fold["gen"] != gen:
        await _res_read(db, _fold)
        _fold["gen"] = gen
    return _fold["by"]


async def _system_resources(db, star: str, inventory: list) -> dict:
    """Mining sites and salvage in a system with the quantities we know, plus stockpiles.

    {"sites": [...], "salvage": [...], "totals": {res: {sites, salvage, stock, level}}, "known_at": iso,
     "unknown_sites": n}  — quantities come from cached location details (belt → resource_sites,
    salvage locations) and `salvage.discovered` events; depleted ones are marked.
    """
    star = (star or "").upper()
    from . import season
    fold = await _res_fold(db)
    if fold is not None:   # the mining / salvage history of every system, folded as it arrives (2.2.4)
        acc = fold.get(star) or {}
        depleted = set(acc.get("depleted") or ())
        sites = copy.deepcopy(acc.get("sites") or {})
        salvage = copy.deepcopy(acc.get("salvage") or {})
    else:
        depleted, sites, salvage = await _res_history(db, star, await season.reset_at(db))
    known_at = None
    listed: dict[str, set[str]] = {}   # belt -> sites its latest detail lists (anything else there has closed)
    body_listed: dict[str, set[str]] = {}   # body -> salvage its latest detail lists (anything else there is used up)
    for r in await db.fetchall("SELECT key, value, updated_at FROM kv WHERE key >= ? AND key < ?",
                                (f"loc:{star}-", f"loc:{star}.")):
        loc = r["key"][4:]
        detail = json.loads(r["value"])
        if "resource_sites" in detail and (detail.get("location_type") == "belt" or "-BELT-" in loc and "-SITE-" not in loc):
            listed[loc] = {(_site_code(x) if isinstance(x, dict) else x) for x in detail.get("resource_sites") or []}
        for site in detail.get("resource_sites") or []:
            if isinstance(site, dict) and (site.get("site_type") == "salvage" or "-SAL-" in (_site_code(site) or "")):
                # a body lists its salvage as resource sites: {designation, name, site_type: "salvage",
                # resources_remaining_pct: {res: pct}} — amounts = discovered amounts × remaining %
                code = _site_code(site)
                body_listed.setdefault(loc, set()).add(code)
                prev = salvage.get(code, {})
                pct = {k: float(v) for k, v in (site.get("resources_remaining_pct") or {}).items() if _num(v) is not None}
                base = prev.get("base") or {}
                amounts, total = site_quantity(site)
                if not amounts and pct:
                    amounts = {k: base[k] * v / 100 for k, v in pct.items() if k in base and v > 0}
                    total = sum(amounts.values()) if all(k in base for k, v in pct.items() if v > 0) else None
                salvage[code] = {"code": code, "name": site.get("name") or prev.get("name"),
                                 "type": site.get("salvage_type") or prev.get("type") or "salvage",
                                 "amounts": amounts, "base": base, "total": total, "remaining_pct": pct,
                                 "used_up": bool(pct) and all(v <= 0 for v in pct.values()),
                                 "at": r["updated_at"], "source": "location"}
                known_at = max(known_at or "", r["updated_at"] or "")
                continue
            if not isinstance(site, dict):
                if isinstance(site, str):
                    sites.setdefault(site, {"code": site, "belt": loc, "resource": None, "level": None, "amounts": {},
                                            "total": None, "at": r["updated_at"], "source": "location"})
                continue
            code = _site_code(site) or f"{loc}-SITE-?"
            amounts, total = site_quantity(site)
            pct = {k: float(v) for k, v in (site.get("resources_remaining_pct") or {}).items() if _num(v) is not None}
            sites[code] = {"code": code, "belt": loc, "resource": site.get("resource_type") or site.get("resource"),
                           "level": site.get("availability") or site.get("abundance") or site.get("richness"),
                           "amounts": amounts, "total": total, "at": r["updated_at"], "source": "location",
                           "remaining_pct": pct, "used_up": bool(pct) and all(v <= 0 for v in pct.values())}
            known_at = max(known_at or "", r["updated_at"] or "")
        sal = detail.get("salvage") or (detail if "-SAL-" in loc else None)
        for item in (sal if isinstance(sal, list) else []):   # a body's detail listing its salvage
            if isinstance(item, dict) and (item.get("designation") or item.get("code")):
                code = item.get("designation") or item.get("code")
                amounts, total = site_quantity(item)
                prev = salvage.get(code, {})
                salvage[code] = {"code": code, "name": item.get("name") or prev.get("name"),
                                 "type": item.get("salvage_type") or prev.get("type"),
                                 "amounts": amounts or prev.get("amounts", {}), "total": total if total is not None else prev.get("total"),
                                 "at": r["updated_at"], "source": "location"}
        if isinstance(sal, dict):
            code = sal.get("designation") or loc
            amounts, total = site_quantity(sal)
            prev = salvage.get(code, {})
            salvage[code] = {"code": code, "name": sal.get("name") or prev.get("name"), "type": sal.get("salvage_type") or prev.get("type"),
                             "amounts": amounts or prev.get("amounts", {}), "total": total if total is not None else prev.get("total"),
                             "at": r["updated_at"], "source": "location"}
    for d in list(sites.values()) + list(salvage.values()):
        d["depleted"] = d["code"] in depleted
    totals: dict[str, dict] = defaultdict(lambda: {"sites": 0.0, "salvage": 0.0, "stock": 0.0, "level": None, "site_count": 0})
    for s in sites.values():
        if s["depleted"]:
            continue
        for res, q in (s["amounts"] or ({s["resource"]: 0} if s["resource"] else {})).items():
            totals[res]["sites"] += q
            totals[res]["site_count"] += 1
    for s in salvage.values():
        if not s["depleted"]:
            for res, q in s["amounts"].items():
                totals[res]["salvage"] += q
    for inv in inventory:
        loc = inv.get("location") or ""
        if loc == star or loc.startswith(star + "-"):
            for res, q in as_amounts(inv.get("items")).items():
                totals[res]["stock"] += q
    row = await db.fetchone("SELECT data FROM systems WHERE star=?", (star,))
    scan = json.loads(row["data"]) if row else {}
    for b in ((scan.get("asteroid_belt") or {}).get("belts")) or []:
        for res, lvl in (b.get("resources") or {}).items():
            if lvl in LEVELS:
                cur = totals[res]["level"]
                if cur is None or LEVELS.index(lvl) > LEVELS.index(cur):
                    totals[res]["level"] = lvl
    order = ["structural", "conductive", "silicates", "carbon", "volatiles", "rares"]
    totals_sorted = dict(sorted(totals.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 99, kv[0])))
    # Hidden from display: salvage that's used up (it never comes back), and sites that are depleted or closed
    # (a belt's latest detail no longer lists them — e.g. the tracking survey drone left). Belts themselves stay:
    # they never run out; new sites are opened by searching.
    hidden: set[str] = set()
    for x in sites.values():
        b = x.get("belt")
        if x["depleted"] or x.get("used_up") or (b in listed and x["code"] not in listed[b]):
            hidden.add(x["code"])
            x["closed"] = not x["depleted"]
    from .salvage import body_of
    for x in salvage.values():
        x["body"] = body_of(x["code"])
        if x["body"] in body_listed and x["code"] not in body_listed[x["body"]]:
            x["used_up"] = True    # its body no longer lists it
    hidden |= {x["code"] for x in salvage.values() if x["depleted"] or x.get("used_up")
               or (x.get("total") is not None and x["total"] <= 0)}
    return {"star": star, "hidden": hidden,
            "sites_shown": sorted((x for x in sites.values() if x["code"] not in hidden), key=lambda s: s["code"]),
            "salvage_shown": sorted((x for x in salvage.values() if x["code"] not in hidden), key=lambda s: s["code"]),
            "sites": sorted(sites.values(), key=lambda s: (s["depleted"], s["code"])),
            "salvage": sorted(salvage.values(), key=lambda s: (s["depleted"], s["code"])), "totals": totals_sorted,
            "known_at": known_at, "unknown_sites": sum(1 for s in sites.values() if s["total"] is None and not s["depleted"]),
            "mineable": sum(t["sites"] for t in totals.values()), "salvageable": sum(t["salvage"] for t in totals.values())}


async def site_yields(db) -> tuple[dict[tuple[str, str], tuple[float, int]], dict[tuple[str, str], tuple[float, int]]]:
    """What a mining site gives before a resource runs out, learned from `mining.resource_depleted` (quantity_mined per
    drone, per site): ({(belt, resource): (avg per site, sites)}, {(level, resource): (avg, sites)} across all belts,
    for belts without their own history yet)."""
    per_site: dict[tuple[str, str], float] = defaultdict(float)
    belt_of: dict[str, str] = {}
    for r in await db.kept_rows("site_yields", "event='mining.resource_depleted'"):   # read once, then only new ones
        try:
            p = json.loads(r["payload"] or "{}")
        except ValueError:
            continue
        site, res, q = p.get("site"), p.get("resource_type") or p.get("resource"), _num(p.get("quantity_mined"))
        if not site or not res or q is None:
            continue
        per_site[(site, res)] += q
        belt_of[site] = p.get("location") or site.rsplit("-SITE-", 1)[0]
    by_belt: dict[tuple[str, str], list[float]] = defaultdict(list)
    for (site, res), q in per_site.items():
        by_belt[(belt_of[site], res)].append(q)
    levels: dict[str, dict] = {}
    for row in await db.fetchall("SELECT data FROM systems"):
        try:
            scan = json.loads(row["data"] or "{}")
        except ValueError:
            continue
        for b in ((scan.get("asteroid_belt") or {}).get("belts")) or []:
            if b.get("designation"):
                levels[b["designation"]] = b.get("resources") or {}
    by_level: dict[tuple[str, str], list[float]] = defaultdict(list)
    for (belt, res), qs in by_belt.items():
        lvl = (levels.get(belt) or {}).get(res)
        if lvl:
            by_level[(lvl, res)] += qs
    avg = lambda d: {k: (sum(v) / len(v), len(v)) for k, v in d.items() if v}   # noqa: E731
    return avg(by_belt), avg(by_level)
