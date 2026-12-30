"""The galaxy map and its relay, hub and prospecting overlays.

Routes split out of web.py by page area; they register on the shared router in the original order."""
from __future__ import annotations

from .web_core import *  # noqa: F401,F403


# --- galaxy map ---------------------------------------------------------------------------
@router.post("/locations/{code}/contribute", response_class=HTMLResponse)
async def location_contribute(request: Request, code: str, user: str = Depends(current_user)):
    """Give devices to a megastructure (docs: POST /locations/{code}/contribute {"devices": [...]}; accepted ones are
    consumed, the rest come back as rejected)."""
    form = await request.form()
    codes = [c.strip().upper() for c in form.getlist("devices") if c.strip()]
    if not codes:
        return HTMLResponse('<div class="result err">Tick at least one device.</div>')
    # only a device's owner, at the structure, can give it (Delta gate, Joe 2026-11-20): hand the others to a replicant
    # of yours that is there first
    from . import megaorders as mo
    st = await load_state(request)
    by = {d.get("device_code"): d for d in st["devices"]}
    present = mo.present_replicants(code.upper(), st["replicants"], st["devices"])
    moved = []
    for c in codes:
        d = by.get(c) or {}
        if present and d.get("replicant_code") and d["replicant_code"] not in present:
            try:
                await request.app.state.api.post(f"/devices/{c}", {"command": "change_owner", "target": present[0]})
                moved.append(c)
            except ApiError as e:
                return HTMLResponse(f'<div class="result err">Handing {c} to {present[0]} failed: {html.escape(e.message)}</div>')
    return await run_action(request, user, "POST", f"/locations/{code.upper()}/contribute", {"devices": codes},
                            f"contribute {len(codes)} device(s) to {code.upper()}")


async def mega_order_ctx(db, code: str, data: Any = None) -> dict:
    """Context for partials/mega_order.html: the order, its device supply rows and the types the structure still needs."""
    from . import contractsupply as cs
    from . import locread
    from . import megaorders as mo
    code = code.upper()
    if data is None:
        data = await db.kv_get(f"loc:{code}", None)
    morder = (await db.kv_get(mo.KV, {}) or {}).get(code)
    mega = mo.mega_of(data)
    mtypes = mo.remaining(mega) if mega.get("requirements") is not None else dict((morder or {}).get("remaining") or {})
    msupply = (await db.kv_get(cs.KV, {}) or {}).get(mo.key(code)) or {}
    return {"code": code, "morder": morder, "mtypes": mtypes, "msupply": msupply}


@router.post("/locations/{code}/deliveries", response_class=HTMLResponse)
async def mega_order_save(request: Request, code: str, user: str = Depends(current_user)):
    """Schedule (or change) a delivery to a megastructure (megaorders.py): the ticked types, an amount each (blank: all
    it still needs), and whether to print what no spare covers."""
    from . import locread
    from . import megaorders as mo
    db, code = request.app.state.db, code.upper()
    form = await request.form()
    try:
        data = await locread.read(db, request.app.state.api, code, mo.READ_S)
    except ApiError as e:
        data = None
        err = e.message
    else:
        err = None
    ctx = await mega_order_ctx(db, code, data)
    types = {}
    for t in form.getlist("bring"):
        raw = str(form.get(f"n:{t}") or "").strip()
        types[t] = int(raw) if raw.isdigit() else 0
    if not types:
        return partial(request, "partials/mega_order.html", **ctx, msg="Tick at least one device type.")
    mega = mo.mega_of(data)
    if not mega and not ctx["morder"]:
        return partial(request, "partials/mega_order.html", **ctx, msg=f"{code} isn't a megastructure ({err or 'no requirements listed'}).")
    orders = await db.kv_get(mo.KV, {}) or {}
    old = orders.get(code)
    if old and old.get("status") != "done":
        old.update(types=types, print=bool(form.get("print")), status="active")
        if mega.get("requirements") is not None:
            old["remaining"] = mo.remaining(mega)
        old["want"] = mo.want(old)
    else:
        orders[code] = mo.new_order(code, types, bool(form.get("print")), mega, now_iso())
        orders[code]["read_at"] = now_iso() if mega.get("requirements") is not None else None
        orders[code]["want"] = mo.want(orders[code])
    await db.kv_set(mo.KV, orders)
    await request.app.state.worker.automations.log(
        "contracts", f"{user}: delivery to megastructure {orders[code].get('title') or code} ({code}) scheduled: "
        + ", ".join(f"{n or 'all'} {t.replace('_', ' ')}" for t, n in sorted(types.items())))
    msg = "Saved. Logistics picks spares within a few minutes (Logistics page lists the devices on their way)."
    if orders[code].get("print"):
        try:   # owner 2026-12-30: expected on a megastructure, but said all the same (printfund.py)
            import logging
            from . import printfund, contractsupply as cs
            fund = await printfund.order_note(db, [{"device_type": t, "quantity": n, "tags": [cs.contract_tag(mo.key(code))]}
                                                   for t, n in (orders[code].get("want") or {}).items()], hand=False)
        except Exception as e:
            logging.getLogger("rsweb.web").warning("print funding note failed: %s", e)
            fund = None
        if fund:
            msg += " If none of it comes from spares: " + fund[0].lower() + fund[1:]
    ctx = await mega_order_ctx(db, code, data)
    return partial(request, "partials/mega_order.html", **ctx, msg=msg)


