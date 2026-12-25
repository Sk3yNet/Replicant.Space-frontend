"""Map › Terraforming: each monitored world's latest status (attributes, projections, what drives them, couplings near,
bio seeder preconditions), your terraforming devices with their strength / direction and on/off, and dropping rocks
(detect Kuiper objects, launch one with a vector charge). terraform.py has the rules."""
from __future__ import annotations

import asyncio
import json
import re
import time

import html
from collections import defaultdict

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from . import rockchase as rc
from . import terraform as tf
from .db import now_iso
from .loadouts import is_factory
from .web import call_action, current_user, load_state, page, partial, render_action, run_action, sim_view, star_of

router = APIRouter()
LAUNCHED_KV = rc.LAUNCHED_KV


async def species_list(request: Request) -> list[dict]:
    """GET /species, cached for a day (kv species): each species' habitable ranges are in its `environment`."""
    from datetime import datetime, timezone
    from .api import ApiError
    db = request.app.state.db
    c = await db.kv_get(tf.SPECIES_KV, {}) or {}
    try:
        fresh = (datetime.now(timezone.utc) - datetime.fromisoformat(c["at"])).total_seconds() < 86400
    except (KeyError, TypeError, ValueError):
        fresh = False
    if not fresh or request.query_params.get("refresh"):
        try:
            body = await request.app.state.api.get("/species") or {}
            if body.get("species"):
                c = {"at": now_iso(), "species": body["species"]}
                await db.kv_set(tf.SPECIES_KV, c)
        except ApiError:
            pass
    return [x for x in c.get("species") or [] if isinstance(x, dict)]


# 1.481.0 (Joe 2026-11-18): while a console is open its devices are read every 20 s with the game's location filter
# (one GET per world, usually one page) instead of waiting for the 3-minute device list
DEVICE_READ_S = 18
_dev_read: dict[str, tuple[float, str]] = {}   # body: (epoch, iso) of the last location read
_last_worlds: set[str] = set()   # the worlds the page showed last, read before the next full page


async def _read_devices(request: Request, bodies) -> None:
    """Re-read the devices at each world (at most once every DEVICE_READ_S per world, however many tabs ask)."""
    if sim_view(request):
        return
    w = request.app.state.worker
    for b in sorted(set(bodies))[:4]:
        if time.time() - _dev_read.get(b, (0.0, ""))[0] < DEVICE_READ_S:
            continue
        _dev_read[b] = (time.time(), now_iso())
        await w.refresh_location(b)


PENDING_KV = "terraform_pending"   # {code: {"on": bool, "set": {...}, "at": epoch}}: what was last commanded
# the game can report a device's old state for a while after a command: show the command (dotted) meanwhile. 1.491.0
# (Joe 2026-11-19): it stays until a device read agrees, up to PENDING_S (was a flat 2 minutes, after which the old
# state came back and the page looked like it undid his settings)
PENDING_S = 900
_pending_lock = asyncio.Lock()


async def _remember(db, code: str, **kw) -> None:
    async with _pending_lock:
        p = await db.kv_get(PENDING_KV, {}) or {}
        p = {c: e for c, e in p.items() if time.time() - float(e.get("at") or 0) < PENDING_S}
        e = p.get(code) or {}
        if "set" in kw:
            kw["set"] = {**(e.get("set") or {}), **kw["set"]}
        p[code] = {**e, **kw, "at": time.time()}
        await db.kv_set(PENDING_KV, p)


async def _settle(db, agreed: dict[str, float]) -> None:
    """Drop the commands the game now reports (agreed: {code: the command's at}), and any older than PENDING_S. An
    entry commanded again meanwhile (a newer at) stays."""
    async with _pending_lock:
        p = await db.kv_get(PENDING_KV, {}) or {}
        keep = {c: e for c, e in p.items() if time.time() - float(e.get("at") or 0) < PENDING_S
                and not (c in agreed and float(e.get("at") or 0) <= agreed[c])}
        if keep != p:
            await db.kv_set(PENDING_KV, keep)


def _overlay(d: dict, pend: dict) -> dict:
    """The device as the console shows it: its reported state, or what was just commanded until the game agrees."""
    import time
    row = {**d, "_set": tf.settings_of(d), "_on": tf.is_on(d)}
    e = pend.get(d.get("device_code") or "")
    if not e or time.time() - float(e.get("at") or 0) >= PENDING_S:
        return row
    row["_cmd_at"] = float(e.get("at") or 0)
    if "on" in e and e["on"] != row["_on"]:
        row["_on"], row["_pending"] = e["on"], True
    for k, v in (e.get("set") or {}).items():
        if row["_set"].get(k) != v:
            row["_set"] = {**row["_set"], k: v}
            row["_pending"] = row["_set_pending"] = True
    return row


