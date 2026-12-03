"""Pages for traffic & civilization contact, asteroid defense, maintenance and your trade shop."""
from __future__ import annotations

import html

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from .api import ApiError
from .db import now_iso
from .web import call_action, current_user, load_state, page, render_action, traders_table
from . import traffic as tr

router = APIRouter()


def _eng(request: Request):
    return request.app.state.worker.automations


def _lines(lines: list[str], ok: bool = True) -> HTMLResponse:
    if not lines:
        lines = ["Nothing to do."]
    body = "".join(f"<div>{html.escape(x)}</div>" for x in lines)
    return HTMLResponse(f'<div class="result {"ok" if ok else "err"} small">{body}</div>')


# =====================================================================================
# traffic & civilization contact
# =====================================================================================
@router.get("/traffic", response_class=HTMLResponse)
async def traffic_page(request: Request, star: str = "", others: int = 0, user: str = Depends(current_user)):
    db = request.app.state.db
    st = await load_state(request)
    state = await db.kv_get("traffic", {}) or {}
    profiles = await db.kv_get("replicant_profiles", {}) or {}
    mine = tr.my_codes(st["account"], st["replicants"], st["devices"])
    entries = state.get("entries") or []
    star = star.strip().upper()
    s = await _eng(request).settings()
    cov = await _eng(request).civ_coverage()
    stowed = await db.kv_get("stowed_map", {}) or {}
    return await page(request, user, "traffic.html", "traffic",
                      coverage=cov, entries=tr.filtered(entries, mine, star, bool(others)),
                      summary=tr.summary(entries, mine, profiles), profiles=profiles, mine=mine, star=star, others=others,
                      beacons=tr.beacons(st["devices"]), state=state, total=len(entries),
                      stars=sorted({e.get("star") for e in entries if e.get("star")}),
                      rules=s["rules"], placements={r["location"]: tr.placement(r["location"], st["devices"], st["replicants"], stowed)
                                                    for r in cov if not r["beacon"]},
                      redundant=tr.redundant_beacons(st["devices"], cov),
                      tsettings=await db.kv_get("traffic_settings", {}) or {},
                      poll_default=round(request.app.state.settings.poll_traffic / 60, 1))


@router.post("/traffic/settings", response_class=HTMLResponse)
async def traffic_settings(request: Request, user: str = Depends(current_user)):
    raw = ((await request.form()).get("poll_minutes") or "").strip()
    try:
        m = None if raw == "" else max(1.0, min(120.0, float(raw)))
    except ValueError:
        return _lines(["Minutes must be a number."], ok=False)
    await request.app.state.db.kv_set("traffic_settings", {"poll_minutes": m})
    return _lines([f"Beacons are read every {m:g} minutes from the next read on." if m else
                   "Back to the default; takes effect from the next read."])


@router.post("/traffic/refresh", response_class=HTMLResponse)
async def traffic_refresh(request: Request, user: str = Depends(current_user)):
    out = await _eng(request).sync_traffic()
    if out["errors"] and not out["beacons"] - len(out["errors"]):
        return _lines([f"{b}: {e}" for b, e in out["errors"].items()], ok=False)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/traffic/beacon", response_class=HTMLResponse)
async def traffic_place_beacon(request: Request, user: str = Depends(current_user)):
    loc = ((await request.form()).get("location") or "").strip().upper()
    eng = _eng(request)
    async with eng.lock:
        lines = await eng.civ_beacon_pass(only_loc=loc, manual=True)
    return _lines(lines or [f"{loc}: already has a beacon"])


@router.post("/traffic/spare-redundant", response_class=HTMLResponse)
async def traffic_spare_redundant(request: Request, user: str = Depends(current_user)):
    eng = _eng(request)
    async with eng.lock:
        lines = await eng.spare_redundant_beacons(manual=True)
    return _lines(lines or ["No redundant beacons."])