@router.post("/megastructures/orders/{code}/{action}", response_class=HTMLResponse)
async def mega_order_action(request: Request, code: str, action: str, user: str = Depends(current_user)):
    """Pause, resume or remove a scheduled megastructure delivery."""
    from . import megaorders as mo
    db, code = request.app.state.db, code.upper()
    orders = await db.kv_get(mo.KV, {}) or {}
    o = orders.get(code)
    msg = ""
    if o is None:
        msg = "No delivery scheduled there."
    elif action == "pause":
        o["status"], msg = "paused", "Paused: devices on their way stay tagged for it."
    elif action == "resume":
        o["status"], msg = "active", "Resumed."
    elif action == "remove":
        orders.pop(code)
        msg = "Removed: its devices become spare on the next pass."
    await db.kv_set(mo.KV, orders)
    ctx = await mega_order_ctx(db, code)
    return partial(request, "partials/mega_order.html", **ctx, msg=msg)


@router.get("/megastructures", response_class=HTMLResponse)
async def megastructures(request: Request, user: str = Depends(current_user)):
    """The all-time megastructure contribution leaderboard (GET /leaderboards/megastructure)."""
    try:
        board, err = (await request.app.state.api.get("/leaderboards/megastructure") or {}).get("leaderboard") or [], None
    except ApiError as e:
        board, err = [], e.message
    from . import megaorders as mo
    db = request.app.state.db
    orders = [await mega_order_ctx(db, loc) for loc in sorted(await db.kv_get(mo.KV, {}) or {})]
    return await page(request, user, "megastructures.html", "systems", board=board, err=err, orders=orders)