TARGET_KV = "terraform_species"   # the species the Terraforming page judges worlds for (humans by default)


def _ts(v) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


async def _ctx(request: Request) -> dict:
    """Everything the Terraforming page shows (the page, and each world's live console partial)."""
    from .sim import is_virtual
    db = request.app.state.db
    sid = sim_view(request)
    st = await load_state(request)
    species = await species_list(request)
    want = (request.query_params.get("species") or "").strip().lower()
    if want:
        await db.kv_set(TARGET_KV, want)
    want = want or await db.kv_get(TARGET_KV, "") or "humans"
    target = next((x for x in species if x.get("species_key") == want), None)
    targets = tf.species_targets(target) or tf.TARGETS   # no species list: the docs' bio seeder ranges
    rows = await db.fetchall("SELECT payload, location, COALESCE(created_at, received_at) AS created_at FROM events WHERE event = 'terraform.status' "
                             "ORDER BY seq DESC LIMIT 400")
    # a simulation's worlds (VIRT…) only on its own view (?sim=), never among your real ones
    run_from = None
    if sid:   # the run's own reports only: none from an earlier run, and none once it has ended
        from . import sim
        a = (await db.kv_get(sim.KV, {}) or {}).get("active") or {}
        run_from = _ts(a.get("started_at")) if str(a.get("id")) == sid else None
        rows = [r for r in rows if run_from is not None and (_ts(r["created_at"]) or 0) >= run_from - 60]
    bodies = {b: v for b, v in tf.latest_by_body(rows).items() if is_virtual(b) == bool(sid)}
    for d in st["devices"]:   # a running monitor carries its latest report too (terraform_status, live 2026-10-17)
        ts = d.get("terraform_status")
        if isinstance(ts, dict) and ts.get("attributes") and (ts.get("body") or d.get("location")) not in bodies:
            bodies[ts.get("body") or d.get("location")] = ts
    devs = [d for d in st["devices"] if tf.kind(d)]
    by_loc: dict[str, list[dict]] = defaultdict(list)
    pend = await db.kv_get(PENDING_KV, {}) or {}
    agreed: dict[str, float] = {}
    for d in devs:
        row = _overlay(d, pend)
        if row.get("_cmd_at") and not row.get("_pending"):   # the game reports what was commanded: no longer dotted
            agreed[row["device_code"]] = row["_cmd_at"]
        by_loc[d.get("location") or "aboard / in transit"].append(row)
    if agreed or any(time.time() - float(e.get("at") or 0) >= PENDING_S for e in pend.values()):
        await _settle(db, agreed)
    # how long each running regulator has been on: its latest terraform.device_activated (the run's goal may need time)
    since: dict[str, str] = {}
    for d in devs:
        if d.get("device_type") == "atmospheric_regulator" and str(d.get("status") or "") == "regulating":
            r = await db.fetchone("SELECT event, created_at FROM events WHERE device_code=? AND event IN "
                                  "('terraform.device_activated', 'terraform.device_deactivated') ORDER BY seq DESC LIMIT 1",
                                  (d.get("device_code"),))
            if r and r["event"] == "terraform.device_activated":
                since[d["device_code"]] = r["created_at"]
    # real worlds (Joe 2026-11-15): a place with a running terraform monitor shows everything; one whose monitors are
    # all off shows only them and their switches (the rest is listed once one is on); a place without a monitor is left off
    mon_rows = [r for rs in by_loc.values() for r in rs if r.get("device_type") == "terraform_monitor" and r.get("location")]
    watched = {r["location"] for r in mon_rows if r.get("_on")}   # _on: as reported, or as just commanded
    # a report in the last 10 minutes means a monitor runs there too (the device list may be a couple of minutes old)
    watched |= {b for b in bodies if any(r["location"] == b and (_ts(r["created_at"]) or 0) > time.time() - 600
                                         for r in rows[:50])}
    idle_mon = {r["location"] for r in mon_rows if not str(r.get("status") or "").startswith(("stowed", "compacted"))} - watched
    if sid:   # a training run is played by hand from here: every place shows in full
        watched |= idle_mon | set(bodies) | {d.get("location") for d in devs if d.get("device_type") in tf.DEVICES and d.get("location")}
        idle_mon = set()
    worlds = []
    for body in sorted(watched | idle_mon):
        s = (bodies.get(body) or {}) if body in watched else {}
        held = 0
        if body in idle_mon:   # monitors only, until one is switched on
            mons = [d for d in by_loc.get(body, []) if d.get("device_type") == "terraform_monitor"]
            held = len(by_loc.get(body, [])) - len(mons)
            by_loc = {**by_loc, body: mons}
        out = tf.out_of_range(s, targets)
        hist = await db.fetchall("SELECT payload, COALESCE(created_at, received_at) AS created_at FROM events WHERE event = 'terraform.status' AND location = ? "
                                 "ORDER BY seq DESC LIMIT ?", (body, tf.HISTORY))
        if sid:   # a training world keeps its name from run to run: graph this run only
            hist = [r for r in hist if run_from is not None and (_ts(r["created_at"]) or 0) >= run_from - 60]
        series = tf.history(list(reversed(hist)))
        need = tf.needs(s, targets) if s else {}
        groups: dict[str, list[dict]] = defaultdict(list)
        for d in by_loc.get(body, []):
            groups["control" if d.get("device_type") in tf.CONTROL else d.get("device_type") or "?"].append(d)
        if groups.get("control"):
            groups["control"].sort(key=lambda d: (tf.CONTROL.index(d["device_type"]), d.get("device_code") or ""))
        order = sorted(groups, key=lambda t: tf.priority("terraform_monitor" if t == "control" else t))   # fixed: never moves
        recent = []
        for r in hist[:10]:
            try:
                recent.append(json.loads(r["payload"] or "{}") or {})
            except ValueError:
                pass
        worlds.append({"body": body, "status": s, "coupling": tf.coupling(s) if s else [], "bio": tf.bio_ready(s) if s else [],
                       "pull": tf.pull_avg(recent, by_loc.get(body, [])) if s else {},
                       "devices": by_loc.get(body, []), "out": out, "held": held, "monitor_only": body in idle_mon,
                       "groups": [{"type": t, "devices": groups[t],
                                   "helps": [a for a, sg in tf.PUSHES.get(t, []) if a in need and (sg == 0 or sg == need[a])]}
                                  for t in order],
                       "sparks": {a: tf.spark(series.get(a) or [], targets.get(a)) for a in tf.ATTRS},
                       "regulating": next((since[d["device_code"]] for d in by_loc.get(body, []) if d.get("device_code") in since), None),
                       "lock_warn": ("Every value is in range: switch the atmospheric regulator on? It holds temperature, "
                                     "pressure and hydrosphere where they are (it can be switched off again)."
                                     if out == [] else
                                     f"Not ready: {', '.join(out)} out of range for {(target or {}).get('name') or 'life'}. The regulator would hold "
                                     "temperature, pressure and hydrosphere there. Switch it on anyway?" if out else
                                     "No monitor report yet. Activate the atmospheric regulator anyway?")})
    monitors = sum(1 for d in devs if d.get("device_type") == "terraform_monitor"
                   and not str(d.get("status") or "").startswith(("inactive", "idle", "stowed")))
    if not sid:
        _last_worlds.clear()
        _last_worlds.update(w["body"] for w in worlds)
    return dict(worlds=worlds, attrs=tf.ATTRS, dev_read={b: v[1] for b, v in _dev_read.items()}, units=tf.UNITS,
                targets=targets, in_range=tf.in_range, range_eta=tf.range_eta, tick_s=tf.TICK_S,
                species=species, target=target, sim_q=f"sim={sid}&" if sid else "",
                effects=tf.EFFECTS, directions=tf.DIRECTIONS, monitors=monitors, cap=tf.MONITOR_CAP,
                rocks=await _rocks(request, st["devices"]))