# =====================================================================================
# asteroid defense
# =====================================================================================
@router.get("/defence", response_class=HTMLResponse)
async def defence_page(request: Request, user: str = Depends(current_user)):
    eng = _eng(request)
    s = await eng.settings()
    objs = await eng.defence_objects()
    rigs: dict[str, list] = {}
    for code, st in (await eng.db.kv_get("rock_mining", {}) or {}).items():
        rigs.setdefault(st.get("rock"), []).append({"code": code, **st})
    return await page(request, user, "defence.html", "defence", report=await eng.defence_report(), objs=objs,
                      rock_scans=await eng.rock_scans(), rock_rigs=rigs,
                      cfg=s["rules"].get("asteroid_defence") or {}, read_at=max((o.get("read_at") or "" for o in objs.values()), default=""))


@router.post("/defence/read", response_class=HTMLResponse)
async def defence_read(request: Request, user: str = Depends(current_user)):
    eng = _eng(request)
    async with eng.lock:
        await eng.sync_objects()
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/defence/track", response_class=HTMLResponse)
async def defence_track(request: Request, user: str = Depends(current_user)):
    des = ((await request.form()).get("designation") or "").strip().upper()
    if "-OBJ-" not in des:
        return _lines([f"'{des}' doesn't look like an object code (e.g. DELTA-OBJ-3)"], ok=False)
    eng = _eng(request)
    objs = await request.app.state.db.kv_get("objects", {}) or {}
    objs.setdefault(des, {"designation": des, "status": "active", "history": [], "detected_at": now_iso(), "source": "added by hand"})
    await request.app.state.db.kv_set("objects", objs)
    async with eng.lock:
        await eng.sync_objects(only=des)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/defence/{des}/act", response_class=HTMLResponse)
async def defence_act(request: Request, des: str, user: str = Depends(current_user)):
    eng = _eng(request)
    async with eng.lock:
        out = await eng.sync_objects(manual=True, only=des.upper())
    return _lines([x for x in out["lines"] if x.startswith(("defence", des.upper()))] or out["lines"])


# =====================================================================================
# maintenance
# =====================================================================================
@router.get("/maintenance", response_class=HTMLResponse)
async def maintenance_page(request: Request, user: str = Depends(current_user)):
    from . import upkeep as up
    eng = _eng(request)
    s = await eng.settings()
    cfg = s["rules"].get("maintenance") or {}
    from . import logistics as lg, wardhub as wh
    st = await load_state(request)
    lst = await eng.db.kv_get(lg.KV_STATE, {}) or {}
    jobs = [j for j in await eng.jobs() if j.get("rule") == "logistics" and j.get("status") in ("running", "waiting")]
    on_way = {(j.get("meta") or {}).get("logistics", {}).get("req"): j for j in jobs}
    why = {u["req"]: u["why"] for u in lst.get("unmet") or []}
    hubs = wh.upkeep_rows(st["devices"], wh.stock_by_star(st["inventory"]))
    for h in hubs:
        rid = f"upkeep:{h['code']}"
        h["job"], h["why"] = on_way.get(rid), why.get(rid)
    return await page(request, user, "maintenance.html", "maintenance", report=up.report(st["devices"], float(cfg.get("threshold") or 80)),
                      cfg=cfg, hubs=hubs, hub_upkeep=bool(cfg.get("enabled")) and cfg.get("hub_upkeep", True), spare_steps=wh.UPKEEP_SPARE_STEPS)


@router.post("/maintenance/run", response_class=HTMLResponse)
async def maintenance_run(request: Request, user: str = Depends(current_user)):
    star = ((await request.form()).get("star") or "").strip().upper() or None
    eng = _eng(request)
    async with eng.lock:
        lines = await eng.maintenance_pass(manual=True, star=star)
    return _lines(lines)


@router.post("/maintenance/repair", response_class=HTMLResponse)
async def maintenance_repair(request: Request, user: str = Depends(current_user)):
    """Ask a maintenance drone in the device's system to repair it now."""
    form = await request.form()
    target, drone = (form.get("target") or "").strip().upper(), (form.get("drone") or "").strip().upper()
    out = await call_action(request, user, "POST", f"/devices/{drone}", {"command": "repair", "target": target},
                            f"{drone} repair {target}")
    return render_action(request, out)


# =====================================================================================
# trade shop
# =====================================================================================
async def _shops(request: Request) -> list[dict]:
    from . import shop as sh
    st = await load_state(request)
    inv = {i.get("location"): i.get("items") or {} for i in st["inventory"]}
    return sh.shops(st["devices"], inv, await request.app.state.db.kv_get("shop_trades", {}) or {})


