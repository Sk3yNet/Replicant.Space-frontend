"""In-game events (contracts): discovered at a body, fulfilled by delivering what the criteria ask for.

From live data:
  event.discovered {designation, location, title, description, category, event_type, tier,
                    criteria: [{name, resources: {res: n}, devices: [...]}], rewards: {...}}
  event.completed  {designation, location, event_type, tier, consumed: {resources: {...}}, rewards: {...}}
A replicant must be present (at the event's location) to fulfill it; the consumed resources match the criteria.

This module builds the tracker: open events, progress against stock at the location / in the system,
what's missing, and whether a replicant is there. Fulfill: POST /v1/locations/{location}/events/{designation}
(no body) with the materials at the location and a replicant present — confirmed by the player.
"""
from __future__ import annotations

import asyncio
import json
import marshal
from collections import defaultdict

from .shapes import as_amounts

DEFAULT_FULFIL = "POST /locations/{location}/events/{designation}"   # confirmed by the player
CLOSED = ("event.completed", "event.expired", "event.failed", "event.cancelled")
DONE_KV = "contracts_done"   # {designation: when}: the game said "already completed by this account"


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def _devices_needed(c: dict) -> dict[str, int]:
    d = c.get("devices") or []
    if isinstance(d, dict):
        return {k: int(v or 0) for k, v in d.items()}
    out: dict[str, int] = defaultdict(int)
    for x in d:
        if isinstance(x, str):
            out[x] += 1
        elif isinstance(x, dict) and x.get("device_type"):
            out[x["device_type"]] += int(x.get("quantity") or x.get("count") or 1)
    return dict(out)


_LOAD_LOCKS: dict[int, asyncio.Lock] = {}
_LOAD_MEMO: dict = {}   # "base" -> [db, (reset, gen kept), last seq, {designation: record from the events alone}]


def _fold(out: dict[str, dict], rows: list[dict], reset) -> None:
    """Apply contract events (oldest first) to the records in `out`."""
    from . import season
    for r in rows:
        if season.before(r["created_at"] or r["received_at"], reset):
            continue
        p = json.loads(r["payload"] or "{}")
        des = p.get("designation")
        if not des:
            continue
        e = out.setdefault(des, {"designation": des, "status": "open"})
        if r["event"] == "event.discovered":
            e.update({k: v for k, v in p.items() if v is not None})
            e["discovered_at"] = r["created_at"]
        elif r["event"] in CLOSED:
            e.update({k: v for k, v in p.items() if v is not None and k not in ("criteria",)})
            e["status"] = r["event"].split(".")[1]
            e["closed_at"] = r["created_at"]
        else:  # event.updated / progress etc.: keep whatever it says
            e.update({k: v for k, v in p.items() if v is not None})


async def load(db) -> dict[str, dict]:
    """designation -> event record, newest info wins; closed ones carry status/rewards/consumed. A copy: callers may
    change it.

    The records built from the events are kept and only the contract events stored since are read on each call. Before
    1.618.0 every call (about 20 callers, several per engine pass) read and sorted every contract event ever kept.
    They are read again from the start only after a season reset or a delete that may take kept events."""
    from . import season
    reset = await season.reset_at(db)   # contracts end with the season (game docs): last season's are gone
    gen = getattr(db, "gen", None)
    key = (str(reset), gen["kept"]) if gen else None
    async with _LOAD_LOCKS.setdefault(id(db), asyncio.Lock()):   # one reader folds new events at a time
        memo = _LOAD_MEMO.get("base")
        if not key or not memo or memo[0] is not db or memo[1] != key:
            memo = [db, key, 0, {}]
        rows = await db.new_events("seq, event, payload, created_at, received_at", memo[2], "event.")
        if rows:
            _fold(memo[3], rows, reset)
            memo[2] = rows[-1]["seq"]
        if key and gen["kept"] == key[1]:   # nothing kept was deleted while it read
            _LOAD_MEMO["base"] = memo
        out: dict[str, dict] = marshal.loads(marshal.dumps(memo[3]))
    for des, at in (await db.kv_get(DONE_KV, {}) or {}).items():
        e = out.get(des)
        if e and e.get("status") == "open":
            e["status"], e["closed_at"] = "completed", at
    choices = await db.kv_get(CHOICE_KV, {}) or {}
    autos = await db.kv_get(AUTO_CHOICE_KV, {}) or {}
    for e in out.values():
        if choices.get(e["designation"]):
            e["chosen"] = choices[e["designation"]]
        elif (autos.get(e["designation"]) or {}).get("option"):
            e["auto_chosen"] = autos[e["designation"]]["option"]
            e["auto_why"] = autos[e["designation"]].get("why") or ""
        e.setdefault("location", "")
        e["star"] = star_of(e.get("location"))
        e.setdefault("title", (e.get("event_type") or e["designation"]).replace("_", " ").title())
    return out