ROCK_SHOWN_H = 48   # a launched rock stays on the card this long after its impact time


def _rock_ready(d: dict) -> bool:
    """A deployed vector charge at a Kuiper or Oort spot: it can launch what was found there."""
    return bool(re.search(r"-(?:KUIPER|OORT)(?:-\d+)?$", d.get("location") or "")) \
        and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")


async def _rocks(request: Request, devices: list[dict]) -> dict:
    """The Dropping rocks card: your launched rocks and their state, one row per system with rock tools (charges ready,
    a scanner to detect with), and the tools at work at your rocks or a Kuiper / Oort spot with their direction."""
    from . import defence as dfn
    from .shapes import game_time
    db = request.app.state.db
    mine = await db.kv_get(LAUNCHED_KV, {}) or {}
    try:
        objs = await request.app.state.worker.automations.defence_objects() if mine else {}
    except Exception:   # the card never fails the page
        objs = {}
    now = time.time()
    at: dict[str, list[dict]] = defaultdict(list)
    for d in devices:
        at[d.get("location") or ""].append(d)
    launched, older = [], 0
    for k, r in mine.items():
        o = objs.get(k) or {}
        eta = game_time(o.get("impact_eta") or r.get("impact_eta"))
        closed = str(o.get("closed") or "")
        if eta and now - eta.timestamp() > ROCK_SHOWN_H * 3600:
            older += 1
            continue
        state = ("struck" if closed == "impacted" else "diverted" if closed == "diverted"
                 else "impact time passed" if closed or (eta and eta.timestamp() < now) else "in flight")
        launched.append({"rock": k, "from": r.get("kuiper_object"), "target": o.get("impact_target") or r.get("destination"),
                         "eta": eta.isoformat() if eta else "", "state": state, "angle": r.get("approach_angle"),
                         "speed": r.get("approach_speed"), "size": " ".join(x for x in (r.get("mass_class"), r.get("composition")) if x),
                         "tools": [d for d in at.get(k, []) if d.get("device_type") in tf.ROCK_TOOLS]})
    launched.sort(key=lambda x: (x["state"] != "in flight", x["eta"]))
    tools = [d for d in devices if d.get("device_type") in tf.ROCK_TOOLS]
    scanners = [d for d in devices if "system_scan" in (d.get("features") or [])
                and "detect_object" in (d.get("available_commands") or ["detect_object"])]
    systems: dict[str, dict] = {}
    for d in tools + scanners:
        s = star_of(d.get("location"))
        if not s:
            continue
        row = systems.setdefault(s, {"star": s, "charges": 0, "ready": [], "propulsor": 0, "trajectory_deflector": 0, "scanners": []})
        t = d.get("device_type")
        if t == "vector_charge":
            row["charges"] += 1
            if _rock_ready(d):
                row["ready"].append(d["device_code"])
        elif t in ("propulsor", "trajectory_deflector"):
            row[t] += 1
        if d in scanners and d not in row["scanners"]:
            row["scanners"].append(d)
    for row in systems.values():   # detect with a free one first: contract and delivery pins last
        row["scanners"].sort(key=lambda d: (any(str(t).startswith(("contract:", "to:")) for t in d.get("tags") or []),
                                            str(d.get("status") or "") != "idle", d.get("device_code") or ""))
    spots = set(mine) | {d.get("location") for d in tools if _rock_ready(d)}
    working = [{**d, "_set": tf.settings_of(d)} for d in tools
               if d.get("location") in spots and d.get("device_type") in tf.DIRECTIONS]
    return {"launched": launched, "older": older, "working": working,
            "systems": sorted(systems.values(), key=lambda r: (-len(r["ready"]), -r["charges"], r["star"])),
            "flying": sum(1 for x in launched if x["state"] == "in flight")}


