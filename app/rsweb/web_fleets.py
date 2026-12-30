"""Fleets: the landing page (status, templates), Fleet details (cards, next pass, tags check, spare & on the way), and
every fleet edit, mission and loadout route. Moved out of web.py (2026-10-15) so edits here don't page through it."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from collections import Counter
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from . import automations as auto
from . import fleets as fl
from . import loadouts as lo
from . import pagecache, printqueue
from .db import now_iso
from .shapes import normalize_blueprints
from .web import current_user, load_state, loadout_ctx, page, partial, star_of, start_chain, traders_table

log = logging.getLogger("rsweb.web")

router = APIRouter()

def fleet_order(f: dict) -> tuple[str, str]:
    """Fleets show alphabetically by name."""
    return ((f.get("name") or f.get("id") or "").casefold(), f.get("id") or "")


def join_choices(items: list[dict], st: dict) -> list[dict]:
    """Every device that could join a fleet, marked with the fleet it's in now (joining moves it out of that one):
    fleetless first, then by fleet, system and type. Vessels hosting a replicant can join too (a replicant riding with
    the fleet keeps it commandable where no relay reaches); they're marked so it's clear the replicant goes wherever the
    fleet goes."""
    hosted = {r.get("hosted_device_code"): (r.get("name") or c) for c, r in st["replicants"].items() if r.get("hosted_device_code")}
    names = {x["id"]: x.get("name") or x["id"] for x in items}
    free = [{**d, "_hosts": hosted.get(d.get("device_code")), "_fleet": fl.fleet_of(d),
             "_fleet_name": names.get(fl.fleet_of(d) or "", fl.fleet_of(d))} for d in st["devices"]]
    return sorted(free, key=lambda d: (bool(d["_fleet"]), (d["_fleet_name"] or "").lower(), star_of(d.get("location")),
                                       d.get("device_type") or "", d.get("device_code") or ""))


async def fleets_ctx(request: Request, only: set[str] | None = None) -> dict:
    """Everything Fleet details shows. The per-fleet work (roster, targets, ownership, plan report) is done only for the
    fleets in `only` (all when None): the page loads each card on its own (fleet_card)."""
    eng = request.app.state.worker.automations
    st = await load_state(request)
    items = sorted(await eng.fleets(), key=fleet_order)
    shown = [f for f in items if only is None or f["id"] in only]
    bps = normalize_blueprints(await request.app.state.db.kv_get("blueprints", []))
    types = sorted({b["device_type"] for b in bps} | {d.get("device_type") for d in st["devices"] if d.get("device_type")})
    jobs = {j["id"]: j for j in await eng.jobs()}
    bp_by = {b["device_type"]: b for b in bps}
    pickups = await request.app.state.db.kv_get("matrix_pickups", {}) or {}
    for f in shown:
        f["roster"] = fl.roster(f, st["devices"])
        f["replicant_aboard"] = fl.has_replicant(f, st["devices"])
        f["matrix_note"] = (pickups.get(f["id"]) or {}) if f.get("pick_matrix") else {}
        f["points"] = fl.attach_points(f, st["devices"], bp_by, f["roster"]["rows"])
        m = f.get("mission") or {}
        f["job"] = jobs.get(m.get("job"))
        if f.get("role") == "trade_post":   # tradepost.py: the formula, every offered device, the last pass's listing
            from . import tradepost as tp_
            tp_pricing = tp_.pricing(await request.app.state.db.kv_get(tp_.KV_PRICING, {}))
            tp_state = await request.app.state.db.kv_get(tp_.KV, {}) or {}
            ctrls = tp_.controllers(f, st["devices"])
            ctrl = ctrls[0] if ctrls else None
            rows = tp_.rows(f, bp_by, tp_pricing)
            fst = tp_state.get(f["id"]) or {}
            spots = sorted({d.get("location") for d in st["devices"] if d.get("location")
                            and star_of(d["location"]) == f.get("home") and d["location"] != f.get("home")}
                           | {f"{f.get('home')}-{n}-L{k}" for n in range(1, 6) for k in (4, 5)} if f.get("home") else set())
            f["tp_view"] = {"pricing": tp_pricing, "rows": rows, "state": fst, "wanted": sum(1 for r in rows if r["onhand"]),
                            "spot": tp_.settings(f)["spot"], "spots": spots,
                            "controller": (ctrl or {}).get("device_code"), "location": (ctrl or {}).get("location"),
                            "shops": [{"code": c.get("device_code"), "location": c.get("location"),
                                       "types": next((x.get("types") for x in fst.get("shops") or []
                                                      if x.get("code") == c.get("device_code")), [])} for c in ctrls],
                            "per_shop": tp_.PER_SHOP, "needed": tp_.shops_needed(f),
                            "status": {r["type"]: r for r in fst.get("rows") or []}}
        if f.get("role") == "terraformer":   # terraformer.py: its planet, the last report, what each device is doing
            from .web_terraform import terraformer_view
            f["tf_view"] = await terraformer_view(request, f, st["devices"], jobs)
        if f.get("role") == "rock_chaser":   # rockchase.py: every setting resolved, and the run with all its keys
            from . import rockchase as rc
            for q in [q for q in await request.app.state.db.kv_get(rc.PENDING_KV, []) or [] if q.get("fid") == f["id"]]:
                rc.apply_form(f, q.get("form") or {}, q.get("user") or "", q.get("at") or "")   # queued: show it already
            f["chase_cfg"] = rc.settings(f)
            f["chase_view"] = {"phase": "idle", "target": None, "resource": None, "note": None, "ship_note": None,
                               "marked": {}, "launch": None, "need": None, "launch_note": None, "fetch": None,
                               **(f.get("chase_run") or {})}
    stars_seen = sorted({star_of(d.get("location")) for d in st["devices"] if d.get("location")})
    from .shop import known_traders
    traders = await known_traders(request.app.state.db)
    profiles = {t: fl.type_profile(t, bp_by, st["devices"]) for t in types}
    lctx = await loadout_ctx(request)
    homes = sorted(fl.worked_systems(items))
    mine_homes = fl.worked_systems(items, st["devices"])   # a hub home without miners is open to mining missions
    from .census import destination_systems
    scanned = {r["star"] for r in await request.app.state.db.fetchall("SELECT star FROM systems")}
    yours = {star_of(d.get("location")) for d in st["devices"] if d.get("location")}
    from . import prospects as _pr
    ranks: dict[str, dict] = {}   # origin -> {star: prospect}
    dests: dict[str, list[dict]] = {}   # home -> destination list (fleets sharing a home share it)
    from .loadouts import _dist as lo_dist
    pos = await eng.star_lookup("pos")
    for f in shown:
        if f.get("home") not in dests:
            async def dl(h=f.get("home")) -> list[dict]:   # the catalog (~14 MB) is read only when the list is made
                cat = await request.app.state.db.kv_view("stars", {}) or {}
                return destination_systems(cat, scanned | yours, yours, h, limit=300)
            dests[f.get("home")] = await pagecache.get(request, f"dests:{f.get('home')}", dl)
        f["recall_dest"] = fl.recall_target(f, items, st["devices"], lambda a, b: lo_dist(a, b, pos))
        f["blocked_homes"] = sorted(mine_homes) if f.get("role") == "mining" else homes
        f["target_options"] = [dict(o) for o in dests[f.get("home")] if o["value"] not in f["blocked_homes"]]
        if f.get("role") == "mining":   # mining targets: best prospects first, with their score and why
            o_star = f.get("home") or ""
            if o_star not in ranks:
                async def rk(o=o_star) -> dict:
                    return {r["star"]: r for r in (await _pr.rank(request.app.state.db, eng, st["devices"], o, weigh=True))["rows"]}
                ranks[o_star] = await pagecache.get(request, f"ranks:{o_star}", rk)
            pr = ranks[o_star]
            for o in f["target_options"]:
                r = pr.get(o["value"])
                if r and r["score"] is not None:
                    o["group"], o["label"] = f"prospect {r['score']}", " · ".join(r["reasons"][:3])
                elif r and r["status"] == "warded":
                    o["group"] = "warded — can't mine"
            def by_prospect(o: dict, pr: dict = pr) -> tuple:
                s = (pr.get(o["value"]) or {}).get("score")
                return (s is None, -(s or 0), o.get("distance") is None, o.get("distance") or 0)
            f["target_options"].sort(key=by_prospect)
    stars_all = sorted(set(stars_seen) | {f["home"] for f in items if f.get("home")})
    reps = {c: (r.get("name") or c) for c, r in st["replicants"].items()}
    for f in shown:
        own = fl.ownership(f, st["devices"])
        f["owner_move"], f["owner_hosts"] = own["move"], own["hosts"]
        f["owners"] = Counter(reps.get(d.get("replicant_code"), d.get("replicant_code") or "?") for d in fl.members(f, st["devices"]))
    boots = [f for f in shown if f.get("role") == "bootstrap" and f.get("boot")]
    if boots:
        import copy
        from . import bootstrap as bt
        w = await eng.bootstrap_world(st["devices"], items)
        for f in boots:
            f["bview"] = bt.evaluate(copy.deepcopy(f), w)
            f["bsettings"] = bt.settings(f["boot"])
            f["bkids"] = [g for g in items if g.get("parent") == f["id"]]
    for f in shown:
        f["report"] = lctx["plan"]["report"].get(f["id"])
        f["orders"] = [o for o in lctx.get("orders") or [] if o.get("fleet") == f["id"] and not o.get("device_code")]
        f["route"] = next((r for r in lctx["plan"].get("routes") or [] if r.get("fleet_id") == f["id"]), None)
        f["sends_to"] = fl.materials_target(f, items)
        f["takes_from"] = [x for x in items if (fl.materials_target(x, items) or {}).get("id") == f["id"]]
    from . import gameevents as gev
    from .shapes import normalize_inventory
    inv = {i.get("location"): i.get("items") or {} for i in normalize_inventory(await request.app.state.db.kv_get("inventory", []))}
    contracts = []
    for e in (await gev.load(request.app.state.db)).values():
        if e.get("status") != "open" or not e.get("location"):
            continue
        prog = gev.progress(e, inv, st["devices"], st["replicants"])
        price = {x["resource"]: x["need"] for x in (prog.get("best") or {}).get("resources") or []}
        dev_short = {x["device_type"]: x["short_here"] for x in (prog.get("best") or {}).get("devices") or [] if x["short_here"]}
        contracts.append({"designation": e["designation"], "location": e["location"], "title": e.get("title"), "price": price,
                          "rewards": (e.get("rewards") or {}).get("resources") or {} if isinstance(e.get("rewards"), dict) else {},
                          "short": fl.site_short(price, inv.get(e["location"]) or {}), "devices_short": dev_short})
    from . import prospecting as _pr
    from .observatory import OBSERVATORY_TYPES, is_observatory
    runs = await request.app.state.db.kv_get("observatory_runs", {}) or {}
    obs_status: dict[str, list[str]] = {}
    for d in st["devices"]:
        if is_observatory(d) and fl.fleet_of(d) and runs.get(d["device_code"]):
            r = runs[d["device_code"]]
            obs_status.setdefault(fl.fleet_of(d), []).append(
                f"{d['device_code']}: {_pr.summary(r)}" + (f" — {r['note']}" if r.get("note") else ""))
    obs_fleets = {fl.fleet_of(d) for d in st["devices"] if is_observatory(d) and fl.fleet_of(d)}
    obs_fleets |= {f["id"] for f in items if any((fl.station_wants(f) or {}).get(t) for t in OBSERVATORY_TYPES)}   # or its loadout wants one
    from . import bootstrap as _bt
    return {**lctx, "plans_age": pagecache.age_minutes(request), "obs_status": obs_status, "obs_fleets": obs_fleets, "contracts": sorted(contracts, key=lambda c: c["location"]), "rep_names": reps, "profiles": profiles, "home_systems": homes, "templates": lctx["cfg"]["phases"], "fleets": items, "shown_fleets": shown, "scout_radii": await eng.db.kv_get("scout_radii", {}) or {}, "prospect_radii": await eng.db.kv_get("prospect_radii", {}) or {},
            "types": types,
            "stars": stars_all, "roles": fl.ROLE_CHOICES, "phases": {**fl.PHASES, "homing": fl.HOMING_PHASES}, "traders": traders,
            "boot_reps": [(c, r.get("name") or c) for c, r in st["replicants"].items() if r.get("hosted_device_code")],
            "stages": _bt.STAGES, "labels": _bt.LABEL}


@router.get("/fleets", response_class=HTMLResponse)
async def fleets_page(request: Request, user: str = Depends(current_user)):
    """Landing: fleet status (loaded after the page, see /fleets/overview) and the templates. Nothing slow here: the
    loadout plan, prospect ranks, contracts and the per-fleet cards are on /fleets/details."""
    eng = request.app.state.worker.automations
    db = request.app.state.db
    st = await load_state(request)
    items = sorted(await eng.fleets(), key=fleet_order)
    cfg = await eng.loadout_cfg()
    bps = normalize_blueprints(await db.kv_get("blueprints", []))
    types = sorted({b["device_type"] for b in bps} | {d.get("device_type") for d in st["devices"] if d.get("device_type")}
                   - {"heaven_vessel"})
    stars = sorted({star_of(d.get("location")) for d in st["devices"] if d.get("location")} | {f["home"] for f in items if f.get("home")})
    return await page(request, user, "fleets.html", "fleets", fleets=items, cfg=cfg, templates=cfg["phases"], types=types,
                      stars=stars, roles=fl.ROLES, last=await db.kv_get("loadouts_last", {}) or {},
                      strays=sorted((await db.kv_get("fleet_strays", {}) or {}).values(), key=lambda x: (x.get("name") or "", x["code"])),
                      home_moves=await db.kv_get("home_moves", {}) or {}, stray_reason=fl.stray_reason, stray_groups=fl.stray_groups,
                      depot=", ".join(lo.gather_points(cfg, st["devices"])),
                      all_tags=sorted({t for d in st["devices"] for t in (d.get("tags") or [])}),
                      boot_reps=[(c, r.get("name") or c) for c, r in st["replicants"].items() if r.get("hosted_device_code")])


@router.get("/fleets/overview", response_class=HTMLResponse)
async def fleets_overview(request: Request, user: str = Depends(current_user)):
    """The landing page's status table: each fleet against the loadout plan (computed here, after the page shows)."""
    eng = request.app.state.worker.automations
    st = await load_state(request)
    items = sorted(await eng.fleets(), key=fleet_order)
    cfg = await eng.loadout_cfg()
    p = await pagecache.get(request, "loadout_plan", eng.loadout_plan)
    for f in items:
        f["report"] = p["report"].get(f["id"])
        f["route"] = next((r for r in p.get("routes") or [] if r.get("fleet_id") == f["id"]), None)
        f["sends_to"] = fl.materials_target(f, items)
        f["takes_from"] = [x for x in items if (fl.materials_target(x, items) or {}).get("id") == f["id"]]
        f["replicant_aboard"] = fl.has_replicant(f, st["devices"])
    pickups = await request.app.state.db.kv_get("matrix_pickups", {}) or {}
    for f in items:
        f["matrix_note"] = (pickups.get(f["id"]) or {}) if f.get("pick_matrix") else {}
    return partial(request, "partials/fleets_overview.html", fleets=items, templates=cfg["phases"],
                   present=Counter(lo.star_of(d.get("location")) for d in st["devices"]), plans_age=pagecache.age_minutes(request))