@router.get("/map/relays", response_class=HTMLResponse)
async def map_relays(request: Request, user: str = Depends(current_user)):
    """Map › Relays: your relay networks (relaynet.py), relay requests on their way, and bridges between networks."""
    from . import relaynet
    from . import relayroll as rr
    from . import ward_orders as wo
    st = await load_state(request)
    pos = await relaynet.star_pos(request.app.state.db)
    bps = await _bp_map(request)
    rn = relaynet.networks(st["devices"], pos, bps)
    rstars = relaynet.replicant_stars(st["replicants"], st["devices"])
    relaynet.coverage(rn, pos, rstars)
    roll = rr.state(await request.app.state.db.kv_get(rr.KV, {}))
    br = await relaynet.bridges_async(rn, pos, long=roll["long"])
    db = request.app.state.db
    relays, stations = await db.kv_get(wo.kv_key("relay"), {}) or {}, await db.kv_get(wo.kv_key("station"), {}) or {}
    orders = {**stations, **relays}
    targets = await db.kv_get(rr.TARGETS_KV, {}) or {}
    planned = relaynet.planned_reach(relays, stations, targets, rn.get("hop") or relaynet.RELAY_LY, rn.get("long_hop") or relaynet.STATION_LY)
    br, folded = relaynet.fold_planned(br, relaynet.plan_groups(rn, pos, planned))
    for b in br:
        b["ordered"] = [s for s in b["stars"] if s in (stations if s in b["long"] else relays)]
    ranges = {**{x: n["range"] for x, n in rn["nodes"].items()}, **{x: rn["long_hop"] for x in stations}}
    up_next = rr.queue(roll["seeds"], pos, set(rn["nodes"]), set(orders) | set(roll["ordered"]), set(roll["skipped"]),
                       float(roll["radius"]), bool(roll["chained"]), radii=roll["radii"], ranges=ranges, hop=rn["hop"],
                       long_hop=rn["long_hop"] if roll["long"] else 0.0) if roll["seeds"] else []
    from .shapes import as_amounts
    sbp = bps.get(relaynet.STATION)
    station = {"known": bool(sbp), "range": rn["long_hop"], "hop": rn["hop"],
               "cost": as_amounts((sbp or {}).get("resources")), "relay_cost": as_amounts((bps.get("ftl_relay") or {}).get("resources"))}
    return await page(request, user, "relays.html", "relays", nets=rn["networks"], bridges=br, targets=targets, folded=folded,
                      orders=orders, stations=stations, max_new=relaynet.MAX_BRIDGE, roll=roll, up_next=up_next[:15],
                      n_next=len(up_next), known=set(pos), station=station)


@router.post("/map/relays/rollout", response_class=HTMLResponse)
async def map_relays_rollout(request: Request, action: str = Form(...), seeds: str = Form(""), radius: float = Form(50),
                             chained: str = Form(""), long: str = Form(""), user: str = Depends(current_user)):
    """Relay rollout (relayroll.py): save its settings and start, pause, or retry the skipped systems. Each seed's radius
    comes from its r_<SEED> field or a SEED:ly entry in the seeds list; one equal to the default isn't kept."""
    from . import relayroll as rr
    db = request.app.state.db
    eng = request.app.state.worker.automations
    form = await request.form()
    async with eng.lock:
        roll = rr.state(await db.kv_get(rr.KV, {}))
        if action in ("start", "save"):
            clamp = lambda v: max(1.0, min(1000.0, float(v)))  # noqa: E731
            radius = clamp(radius)
            names, radii = [], {}
            for x in seeds.replace(",", " ").split():
                star, _, ly = x.strip().upper().partition(":")
                if not star:
                    continue
                names.append(star)
                raw = ly or str(form.get(f"r_{star}") or "").strip()
                try:
                    if raw and clamp(raw) != radius:
                        radii[star] = clamp(raw)
                except ValueError:
                    pass
            roll.update(seeds=list(dict.fromkeys(names)), radius=radius, radii=radii, chained=bool(chained), long=bool(long))
        if action == "start":
            if not roll["seeds"]:
                return HTMLResponse('<span class="lv-alert small">Name at least one seed system.</span>')
            roll.update(on=True, streak=0, by=user, paused=False)
        elif action == "stop":
            roll["on"] = False   # orders sending or switching on a relay stay; pause_relay_prints drops the prints
        elif action == "retry":
            roll.update(skipped={}, streak=0)
        await db.kv_set(rr.KV, roll)
        if action == "stop":
            await eng.pause_relay_prints(user)
        if roll["on"]:
            await eng.relay_rollout_pass()
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/map/relays/target", response_class=HTMLResponse)
async def map_relays_target(request: Request, action: str = Form(...), star: str = Form(""), max_: str = Form("", alias="max"),
                            user: str = Depends(current_user)):
    """Relay targets: add a system (its chain to a hub's network is ordered right away), check one again now, remove
    one (relay orders already made stay; cancel them on the Wards & hubs page), or `allow` a longer chain than the
    default 25 relays for one (`max`, up to relaynet.MAX_CHAIN_OVERRIDE; blank or 0 goes back to the default)."""
    from . import relaynet
    from . import relayroll as rr
    from .db import now_iso
    db = request.app.state.db
    eng = request.app.state.worker.automations
    stars = [x.strip().upper() for x in star.replace(",", " ").split() if x.strip()]
    if not stars:
        return HTMLResponse('<span class="lv-alert small">Name a system.</span>')
    pos = await relaynet.star_pos(db)
    async with eng.lock:
        targets = await db.kv_get(rr.TARGETS_KV, {}) or {}
        if action == "add":
            unknown = [s for s in stars if s not in pos]
            if unknown:
                return HTMLResponse(f'<span class="lv-alert small">{html.escape(", ".join(unknown))}: not in the star catalog.</span>')
            for s in stars:
                targets.setdefault(s, {"at": now_iso(), "by": user, "status": "planning"})
            await db.kv_set(rr.TARGETS_KV, targets)
            await eng.log("wards", f"relay target {', '.join(stars)} added (by {user})")
        elif action == "allow":
            try:
                n = int(max_ or 0)
            except ValueError:
                return HTMLResponse('<span class="lv-alert small">Give a number of relays.</span>')
            n = min(n, relaynet.MAX_CHAIN_OVERRIDE)
            for s in stars:
                if s in targets:
                    if n > 0:
                        targets[s]["max"] = n
                    else:
                        targets[s].pop("max", None)
            await db.kv_set(rr.TARGETS_KV, targets)
            await eng.log("wards", f"relay target {', '.join(stars)}: chains up to "
                          f"{n if n > 0 else relaynet.MAX_CHAIN} relays allowed (by {user})")
        elif action == "remove":
            for s in stars:
                targets.pop(s, None)
            await db.kv_set(rr.TARGETS_KV, targets)
        if action in ("add", "check", "allow"):
            for s in stars:
                await eng.relay_target_pass(only=s)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/map/relays/route", response_class=HTMLResponse)