@router.get("/terraforming", response_class=HTMLResponse)
async def terraforming_page(request: Request, user: str = Depends(current_user)):
    await _read_devices(request, _last_worlds)
    return await page(request, user, "terraforming.html", "terraforming", **await _ctx(request))


async def _world(request: Request, body: str, note: str = "", ok: bool = True, fresh: bool = True) -> HTMLResponse:
    """One world's console (partials/tf_world.html): the live refresh (fresh=False: the run's devices may be a minute
    old, the monitor's reports arrive as events), and the answer to every control (read again from the game)."""
    sid = sim_view(request)
    if sid and fresh:   # the run's devices again, so a switch shows its new state at once
        await request.app.state.db.kv_set(f"sim:world:{sid}", {})
    ctx = await _ctx(request)
    w = next((x for x in ctx["worlds"] if x["body"] == body), None)
    if not w:
        return HTMLResponse(f'<div class="card muted small">{html.escape(body)}: no longer reported.</div>')
    return partial(request, "partials/tf_world.html", w=w, note=note, note_ok=ok, **ctx)


@router.get("/terraforming/world/{body}", response_class=HTMLResponse)
async def terraforming_world(request: Request, body: str, user: str = Depends(current_user)):
    await _read_devices(request, [body.upper()])
    return await _world(request, body.upper(), fresh=False)