@router.post("/fleets/recompute", response_class=HTMLResponse)
async def fleets_recompute(request: Request, user: str = Depends(current_user)):
    """Recompute the kept plans (pagecache): the POST itself clears them (main.py); the page reloads to show fresh ones.
    The Tags & controllers check's Refresh posts here too."""
    pagecache.clear(request.app)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.get("/fleets/production", response_class=HTMLResponse)
async def fleets_production(request: Request, days: int = 7, user: str = Depends(current_user)):
    """What each mining and rock chaser fleet mined: totals for 24 h / 7 / 30 days, and for the chosen window the split
    by resource, location and day (fleetyield.py: stockpile gains where each fleet mines, and the game's mining.stopped
    reports)."""
    from . import fleetyield
    days = days if days in dict(fleetyield.WINDOWS) else 7
    eng = request.app.state.worker.automations
    st = await load_state(request)
    db = request.app.state.db
    rep = fleetyield.report(await eng.fleets(), st["devices"], await fleetyield.rows(db), await fleetyield.sessions(db),
                            days, since=((await db.kv_get("fleet_yield_state")) or {}).get("since"))
    return await page(request, user, "fleet_production.html", "fleets", rep=rep, no_fleet=fleetyield.NO_FLEET)


@router.get("/fleets/details", response_class=HTMLResponse)
async def fleets_details(request: Request, fleet: str = "", all: str = "", user: str = Depends(current_user)):
    """An index of the fleets, then their cards: ?fleet=<id> shows that one alone, ?all=1 every card at once, and by
    default each card loads as it scrolls into view (/fleets/details/card/<id>), so a long list shows at once."""
    ctx = await fleets_ctx(request, None if all else ({fleet} if fleet else set()))
    shown, index = ctx["shown_fleets"], ctx["fleets"]
    if fleet and shown:   # an unknown id shows the whole (lazy) list
        ctx["fleets"] = shown
    return await page(request, user, "fleet_details.html", "fleet_details", **ctx, index=index,
                      shown={f["id"] for f in shown}, focus=bool(fleet and shown))


@router.get("/fleets/details/card/{fid}", response_class=HTMLResponse)
async def fleets_details_card(request: Request, fid: str, user: str = Depends(current_user)):
    """One fleet's card for Fleet details, loaded when it scrolls into view."""
    ctx = await fleets_ctx(request, {fid})
    if not ctx["shown_fleets"]:
        return HTMLResponse(f'<div class="card muted" id="fleet-{html.escape(fid)}">No fleet {html.escape(fid)} (deleted?)</div>')
    return partial(request, "partials/fleet_card.html", **ctx, f=ctx["shown_fleets"][0])


@router.get("/fleets/{fid}/picker", response_class=HTMLResponse)
async def fleet_picker(request: Request, fid: str, user: str = Depends(current_user)):
    """Fleet details › Add / remove devices: the devices to add, loaded when the box opens (every device per fleet was
    over half of the page, 2026-10-25)."""
    items = await request.app.state.worker.automations.fleets()
    f = next((x for x in items if x["id"] == fid), None)
    if not f:
        return HTMLResponse('<span class="muted">no such fleet</span>')
    return partial(request, "partials/fleet_picker.html", f=f, free=join_choices(items, await load_state(request)))


FLEET_REPLY_S = 8.0   # a locked fleet edit answers within this long, finished or not
_RUNNING: set = set()   # fleet edits still waiting for the engine after their answer went out


def _fleet_locked(fn):
    """Run a fleet-editing route under the engine's lock, for edits that start jobs or engine passes (pure edits need no
    lock: save_fleets merges them, fleetmerge.py). The edit runs as its own task, so it finishes even if the browser
    gives up: an engine pass can hold the lock for minutes (live 2026-12-25 the phone dropped a save after 98 s and it
    was lost). After FLEET_REPLY_S the page is told it is on its way."""
    import functools

    @functools.wraps(fn)
    async def run(request: Request, *a, **kw):
        eng = request.app.state.worker.automations
        await request.form()   # read the body now: Starlette keeps it, and the browser may be gone by the time the lock frees

        async def go():
            async with eng.lock:
                return await fn(request, *a, **kw)
        task = asyncio.ensure_future(go())
        _RUNNING.add(task)

        def done(t: asyncio.Task) -> None:
            _RUNNING.discard(t)
            if not t.cancelled() and t.exception() is not None:
                log.warning("fleet edit %s failed: %r", request.url.path, t.exception())
        task.add_done_callback(done)
        try:
            return await asyncio.wait_for(asyncio.shield(task), FLEET_REPLY_S)
        except asyncio.TimeoutError:
            return HTMLResponse('<div class="result">Saving: the engine is finishing a pass, so this takes effect within a '
                                'few minutes. You can leave the page.</div>')
    return run


async def _fleets(request: Request) -> tuple[Any, list[dict]]:
    eng = request.app.state.worker.automations
    return eng, await eng.fleets()