async def map_relays_route(request: Request, stars: str = Form(...), long: str = Form(""), user: str = Depends(current_user)):
    """Add route: a relay request for every system on a bridge (as the Systems list's add relay); the systems in `long`
    get a long-range station instead (deep space relay station)."""
    eng = request.app.state.worker.automations
    wide = {x.strip().upper() for x in long.split(",") if x.strip()}
    out = []
    async with eng.lock:
        for s in [x.strip().upper() for x in stars.split(",") if x.strip()][:relaynet_max()]:
            out.append(f"{s}: {await eng.order_outpost('station' if s in wide else 'relay', s, user, settle=False)}")
        await eng.ward_orders_pass()
    return HTMLResponse('<div class="result small">' + "<br>".join(html.escape(x) for x in out) + "</div>",
                        headers={"HX-Refresh": "true"})


@router.get("/map", response_class=HTMLResponse)
async def galaxy_map(request: Request, user: str = Depends(current_user)):
    st = await load_state(request)
    focus = None
    if sim_view(request):   # the virtual galaxy: start at the run's vessel
        focus = next((star_of(d.get("location")) for d in st["devices"] if "vessel" in str(d.get("device_type"))
                      and d.get("location")), None) or next((star_of(d.get("location")) for d in st["devices"]
                                                             if d.get("location")), None)
    return await page(request, user, "map.html", "map", replicants=st["replicants"], map_focus=focus)


@router.get("/api/map.json")
async def map_data(request: Request, user: str = Depends(current_user)):
    part = request.query_params.get("part") or "all"
    # scope is part of the key: before, a swoop run could answer scope=rest with the scope=mine stars
    key = f"{part}?{request.query_params.get('scope') or ''}?{sim_view(request) or ''}"
    # a swoop run is on: a map redraw took up to 21 s of the event loop, so any answer we have is reused
    focused = request.app.state.worker.automations.focused()
    body = await cached_answer(request, _MAP_LAST, key,
                               lambda b: float("inf") if focused else map_fresh_for(part, b),
                               lambda: map_payload(request, part))
    return Response(body, media_type="application/json")