def _type_star_index(devices: list[dict]) -> dict:
    out: dict[tuple, list] = defaultdict(list)
    for d in devices:
        out[(d.get("device_type"), star_of(d.get("location")))].append(d)
    return dict(out)


def _by_type_star(devices: list[dict]) -> dict:
    """{(device type, star): devices}, built once per shared device list (each contract counted every device twice
    per device type it asks for)."""
    from .frozen import derived
    return derived(devices, "type_star", _type_star_index)


def at_place(d: dict, loc: str | None) -> bool:
    """At the exact location `loc`. The game names only the star of a device out of command range (live 2026-10-28: the
    propulsors paying a shop trade at ALKALAROPS-OORT listed at ALKALAROPS), so one pinned there (at:) counts too."""
    where = d.get("location")
    if not loc or not where:
        return False
    if where == loc:
        return True
    from .loadouts import at_tag
    return where == star_of(loc) and d.get("in_control_range") is False and at_tag(loc) in (d.get("tags") or [])


def progress(e: dict, inventory: dict[str, dict], devices: list[dict], replicants: dict) -> dict:
    """Per criterion: needed vs what's at the location / in the system; replicants present."""
    loc, star = e.get("location"), e.get("star")
    at_loc = as_amounts(inventory.get(loc) or {})
    in_sys: dict[str, float] = defaultdict(float)
    piles: dict[str, dict] = {}
    for l, items in inventory.items():
        if star_of(l) == star:
            amounts = as_amounts(items)
            piles[l] = amounts
            for r, q in amounts.items():
                in_sys[r] += q
    crits = []
    for c in e.get("criteria") or [{"name": "default", "resources": {}, "devices": []}]:
        need = {r: float(v) for r, v in as_amounts(c.get("resources") or {}).items() if v}
        rows = []
        for r, n in sorted(need.items()):
            here, sysq = at_loc.get(r, 0.0), in_sys.get(r, 0.0)
            rows.append({"resource": r, "need": n, "at_location": here, "in_system": sysq,
                         "short_here": max(0.0, n - here), "short_system": max(0.0, n - sysq)})
        dneed = _devices_needed(c)
        drows = []
        by_ts = _by_type_star(devices) if dneed else {}
        for t, n in sorted(dneed.items()):
            mine = by_ts.get((t, star), ())
            here = sum(1 for d in mine if at_place(d, loc))
            sysn = len(mine)
            drows.append({"device_type": t, "need": n, "at_location": here, "in_system": sysn,
                          "short_here": max(0, n - here), "short_system": max(0, n - sysn)})
        crits.append({"name": c.get("name") or "default", "resources": rows, "devices": drows,
                      "ready_here": all(x["short_here"] == 0 for x in rows + drows),
                      "ready_system": all(x["short_system"] == 0 for x in rows + drows)})
    present, nearby = [], []
    for code, r in (replicants or {}).items():
        rloc = r.get("location") or r.get("current_location")
        name = r.get("name") or code
        if rloc == loc:
            present.append({"code": code, "name": name})
        elif star_of(rloc) == star:
            nearby.append({"code": code, "name": name, "location": rloc})
    chosen = next((c for c in crits if e.get("chosen") and c["name"] == e["chosen"]), None)
    auto = next((c for c in crits if e.get("auto_chosen") and c["name"] == e["auto_chosen"]), None)
    for c in crits:
        c["chosen"] = c is chosen
        c["auto"] = c is auto and not chosen
    # the option you picked on the Contracts page; else one ready here; else the one picked for spares and stock
    # (pick_option, approved contracts); else whichever is ready in the system first
    best = chosen or next((c for c in crits if c["ready_here"]), None) or auto \
        or next((c for c in crits if c["ready_system"]), None) or (crits[0] if crits else None)
    state = ("ready" if best and best["ready_here"] and present else
             "needs replicant" if best and best["ready_here"] else
             "deliver" if best and best["ready_system"] else "gather")
    return {"criteria": crits, "best": best, "present": present, "nearby": nearby, "state": state, "piles": piles}