async def _read_trades(request: Request, code: str) -> None:
    db = request.app.state.db
    cache = await db.kv_get("shop_trades", {}) or {}
    try:
        body = await request.app.state.api.get(f"/devices/{code}/trades")
        cache[code] = {"trades": (body or {}).get("trades") or [], "at": now_iso()}
    except ApiError as e:
        cache[code] = {**(cache.get(code) or {}), "error": e.message, "at": now_iso()}
    await db.kv_set("shop_trades", cache)


@router.get("/shop", response_class=HTMLResponse)
async def shop_page(request: Request, user: str = Depends(current_user)):
    from . import shop as sh, shopstock as ss
    traders = await sh.known_traders(request.app.state.db)
    st = await load_state(request)
    types = sorted({d.get("device_type") for d in st["devices"] if d.get("device_type")})
    from datetime import datetime, timezone
    for s in await _shops(request):   # read a shop's trades when we have none or they're over 10 minutes old
        at = s.get("trades_at")
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(at)).total_seconds() if at else None
        if age is None or age > 600:
            await _read_trades(request, s["code"])
    from . import tradepost as tp
    from .contractsupply import contract_tag
    from .fleets import members
    posts, stock_of, by_loc = {}, {}, {}
    for f_ in await request.app.state.worker.automations.fleets():
        if f_.get("role") == tp.ROLE:
            for c_ in members(f_, st["devices"]):
                if sh.is_shop(c_):
                    posts[c_["device_code"]] = f_
            spot_ = tp.settings(f_)["spot"] or next((c_.get("location") for c_ in tp.controllers(f_, st["devices"])), None)
            if spot_:   # the shop spot only (Joe 2026-11-14: B3F801E9 elsewhere was put on the card)
                by_loc.setdefault(spot_, f_)
            tag_ = contract_tag(tp.supply_key(f_["id"]))
            for d_ in st["devices"]:
                if tag_ in (d_.get("tags") or []) and sh.is_shop(d_):
                    stock_of[d_["device_code"]] = f_
    shops = await _shops(request)
    spare: list[dict] = []
    groups: list[dict] = []   # a trade post's shops share one card (owner 2026-11-14), in shop order
    for s in shops:   # its stock for sale and any other controller at its spot go on its card too
        post = posts.get(s["code"]) or stock_of.get(s["code"]) or by_loc.get(s.get("location"))
        if post and s["code"] not in posts:
            s["outside"] = "stock for sale" if s["code"] in stock_of else "at the shop spot, not in the fleet"
        if not post and not s.get("configured"):   # a controller that's no shop yet: listed apart, folded
            spare.append(s)
            continue
        g = next((x for x in groups if post and x["post"] and x["post"].get("id") == post.get("id")), None)
        if g:
            g["shops"].append(s)
        else:
            groups.append({"post": post, "shops": [s]})
    from .chatter import relay_stars, rep_star
    rc = sh.rollcall_settings(await request.app.state.db.kv_get(sh.ROLLCALL_KV, {}))
    relays_ = relay_stars(st["devices"])
    posters = sorted(({"code": c, "name": r.get("name") or c, "star": rep_star(r), "relay": rep_star(r) in relays_}
                      for c, r in st["replicants"].items()), key=lambda r: (not r["relay"], r["name"].lower()))
    from .chatter import RELAY_TYPES
    from .wardhub import active
    relay_posters = [{"code": f"relay:{d['device_code']}", "name": f"{(d.get('device_type') or '').replace('_', ' ')} "
                      f"{d['device_code']}", "star": sh.star_of(d.get("location")), "relay": True}
                     for d in st["devices"] if d.get("device_type") in RELAY_TYPES and active(d)]
    rollcall = {**rc, "text": sh.roll_call(shops, rc["intro"]), "posters": posters,
                "default": await _eng(request).shop_rollcall_default(st["devices"]),
                "relays": sorted(relay_posters, key=lambda r: r["star"])}
    return await page(request, user, "shop.html", "shop", shops=shops, shop_groups=groups, rollcall=rollcall, spare_shops=spare, traders=traders, posts=posts,
                      sold=await sh.sales(request.app.state.db),
                      traders_last=await request.app.state.db.kv_get(sh.LAST_KV),
                      listing_wanted=await request.app.state.db.kv_get(sh.LISTING_KV, {}) or {},
                      trade_ok=await request.app.state.db.kv_get("trade_approvals", {}) or {},
                      resources=sh.RESOURCES, describe=sh.describe_side, trade_side=sh.describe_side, device_types=types,
                      mine=set(st["replicants"]),
                      stockpile=ss.view(ss.settings(await request.app.state.db.kv_get(ss.KV, {})), traders,
                                        {i.get("location"): i.get("items") or {} for i in st["inventory"]}))