@router.post("/terraforming/{code}/settings", response_class=HTMLResponse)
async def terraforming_settings(request: Request, code: str, strength: str = Form(""), direction: str = Form(""),
                                body: str = Form(""), user: str = Depends(current_user)):
    s: dict = {}
    v = tf.clamp_strength(strength) if strength.strip() else None
    if v is not None:
        s["strength"] = round(v, 3)
    if direction:
        s["direction"] = direction
    if not s:
        return HTMLResponse('<span class="result err">Nothing to set.</span>')
    label = f"{code}: strength {s.get('strength', '—')} · direction {s.get('direction', '—')}"
    out = await call_action(request, user, "PATCH", f"/devices/{code}", {"configuration": {"settings": s}}, label)
    if out.get("ok"):
        await _remember(request.app.state.db, code, set=s)
    if body:
        return await _world(request, body, label if out.get("ok") else f"{label}: {out.get('error')}", out.get("ok"))
    return render_action(request, out)


@router.post("/terraforming/group/power", response_class=HTMLResponse)
async def terraforming_group_power(request: Request, action: str = Form(...), codes: str = Form(""), sim: str = Form(""),
                                   body: str = Form(""), user: str = Depends(current_user)):
    """Switch several devices on or off at once (e.g. all six orbital mirrors)."""
    if action not in ("activate", "deactivate"):
        return HTMLResponse('<span class="result err">activate or deactivate</span>')
    done, failed = [], []
    for c in [x for x in codes.replace(",", " ").split() if x][:40]:
        out = await call_action(request, user, "POST", f"/devices/{c}", {"command": action}, f"{action} {c}")
        if out.get("ok"):
            await _remember(request.app.state.db, c, on=action == "activate")
        (done if out.get("ok") else failed).append(f"{c}" + ("" if out.get("ok") else f" ({out.get('error')})"))
    text = f"{action}: {len(done)} done" + (f" · failed: {', '.join(failed)}" if failed else "")
    if body:
        return await _world(request, body, text, not failed)
    if sim.isdigit():
        await request.app.state.db.kv_set(f"sim:world:{sim}", {})
    return HTMLResponse(f'<span class="result {"err" if failed else "ok"}">{html.escape(text)}</span>',
                        headers={} if failed else {"HX-Refresh": "true"})


@router.post("/terraforming/{code}/power", response_class=HTMLResponse)
async def terraforming_power(request: Request, code: str, action: str = Form(""), on: str = Form(""), body: str = Form(""),
                             user: str = Depends(current_user)):
    """One device on or off: `action`, or a console switch (`on` checked or not)."""
    action = action or ("activate" if on else "deactivate")
    if action not in ("activate", "deactivate"):
        return HTMLResponse('<span class="result err">activate or deactivate</span>')
    out = await call_action(request, user, "POST", f"/devices/{code}", {"command": action}, f"{action} {code}")
    if out.get("ok") or "already" in str(out.get("error") or "").lower():   # "Device is already terraforming": it is on
        await _remember(request.app.state.db, code, on=action == "activate")
    if body:
        return await _world(request, body, f"{action} {code}" + ("" if out.get("ok") else f": {out.get('error')}"), out.get("ok"))
    return render_action(request, out)


@router.post("/terraforming/{code}/detect", response_class=HTMLResponse)
async def terraforming_detect(request: Request, code: str, user: str = Depends(current_user)):
    """Sweep the outer system for Kuiper objects (about an hour; found ones stay 24 h)."""
    return await run_action(request, user, "POST", f"/devices/{code}", {"command": "detect_object"}, f"{code}: detect objects")