def option_costs(prog: dict, devices: list[dict], blueprints: list[dict]) -> None:
    """Per criterion with devices: how many of each type are tagged spare, and the option's total cost in resources
    (what it asks for plus each device's blueprint cost times the quantity). Types without a blueprint go in
    cost_unknown."""
    bps = {b.get("device_type"): b for b in blueprints or []}
    spare: dict[str, int] = defaultdict(int)
    for d in devices:
        if "spare" in (d.get("tags") or []):
            spare[d.get("device_type") or ""] += 1
    for c in prog.get("criteria") or []:
        if not c.get("devices"):
            continue
        total: dict[str, float] = defaultdict(float)
        for x in c.get("resources") or []:
            total[x["resource"]] += x["need"]
        unknown = []
        for x in c["devices"]:
            x["spare"] = spare.get(x["device_type"], 0)
            bp = bps.get(x["device_type"])
            if bp is None:
                unknown.append(x["device_type"])
                continue
            for r, q in as_amounts(bp.get("resources") or {}).items():
                total[r] += float(q) * x["need"]
        c["cost"] = dict(sorted(((r, q) for r, q in total.items() if q), key=lambda kv: -kv[1]))
        c["cost_unknown"] = unknown


def stock_totals(inventory: dict[str, dict]) -> dict[str, float]:
    """Every stockpile summed, per resource: what you hold account-wide."""
    out: dict[str, float] = defaultdict(float)
    for items in (inventory or {}).values():
        for r, q in as_amounts(items).items():
            out[r] += float(q)
    return dict(out)


def pick_option(prog: dict, spare: dict[str, int], blueprints: list[dict], stock: dict[str, float]) -> tuple[str, str] | None:
    """For a contract with several options: the one that draws least on what you're low on (Joe 2026-11-17).

    Per option, the draw is what isn't at the location yet: resources short there, plus the blueprint cost of each device
    no spare covers (spare = free devices of the type in range). A resource is judged low by the share of your
    account-wide stock the option would use. Options are ranked: everything at hand first; then those you can pay at all
    (no resource drawn beyond stock, a blueprint for every device to print); then the smallest share of your scarcest
    resource; then the fewest devices printed; then the least drawn in all. Returns (option name, why) or None."""
    crits = prog.get("criteria") or []
    if len(crits) < 2:
        return None
    bps = {b.get("device_type"): b for b in blueprints or []}
    ranked = []
    for i, c in enumerate(crits):
        draw: dict[str, float] = defaultdict(float)
        for x in c.get("resources") or []:
            if x.get("short_here"):
                draw[x["resource"]] += float(x["short_here"])
        printed, unknown, spares = 0, [], 0
        for x in c.get("devices") or []:
            short = int(x.get("short_here") or 0)
            use = min(short, int(spare.get(x["device_type"], 0)))
            spares += use
            k = short - use
            if not k:
                continue
            printed += k
            bp = bps.get(x["device_type"])
            if bp is None:
                unknown.append(x["device_type"])
                continue
            for r, q in as_amounts(bp.get("resources") or {}).items():
                draw[r] += float(q) * k
        shares = {r: (q / stock[r] if stock.get(r) else float("inf")) for r, q in draw.items() if q > 0}
        worst = max(shares.items(), key=lambda kv: kv[1]) if shares else (None, 0.0)
        cant = bool(unknown) or worst[1] > 1
        ranked.append(((not c.get("ready_here"), cant, worst[1], printed, sum(draw.values()), i),
                       c, worst, spares, printed, unknown))
    ranked.sort(key=lambda r: r[0])
    _, c, worst, spares, printed, unknown = ranked[0]
    if c.get("ready_here"):
        why = "everything is at the location"
    else:
        bits = []
        if spares:
            bits.append(f"{spares} spare device(s)")
        if printed:
            bits.append(f"{printed} printed")
        if worst[0]:
            pct = "more than you hold" if worst[1] > 1 else f"{worst[1] * 100:.0f}% of your {worst[0]}"
            bits.append(f"uses at most {pct}")
        elif not unknown:
            bits.append("no resources drawn")
        if unknown:
            bits.append("no blueprint for " + ", ".join(unknown))
        why = "; ".join(bits) or "least drawn on your stock"
    return c["name"], why