@router.post("/fleets", response_class=HTMLResponse)
async def fleets_create(request: Request, name: str = Form(...), role: str = Form("mining"), home: str = Form(""),
                        station: str = Form(""), template: str = Form(""), user: str = Depends(current_user)):
    eng, items = await _fleets(request)
    fid = fl.fleet_id_for(name, items)
    items.append({"id": fid, "name": name.strip(), "role": role if role in fl.ROLES else "mining", "home": home.strip().upper(),
                  "wants": {}, "station": station == "on", "materials": "", "template": template or None})
    if role == "terraformer" and not template:   # terraformer.py: a starting kit, carried by a cargo vessel with a replicant
        from . import terraformer as tr_
        items[-1].update({"wants": dict(tr_.KIT), "pick_matrix": True, "tf_init": True})
    if role == "trade_post" and not template:   # tradepost.py: the shop and a relay for the directory, kept at home
        items[-1].update({"wants": {"ami_trade_controller": 1, "ftl_relay": 1}, "station": True})
    await eng.save_fleets(items)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/bootstrap", response_class=HTMLResponse)
@_fleet_locked
async def fleets_bootstrap_new(request: Request, name: str = Form(...), replicant: str = Form(...),
                               user: str = Depends(current_user)):
    """A bootstrap fleet (bootstrap.py): the replicant's heaven vessel and what's aboard it, from its home system to an
    autofactory hub with mining outposts. Only uses what it starts with and prints."""
    from . import bootstrap as bt
    eng, items = await _fleets(request)
    st = await load_state(request)
    r = st["replicants"].get(replicant) or {}
    vessel = r.get("hosted_device_code")
    if not vessel:
        return HTMLResponse('<div class="result err">That replicant isn\'t in a vessel.</div>')
    if any((x.get("boot") or {}).get("vessel") == vessel for x in items):
        return HTMLResponse('<div class="result err">That vessel already runs a bootstrap.</div>')
    by = {d.get("device_code"): d for d in st["devices"]}
    v = by.get(vessel) or {}
    if v and v.get("device_type") != "heaven_vessel":   # its matrix deployed on its own: the heaven vessel beside it
        hv = next((d for d in st["devices"] if d.get("device_type") == "heaven_vessel" and d.get("location") == v.get("location")
                   and d.get("replicant_code") == replicant), None)
        if hv:
            vessel, v = hv["device_code"], hv
    home = star_of(v.get("location") or r.get("location") or r.get("current_location"))
    fid = fl.fleet_id_for(name, items)
    items.append({"id": fid, "name": name.strip(), "role": "bootstrap", "home": home, "wants": {}, "station": False,
                  "materials": "", "template": None, "boot": bt.new_state(vessel, replicant, home)})
    await eng.save_fleets(items)
    stowed = (await request.app.state.db.kv_get("stowed_map", {}) or {}).get(vessel) or []
    aboard = sorted(set(stowed) | {d["device_code"] for d in st["devices"] if d.get("stowed_in_device_code") == vessel}
                    | ({r["hosted_device_code"]} - {vessel}))   # the replicant's matrix, wherever it is
    steps = [eng._tag_step(c, [bt.family_tag(fid), fl.fleet_tag(fid)]) for c in [vessel] + aboard]
    await eng.create_job("fleets", f"{name}: bootstrap starts in {home}", vessel, steps,
                         {"devices": [vessel] + aboard, "bootstrap": fid}, force=True)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/to-bootstrap", response_class=HTMLResponse)
@_fleet_locked
async def fleets_to_bootstrap(request: Request, fid: str, user: str = Depends(current_user)):
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or f.get("role") == "bootstrap":
        return HTMLResponse('<div class="result err">No such fleet, or it already is a bootstrap.</div>')
    return await _to_bootstrap(request, eng, items, f, user)


async def _to_bootstrap(request: Request, eng: Any, items: list[dict], f: dict, user: str) -> HTMLResponse:
    """Convert a fleet into a bootstrap (keeping its id, so its fleet: tag still names its members): it needs a member
    vessel hosting a replicant; every member is tagged boot:<id>, and it starts from where that vessel is. Picking the
    bootstrap role in a fleet's Save row does this too."""
    from . import bootstrap as bt
    fid = f["id"]
    err = {"HX-Retarget": f"#fp-{fid}", "HX-Reswap": "innerHTML"}   # the Save row swaps nothing: show it under it
    st = await load_state(request)
    mine = fl.members(f, st["devices"])
    codes = {d.get("device_code") for d in mine}
    rep = next(((c, r) for c, r in st["replicants"].items() if r.get("hosted_device_code") in codes), None)
    # the vessel: the replicant's host, or (its matrix deployed on its own) a member heaven vessel, nearest it first
    host = next((d for d in mine if rep and d.get("device_code") == rep[1]["hosted_device_code"]), {})
    vessels = sorted((d for d in mine if d.get("device_type") == "heaven_vessel"),
                     key=lambda d: (d.get("location") != host.get("location"), d.get("device_code")))
    vessel = host.get("device_code") if host.get("device_type") == "heaven_vessel" else (vessels[0]["device_code"] if vessels else None)
    if not rep or not vessel:
        return HTMLResponse('<div class="result err">A bootstrap needs a heaven vessel and a replicant among the '
                            'fleet\'s members — add them under Add / remove devices first.</div>', headers=err)
    code, r = rep
    if any((x.get("boot") or {}).get("vessel") == vessel for x in items):
        return HTMLResponse('<div class="result err">That vessel already runs a bootstrap.</div>', headers=err)
    m = f.get("mission") or {}
    if m.get("status") in fl.AWAY:   # stopped where it is: the bootstrap carries on from there
        job = await eng._get(m["job"]) if m.get("job") else None
        if job and job["status"] in ("running", "waiting"):
            job["status"], job["finished_at"] = "cancelled", now_iso()
            await eng._update(job)
    v = next((d for d in st["devices"] if d.get("device_code") == vessel), {})
    home = star_of(v.get("location") or r.get("location") or r.get("current_location")) or f.get("home")
    f.update({"role": "bootstrap", "home": home, "station": False, "materials": "", "template": None, "wants": {},
              "boot": bt.new_state(vessel, code, home)})
    f.pop("mission", None)
    for x in items:   # nobody sends materials to it any more
        if x.get("materials") == fid:
            x["materials"] = ""
    await eng.save_fleets(items)
    steps = [eng._tag_step(c, [bt.family_tag(fid)]) for c in sorted(codes)]
    await eng.create_job("fleets", f"{f['name']}: converted to a bootstrap in {home}", vessel, steps,
                         {"devices": sorted(codes), "bootstrap": fid}, force=True)
    await eng.log("fleets", f"{f['name']} converted to a bootstrap by {user}: {len(codes)} device(s), starting in {home}")
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/bootstrap", response_class=HTMLResponse)
async def fleets_bootstrap_control(request: Request, fid: str, user: str = Depends(current_user)):
    """Bootstrap controls: decide (your OK on the hub, an outpost, a waypoint, a replacement), pause / resume,
    settings, run a pass now, end."""
    form = await request.form()
    eng = request.app.state.worker.automations
    action = form.get("action") or ""
    if action == "decide":
        async with eng.lock:
            msg = await eng.bootstrap_decide(fid, form.get("pick") or "", form.get("kind") or "")
        return HTMLResponse(f'<div class="result ok">{html.escape(msg)}</div>', headers={"HX-Refresh": "true"})
    async with eng.lock:
        items = await eng.fleets()
        f = next((x for x in items if x["id"] == fid and x.get("role") == "bootstrap"), None)
        if not f:
            return HTMLResponse("", status_code=404)
        b = f["boot"]
        if action in ("pause", "resume"):
            b["paused"] = action == "pause"
        elif action == "settings":
            st = b.setdefault("settings", {})
            home = (form.get("home") or "").strip().upper()
            if home and home != b.get("home"):
                if b["stage"] not in ("home", "survey", "hub_choice"):
                    return HTMLResponse('<div class="result err">The hub is chosen: home moved there already.</div>')
                # a new place to start (owner 2026-10-22: it stopped in a system with no belt): compound there first
                b["home"] = f["home"] = home
                b.update(stage="home", decision=None, candidates=[])
                await eng.log("fleets", f"{f['name']}: bootstrap home set to {home} by {user}")
            for k in ("radius", "ward_hours", "min_score", "hub_miners", "supply_miners"):
                v = (form.get(k) or "").strip()
                if v:
                    try:
                        st[k] = max(0.0, float(v))
                    except ValueError:
                        return HTMLResponse(f'<div class="result err">{k} must be a number</div>')
        elif action == "normal":
            # back to an ordinary stationed fleet, homed where most of its devices are (the vessel aside), loadout = them
            from . import bootstrap as bt
            st = await load_state(request)
            mine = [d for d in bt.members(f, st["devices"])]
            others = [d for d in mine if d.get("device_code") != b.get("vessel")]
            homes = Counter(star_of(d.get("location")) for d in others if d.get("location"))
            home = homes.most_common(1)[0][0] if homes else (f.get("home") or b.get("home"))
            for k in ("boot",):
                f.pop(k, None)
            role = form.get("role") if form.get("role") in fl.ROLES else "mining"
            f.update({"role": role, "home": home, "station": True, "template": None,
                      "wants": dict(Counter(d.get("device_type") for d in others if d.get("device_type")))})
            for x in items:
                if x.get("parent") == fid:
                    x.pop("parent", None)
            steps = [eng._tag_step(d["device_code"], [fl.fleet_tag(fid)], [bt.family_tag(fid)]) for d in mine]
            await eng.save_fleets(items)
            await eng.create_job("fleets", f"{f['name']}: back to a normal fleet in {home}", None, steps,
                                 {"devices": [d["device_code"] for d in mine]}, force=True)
            await eng.log("fleets", f"{f['name']} is a normal stationed fleet again, home {home} ({len(mine)} device(s))")
            return HTMLResponse("", headers={"HX-Refresh": "true"})
        elif action == "end":
            items = [x for x in items if x["id"] != fid]
            for x in items:
                if x.get("parent") == fid:
                    x.pop("parent", None)
        await eng.save_fleets(items)
    if action == "run":
        async with eng.lock:
            lines = await eng.bootstrap_pass(only=fid)
        return HTMLResponse(f'<div class="result ok small">{html.escape("; ".join(lines) or "nothing to do right now")}</div>',
                            headers={"HX-Refresh": "true"})
    return HTMLResponse("", headers={"HX-Refresh": "true"})