@router.post("/shop/stockpile", response_class=HTMLResponse)
async def shop_stockpile(request: Request, user: str = Depends(current_user)):
    """The stockpile kept at Riker's shop (shopstock.py): on/off, a floor per resource and the listing units."""
    from . import shopstock as ss
    db = request.app.state.db
    form = await request.form()
    cfg = ss.settings({"on": form.get("on") == "1", "units": form.get("units"),
                       "floor": {r: form.get(f"floor_{r}") for r in ss.RESOURCES}})
    await db.kv_set(ss.KV, cfg)
    if not cfg["on"]:
        return HTMLResponse('<div class="result ok">Saved: the stockpile is off. What is there stays until logistics '
                            'returns it.</div>')
    floor = ", ".join(f"{q:,} {r}" for r, q in cfg["floor"].items()) or "none"
    return HTMLResponse(f'<div class="result ok">Saved: floor {html.escape(floor)}; plus {cfg["units"]} of each '
                        f'listing. Logistics tops it up on its next pass. Reload to see the new targets.</div>')


@router.post("/shop/rollcall", response_class=HTMLResponse)
async def shop_rollcall(request: Request, user: str = Depends(current_user)):
    """The BobNet shop roll call: save who posts it, where and how often (action=save), or post it now (action=post)."""
    from . import shop as sh
    from .web_core import BOBNET_REPEAT_MINUTES, bobnet_note_sent, bobnet_repeat
    db = request.app.state.db
    form = await request.form()
    raw = await db.kv_get(sh.ROLLCALL_KV, {}) or {}
    cfg = sh.rollcall_settings({**raw, **{k: form.get(k) for k in ("by", "channel", "hours", "intro") if k in form}})
    raw.update({k: cfg[k] for k in ("by", "channel", "hours", "intro")})
    await db.kv_set(sh.ROLLCALL_KV, raw)
    if form.get("action") != "post":
        every = f"every {cfg['hours']:g} h" if cfg["hours"] else "by hand only"
        warn = (" No active relay at the trade post: choose who posts it, or it never goes out on its own."
                if cfg["hours"] and not cfg["by"] and not await _eng(request).shop_rollcall_default() else "")
        return HTMLResponse(f'<div class="result ok">Saved: {html.escape(cfg["channel"])}, {every}.{warn}</div>')
    text = str(form.get("text") or "").strip() or await _eng(request).shop_rollcall_text()
    cfg["by"] = cfg["by"] or await _eng(request).shop_rollcall_default()
    if not cfg["by"]:
        return HTMLResponse('<div class="result err">No active relay at the trade post: choose who posts it.</div>')
    if not text:
        return HTMLResponse('<div class="result err">Nothing to announce: no shop of yours lists anything in stock.</div>')
    if await bobnet_repeat(db, cfg["channel"], text):
        return HTMLResponse(f'<div class="result err">Already sent that to {html.escape(cfg["channel"])} in the last '
                            f'{BOBNET_REPEAT_MINUTES} minutes.</div>')
    ok, err = await _eng(request).shop_rollcall_post(cfg["by"], cfg["channel"], text, f"by {user}")
    if not ok:
        return HTMLResponse(f'<div class="result err">Not posted: {html.escape(err or "refused")}</div>')
    await bobnet_note_sent(db, cfg["channel"], text)
    return HTMLResponse(f'<div class="result ok">Posted on {html.escape(cfg["channel"])}.</div>')