@router.get("/api/markers.json")
async def map_markers(request: Request, user: str = Depends(current_user)):
    from . import mapmarks
    return JSONResponse({"shapes": list(mapmarks.SHAPES), "markers": mapmarks.normalize(await request.app.state.db.kv_get(mapmarks.KV))})


@router.post("/api/markers")
async def map_markers_save(request: Request, user: str = Depends(current_user)):
    """The galaxy map's saved markers: {"add": [{star, shape, color, note}]}, {"remove": [star]} or {"clear": true}."""
    from . import mapmarks
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "expected a JSON object"}, status_code=400)
    db = request.app.state.db
    markers, msg = mapmarks.apply(mapmarks.normalize(await db.kv_get(mapmarks.KV)), body)
    await db.kv_set(mapmarks.KV, {"markers": markers})
    return JSONResponse({"shapes": list(mapmarks.SHAPES), "markers": markers, "msg": msg})


@router.get("/api/bookmarks.json")
async def bookmarks_list(request: Request, user: str = Depends(current_user)):
    from . import bookmarks
    return JSONResponse({"items": bookmarks.normalize(await request.app.state.db.kv_get(bookmarks.KV))})


@router.post("/api/bookmarks")
async def bookmarks_save(request: Request, user: str = Depends(current_user)):
    """Bookmarked systems and pages: {"add": {kind, ref, label}}, {"remove": {kind, ref}}, {"rename": {kind, ref,
    label}} or {"move": {kind, ref}, "by": -1|1}."""
    from . import bookmarks
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "expected a JSON object"}, status_code=400)
    db = request.app.state.db
    items, msg = bookmarks.apply(bookmarks.normalize(await db.kv_get(bookmarks.KV)), body)
    await db.kv_set(bookmarks.KV, {"items": items})
    return JSONResponse({"items": items, "msg": msg})


MAP_FRESH = {"overlay": 20.0, "core": 120.0, "all": 60.0, "deals": 120.0}   # seconds a map answer is served again before a rebuild


def map_fresh_for(part: str, build_s: float) -> float:
    """How long a map answer is reused: every open map tab asks for the overlay on each device event (at most every
    5 s), and a build took 30-45 s on a busy server (live 2026-11-18, 92 requests in the perf window), so the server
    rebuilt the map without pause. An answer now holds at least MAP_FRESH[part], and three times what it took to build."""
    return max(MAP_FRESH.get(part, 60.0), 3 * build_s)


@router.get("/api/route", response_class=HTMLResponse)
async def route_estimate(request: Request, replicant: str, star: str, user: str = Depends(current_user)):
    try:
        body = await request.app.state.api.get(f"/replicants/{replicant}/stars/{star}")
        err = None
    except ApiError as e:
        body, err = {}, e.message
    return partial(request, "partials/route_estimate.html", s=(body or {}).get("star") or {}, err=err,
                   replicant=replicant, star=star)


@router.post("/map/refresh", response_class=HTMLResponse)
async def map_refresh(request: Request, user: str = Depends(current_user)):
    try:
        from .census import fetch_catalogue, full_catalogue
        stars = await full_catalogue(request.app.state.db, await fetch_catalogue(request.app.state.api))
        await request.app.state.db.kv_set("stars", stars)
        src = stars["sources"]
        bits = [f"{src['catalogue']} from the game's catalog"
                + (f" (it says {src['catalogue_total']})" if src.get("catalogue_total") not in (None, src["catalogue"]) else "")]
        if src["census"]:
            bits.append(f"{src['census']} from censuses")
        if src["observatory"]:
            bits.append(f"{src['observatory']} found by your observatories")
        if src["observatory_unplaced"]:
            bits.append(f"{len(src['observatory_unplaced'])} found without a position yet")
        return HTMLResponse(f"Catalog refreshed: {', '.join(bits)}. Reload the map.")
    except ApiError as e:
        return HTMLResponse(f"Refresh failed: {html.escape(e.message)} (the catalog allows 1 request/minute)")