async def rename_fleet(request: Request, f: dict, items: list[dict], name: str) -> None:
    """A renamed fleet gets the id (and fleet: tag) of its new name. Everything holding the old id follows: other
    fleets' materials, queued print orders, running jobs, the stored device list (devices show the new tag at once,
    marked for retagging) — and the engine's rename pass changes the tags in the game (fleet_rename_pass)."""
    old = f["id"]
    new = fl.fleet_id_for(name, items, keep=old)
    if new == old or fl.fleet_tag(new) == fl.fleet_tag(old):
        return
    db, eng = request.app.state.db, request.app.state.worker.automations
    f["id"] = new
    for x in items:
        if x.get("materials") == old:
            x["materials"] = new
    renames = await db.kv_get(fl.RENAMES_KV, {}) or {}
    renames = {k: (new if v == old else v) for k, v in renames.items()}
    renames[old] = new
    renames.pop(new, None)
    await db.kv_set(fl.RENAMES_KV, renames)
    orders = await db.kv_get("loadout_orders", []) or []
    for o in orders:
        if o.get("fleet") == old:
            o["fleet"] = new
    await db.kv_set("loadout_orders", orders)
    jobs = await db.kv_get("automation_jobs", []) or []
    for j in jobs:
        if (j.get("meta") or {}).get("fleet") == old:
            j["meta"]["fleet"] = new
    await db.kv_set("automation_jobs", jobs)
    devices = await db.kv_get("devices", []) or []
    n = fl.apply_renames(devices, renames)
    await db.kv_set("devices", devices)
    await eng.log("fleets", f"fleet {old} renamed to {name}: its tag becomes {fl.fleet_tag(new)} ({n} device(s) to retag)")


@router.post("/fleets/{fid}/edit", response_class=HTMLResponse)
@_fleet_locked
async def fleets_edit(request: Request, fid: str, user: str = Depends(current_user)):
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f:
        return HTMLResponse("", status_code=404)
    into = form.get("merge") == "1" and next((x for x in items if x["id"] == form.get("merge_into") and x["id"] != fid and x.get("role") == f.get("role")), None)
    if form.get("delete") == "1" or into:
        items = [x for x in items if x["id"] != fid]
        if into:   # the loadout adds up, so no merged member is let go as surplus
            w = into.setdefault("wants", {})
            for t, n in (f.get("wants") or {}).items():
                w[t] = int(w.get(t) or 0) + int(n or 0)
        # its devices drop the fleet's tag (and any to:<fleet> sending one to it): they're fleetless, free to be used
        # again; merged (Joe 2026-12-03: the two logistics fleets once the TWAFFY gate went two-way) they join `into`
        tag, to_fleet = fl.fleet_tag(fid), "to:" + re.sub(r"[^a-z0-9\-_:.]", "", fid.lower())[:29]
        steps = []
        for d in (await load_state(request))["devices"]:
            had = {tag, to_fleet} & set(d.get("tags") or [])
            if not had:
                continue
            cfg = {"remove_tags": sorted(had)}
            if into and tag in had and fl.fleet_tag(into["id"]) not in (d.get("tags") or []):
                cfg["add_tags"] = [fl.fleet_tag(into["id"])]
            steps.append(auto.step(f"{d['device_code']} " + (f"moves to {into['name']} (fleets merged)" if into
                                                             else f"leaves {f['name']} (fleet deleted)"),
                                   f"/devices/{d['device_code']}", {"configuration": cfg}, method="PATCH"))
        if steps:
            async with eng.lock:
                await eng.create_job("fleets", (f"fleet {f['name']} merged into {into['name']}: {len(steps)} device(s) moved"
                                                if into else f"fleet {f['name']} deleted: {len(steps)} device(s) untagged"),
                                     None, steps, {"devices": []}, force=True)
    else:
        new_name = (form.get("name") or f["name"]).strip()
        if new_name != f["name"]:
            await rename_fleet(request, f, items, new_name)
        f["name"] = new_name
        if form.get("role") == "bootstrap" and f.get("role") != "bootstrap":
            return await _to_bootstrap(request, eng, items, f, user)
        old_home = f.get("home")
        f["home"] = (form.get("home") or f["home"]).upper()
        f["role"] = form.get("role") if form.get("role") in fl.ROLES else f["role"]
        if f["home"] != old_home:   # a home set by hand is the fleet's station; auto relocate keeps within reach of it
            f["station_star"] = f["home"]
            if f.get("stay_near"):
                f["stay_near"]["star"] = f["home"]
        if old_home and f["home"] != old_home and f.get("station"):   # a stationed fleet's new home: move together if it can
            how = await eng.start_relocation(f, old_home, f["home"])
            await eng.log("fleets", f"{f['name']}: new home {f['home']} (was {old_home}) — {how}")
        wants = None
        if "pick_matrix_set" in form and not form.get("template"):   # a template's fleets follow its box
            f["pick_matrix"] = bool(form.get("pick_matrix"))
        if "template" in form:
            f["template"] = form.get("template") or None
            if f["template"]:
                fl.resolve_template(f, await eng.loadout_cfg())
        if f.get("template"):
            pass   # the loadout comes from the template
        elif form.get("lines"):   # the loadout editor: parallel type / qty lists, blank or 0 lines ignored
            wants, stock = {}, {}
            stocks = form.getlist("stock")
            for i, (t, q) in enumerate(zip(form.getlist("type"), form.getlist("qty"))):
                t = (t or "").strip()
                try:
                    q = int(str(q).strip() or 0)
                except ValueError:
                    q = 0
                try:   # keep in stock (stock.py): printed as spares at home beyond the loadout
                    k = int(str(stocks[i] if i < len(stocks) else "").strip() or 0)
                except ValueError:
                    k = 0
                if t and q > 0:
                    wants[t] = wants.get(t, 0) + q
                if t and k > 0:
                    stock[t] = stock.get(t, 0) + k
            if stocks:
                f["stock"] = stock
        elif any(k.startswith("want:") for k in form.keys()):   # older bulk form / API use
            wants = {}
            for k, v in form.multi_items():
                if k.startswith("want:") and k[5:] and str(v).strip():
                    try:
                        if int(v) > 0:
                            wants[k[5:]] = int(v)
                    except ValueError:
                        pass
        if wants is not None:
            f["wants"] = wants
            gone = {t for t in form.getlist("release") if t and t not in wants}
            if gone:
                st = await load_state(request)
                tag = fl.fleet_tag(fid)
                steps = [auto.step(f"{d['device_code']} leaves {fid}", f"/devices/{d['device_code']}",
                                   {"configuration": {"remove_tags": [tag]}}, method="PATCH")
                         for d in fl.members(f, st["devices"]) if d.get("device_type") in gone]
                if steps:
                    async with eng.lock:
                        await eng.create_job("fleets", f"fleet {fid}: {', '.join(sorted(gone))} removed ({len(steps)} device(s) released)",
                                             None, steps, {"devices": []}, force=True)
        if form.get("autosave") and form.get("delete") != "1":
            await eng.save_fleets(items)
            n = sum((f.get("wants") or {}).values())
            return HTMLResponse(f'<span class="muted">Loadout saved · {len(f.get("wants") or {})} type(s), {n} device(s)</span>')
    await eng.save_fleets(items)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/station", response_class=HTMLResponse)
async def fleets_station(request: Request, fid: str, user: str = Depends(current_user)):
    """Stationed (kept at its loadout in its home system) and materials: '' none, 'self' takes materials in, or the id of
    the fleet this one's home system ferries its stockpile to."""
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f:
        return HTMLResponse("", status_code=404)
    f["station"] = form.get("station") == "on"
    if f["station"] and f.pop("stand_down", None):   # back on station: its hub unfurls and switches on (hubstand.py)
        f["hub_restore"] = True
    if "materials" in form:   # receiving is automatic (hub fleets, fleets.designate_hubs); the page no longer sends this
        m = (form.get("materials") or "").strip()
        f["materials"] = m if m in ("self", "supply") or any(x["id"] == m and x["id"] != fid for x in items) else ""
    f.pop("supplied_from", None)   # retired with the Materials column (1.464.0)
    await eng.save_fleets(items)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/stand-down", response_class=HTMLResponse)
async def fleets_stand_down(request: Request, fid: str, action: str = Form("down"), user: str = Depends(current_user)):
    """Hub stand-down (hubstand.py, Joe 2026-12-02): off station, its system hub switched off and compacted; `up` puts
    the fleet back on station and its hub unfurls and switches on again."""
    from . import hubstand as hs
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or not hs.hub_fleet(f):
        return HTMLResponse('<div class="result err">Only a fleet with a system hub in its loadout can stand down.</div>')
    if action == "up":
        f["station"] = True
        f.pop("stand_down", None)
        f["hub_restore"] = True
    else:
        f["station"] = False
        f["stand_down"] = True
        f.pop("hub_restore", None)
        eng._stood_down = (eng.__dict__.get("_stood_down") or set()) | {
            d["device_code"] for d in hs.hubs_of(f, (await load_state(request))["devices"])}
    await eng.save_fleets(items)
    await eng.log("hub_stand_down", f"{f.get('name') or fid}: " + (
        "back on station; its hub unfurls and switches on" if action == "up"
        else "stood down (off station); its hub switches off and compacts"))
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/owner", response_class=HTMLResponse)
@_fleet_locked
async def fleets_owner(request: Request, fid: str, owner: str = Form(""), keep_owner: str = Form(""), now: str = Form(""),
                       user: str = Depends(current_user)):
    """The replicant that should own every device in the fleet; `keep_owner` re-checks it every few minutes; `now`
    transfers the members it doesn't own yet straight away."""
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f:
        return HTMLResponse("", status_code=404)
    reps = (await load_state(request))["replicants"]
    f["owner"] = owner if owner in reps else ""
    f["keep_owner"] = keep_owner == "on" and bool(f["owner"])
    await eng.save_fleets(items)
    if now and f["owner"]:
        async with eng.lock:
            lines = await eng.fleet_owners(force=True, only=fid)
        msg = "<br>".join(html.escape(x) for x in lines) or "Every member already belongs to that replicant."
        return HTMLResponse(f'<div class="result ok">{msg}</div>', headers={"HX-Trigger": "fleet-owner"})
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/want", response_class=HTMLResponse)
@_fleet_locked
async def fleets_want(request: Request, fid: str, user: str = Depends(current_user)):
    """Set one loadout line. A new type defaults to 1; qty 0 removes the type completely — the line goes
    and any member devices of that type leave the fleet (their fleet tag is removed)."""
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    t = (form.get("type") or "").strip()
    if not f or not t:
        return HTMLResponse("", status_code=404 if not f else 400)
    raw = str(form.get("qty") if form.get("qty") is not None else "1").strip()
    try:
        qty = int(raw or 0)
    except ValueError:
        qty = 1
    wants = dict(f.get("wants") or {})
    if qty > 0:
        wants[t] = qty
    else:
        wants.pop(t, None)
        st = await load_state(request)
        tag = fl.fleet_tag(fid)
        steps = [auto.step(f"{d['device_code']} leaves {fid}", f"/devices/{d['device_code']}",
                           {"configuration": {"remove_tags": [tag]}}, method="PATCH")
                 for d in fl.members(f, st["devices"]) if d.get("device_type") == t]
        if steps:
            async with eng.lock:
                await eng.create_job("fleets", f"fleet {fid}: {t} removed ({len(steps)} device(s) released)",
                                     None, steps, {"devices": []}, force=True)
    f["wants"] = wants
    await eng.save_fleets(items)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/members", response_class=HTMLResponse)