@router.post("/shop/{code}/refresh", response_class=HTMLResponse)
async def shop_refresh(request: Request, code: str, user: str = Depends(current_user)):
    await _read_trades(request, code.upper())
    return HTMLResponse("", headers={"HX-Refresh": "true"})


@router.post("/shop/{code}/configure", response_class=HTMLResponse)
async def shop_configure(request: Request, code: str, user: str = Depends(current_user)):
    form = await request.form()
    name = (form.get("name") or "").strip()
    if not name:
        return _lines(["A shop needs a name."], ok=False)
    cfg = {"name": name}
    for k in ("description", "announcement"):
        if (form.get(k) or "").strip():
            cfg[k] = form.get(k).strip()
    from .shop import TEXT_LIMITS
    long_ = [f"{k} is {len(cfg[k])} characters, the game takes at most {n}" for k, n in TEXT_LIMITS.items() if len(cfg.get(k) or "") > n]
    if long_:
        return _lines(long_, ok=False)
    out = await call_action(request, user, "POST", f"/devices/{code}",
                            {"command": "set_directive", "directive": "trade", "configuration": cfg}, f"shop {code}: {name}")
    if out["ok"]:
        try:
            await request.app.state.worker.sync_devices()
        except Exception:  # noqa: BLE001 — the next poll catches up
            pass
    return render_action(request, out, "Shop configured. Re-send to change the name, description or announcement." if out["ok"] else None)


@router.post("/shop/{code}/trades", response_class=HTMLResponse)
async def shop_add_trade(request: Request, code: str, user: str = Depends(current_user)):
    from . import shop as sh
    form = dict(await request.form())
    name = (form.get("name") or "").strip()
    try:
        stock = max(1, int(form.get("stock") or 1))
    except ValueError:
        stock = 1
    criteria, rewards = sh.parse_side(form, "cr"), sh.parse_side(form, "rw")
    if not name or not (criteria["resources"] or criteria["devices"]) or not (rewards["resources"] or rewards["devices"]):
        return _lines(["A trade needs a name, something the buyer pays and something they get."], ok=False)
    shop = next((s for s in await _shops(request) if s["code"] == code.upper()), None)
    problems = sh.check_escrow(rewards, stock, shop) if shop else []
    if problems and not form.get("anyway"):
        return _lines(["Not enough to put in escrow at the shop:"] + problems
                      + ["Tick 'try anyway' to send it regardless (the game decides)."], ok=False)
    out = await call_action(request, user, "POST", f"/devices/{code}/trades",
                            {"name": name, "stock": stock, "criteria": criteria, "rewards": rewards}, f"shop {code}: new trade {name}")
    if out["ok"]:
        await _read_trades(request, code.upper())
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return render_action(request, out)


@router.post("/shop/{code}/trades/{trade}/delete", response_class=HTMLResponse)
async def shop_delete_trade(request: Request, code: str, trade: str, user: str = Depends(current_user)):
    out = await call_action(request, user, "DELETE", f"/devices/{code}/trades/{trade}", None, f"shop {code}: remove {trade}")
    if out["ok"]:
        await _read_trades(request, code.upper())
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return render_action(request, out)


@router.post("/shop/buy", response_class=HTMLResponse)
async def shop_buy(request: Request, user: str = Depends(current_user)):
    form = await request.form()
    ctrl, trade = (form.get("controller") or "").strip().upper(), (form.get("trade_code") or "").strip()
    qty = str(form.get("qty") or "1").strip()
    n = min(int(qty), 100) if qty.isdigit() and int(qty) > 0 else 1
    bought = 0   # the game sells one unit per call (no quantity): buy n times, stop at the first refusal
    for i in range(n):
        out = await call_action(request, user, "POST", f"/devices/{ctrl}/trades/{trade}", None,
                                f"buy {trade} at {ctrl}" + (f" ({i + 1}/{n})" if n > 1 else ""))
        if not out["ok"]:
            break
        bought += 1
    note = None
    if not out["ok"]:
        note = "Trades are paid from what you hold at the shop's location — bring the payment there first."
        if bought:
            note = f"Bought {bought} of {n}, then the game refused. " + note
    elif n > 1:
        note = f"Bought all {n}."
    return render_action(request, out, note)