__all__ = [n for n in dir() if not n.startswith("__")]   # everything, underscore helpers too


# --- star actions (right-click a star on the galaxy map, Joe 2026-12-03) -------------------------------------------
# Manual tasks and overrides of what automations would pick: a survey fleet's next system, a mining fleet's next home
# (when its home runs dry, or now), relays to connect the system, a replicant's trip there.
def _act_msg(text: str, ok: bool = True) -> HTMLResponse:
    return HTMLResponse(f'<span class="small {"lv-done" if ok else "lv-alert"}">{html.escape(text)}</span>')


@router.get("/map/actions", response_class=HTMLResponse)
async def map_star_actions(request: Request, star: str, rep: str = "", user: str = Depends(current_user)):
    from . import relayroll as rr
    star = star.strip().upper()
    items = await request.app.state.worker.automations.fleets()
    st = await load_state(request)
    esc = html.escape
    row = lambda body: f'<div class="row" style="gap:6px;flex-wrap:wrap;align-items:center;margin:4px 0">{body}</div>'  # noqa: E731
    form = lambda action, body, confirm="": (  # noqa: E731
        f'<form hx-post="/map/actions" hx-target="#act-out" style="display:contents"'
        + (f' hx-confirm="{esc(confirm)}"' if confirm else "") + f'><input type="hidden" name="star" value="{esc(star)}">'
        f'<input type="hidden" name="action" value="{action}">{body}</form>')

    def pick(fleets: list[dict]) -> str:
        return '<select name="fleet">' + "".join(
            f'<option value="{esc(f["id"])}">{esc(f.get("name") or f["id"])} ({esc(f.get("home") or "no home")}'
            f'{", on a mission" if (f.get("mission") or {}).get("status") in ("running", "stalled") else ""})</option>'
            for f in fleets) + "</select>"
    out = [f'<h3 style="margin:8px 0 2px">Actions at {esc(star)}</h3>']
    explore = [f for f in items if f.get("role") == "explore"]
    if explore:
        out.append(row(form("survey", pick(explore) + '<button class="small">survey next</button>')))
    mining = [f for f in items if f.get("role") == "mining" and f.get("home") != star]
    if mining:
        out.append(row(form("mine_next", pick([f for f in mining if f.get("auto_relocate")]) +
                            '<button class="small" title="When its home runs dry it moves here instead of the system it would pick">next home when dry</button>')
                       if any(f.get("auto_relocate") for f in mining) else ""))
        out.append(row(form("home", pick(mining) + '<button class="small">make home now</button>',
                            f"Make {star} the fleet's home now? A stationed fleet moves there.")))
    targets = await request.app.state.db.kv_get(rr.TARGETS_KV, {}) or {}
    if star in targets:
        out.append(row(f'<span class="small muted">Relay target since {esc(str(targets[star].get("at"))[:10])}: '
                       f'{esc(str(targets[star].get("status") or ""))}</span>'))
    else:
        out.append(row(form("relays", '<button class="small" title="Orders the fewest relays that link it to a hub network (Map › Relays › targets)">connect with relays</button>',
                            f"Order relays to connect {star} to a hub network?")))
    r = st["replicants"].get(rep) if rep else None
    if r:
        name = r.get("name") or rep
        out.append(row(f'<button class="small" hx-post="/replicants/{esc(rep)}/travel" hx-vals=\'{esc(json.dumps({"destination": star}))}\' '
                       f'hx-target="#act-out" hx-confirm="{esc(f"Send {name} to {star}?")}">send {esc(name)} here</button>'))
    out.append('<div id="act-out"></div><p class="muted small">Survey next: a fleet on a run goes there after the system it is in; '
               'an idle auto-scout fleet takes it on its next run; an idle fleet without auto-scout leaves now. '
               'Next home when dry: replaces the system auto relocate would pick.</p>')
    return HTMLResponse("".join(out))