@router.get("/terraforming/kuiper/{star}", response_class=HTMLResponse)
async def terraforming_kuiper(request: Request, star: str, user: str = Depends(current_user)):
    """The Kuiper objects detected in a system, with a launch form for each vector charge of yours at one."""
    from .api import ApiError
    star = star.upper()
    try:
        body = await request.app.state.api.get(f"/locations/{star}-KUIPER") or {}
    except ApiError as e:
        return HTMLResponse(f'<div class="result err">{html.escape(e.message)}</div>')
    objs = body.get("kuiper_objects") or []
    st = await load_state(request)
    charges = [d for d in st["devices"] if d.get("device_type") == "vector_charge" and star_of(d.get("location")) == star]
    scan = await request.app.state.worker.automations.system_scan(star) or {}
    from .commands import moon_numbers   # a scan gives moon_count only: STAR-P-1 … STAR-P-n
    targets = [t for p in scan.get("planets") or [] if isinstance(p, dict) and p.get("designation")
               for t in [p["designation"]] + [f'{p["designation"]}-{n}' for n in moon_numbers(p)]]
    out = [f'<div class="small"><b>{html.escape(star)} Kuiper objects</b> ({len(objs)} found; each stays 24 h after detection)</div>']
    if not objs:
        out.append('<p class="muted small">None found — run a detection first.</p>')
    for o in objs:
        des = html.escape(str(o.get("designation") or "?"))
        here = [c for c in charges if rc.can_launch(c, str(o.get("designation") or ""))]
        out.append(f'<div class="small">• <span class="mono">{des}</span> {html.escape(str(o.get("mass_class") or ""))} '
                   f'{html.escape(str(o.get("composition") or ""))}')
        if here:
            opts = "".join(f'<option>{html.escape(t)}</option>' for t in targets)
            out.append(f' <form class="inline" hx-post="/terraforming/{here[0]["device_code"]}/detonate" hx-target="next .tf-out" '
                       f'hx-confirm="Launch {des} with vector charge {here[0]["device_code"]}? The charge is used up and the rock '
                       f'will strike the planet or moon you pick.">'
                       f'<input type="hidden" name="target" value="{des}">'
                       f'<select name="destination" required title="planet or moon to strike (nothing else is accepted)">'
                       f'<option value="">planet or moon…</option>{opts}</select> <button class="small">Launch</button></form>'
                       f'<span class="tf-out"></span>')
        else:
            out.append(f' <span class="muted">— a vector charge of yours deployed at {html.escape(rc.launch_spot(str(o.get("designation") or "")))} can launch it</span>')
        out.append('</div>')
    return HTMLResponse("".join(out))


@router.post("/terraforming/{code}/detonate", response_class=HTMLResponse)
async def terraforming_detonate(request: Request, code: str, target: str = Form(...), destination: str = Form(...),
                                user: str = Depends(current_user)):
    r = await call_action(request, user, "POST", f"/devices/{code}",
                          {"command": "detonate", "target": target.strip().upper(), "destination": destination.strip().upper()},
                          f"launch {target} at {destination}")
    return render_action(request, r)   # call_action keeps the launch (rockchase.remember_launch)


# --- Map › Terraforming candidates (tfcandidates.py) -------------------------------------------------------------
async def _candidates(request: Request) -> dict:
    import json
    from . import tfcandidates as tc
    db = request.app.state.db
    q = request.query_params
    species = await species_list(request)
    want = (q.get("species") or "").strip().lower() or await db.kv_get(TARGET_KV, "") or "humans"
    target = next((x for x in species if x.get("species_key") == want), None)
    targets = dict(tf.species_targets(target) or tf.TARGETS)
    g = ((target or {}).get("environment") or {}).get("gravity")
    if isinstance(g, (list, tuple)) and len(g) == 2:
        targets["gravity"] = (g[0], g[1])
    try:
        kit = max(1, min(20, int(q.get("kit") or tc.DEFAULT_KIT)))
    except ValueError:
        kit = tc.DEFAULT_KIT
    try:
        max_ly = float(q["max_ly"]) if q.get("max_ly") else None
    except ValueError:
        max_ly = None
    covered_only = bool(q.get("covered"))
    st = await load_state(request)
    cat = await db.kv_view("stars", {}) or {}
    pos = {x.get("designation"): x.get("position") for x in cat.get("stars") or [] if isinstance(x, dict)}
    for r in await db.fetchall("SELECT star, data FROM systems"):   # scanned systems carry their own position
        if r["star"] not in pos:
            pos[r["star"]] = ((json.loads(r["data"]) or {}).get("star") or {}).get("position")
    factories = {star_of(d.get("location")) for d in st["devices"]
                 if is_factory(d) and d.get("location")}
    commandable = await request.app.state.worker.automations.commandable(st["devices"])
    rows, dropped, unsurveyed = [], [], []
    for r in await db.fetchall("SELECT key, value FROM kv WHERE key >= 'loc:' AND key < 'loc;'"):
        try:
            body = tc.body_of(json.loads(r["value"]))
        except ValueError:
            continue
        code = r["key"][4:]
        if not body or "-BELT-" in code or "-OBJ-" in code:
            continue
        if not body.get("scanned", True):
            unsurveyed.append(code)
            continue
        rated = tc.rate_body(body, targets, kit)
        star = star_of(code)
        near = min(((tc.ly(pos.get(star), pos.get(f)), f) for f in factories if tc.ly(pos.get(star), pos.get(f)) is not None),
                   default=(None, None))
        row = {"body": code, "star": star, "type": body.get("type") or body.get("location_type"), **rated,
               "factory_ly": near[0], "factory": near[1], "covered": star in commandable}
        if rated["dropped"]:
            dropped.append(row)
        elif (max_ly is None or (near[0] is not None and near[0] <= max_ly)) and (row["covered"] or not covered_only):
            rows.append(row)
    rows.sort(key=lambda x: (bool(x["blocked"]), x["ticks"], x["body"]))
    scans = {r["star"]: json.loads(r["data"]) for r in await db.fetchall("SELECT star, data FROM systems")}
    known = tc.bodies_to_read(scans, await db.kv_get("surveyed", {}) or {}, await db.kv_get("ami_surveyed", {}) or {})
    have = {r["key"][4:] for r in await db.fetchall("SELECT key FROM kv WHERE key >= 'loc:' AND key < 'loc;'")}
    return dict(rows=rows, dropped=sorted(dropped, key=lambda x: x["body"]), unsurveyed=sorted(unsurveyed),
                to_read=[b for b in known if b not in have], species=species, target=target, targets=targets,
                attrs=[a for a in tf.ATTRS if a in targets], units=tf.UNITS, kit=kit, max_ly=q.get("max_ly") or "",
                covered=covered_only, tick_s=tf.TICK_S, factories=factories)