@router.post("/shop/listing", response_class=HTMLResponse)
async def shop_listing(request: Request, user: str = Depends(current_user)):
    """Get a shop's trades: read now if a replicant of yours is in its system, else a low-priority logistics request
    sends one there (owner, 2026-10-20), Bill's too: following his trail is for the Trail page only (owner, 2026-10-22)."""
    from . import shop as sh
    ctrl = ((await request.form()).get("controller") or "").strip().upper()
    db = request.app.state.db
    t = (await sh.known_traders(db)).get(ctrl) or {}
    name = html.escape(t.get("shop_name") or ctrl)
    try:
        trades = await sh.read_listing(db, request.app.state.api, ctrl)
    except ApiError:
        pass
    else:
        return HTMLResponse(f'<span class="small">{len(trades)} trades read.</span>', headers={"HX-Refresh": "true"})
    wanted = await db.kv_get(sh.LISTING_KV, {}) or {}
    rq = {"at": now_iso(), "by": user}
    if not t.get("location") and ctrl in (await db.kv_get(sh.GONE_KV, {}) or {}):   # Bill moved it: no trail follow
        wanted[ctrl] = rq                                                             # (owner, 2026-10-22)
        await db.kv_set(sh.LISTING_KV, wanted)
        return HTMLResponse(f'<span class="small">{name} has moved: logistics brings a replicant once the shop is seen '
                            'again (follow the trail by hand on the Trail page to find it sooner).</span>')
    if not t.get("location"):
        return HTMLResponse(f'<span class="lv-alert small">Where {name} is isn\'t known.</span>')
    wanted[ctrl] = rq
    await db.kv_set(sh.LISTING_KV, wanted)
    return HTMLResponse(f'<span class="small">Asked logistics (lowest priority) to bring a replicant to '
                        f'{html.escape(t["location"])}; the trades are read once one is in the system.</span>')


@router.post("/shop/forget", response_class=HTMLResponse)
async def shop_forget(request: Request, user: str = Depends(current_user)):
    """You've checked a shop is gone: leave it off the list until a scan or the trader directory shows it again."""
    from . import shop as sh
    ctrl = ((await request.form()).get("controller") or "").strip()
    ctrl = ctrl if ctrl.startswith("post:") else ctrl.upper()   # post:<owner>: a shop only its BobNet post placed
    db = request.app.state.db
    t = (await sh.known_traders(db)).get(ctrl) or {}
    await sh.mark_gone(db, ctrl, t.get("location"), now_iso(), manual=True)
    return await traders_table(request)


# =====================================================================================
# lost equipment
# =====================================================================================
@router.get("/lost", response_class=HTMLResponse)
async def lost_page(request: Request, user: str = Depends(current_user)):
    from . import lost as ls
    db = request.app.state.db
    s = ls.normalize(await db.kv_get(ls.KV, {}))
    st = await load_state(request)
    names = {c: (r.get("name") or c) for c, r in st["replicants"].items()}
    rows = sorted(s["lost"].values(), key=lambda r: r.get("since") or "", reverse=True)
    return await page(request, user, "lost.html", "lost", rows=rows, found=list(reversed(s["found"])), names=names,
                      gone=list(reversed(s.get("gone") or [])))


@router.post("/lost/forget", response_class=HTMLResponse)
async def lost_forget(request: Request, user: str = Depends(current_user)):
    """Stop tracking a device you've written off (it comes back if it's seen lost again)."""
    from . import lost as ls
    code = ((await request.form()).get("code") or "").strip()
    db = request.app.state.db
    s = ls.normalize(await db.kv_get(ls.KV, {}))
    rec = s["lost"].pop(code, None)
    if rec:
        s["found"].append({**rec, "found_at": now_iso(), "found_location": None, "outcome": f"written off by {user}"})
        await db.kv_set(ls.KV, s)
    return HTMLResponse("", headers={"HX-Refresh": "true"})


# =====================================================================================
# contacts: other players' replicants and their profiles
# =====================================================================================

async def _contacts_mine(request: Request) -> set[str]:
    st = await load_state(request)
    return tr.my_codes(st["account"], st["replicants"], st["devices"])