async def fleets_members(request: Request, fid: str, user: str = Depends(current_user)):
    """Add (tag) or remove (untag) devices. Fleet devices drop their home:/spare/to: tags — the fleet owns them."""
    form = await request.form()
    tag = fl.fleet_tag(fid)
    eng = request.app.state.worker.automations
    if form.getlist("add") and not any(x.get("id") == fid for x in await eng.fleets()):
        return HTMLResponse('<div class="result err">No such fleet.</div>')   # a stale card or drop target (desk)
    st = await load_state(request)
    by = {d.get("device_code"): d for d in st["devices"]}
    steps = []
    for code in form.getlist("add"):
        d = by.get(code) or {}
        if tag in (d.get("tags") or []):
            continue   # already in this fleet (sending its tag in both add and remove is refused)
        rem = [t for t in d.get("tags") or [] if (t.startswith(("home:", "to:", "fleet:")) or t == "spare") and t != tag]
        steps.append(auto.step(f"{code} joins {fid}", f"/devices/{code}",
                               {"configuration": {"add_tags": [tag], **({"remove_tags": rem} if rem else {})}}, method="PATCH"))
    released = [c for c in form.getlist("release") if c not in form.getlist("remove")]
    for code in form.getlist("remove"):
        steps.append(auto.step(f"{code} leaves {fid}", f"/devices/{code}", {"configuration": {"remove_tags": [tag]}}, method="PATCH"))
    for code in released:
        # release after its run (Joe 2026-11-19): it leaves the fleet now, so no new run picks it, while the job it's on
        # carries on; tagged spare it then gathers at the nearest hub for you to assign. The fleet wants one fewer.
        steps.append(auto.step(f"{code} leaves {fid} (after its current run), spare", f"/devices/{code}",
                               {"configuration": {"remove_tags": [tag], "add_tags": ["spare"]}}, method="PATCH"))
    if released:
        items = await eng.fleets()
        f = next((x for x in items if x["id"] == fid), None)
        if f and not f.get("template"):
            wants = dict(f.get("wants") or {})
            for code in released:
                t = (by.get(code) or {}).get("device_type")
                if t and int(wants.get(t) or 0) > 0:
                    wants[t] = int(wants[t]) - 1
            f["wants"] = {k: v for k, v in wants.items() if v}
            await eng.save_fleets(items)
    if not steps and form.getlist("add"):
        return HTMLResponse('<div class="result">Those devices are already in this fleet.</div>')
    if not steps:
        return HTMLResponse('<div class="result err">Pick at least one device.</div>')
    async with eng.lock:
        await eng.create_job("fleets", f"fleet {fid}: {len(steps)} membership change(s)", None, steps, {"devices": []}, force=True)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


def _int(v, default: int, lo: int, hi: int) -> int:
    """A form number, clamped; the default when it isn't one."""
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


async def known_stars(request: Request) -> set[str]:
    """Every system the app knows: the catalog (census stars included), scanned systems, where devices are."""
    db = request.app.state.db
    cat = await db.kv_view("stars", {}) or {}
    out = {s.get("designation") for s in cat.get("stars") or [] if isinstance(s, dict) and s.get("designation")}
    out |= {r["star"] for r in await db.fetchall("SELECT star FROM systems")}
    out |= {star_of(d.get("location")) for d in (await load_state(request))["devices"] if d.get("location")}
    out |= {f.get("home") for f in await request.app.state.worker.automations.fleets() if f.get("home")}
    return out - {"", None}