@router.post("/map/actions", response_class=HTMLResponse)
async def map_star_action(request: Request, action: str = Form(...), star: str = Form(...), fleet: str = Form(""),
                          user: str = Depends(current_user)):
    from . import fleets as fl
    from . import relaynet
    from . import relayroll as rr
    from .db import now_iso
    star = star.strip().upper()
    eng = request.app.state.worker.automations
    db = request.app.state.db
    pos = await relaynet.star_pos(db)
    if star not in pos:
        return _act_msg(f"{star} is not in the star catalog.", False)
    async with eng.lock:
        if action == "relays":
            targets = await db.kv_get(rr.TARGETS_KV, {}) or {}
            targets.setdefault(star, {"at": now_iso(), "by": user, "status": "planning"})
            await db.kv_set(rr.TARGETS_KV, targets)
            await eng.log("wards", f"relay target {star} added on the map (by {user})")
            await eng.relay_target_pass(only=star)
            st = ((await db.kv_get(rr.TARGETS_KV, {}) or {}).get(star) or {}).get("status") or "planning"
            return _act_msg(f"Relay target {star} added ({st}). Map › Relays lists its chain.")
        items = await eng.fleets()
        f = next((x for x in items if x.get("id") == fleet), None)
        if not f:
            return _act_msg("Pick a fleet.", False)
        name = f.get("name") or f["id"]
        m = f.get("mission") or {}
        busy = m.get("status") in ("running", "stalled")
        if action == "survey":
            if f.get("role") != "explore":
                return _act_msg(f"{name} isn't a survey fleet.", False)
            if busy:
                tg = m.setdefault("targets", [])
                at = min(len(tg), int(m.get("idx") or 0) + 1)
                if star in tg[at:]:
                    tg.remove(star)
                tg.insert(at, star)
                m.pop("scout_ended", None)
                eng._mlog(m, f"{star} next: picked on the map by {user}")
                msg = f"{name} surveys {star} after the system it is in."
            elif f.get("auto_scout"):
                f["scout_pick"] = [star] + [s for s in f.get("scout_pick") or [] if s != star]
                msg = f"{name} scouts {star} on its next run (auto-scout starts it when the fleet is ready)."
            else:
                ready = fl.readiness(f, await eng.devices())
                if not ready["ready"]:
                    return _act_msg(f"{name} isn't ready: {fl.readiness_text(ready)}.", False)
                m = {"status": "running", "phase": None, "idx": 0, "targets": [star], "started_at": now_iso(), "log": [], "opts": {}}
                eng._mlog(m, f"started on the map by {user}: survey {star}")
                f["mission"] = m
                msg = f"{name} leaves to survey {star}."
            await eng.save_fleets(items)
            await eng.log("fleets", f"{name}: {msg} (map, {user})")
            return _act_msg(msg)
        if f.get("role") != "mining":
            return _act_msg(f"{name} isn't a mining fleet.", False)
        if action == "mine_next":
            if not f.get("auto_relocate"):
                return _act_msg(f"{name} doesn't relocate on its own: use make home now.", False)
            f["pick_home"] = star
            if f.get("next_home"):   # a move it already planned: this one instead, same grace period
                f["next_home"] = star
            msg = f"{name} moves to {star} when {f.get('home')} runs dry" + (" (replaces its planned move)." if f.get("next_home") else ".")
        elif action == "home":
            old = f.get("home")
            f["home"], f["station_star"] = star, star
            if f.get("stay_near"):
                f["stay_near"]["star"] = star
            for k in ("next_home", "next_home_at", "pick_home", "depleted_since"):
                f.pop(k, None)
            how = await eng.start_relocation(f, old, star) if old and f.get("station") else "home changed"
            msg = f"{name}: new home {star} (was {old or 'none'}): {how}"
        else:
            return _act_msg("Unknown action.", False)
        await eng.save_fleets(items)
        await eng.log("fleets", f"{msg} (map, {user})")
        return _act_msg(msg)