@router.get("/contacts", response_class=HTMLResponse)
async def contacts_page(request: Request, q: str = "", no_npcs: int = 0, text: int = 0, hidden: int = 0,
                        user: str = Depends(current_user)):
    from . import contacts as ct
    state = await request.app.state.db.kv_get(ct.KV, {}) or {}
    people = state.get("people") or {}
    rows = ct.listing(people, q, not no_npcs, bool(text), bool(hidden))
    return await page(request, user, "contacts.html", "contacts", rows=rows, state=state, q=q, npcs=not no_npcs, text=text,
                      hidden=hidden, total=sum(1 for p in people.values() if not p.get("hidden")),
                      n_hidden=sum(1 for p in people.values() if p.get("hidden")), refresh_hours=ct.REFRESH_HOURS)


@router.post("/contacts/refresh", response_class=HTMLResponse)
async def contacts_refresh(request: Request, user: str = Depends(current_user)):
    from . import contacts as ct
    out = await ct.update(request.app.state.db, request.app.state.api, await _contacts_mine(request), 20)
    request.app.state.hub.publish("state", "contacts")
    return _lines([f"{out['new']} new contacts, {out['fetched']} profiles read."])


@router.post("/contacts/add", response_class=HTMLResponse)
async def contacts_add(request: Request, user: str = Depends(current_user)):
    """Look a name up in the public directory (GET /replicants?name=…) and add the exact match, or every partial one."""
    from . import contacts as ct
    db, api = request.app.state.db, request.app.state.api
    name = str((await request.form()).get("name") or "").strip()
    if not name:
        return _lines(["Type a name."], ok=False)
    try:
        found = ((await api.get("/replicants", name=name, limit=20)) or {}).get("replicants") or []
    except ApiError as e:
        return _lines([f"Directory lookup failed: {e.message}"], ok=False)
    mine = await _contacts_mine(request)
    found = [r for r in found if r.get("replicant_code") and r["replicant_code"] not in mine]
    exact = [r for r in found if str(r.get("name") or "").lower() == name.lower()]
    picks = (exact or found)[:10]
    if not picks:
        return _lines([f"No other player's replicant called {name} in the directory."], ok=False)
    state = await db.kv_get(ct.KV, {}) or {}
    people = state.setdefault("people", {})
    for r in picks:
        ct.sight(people, r["replicant_code"], "added", ct.star_of(r.get("last_location")), name=r.get("name"))
        people[r["replicant_code"]].pop("hidden", None)
        if r.get("last_location") and not people[r["replicant_code"]].get("location"):
            people[r["replicant_code"]]["location"] = r["last_location"]
    await ct.fetch(api, people, [r["replicant_code"] for r in picks])
    await db.kv_set(ct.KV, state)
    await db.kv_set("replicant_profiles", ct.sync_names(await db.kv_get("replicant_profiles", {}) or {}, people))
    request.app.state.hub.publish("state", "contacts")
    return _lines([f"Added {', '.join(r.get('name') or r['replicant_code'] for r in picks)}. Reload to see "
                   + ("them." if len(picks) > 1 else "the profile.")])


@router.post("/contacts/{code}/{what}", response_class=HTMLResponse)
async def contacts_edit(request: Request, code: str, what: str, user: str = Depends(current_user)):
    from . import contacts as ct
    db = request.app.state.db
    state = await db.kv_get(ct.KV, {}) or {}
    p = (state.get("people") or {}).get(code)
    if p is None:
        return _lines([f"{code} isn't a contact."], ok=False)
    if what == "profile":
        await ct.fetch(request.app.state.api, state["people"], [code])
        msg = f"Profile read failed: {p['error']}" if p.get("error") else "Profile read. Reload to see it."
    elif what == "note":
        p["note"] = str((await request.form()).get("note") or "").strip()[:1000] or None
        msg = "Note saved."
    elif what == "hide":
        p["hidden"] = not p.get("hidden")
        msg = "Hidden: it stays in the list of hidden contacts." if p["hidden"] else "Shown again."
    else:
        return _lines(["Unknown action."], ok=False)
    await db.kv_set(ct.KV, state)
    if what == "profile":
        await db.kv_set("replicant_profiles", ct.sync_names(await db.kv_get("replicant_profiles", {}) or {}, state["people"]))
    return _lines([msg], ok=not p.get("error") or what != "profile")