@router.post("/fleets/{fid}/mission", response_class=HTMLResponse)
@_fleet_locked
async def fleets_mission(request: Request, fid: str, user: str = Depends(current_user)):
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f:
        return HTMLResponse("", status_code=404)
    if (f.get("mission") or {}).get("status") == "running":
        return HTMLResponse('<div class="result err">This fleet is already on a mission — recall or stop it first.</div>')
    if f.get("role") == "logistics":
        return HTMLResponse('<div class="result err">A logistics fleet takes no missions: it runs the logistics service (Fleets › Logistics).</div>')
    if f.get("role") in fl.NO_MISSION_ROLES:
        return HTMLResponse(f'<div class="result err">A {f["role"].replace("_", " ")} fleet takes no missions: it works on its own (its card above).</div>')
    targets = [t.strip().upper() for t in re.split(r"[,\s]+", form.get("targets") or "") if t.strip()]
    m = {"status": "running", "phase": None, "idx": 0, "targets": targets, "started_at": now_iso(), "log": [],
         "opts": {"deliver": form.get("deliver") == "on", "exhausted_minutes": _int(form.get("exhausted_minutes"), 30, 1, 24 * 60)}}
    if f["role"] == "trade":
        try:
            if form.get("contract"):
                m["contract"] = json.loads(form.get("contract"))
                m["targets"] = [star_of(m["contract"].get("location"))]
            else:
                m["trade"] = json.loads(form.get("trade") or "{}")
                m["targets"] = [m["trade"].get("star") or star_of(m["trade"].get("location"))]
        except ValueError:
            m["targets"] = []
        if not m["targets"] or not m["targets"][0]:
            return HTMLResponse('<div class="result err">Pick a contract or a trade.</div>')
    if not m["targets"] or not m["targets"][0]:
        return HTMLResponse('<div class="result err">Give the mission a target system.</div>')
    if f["role"] == "mining":
        m["targets"] = m["targets"][:1]
    # nothing leaves short: the whole loadout must be in its home system (aboard, there, or arriving) — or Launch anyway
    st_r = await load_state(request)
    ready = fl.readiness(f, st_r["devices"])
    if not ready["ready"]:
        if form.get("partial") != "on":
            return HTMLResponse(f'<div class="result err">{html.escape(fl.readiness_text(ready))}. Use <b>Fill from spares</b> or '
                                '<b>Print what\'s missing</b> (the loadout pass also fills a stationed fleet), or tick '
                                '<b>Launch anyway</b> to send it short.</div>')
        m["opts"]["partial"] = True
        eng._mlog(m, f"launched short on purpose: {fl.readiness_text(ready)}")
    # seen live 2026-10-06: a typo (LORALEL for LORALAEL) stalled a mission with "Unknown star designation"
    known = await known_stars(request)
    bad = [t for t in m["targets"] if f["role"] != "trade" and star_of(t) not in known]
    if bad and known:
        import difflib
        hints = []
        for t in bad:
            close = difflib.get_close_matches(star_of(t), sorted(known), n=3, cutoff=0.6)
            hints.append(f"{t}" + (f" (did you mean {' / '.join(close)}?)" if close else ""))
        return HTMLResponse(f'<div class="result err">Unknown system: {html.escape(", ".join(hints))}. Pick one from the list — '
                            'stars beyond the catalog need a census first (Map › Stars).</div>')
    if f["role"] in ("mining", "explore"):
        homes = fl.worked_systems(items, st_r["devices"] if f["role"] == "mining" else None)
        taken = [t for t in m["targets"] if star_of(t) in homes]
        if taken:
            return HTMLResponse(f'<div class="result err">{html.escape(", ".join(taken))}: '
                                f'{"has" if len(taken) == 1 else "have"} a stationed fleet, and only the stationed fleet works '
                                'its home system'
                                f'{" (its loadout has miners)" if f["role"] == "mining" else ""}. Pick another system.</div>')
    # another player's system ward: no mission there (a trade only visits the deal's site, so it may go)
    from . import wards
    st0 = await load_state(request)
    warded = sorted({star_of(t) for t in m["targets"] if t}
                    & wards.foreign(await request.app.state.db.kv_view("stars", {}) or {}, st0["devices"]))
    if warded and f["role"] != "trade":
        return HTMLResponse(f'<div class="result err">{html.escape(", ".join(warded))}: another player\'s system ward or hub is '
                            'there, so nothing of yours can mine it. Pick another system (Systems › Mining prospects).</div>')
    if m.get("contract"):   # devices the contract asks for: a trade run carries resources only
        from . import gameevents as gev
        e = (await gev.load(request.app.state.db)).get(m["contract"].get("designation") or "")
        if e:
            prog = gev.progress(e, {}, st0["devices"], st0["replicants"])
            miss = {x["device_type"]: x["short_here"] for x in (prog.get("best") or {}).get("devices") or [] if x["short_here"]}
            if miss:
                w = ("this contract also asks for devices at " + e.get("location", "?") + ": "
                     + ", ".join(f"{n}× {t}" for t, n in miss.items())
                     + " — the run waits at the site until they're there; they're delivered from spares automatically, "
                       "and printing any no spare covers needs your authorization on the Contracts page")
                eng._mlog(m, "warning: " + w)
                await eng.log("fleets", f"{f['name']}: {w}", "alert", notify=True)
    if warded and m.get("contract"):   # species interaction lock: other players can't complete location events there
        return HTMLResponse(f'<div class="result err">{html.escape(", ".join(warded))}: another player\'s system ward or hub is there, and '
                            "its species interaction lock stops anyone else completing the civilization's events. "
                            'Trades with traders are still fine.</div>')
    if warded:
        eng._mlog(m, f"warning: another player's ward or hub in {', '.join(warded)} — fine for a trade, but nothing can mine there")
    # out of relay range only a replicant riding with the fleet keeps it under command
    from . import outposts as _op
    member_codes = {d["device_code"] for d in fl.members(f, st0["devices"])}
    aboard = [r.get("name") or c for c, r in st0["replicants"].items() if r.get("hosted_device_code") in member_codes]
    dark = [t for t in dict.fromkeys(star_of(x) for x in m["targets"] if x) if not _op.deployed_in(st0["devices"], t, "relay")]
    if dark and not aboard:
        w = (f"no relay of yours in {', '.join(dark)} and no replicant rides with the fleet — devices there may be out of "
             "control range; add a vessel hosting a replicant to the fleet")
        eng._mlog(m, "warning: " + w)
        await eng.log("fleets", f"{f['name']}: {w}", "error", notify=True)
    elif aboard:
        eng._mlog(m, f"replicant aboard: {', '.join(aboard)}")
    f["mission"] = m
    await eng.save_fleets(items)
    async with eng.lock:
        await eng.run_fleets()
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/control", response_class=HTMLResponse)
@_fleet_locked
async def fleets_control(request: Request, fid: str, action: str = Form(...), user: str = Depends(current_user)):
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if f and action == "partial":   # Launch anyway: a mission waiting to leave goes short; a pending move goes now
        m = f.get("mission") or {}
        if m.get("status") in ("running", "stalled") and not m.get("departed"):
            m.setdefault("opts", {})["partial"] = True
            if m["status"] == "stalled":   # stalled before leaving (nobody could board): leave without them now
                fl.rewind(f, m)
                m.pop("auto_retry", None)
            eng._mlog(m, f"sent short on purpose by {user}")
        if f.get("pending_home"):
            f["move_partial"] = True
        await eng.save_fleets(items)
        await eng.log("fleets", f"{f['name']}: sent short on purpose by {user}")
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    if f and action in ("recall", "recall_now", "recall_after"):
        # the standard recall, every role (owner 2026-11-01): to its station, else the nearest receiving point
        mode = "now" if action == "recall_now" else "after"
        async with eng.lock:
            what = await eng.recall_fleet(f, items, mode, user)
            await eng.save_fleets(items)
            await eng.log("fleets", f"{f['name']}: recall {'now' if mode == 'now' else 'after task'} by {user} — {what}")
            await eng.run_fleets()
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    if f and action == "resume_recall":   # a held fleet back to its own work; a recall still on its way stops
        rh = f.pop("recall_hold", None) or {}
        m = f.get("mission") or {}
        async with eng.lock:
            if m.get("homing") and m.get("status") in ("running", "stalled"):
                if m.get("job"):
                    await eng.cancel(m["job"])
                m["status"], m["job"] = "stopped", None
                eng._mlog(m, f"recall canceled by {user}")
            elif m.get("recall") and m.get("status") in ("running", "stalled"):
                m.pop("recall")
                eng._mlog(m, f"recall after task canceled by {user}")
            if rh.get("paused_boot") and f.get("boot"):
                f["boot"]["paused"] = False
            await eng.save_fleets(items)
        await eng.log("fleets", f"{f['name']}: recall lifted by {user}")
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    if f and action == "end" and not f.get("mission"):
        f["mission"] = {"status": "ended", "targets": [], "log": []}   # no mission yet: just gather everyone aboard
    m = (f or {}).get("mission") or {}
    if not f or not m:
        return HTMLResponse("", status_code=404)
    async with eng.lock:
        if m.get("job"):
            await eng.cancel(m["job"])
        if action == "end":
            m["status"], m["end_here"] = "running", True
            m.pop("end_started", None)
            eng._mlog(m, "end mission ordered: recall everything aboard the carriers and stay here")
        elif action == "resume":
            fl.rewind(f, m)   # re-run the phase that stalled
            eng._mlog(m, "resumed (end mission & board)" if m.get("end_here") else "resumed")
        elif action == "stop":
            m["status"] = "stopped"
            eng._mlog(m, "stopped (devices stay where they are)")
        elif action == "station":
            m["status"] = "done"
            eng._mlog(m, "back to station: the loadout pass brings its devices home" if f.get("station")
                      else "mission cleared")
            if f.get("station"):   # members away from home gather where they are and travel home together
                moved = await eng.gather_home(f, await eng.devices(), force=True)
                if moved:
                    eng._mlog(f["mission"], moved)
        m["job"] = None
        m.pop("auto_retry", None)   # a hand on it: automatic retries start over at the next stall
        await eng.save_fleets(items)
        await eng.run_fleets()
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/auto-deals", response_class=HTMLResponse)
async def fleets_auto_deals(request: Request, fid: str, user: str = Depends(current_user)):
    """A trade fleet's 'auto-fulfil contracts' / 'auto-fulfil trades' checkboxes."""
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or f.get("role") != "trade":
        return HTMLResponse("", status_code=404)
    f["auto_contracts"] = form.get("auto_contracts") == "on"
    f["auto_trades"] = form.get("auto_trades") == "on"
    await eng.save_fleets(items)
    on = [x for x, k in (("contracts", "auto_contracts"), ("trades", "auto_trades")) if f[k]]
    return HTMLResponse(f'<span class="small {"lv-done" if on else "muted"}">'
                        + (f"Picks up {' and '.join(on)} on its own when it's free." if on else "Off.") + "</span>")


@router.post("/fleets/{fid}/path", response_class=HTMLResponse)
async def fleets_path(request: Request, fid: str, user: str = Depends(current_user)):
    """A stationed mining fleet's path forward (pathing.py): heading, cone, auto-relocate, auto-prospect."""
    from . import pathing as pa
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or f.get("role") not in ("mining", "explore"):
        return HTMLResponse("", status_code=404)
    cat = await request.app.state.db.kv_view("stars", {}) or {}
    pos = {s.get("designation"): s.get("position") for s in cat.get("stars") or [] if isinstance(s, dict)}
    kind = form.get("heading_kind") or "keep"
    # the form shows the saved heading: the same choice sent back unchanged keeps the saved vector (it's fixed when set,
    # so re-saving the cone mustn't recompute "outward" from a home the fleet has since moved to)
    h = f.get("heading") or {}
    same = (h and kind == h.get("kind") and (kind != "star" or (form.get("heading_star") or "").strip().upper() == h.get("star"))
            and (kind != "custom" or [round(float(x), 4) for x in re.split(r"[,\s]+", form.get("heading_vec") or "") if x]
                 == [round(float(x), 4) for x in h.get("vector") or []]))
    if same or (kind == "none" and not h):
        kind = "keep"
    try:
        if kind == "none":
            f.pop("heading", None)
        elif kind == "outward":
            f["heading"] = {"vector": pa.heading_from("outward", pa.xyz(pos.get(f.get("home")))),
                            "label": f"outward from Sol through {f.get('home')}", "kind": "outward"}
        elif kind == "star":
            tgt = (form.get("heading_star") or "").strip().upper()
            f["heading"] = {"vector": pa.heading_from("star", pa.xyz(pos.get(f.get("home"))), pa.xyz(pos.get(tgt))),
                            "label": f"from {f.get('home')} toward {tgt}", "kind": "star", "star": tgt}
        elif kind == "custom":
            vec = [x for x in re.split(r"[,\s]+", form.get("heading_vec") or "") if x]
            f["heading"] = {"vector": pa.heading_from("custom", None, custom=vec), "label": "custom", "kind": "custom"}
    except ValueError as e:
        return HTMLResponse(f'<span class="lv-alert small">{html.escape(str(e))}</span>')
    f["cone"] = _int(form.get("cone"), pa.DEFAULT_CONE, 10, 180)
    if f.get("role") == "explore":   # advancing explorer: each finished system's farthest star ahead becomes home
        f["advance"] = form.get("advance") == "on"
        try:
            f["hop_ly"] = max(1.0, min(100.0, float(form.get("hop_ly") or 30)))
        except ValueError:
            f["hop_ly"] = 30.0
        if f["advance"]:
            f["station"] = True   # the loadout pass carries a stationed fleet to its new home
        await eng.save_fleets(items)
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    f["auto_relocate"] = form.get("auto_relocate") == "on"
    f["auto_prospect"] = form.get("auto_prospect") == "on"
    try:
        stay_ly = max(1.0, min(1728.0, float(form.get("stay_ly") or 0))) if form.get("stay_ly") else 0.0
    except ValueError:
        stay_ly = 0.0
    if stay_ly:   # 1.571.0/1.573.0 (Joe 2026-11-28): every home stays within this distance of the fleet's station
        f["station_star"] = f.get("station_star") or f.get("home")
        f["stay_near"] = {"star": f["station_star"], "ly": stay_ly}
    else:
        f.pop("stay_near", None)
    if not f["auto_relocate"]:
        for k in ("next_home", "next_home_at", "depleted_since"):
            f.pop(k, None)
    await eng.save_fleets(items)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/next-home", response_class=HTMLResponse)
@_fleet_locked
async def fleets_next_home(request: Request, fid: str, action: str = Form(...), user: str = Depends(current_user)):
    """A planned move: cancel it (the fleet stays; it chooses again only after the home has been dry for a while
    longer) or carry it out now."""
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or not f.get("next_home"):
        return HTMLResponse("", status_code=404)
    if action == "cancel":
        f["path_note"] = f"move to {f['next_home']} canceled by {user}"
        f.pop("next_home", None), f.pop("next_home_at", None)
        f["depleted_since"] = now_iso()   # wait out the dry period again before choosing
    elif action == "now":
        f["next_home_at"] = now_iso()
    await eng.save_fleets(items)
    if action == "now":
        await eng.pathing_pass(force=True)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/fleets/{fid}/prospect-radius", response_class=HTMLResponse)