@router.get("/terraforming/candidates", response_class=HTMLResponse)
async def terraforming_candidates(request: Request, user: str = Depends(current_user)):
    return await page(request, user, "tf_candidates.html", "tfcandidates", **await _candidates(request))


@router.post("/terraforming/candidates/read", response_class=HTMLResponse)
async def terraforming_candidates_read(request: Request, user: str = Depends(current_user)):
    """Read the details of surveyed planets and moons (GET /locations/<body>), at most READ_CAP a click: unread ones
    first, then the oldest reads; a body read within READ_EVERY_S is left alone."""
    import json
    from datetime import datetime, timezone
    from .api import ApiError
    from . import tfcandidates as tc
    db, api = request.app.state.db, request.app.state.api
    scans = {r["star"]: json.loads(r["data"]) for r in await db.fetchall("SELECT star, data FROM systems")}
    known = tc.bodies_to_read(scans, await db.kv_get("surveyed", {}) or {}, await db.kv_get("ami_surveyed", {}) or {})
    reads = await db.kv_get(tc.READS_KV, {}) or {}
    now = datetime.now(timezone.utc)

    def age(b: str) -> float:
        try:
            return (now - datetime.fromisoformat(reads[b])).total_seconds()
        except (KeyError, TypeError, ValueError):
            return float("inf")
    due = sorted((b for b in known if age(b) > tc.READ_EVERY_S), key=age, reverse=True)
    n, failed = 0, []
    for b in due[:tc.READ_CAP]:
        reads[b] = now_iso()
        try:
            data = await api.get(f"/locations/{b}")
        except ApiError as e:
            failed.append(f"{b}: {e.message}")
            continue
        if isinstance(data, dict) and tc.body_of(data):
            from . import locread
            await locread.save(db, b, data)   # stamped for the engine's belt counts too
            n += 1
    await db.kv_set(tc.READS_KV, reads)
    left = max(0, len(due) - tc.READ_CAP)
    msg = f"Read {n} body/bodies." + (f" {left} more to read: click again." if left else "") + \
          (f" Not read: {html.escape('; '.join(failed[:5]))}{' …' if len(failed) > 5 else ''}" if failed else "")
    return HTMLResponse(f'<span class="{"lv-warning" if failed else "muted"}">{msg} Reload the page to see them.</span>')