def delivery_plan(e: dict, prog: dict, devices: list[dict]) -> dict:
    """How to get the best criterion's resources to the event location: one AMI transport `delivery` per
    source pile (biggest piles first), until the shortfall is covered."""
    best = prog.get("best") or {}
    loc, star = e.get("location"), e.get("star")
    short = {x["resource"]: x["short_here"] for x in best.get("resources") or [] if x["short_here"] > 0}
    ctrl = next((d for d in devices if star_of(d.get("location")) == star and "transport" in (d.get("device_type") or "")
                 and "controller" in (d.get("device_type") or "") and "ferry" not in (d.get("tags") or [])), None)
    legs = []
    remaining = dict(short)
    level = dict(prog.get("piles", {}).get(loc) or {})   # a delivery's requirement is what the location should hold
    for pile, items in sorted(prog.get("piles", {}).items(), key=lambda kv: -sum(kv[1].values())):
        if pile == loc or not remaining:
            continue
        take = {r: min(q, items.get(r, 0.0)) for r, q in remaining.items() if items.get(r, 0.0) > 0}
        if not take:
            continue
        for r, q in take.items():
            level[r] = level.get(r, 0.0) + q
        legs.append({"collect": pile, "deliver": loc, "requirement": {r: int(level[r] + 0.999) for r in take}})
        for r, q in take.items():
            remaining[r] -= q
            if remaining[r] <= 0:
                remaining.pop(r)
    return {"controller": ctrl, "legs": legs, "missing": {r: q for r, q in remaining.items() if q > 0}, "short": short}


# --- approval before anything fulfills a contract on its own ----------------------------------------------------------
# Auto-fulfil (the Work on contracts rule, trade fleets' auto-fulfil contracts) only takes a contract you approved on the
# Contracts page (off until you tick it): that one contract, or every contract from its location (Joe 2026-10-31: a
# species with several colonies is approved place by place), or, with BEACON_KEY on, any location where a beacon of
# yours is deployed. Approvals saved per species before 1.321.0 are spread over that species' known locations once.
APPROVALS_KV = "contract_approvals"
BEACON_KEY = "auto:beacon"
CHOICE_KV = "contract_choice"   # {designation: option name}: the way a contract with several options is fulfilled
AUTO_CHOICE_KV = "contract_auto_choice"   # {designation: {option, why, at}}: picked for approved contracts (pick_option)


async def life_map(db) -> dict[str, dict]:
    from .traffic import inhabited, life_sources
    return inhabited(*await life_sources(db))


def place_key(e: dict, life: dict[str, dict]) -> tuple[str, str]:
    """(approval key, label) for every contract from one location: its species and body, else the body alone."""
    loc = e.get("location")
    sp = (life.get(loc or "") or {}).get("species") or e.get("species")
    return f"body:{loc}", (f"{sp} at {loc}" if sp else f"the inhabitants of {loc}")


def contract_key(e: dict) -> str:
    """The approval key of one contract (approved on its own, not its whole civilization)."""
    return f"contract:{e.get('designation')}"


async def approvals_of(db, life: dict[str, dict] | None = None) -> dict:
    """The saved approvals, with any old per-species approval turned into one per location of that species."""
    approvals = await db.kv_get(APPROVALS_KV, {}) or {}
    old = {k: v for k, v in approvals.items() if k.startswith("species:")}
    if not old:
        return approvals
    life = life if life is not None else await life_map(db)
    places = [(loc, (info or {}).get("species")) for loc, info in life.items()]
    places += [(e.get("location"), e.get("species")) for e in (await load(db)).values()]
    for k, v in old.items():
        for loc, sp in places:
            if loc and sp and f"species:{str(sp).lower()}" == k:
                approvals.setdefault(f"body:{loc}", v)
        approvals.pop(k)
    await db.kv_set(APPROVALS_KV, approvals)
    return approvals


_BEACON_BODIES: list = [None, None]   # (the device list it was computed from, its result)


def beacon_bodies(devices: list[dict]) -> set[str]:
    """Locations where a beacon of yours is deployed. Remembered for the last device list: approved() asks once per
    contract and pass with the same list, and each answer walked and sorted all ~3,100 devices (4 % of the engine's
    time on 2026-12-21)."""
    from .traffic import beacons
    if devices and _BEACON_BODIES[0] is devices:
        return set(_BEACON_BODIES[1])
    out = {d["location"] for d in beacons(devices or [])}
    if devices:
        _BEACON_BODIES[0], _BEACON_BODIES[1] = devices, frozenset(out)
    return out


async def approved(db, e: dict, life: dict[str, dict] | None = None, approvals: dict | None = None,
                   devices: list[dict] | None = None) -> bool:
    """Approved: this contract, its location, or (auto-approve with a beacon on) a beacon of yours at its location."""
    life = life if life is not None else await life_map(db)
    approvals = approvals if approvals is not None else await approvals_of(db, life)
    if contract_key(e) in approvals or place_key(e, life)[0] in approvals:
        return True
    if BEACON_KEY in approvals:
        devices = devices if devices is not None else (await db.kv_get("devices", []) or [])
        return e.get("location") in beacon_bodies(devices)
    return False