async def fleets_prospect_radius(request: Request, fid: str, user: str = Depends(current_user)):
    """A prospector fleet's tour radius: one value per home, shared by every prospector fleet based there (Joe 2026-11-16).
    Writes only kv prospect_radii, so it needs no engine lock: under _fleet_locked it waited out the whole tick (often
    over 100 s, 2026-12-25) and the phone gave up before it saved. A tour that ran out of stars sees the new radius
    on the next prospector pass (tour.out_ly)."""
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or f.get("role") != "prospector" or not f.get("home"):
        return HTMLResponse("", status_code=404)
    try:
        r = max(1.0, min(1728.0, float(form.get("prospect_radius") or eng.PROSPECT_RADIUS_LY)))
    except ValueError:
        return HTMLResponse('<span class="result err">radius must be a number</span>')
    radii = await eng.db.kv_get("prospect_radii", {}) or {}
    radii[f["home"]] = r
    await eng.db.kv_set("prospect_radii", radii)
    await eng.log("fleets", f"prospecting radius for {f['home']} set to {r:g} ly by {user}")
    return HTMLResponse(f'<span class="small lv-done">Saved: every prospector based at {f["home"]} tours within {r:g} ly.</span>')


@router.post("/fleets/{fid}/auto-scout", response_class=HTMLResponse)
async def fleets_auto_scout(request: Request, fid: str, user: str = Depends(current_user)):
    """An explore fleet's 'auto-scout prospects' checkbox and how many systems a run visits."""
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    if not f or f.get("role") != "explore":
        return HTMLResponse("", status_code=404)
    f["auto_scout"] = form.get("auto_scout") == "on"
    try:
        f["scout_count"] = max(1, min(10, int(form.get("scout_count") or 3)))
    except ValueError:
        f["scout_count"] = 3
    if form.get("scout_radius") is not None and f.get("home"):
        # one radius per home hub, shared by every survey fleet based there, like the relay rollout radii (Joe 2026-11-12)
        try:
            radii = await eng.db.kv_get("scout_radii", {}) or {}
            radii[f["home"]] = max(5.0, min(1728.0, float(form.get("scout_radius") or eng.SCOUT_RADIUS_LY)))
            await eng.db.kv_set("scout_radii", radii)
        except ValueError:
            pass
    await eng.save_fleets(items)
    return HTMLResponse(f'<span class="small {"lv-done" if f["auto_scout"] else "muted"}">'
                        + ("On: scouts the nearest unsurveyed systems when it's free." if f["auto_scout"] else "Off.")
                        + "</span>")


@router.post("/fleets/traders", response_class=HTMLResponse)
async def fleets_traders(request: Request, user: str = Depends(current_user)):
    """Refresh the trader directory (every replicant's) and each trader's trades (one request per trader, at most 20)."""
    st = await load_state(request)
    api = request.app.state.api
    if not st["replicants"]:
        return HTMLResponse('<span class="lv-alert small">No replicant to ask.</span>')
    from .shop import refresh_directory
    n, err = await refresh_directory(request.app.state.db, api, list(st["replicants"]))
    if n:
        return await traders_table(request)
    asked = len(st["replicants"])
    if err:
        return HTMLResponse(f'<span class="lv-alert small">Asked {asked} replicants, no traders: {html.escape(err)}</span>')
    return HTMLResponse(f'<span class="muted small">Asked {asked} replicants: the game lists no traders for any of them '
                        '(only shops in their own systems, or where the owner has an FTL relay and you have one).</span>')


@router.post("/fleets/{fid}/fill", response_class=HTMLResponse)
async def fleets_fill(request: Request, fid: str, user: str = Depends(current_user)):
    """Fill this fleet's gaps from spares now (the same as the Fill unstationed fleets rule, for one fleet)."""
    eng = request.app.state.worker.automations
    async with eng.lock:
        lines = await eng.fill_fleets(force=True, only=fid)
    if not lines:
        return HTMLResponse('<div class="result ok">Nothing to fill (full loadout, on a mission, or already busy).</div>')
    return HTMLResponse('<div class="result ok">' + "<br>".join(html.escape(x) for x in lines) + "</div>")


# --- reset & reform -----------------------------------------------------------------------------------
async def reform_plan(request: Request, full: bool) -> dict:
    from . import reform
    eng = request.app.state.worker.automations
    st = await load_state(request)
    hosts = {r.get("hosted_device_code") for r in st["replicants"].values() if r.get("hosted_device_code")}
    return reform.plan(await eng.loadout_cfg(), st["devices"], await eng.fleets(), eng.busy_devices(await eng.jobs()),
                       hosts, full=full)


@router.get("/fleets/reform", response_class=HTMLResponse)
async def fleets_reform_page(request: Request, user: str = Depends(current_user)):
    return await page(request, user, "reform.html", "reform")


@router.post("/fleets/reform/preview", response_class=HTMLResponse)
async def fleets_reform_preview(request: Request, user: str = Depends(current_user)):
    form = await request.form()
    return partial(request, "partials/reform_plan.html", p=await reform_plan(request, form.get("full") == "on"))


@router.post("/fleets/reform/apply", response_class=HTMLResponse)
async def fleets_reform_apply(request: Request, user: str = Depends(current_user)):
    """Re-plan from the current state (it may have moved since the preview) and send it as one job."""
    from . import reform
    form = await request.form()
    eng = request.app.state.worker.automations
    async with eng.lock:
        p = await reform_plan(request, form.get("full") == "on")
        steps = reform.steps(p)
        if not steps:
            return HTMLResponse('<div class="result ok">Nothing to change: every tag and controller already matches.</div>')
        codes = sorted({r["code"] for r in p["retag"]} | {c for ds in p["releases"].values() for c in ds})
        job = await eng.create_job("reform", f"reset & reform: {len(p['retag'])} retag(s), "
                                             f"{sum(len(v) for v in p['releases'].values())} release(s)", None, steps,
                                   {"devices": codes}, force=True)
        await eng.log("reform", f"reset & reform started by {user}: {len(p['retag'])} device(s) retagged, "
                                f"{sum(len(v) for v in p['releases'].values())} drone(s) released"
                                + (" (full)" if p["full"] else ""))
    return HTMLResponse(f'<div class="result ok">Started job <a href="/automations">{html.escape(job["title"]) if job else "?"}</a>. '
                        "The next loadout pass and the fleets' own phases adopt released drones again.</div>")


@router.post("/fleets/{fid}/print", response_class=HTMLResponse)
@_fleet_locked
async def fleets_print(request: Request, fid: str, user: str = Depends(current_user)):
    """Fill the fleet's gaps from idle spares first (the Fill from spares button), then queue what's still short on an
    autofactory (home system first); prints come out already in the fleet (Joe 2026-11-16)."""
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid), None)
    st = await load_state(request)
    short = fl.short_list(f, st["devices"]) if f else {}
    fill = await eng.fill_fleets(force=True, only=fid) if short else []
    if any(" takes " in x for x in fill):
        st = await load_state(request)   # a fill that finished at once already tagged its recruits
        short = fl.short_list(f, st["devices"])
    # spares on their way in a fill job of this fleet (just started, or from an earlier press) aren't printed
    by_code = {d.get("device_code"): d for d in st["devices"]}
    members = {d.get("device_code") for d in fl.roster(f, st["devices"])["members"]} if short else set()
    for j in (await eng.jobs()) if short else []:
        if j.get("rule") == "fleet_fill" and j.get("status") in ("running", "waiting") and (j.get("meta") or {}).get("fleet") == fid:
            for c in (j.get("meta") or {}).get("devices") or []:
                t = (by_code.get(c) or {}).get("device_type")
                if c not in members and short.get(t):
                    short[t] -= 1
    # a terraformer at work sends for spares itself (tf_run.fetch: tagged for delivery, not yet in the fleet; Joe
    # 2026-11-16: Print what's missing printed 3 lances on their way to Terraformer 1)
    for v in ((f.get("tf_run") or {}).get("fetch") or {}).values() if short else []:
        if short.get(v.get("type")):
            short[v["type"]] -= 1
    note = "".join(f'<div class="result ok">{html.escape(x)}</div>' for x in fill if " takes " in x)
    # prints already queued for the fleet count (live 2026-11-14: Terraformer 1 lacked one bio seeder and had three queued)
    tag = fl.fleet_tag(fid)
    for d in st["devices"]:
        for it in printqueue.items(d):
            if tag in it["tags"] and short.get(it["device_type"]):
                short[it["device_type"]] = max(0, short[it["device_type"]] - max(1, int(it.get("quantity") or 1)))
    short = {t: n for t, n in short.items() if n}
    if not short:
        return HTMLResponse(note or '<div class="result ok">Nothing missing (or it is queued already).</div>')
    # autofactories only: vessels take enqueue_print too, but a fleet's shortfall never goes on one (owner 2026-11-07:
    # a heaven vessel was printing on another heaven vessel)
    from .loadouts import is_factory
    facs = [d for d in st["devices"] if is_factory(d) and d.get("location") and d.get("in_control_range") is not False
            and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")
            and not str(d.get("status") or "").startswith(("compact", "stowed", "attach"))]
    # never print beyond the supply range of the fleet's home (live 2026-11-22: Chaser_2, home KELMONENT with no
    # factory, got its freighters queued at ISOLITHOR in the Delta sector; the old pick was home first, then by code)
    pos = await eng.star_lookup("pos_all")
    reach = fl.sector_reach(await eng.supply_reach())
    home = f["home"]
    far = [d for d in facs if fl.beyond_reach(home, star_of(d.get("location")), pos, reach)]
    facs = [d for d in facs if d not in far]

    def ly(d: dict) -> float:
        s = star_of(d.get("location"))
        return fl._dist(home, s, pos) if (pos.get(home) and pos.get(s)) or s == home else float("inf")

    facs.sort(key=lambda d: (ly(d), d.get("device_code")))
    if not facs:
        why = f" within {reach:,.0f} ly of {home}" if far else ""
        return HTMLResponse(f'<div class="result err">No autofactory to print on{html.escape(why)}.</div>')
    # every autofactory in the chosen system shares the prints, evenly by print time
    peers = [d for d in facs if star_of(d.get("location")) == star_of(facs[0].get("location"))]
    bps = {b["device_type"]: b for b in normalize_blueprints(await request.app.state.db.kv_get("blueprints", []))}
    load = {d["device_code"]: printqueue.load_seconds(d, bps) for d in peers}
    steps = []
    for t, n in sorted(short.items(), key=lambda tn: -float((bps.get(tn[0]) or {}).get("print_time") or 0)):
        for fac, k in printqueue.split(peers, t, n, bps, load):
            steps.append(auto.step(f"print {k}× {t} on {fac['device_code']} for {f['name']}", f"/devices/{fac['device_code']}",
                                   {"command": "enqueue_print", "device_type": t, "quantity": k, "tags": [fl.fleet_tag(fid)]}))
    r = await start_chain(request, user, f"fleet {f['name']}: print {fl.summarize(short)}", steps[0], steps[1:],
                          facs[0]["device_code"])
    try:   # owner 2026-12-30: say so when the stock can't pay for the order (printfund.py)
        from . import printfund
        fund = await printfund.order_note(request.app.state.db, [s_["body"] for s_ in steps if isinstance(s_.get("body"), dict)])
    except Exception as e:
        log.warning("print funding note failed: %s", e)
        fund = None
    if fund:
        note = (note or "") + f'<div class="result warn">{html.escape(fund)}</div>'
    return HTMLResponse(note + r.body.decode()) if note else r