# --- terraformer fleets (terraformer.py, tf_engine.py): the fleet card and its settings -------------------------------
async def terraformer_view(request: Request, f: dict, devices: list[dict], jobs: dict) -> dict:
    """What a terraformer fleet's card shows: settings, the run, the last report against the species' ranges, and what
    each terraform device at the planet is doing."""
    from . import fleets as fl
    from . import terraformer as tr
    cfg = tr.settings(f)
    run = {"phase": "idle", "note": None, **(f.get("tf_run") or {})}
    species = await species_list(request)
    targets = tr.targets_for(cfg["species"], species)
    rep = run.get("report") or {}
    vals = rep.get("values") or {}
    push = run.get("push") or {}
    rows = []
    for a in tf.ATTRS:
        lo, hi = targets.get(a, (None, None))
        v = vals.get(a)
        rows.append({"attr": a, "value": v, "lo": lo, "hi": hi, "unit": tf.UNITS.get(a, ""),
                     "ok": tf.in_range(a, v, targets), "push": push.get(a, 0)})
    at = [d for d in fl.members(f, devices) if (d.get("device_type") or "") in tf.DEVICES]
    groups: dict[str, list[dict]] = defaultdict(list)
    for d in at:
        groups[d.get("device_type") or "?"].append({"code": d.get("device_code"), "on": tf.is_on(d),
                                                    "here": d.get("location") == cfg["planet"] and not d.get("stowed_in_device_code")
                                                    and not d.get("attached_to_device_code"),
                                                    "set": tf.settings_of(d), "capacity": d.get("capacity")})
    order = sorted(groups, key=tf.priority)
    return {"cfg": cfg, "run": run, "rows": rows, "species": species, "target_name": next(
                (s.get("name") for s in species if str(s.get("species_key") or "").lower() == cfg["species"]), cfg["species"]),
            "groups": [{"type": t, "devices": groups[t], "why": (run.get("why") or {}).get(t)} for t in order],
            "alerts": sorted(run.get("alerts") or {}), "job": jobs.get(run.get("job")), "steer_job": jobs.get(run.get("steer_job"))}


@router.post("/fleets/{fid}/terraform", response_class=HTMLResponse)
async def fleets_terraform(request: Request, fid: str, user: str = Depends(current_user)):
    """A terraformer fleet's settings (action=settings: planet, species, margin_pct, steer), leaving without
    its whole loadout (action=go), or pausing / resuming the steering (action=pause / steer)."""
    from . import terraformer as tr
    form = await request.form()
    eng = request.app.state.worker.automations
    async with eng.lock:
        items = await eng.fleets()
        f = next((x for x in items if x["id"] == fid and x.get("role") == tr.ROLE), None)
        if not f:
            return HTMLResponse('<div class="result err">No such terraformer fleet.</div>', status_code=404)
        c = f.setdefault("terraform", {})
        run = f.setdefault("tf_run", {})
        action = form.get("action") or "settings"
        if action == "settings":
            planet = str(form.get("planet") or "").strip().upper()
            if planet and not tr.valid_body(planet):
                return HTMLResponse('<div class="result err">A planet (STAR-3) or a moon (STAR-3-1), please.</div>')
            if planet.startswith("VIRT"):
                return HTMLResponse('<div class="result err">That is a simulated world.</div>')
            c["planet"] = planet
            for k in ("margin_pct",):
                raw = str(form.get(k) or "").strip()
                if raw:
                    try:
                        c[k] = max(0.0, float(raw))
                    except ValueError:
                        return HTMLResponse(f'<div class="result err">{html.escape(k)} must be a number</div>')
            if form.get("species"):
                c["species"] = str(form.get("species")).strip().lower()
            c["steer"] = form.get("steer") == "on"
            f["terraform"] = {k: v for k, v in tr.settings(f).items() if k in tr.DEFAULTS}
            msg = "Saved." + (f" Assigned to {planet}." if planet else " No planet assigned.")
        elif action == "home":   # back to the home system with everyone aboard, for a new assignment
            c["planet"] = ""
            stop = [run.pop(k) for k in ("job", "steer_job") if run.get(k)]
            run.update({"home_trip": True, "phase": "returning", "note": f"returning to {f['home']}"})
            msg = f"Returning to {f['home']}: the devices switch off and board, then the carrier flies home."
        elif action == "go":
            run["go"] = True
            msg = "It leaves on the next pass with what it has (it still needs its monitor and a carrier)."
        elif action in ("pause", "steer"):
            c["steer"] = action == "steer"
            msg = "Steering resumed." if c["steer"] else "Steering paused: the devices stay as they are."
        else:
            return HTMLResponse('<div class="result err">Unknown action.</div>')
        await eng.save_fleets(items)
    for jid in (stop if action == "home" else []):   # a trip to the old planet ends here (cancel takes the lock)
        await eng.cancel(jid)
    await eng.log("terraformer", f"{f['name']}: {action} by {user}")
    return HTMLResponse(f'<div class="result ok">{html.escape(msg)}</div>')