# --- rock chaser fleets (rockchase.py) ----------------------------------------------------------------------------
@router.post("/fleets/{fid}/chase", response_class=HTMLResponse)
async def fleets_chase(request: Request, fid: str, user: str = Depends(current_user)):
    """A rock chaser's settings (action=settings), a launch of a marked Kuiper object (action=launch, rock, at), calling a
    launch off (action=unlaunch) or dropping the current target (action=drop: the fleet picks again).
    Live 2026-11-16: a tick holds the engine lock up to ~110 s, so a save that waited for it never came back (Chaser_1's
    hub mode was lost). When the lock is busy the change is queued (kv chase_pending) and the next rock chaser pass
    applies it first; the card shows queued settings at once."""
    import asyncio
    from . import rockchase as rc
    form = {k: v for k, v in (await request.form()).items()}
    eng = request.app.state.worker.automations
    got = False
    try:
        got = await asyncio.wait_for(eng.lock.acquire(), timeout=3)
    except asyncio.TimeoutError:
        pass
    try:
        items = await eng.fleets()
        f = next((x for x in items if x["id"] == fid and x.get("role") == rc.ROLE), None)
        if not f:
            return HTMLResponse('<div class="result err">No such rock chaser fleet.</div>', status_code=404)
        msg, err = rc.apply_form(f, form, user, now_iso())
        if err:
            return HTMLResponse(f'<div class="result err">{html.escape(err)}</div>')
        if got:
            await eng.save_fleets(items)
        else:
            pending = await eng.db.kv_get(rc.PENDING_KV, []) or []
            pending.append({"fid": fid, "form": form, "user": user, "at": now_iso()})
            await eng.db.kv_set(rc.PENDING_KV, pending)
            msg += " (queued: the engine is busy with a pass; it applies this as soon as that ends)"
    finally:
        if got:
            eng.lock.release()
    await eng.log("rock_chaser", f"{f['name']}: {form.get('action') or 'settings'} by {user}" + ("" if got else " (queued)"))
    return HTMLResponse(f'<div class="result ok">{html.escape(msg)}</div>')


# --- trade post fleets (tradepost.py) -----------------------------------------------------------------------------
@router.post("/fleets/{fid}/tradepost", response_class=HTMLResponse)
@_fleet_locked
async def fleets_tradepost(request: Request, fid: str, user: str = Depends(current_user)):
    """The price formula shared by every trade post (action=pricing: factor, pct_per_hour), or a trade post's stock and
    price overrides (action=stock: type / onhand / price per row)."""
    from . import tradepost as tp
    form = await request.form()
    eng, items = await _fleets(request)
    f = next((x for x in items if x["id"] == fid and x.get("role") == tp.ROLE), None)
    if not f:
        return HTMLResponse('<div class="result err">No such trade post fleet.</div>', status_code=404)
    db = request.app.state.db
    if form.get("action") == "pricing":
        new = {}
        for k in tp.DEFAULT_PRICING:
            try:
                v = float(str(form.get(k) or "").strip())
            except ValueError:
                return HTMLResponse(f'<div class="result err">{html.escape(k)} must be a number</div>')
            if v < 0:
                return HTMLResponse(f'<div class="result err">{html.escape(k)} cannot be negative</div>')
            new[k] = v
        await db.kv_set(tp.KV_PRICING, new)
        await eng.log("trade_post", f"price formula: materials × {new['factor']:g} + {new['pct_per_hour']:g} % per print hour, by {user}")
        return HTMLResponse('<div class="result ok">Saved. Listings are repriced on the next pass (reload to see the new prices).</div>')
    if form.get("action") == "texts":   # the shops' description and announcement, applied to every shop now
        from .shop import TEXT_LIMITS
        new = {k: str(form.get(k) or "").strip() for k in ("description", "announcement")}
        long_ = [f"{k} is {len(new[k])} characters, the game takes at most {n}" for k, n in TEXT_LIMITS.items()
                 if len(new[k]) > n]
        if long_:
            return HTMLResponse(f'<div class="result err">{html.escape("; ".join(long_))}</div>')
        f.setdefault("trade_post", {}).update(new)
        await eng.save_fleets(items)
        nums = ((await db.kv_get(tp.KV, {}) or {}).get(fid) or {}).get("numbers") or {}
        st = await load_state(request)
        ctrls = tp.controllers(f, st["devices"])
        nums = tp.number_shops(nums, [c["device_code"] for c in ctrls])
        loc = tp.settings(f)["spot"] or (ctrls[0].get("location") if ctrls else None)
        codes = [c["device_code"] for c in ctrls if c.get("location") == loc]   # the rest open on arrival
        bad = []
        for code in codes:
            ok, _, err = await eng.send("POST", f"/devices/{code}", {"command": "set_directive", "directive": "trade",
                                                                    "configuration": tp.shop_config(f, nums[code], loc)},
                                        f"trade post {f.get('name')}: shop texts on {code}, by {user}")
            if not ok:
                bad.append(f"{code}: {err}")
        if bad:
            return HTMLResponse(f'<div class="result err">Saved, but not every shop took it: {html.escape("; ".join(bad))}</div>')
        return HTMLResponse(f'<div class="result ok">Saved and sent to {len(codes)} shop(s): the first announces itself, '
                            'the others carry a generic description.</div>')
    if form.get("action") == "spot":
        spot = str(form.get("spot") or "").strip().upper()
        if spot and star_of(spot) != f.get("home"):
            return HTMLResponse(f'<div class="result err">{html.escape(spot)} is not in the home system {html.escape(f.get("home") or "?")}.</div>')
        if spot and "-" not in spot:
            return HTMLResponse('<div class="result err">Pick a spot in the system (a planet, moon or L-point), not the star.</div>')
        f.setdefault("trade_post", {})["spot"] = spot
        await eng.save_fleets(items)
        await eng.log("trade_post", f"{f['name']}: shop spot {spot or 'cleared'} by {user}")
        return HTMLResponse('<div class="result ok">' + (f"Saved: the shop is pinned to {html.escape(spot)} on the next pass and Loadouts carries it there; stock is delivered there."
                            if spot else "Cleared: the shop works wherever its controller is.") + '</div>')
    if form.get("action") == "run":
        out = await eng.trade_post_pass(force=True)
        note = ((await request.app.state.db.kv_get(tp.KV, {}) or {}).get(fid) or {}).get("note")
        lines = out or ["Nothing to list or change right now."]
        return HTMLResponse('<div class="result ok">' + "<br>".join(html.escape(x) for x in lines)
                            + (f'<br><span class="lv-alert">{html.escape(note)}</span>' if note else "") + '</div>')
    if form.get("action") in ("consolidate", "consolidate_stop"):   # owner 2026-11-22: shops hold 10 listings, not 5
        from .db import now_iso
        state = await db.kv_get(tp.KV, {}) or {}
        st = state.setdefault(fid, {})
        if form.get("action") == "consolidate_stop":
            st.pop("consolidate", None)
            await db.kv_set(tp.KV, state)
            await eng.log("trade_post", f"{f['name']}: consolidation stopped by {user}")
            return HTMLResponse('<div class="result ok">Consolidation stopped: listings stay where they are now.</div>')
        st["consolidate"] = {"at": now_iso(), "by": user}
        st.pop("consolidated", None)
        await db.kv_set(tp.KV, state)
        await eng.log("trade_post", f"{f['name']}: consolidation into {tp.shops_needed(f)} shop(s) started by {user}")
        out = await eng.trade_post_pass(force=True)
        note = ((await db.kv_get(tp.KV, {}) or {}).get(fid) or {}).get("note")
        lines = out or ["Nothing to move right now."]
        return HTMLResponse(f'<div class="result ok">Consolidating into {tp.shops_needed(f)} shop(s), up to '
                            f'{tp.MOVES_PER_PASS} listings per pass (every 5 minutes) until done.<br>'
                            + "<br>".join(html.escape(x) for x in lines)
                            + (f'<br><span class="lv-alert">{html.escape(note)}</span>' if note else "") + '</div>')
    if form.get("action") != "stock":
        return HTMLResponse('<div class="result err">Unknown action.</div>')
    onhand, prices, bad = {}, {}, []
    for t, n, pr in zip(form.getlist("type"), form.getlist("onhand"), form.getlist("price")):
        try:
            if int(n or 0) > 0:
                onhand[t] = int(n)
        except ValueError:
            bad.append(f"{t}: on hand must be a whole number")
        p = tp.parse_price(pr)
        if p is None:
            bad.append(f"{t}: can't read the price '{pr}' (write e.g. 200 structural, 50 conductive)")
        elif p:
            prices[t] = p
    if bad:
        return HTMLResponse('<div class="result err">' + "<br>".join(html.escape(b) for b in bad) + '</div>')
    f["trade_post"] = {**(f.get("trade_post") or {}), "onhand": onhand, "prices": prices}
    await eng.save_fleets(items)
    await eng.log("trade_post", f"{f['name']}: stock set for {len(onhand)} device type(s), {len(prices)} price override(s), by {user}")
    return HTMLResponse(f'<div class="result ok">Saved: {len(onhand)} device type(s) stocked, {len(prices)} override(s). '
                        'The next pass supplies and lists them.</div>')
