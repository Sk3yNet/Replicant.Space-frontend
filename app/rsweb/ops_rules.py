"""Automation rules for the 'watch' side of the game: civilization beacons, asteroid defense and maintenance.

Mixed into AutomationEngine (automations.py), so `self` has db, api, hub, worker, create_job, log, settings …
"""
from __future__ import annotations

import asyncio
import json
import re
import logging
from datetime import datetime, timezone
from typing import Any

from .engine_base import off_loop
from .api import ApiError
from .db import now_iso

LIFE_WAIT = 5.0   # seconds a pass waits for the life tables before it sits out this tick (life_ready)
log = logging.getLogger("rsweb.auto")


def can_scan(d: dict) -> bool:
    """A device that can run a system scan for the replicant it hosts (heaven, racing and cargo vessels). Matrix
    containers and hubs host replicants without it. A device with no features listed counts as able."""
    f = d.get("features")
    return f is None or "system_scan" in f


def _now() -> datetime:
    return datetime.now(timezone.utc)


def star_of_(loc) -> str:
    return (loc or "").split("-")[0]


def _ts(v):
    from .automations import _ts as ts
    return ts(v)


def _after(a, b) -> bool:
    """Time a is later than time b (both known)."""
    ta, tb = _ts(a), _ts(b)
    return bool(ta and tb and ta > tb)


def _born(o: dict):
    """When this rock was first seen: an object's designation is reused by a later rock."""
    return o.get("detected_at") or o.get("discovered_at")



REDUNDANT_PER_PASS = 40   # redundant beacons tagged spare per pass
CIV_BEACON_ORDERS = 5   # beacon orders a civ beacon pass places for relay-covered systems with nothing local (every 10 min)


def civ_prints(devices: list[dict], kept: list[dict]) -> dict[str, dict]:
    """Beacon prints the civ beacon rule ordered (tag `civ`) that wait in a system's printers, by star: {"game": n in
    the game's queues, "kept": [orders kept in the app's queue (vqueue.py), newest first]}. Live 2026-11-24: NIO's five
    autofactories kept 9 for one body (NIO-2), as the rule ordered another every 3 hours while none came out."""
    where = {d.get("device_code"): star_of_(d.get("location")) for d in devices if d.get("device_code") and d.get("location")}
    out: dict[str, dict] = {}
    for d in devices:
        star = where.get(d.get("device_code"))
        for it in d.get("print_queue") or []:
            if (star and isinstance(it, dict) and not it.get("virtual") and it.get("device_type") == "ftl_beacon"
                    and "civ" in (it.get("tags") or [])):
                out.setdefault(star, {"game": 0, "kept": []})["game"] += max(1, int(it.get("quantity") or 1))
    for o in sorted(kept, key=lambda o: -int(o.get("seq") or 0)):
        b = o.get("body") or {}
        star = where.get(o.get("factory"))
        if star and b.get("device_type") == "ftl_beacon" and "civ" in (b.get("tags") or []):
            out.setdefault(star, {"game": 0, "kept": []})["kept"].append(o)
    return out

WAKE_STOPS = 10   # dark relays: systems one trip visits


class OpsRules:
    # --- ward, relay and beacon orders (Map › Prospects, Systems) --------------------------------------------------
    async def order_ward(self, star: str, user: str = "") -> str:
        return await self.order_outpost("ward", star, user)

    async def remove_ward(self, star: str, user: str = "") -> str:
        return await self.remove_outpost("ward", star, user)

    async def _outpost_ctx(self) -> tuple[dict, float]:
        pos = await self.star_lookup("pos_any")   # shared: don't change it
        from .loadouts import DEFAULT_SETTINGS
        reach = float(((await self.loadout_cfg()).get("settings") or {}).get("max_supply_ly") or DEFAULT_SETTINGS["max_supply_ly"])
        return pos, reach

    async def order_outpost(self, kind: str, star: str, user: str = "", rollout: bool = False, target: bool = False,
                            settle: bool = True) -> str:
        """Add a ward / relay / beacon in `star`: activate one there, else send a spare, else print one (ward_orders.py).
        A beacon in a system with local civilizations goes to each civilization body still missing one.
        `rollout`: ordered by the relay rollout, so a print for it is tagged `rollout` and waits behind every other
        print (vqueue.ROLLOUT, owner 2026-11-16). `target`: for a relay target's chain, tagged vqueue.TARGET, just ahead
        of the rollout's prints (Joe 2026-11-19)."""
        from . import ward_orders as wo
        from . import wardhub as wh
        from . import wards
        if kind not in wo.KINDS:
            return f"unknown kind {kind}"
        dtype, label = wo.KINDS[kind], wo.LABELS[kind]
        star = star.upper()
        if kind in wo.RELAY_KINDS and star in await wo.no_lagrange(self.db):
            return f"{star} has no L4/L5 point (no planet): an FTL relay can't switch on there"
        devices = await self.devices()
        orders = await self.db.kv_get(wo.kv_key(kind), {}) or {}
        if kind == "ward":
            cat = await self.db.kv_view("stars", {}) or {}
            if star in wards.foreign(cat, devices):
                return f"{star} is already warded by another player"
            if star in {star_of_(x.get("location")) for x in devices if wh.is_hub(x) and wh.deployed(x)}:
                return f"you have a system hub in {star}: wards and hubs don't go together"
            if star in await self.no_ward_stars(devices):
                return f"{star} has a system hub or a space station: the game won't switch a ward on there"
            w = wh.wards(devices)
            if w["active"] + len([o for s_, o in orders.items() if s_ != star]) >= wh.WARD_CAP:
                return f"{w['active']} wards active and {len(orders)} on order — the game allows {wh.WARD_CAP}"
        here = wo.ward_here(devices, star, dtype)
        civ = wo.civ_places(await self.civ_coverage(), star) if kind == "beacon" else []
        if civ:   # one beacon per civilization body: a loose one in the system goes on to the next body missing one
            missing = wo.civ_missing(devices, civ, dtype)
            if not missing:
                return f"every civilization in {star} has a working {label} ({', '.join(civ)})"
            here = wo.loose_here(devices, star, civ, dtype)
            idle = next((d for d in devices if d.get("device_type") == dtype and d.get("location") in missing
                         and wh.deployed(d)), None)
            if idle and not here:
                here = idle
        elif here and wh.active(here):
            return f"{here['device_code']} already works in {star}"
        busy = self.busy_devices(await self.jobs())
        order = {"at": now_iso(), "by": user}
        if rollout:
            order["rollout"] = True
        if target:
            order["target"] = True
        if here:
            order.update(how="activate", device=here["device_code"])
            msg = f"activating {here['device_code']} in {star} ({label})"
        elif (bound := wo.bound_to(devices, star, dtype)):
            order.update(how="send", device=bound["device_code"])
            msg = f"{label} {bound['device_code']} is already on its way to {star} (the loadout pass carries it)"
        elif (fab := wo.printing_for(devices, star, dtype)):
            order.update(how="print", factory=fab["device_code"])
            msg = f"a {label} for {star} is already in the print queue of {fab['device_code']} (the loadout pass then carries it)"
        else:
            how, msg = await self._outpost_source(kind, star, devices, busy, orders, at=missing[0] if civ else None,
                                                  rollout=rollout, target=target)
            if not how:
                return msg
            order.update(how)
        if civ:
            order["civ"] = missing
            if len(civ) > 1:
                msg += f" · {len(missing)} of {len(civ)} civilizations still need one ({', '.join(missing)})"
        orders[star] = order
        await self.db.kv_set(wo.kv_key(kind), orders)
        await self.log("wards", f"{star}: {msg}" + (f" (by {user})" if user else ""))
        if settle:
            await self.ward_orders_pass()
        return msg

    async def _outpost_source(self, kind: str, star: str, devices: list[dict], busy: set[str],
                              orders: dict, at: str | None = None, rollout: bool = False,
                             target: bool = False) -> tuple[dict | None, str]:
        """Get a ward / relay / beacon on its way to `star`: send a spare, else print one on the nearest autofactory.
        `at`: the exact spot (a civilization's body for a beacon), pinned so the carrier drops it right there and not
        at the relay's drop point, where no vessel is left to move it on.
        Returns the order fields (how, device / factory) and a line, or (None, why not)."""
        from . import loadouts as lo
        from . import vqueue as vqm
        from . import ward_orders as wo
        dtype, label = wo.KINDS[kind], wo.LABELS[kind]
        pos, reach = await self._outpost_ctx()
        from .stock import kept
        spare = wo.spare_ward(devices, star, busy, pos, reach, dtype, kept(await self.fleets(), dtype, devices))
        if spare:
            rem = [t for t in spare.get("tags") or [] if t in (lo.SPARE, lo.STOCK) or t.startswith(("home:", "at:"))]
            await self.create_job("wards", f"{label} {spare['device_code']} → {star}", spare["device_code"],
                                  [lo.tag_step(spare["device_code"], [lo.to_tag(star)] + ([lo.at_tag(at)] if at else []),
                                               rem or None)],
                                  {"devices": [spare["device_code"]]}, force=True)
            busy.add(spare["device_code"])
            return ({"how": "send", "device": spare["device_code"]},
                    f"sending spare {label} {spare['device_code']} to {star} (the loadout pass carries it)")
        ordered: dict[str, int] = {}   # prints ordered so lately their factory's queue may not list them yet
        for k in wo.KINDS:
            for o in ((await self.db.kv_get(wo.kv_key(k), {}) or {}) if k != kind else orders).values():
                if wo.pending_print(o):
                    ordered[o["factory"]] = ordered.get(o["factory"], 0) + 1
        if kind in wo.RELAY_KINDS and await self.relay_prints_paused():
            return None, f"no spare {label} within {reach:g} ly of {star}, and relay prints are paused (Map › Relays)"
        from .shapes import as_amounts, normalize_blueprints, normalize_inventory
        bp = next((b for b in normalize_blueprints(await self.db.kv_get("blueprints", [])) if b.get("device_type") == dtype), {})
        inv = {i.get("location"): i.get("items") or {} for i in normalize_inventory(await self.db.kv_get("inventory", []))}
        # a factory with only print jobs open isn't busy for another print
        jobs = await self.jobs()
        fbusy = {c for c in busy if not wo.print_only(jobs, c)}
        f = wo.factory_near(devices, star, fbusy, pos, reach, ordered, wo.stocked(devices, as_amounts(bp.get("resources")), inv),
                            virtual=getattr(self.api, "vq", None) is not None)
        if not f:
            return None, f"no spare {label} and no autofactory with a free print slot within {reach:g} ly of {star}"
        await self.create_job("wards", f"print a {label} on {f['device_code']} for {star}", f["device_code"],
                              lo.print_steps({"factory": f["device_code"], "factory_star": star_of_(f.get("location")),
                                              "device_type": dtype, "n": 1, "star": star,
                                              "tags": [lo.to_tag(star)] + ([lo.at_tag(at)] if at else [])
                                              + ([vqm.TARGET] if target and kind in wo.RELAY_KINDS
                                                 else [vqm.ROLLOUT] if rollout and kind in wo.RELAY_KINDS else [])}),
                              {"devices": [], "outpost": star}, force=True)
        return ({"how": "print", "factory": f["device_code"], "sourced": now_iso()},
                f"printing a {label} on {f['device_code']} for {star} (the loadout pass then carries it there)")

    async def no_ward_stars(self, devices: list[dict] | None = None) -> set[str]:
        """Systems where no ward can be switched on: a hub there (anyone's) or a space station (wards.no_ward)."""
        from . import megas
        from . import wards
        if devices is None:
            devices = await self.devices()
        return wards.no_ward(await self.db.kv_view("stars", {}) or {}, devices, await megas.stations(self.db),
                             await self.db.kv_get(wards.REFUSED_KV, {}) or {})

    async def learn_ward_refused(self, code: str) -> None:
        """The game refused to switch ward `code` on beside a hub: remember its system (kv ward_refused), so no ward
        automation tries there again."""
        from . import wards
        loc = next((d.get("location") for d in await self.db.kv_get("devices", []) or [] if d.get("device_code") == code), None)
        star = wards.star_of(loc)
        if not star:
            return
        known = await self.db.kv_get(wards.REFUSED_KV, {}) or {}
        if star not in known:
            known[star] = now_iso()
            await self.db.kv_set(wards.REFUSED_KV, known)
            await self.log("wards", f"{star}: the game won't switch a ward on beside a hub or station there; "
                                    "no ward goes there again", "warning")

    async def learn_no_kuiper(self, dest: str) -> None:
        """The game has no Kuiper belt at `dest` (STAR-KUIPER): devices pinned there are pinned to STAR-OORT instead, and
        an information beacon's deploy location follows, its text saying Oort cloud where it said Kuiper belt (Joe
        2026-12-01: XANRANIS-KUIPER refused, the beacon novel's trail hints name systems only)."""
        from . import infobeacons as ib
        from . import loadouts as lo
        dest = dest.upper()
        if not dest.endswith("-KUIPER"):
            return
        new = dest[:-len("KUIPER")] + "OORT"
        old_tag, new_tag = "at:" + dest.lower(), "at:" + new.lower()
        moved = []
        for d in await self.db.kv_get("devices", []) or []:
            tags = d.get("tags") or []
            if old_tag in tags:
                code = d["device_code"]
                ok, _r, _e = await self.send("PATCH", f"/devices/{code}", lo.tag_step(code, [new_tag], [old_tag])["body"],
                                             f"{dest} has no Kuiper belt: {code} pinned to {new}")
                if ok:
                    await self.remember_tags(code, [t for t in tags if t != old_tag] + [new_tag])
                    moved.append(code)
        targets = await self.db.kv_get(ib.TARGETS_KV, {}) or {}
        changed = False
        for code, t in targets.items():
            if str(t.get("dest") or "").upper() == dest:
                t["dest"] = new
                if t.get("text"):
                    t["text"] = ib.kuiper_to_oort(t["text"])
                    t["described"] = False
                for k in ("stuck", "sent", "tries"):
                    t.pop(k, None)
                changed = True
                if code not in moved:
                    moved.append(code)
        if changed:
            await self.db.kv_set(ib.TARGETS_KV, targets)
        await self.log("info_beacons", f"{dest}: the game says there is no Kuiper belt; "
                       + (f"{', '.join(moved)} now go to {new}" if moved else "nothing was pinned there"), "warning")

    async def _retire_ward_order(self, star: str, o: dict, devices: list[dict], busy: set[str]) -> str:
        """A ward order for a system where no ward can work: the order goes, and the ward of ours there (idle, or on its
        way) is marked spare, so a later order elsewhere can send it."""
        from . import loadouts as lo
        from . import ward_orders as wo
        code = o.get("device")
        d = next((x for x in devices if x.get("device_code") == code), None) if code else None
        d = d or wo.ward_here(devices, star) or wo.bound_to(devices, star)
        msg = f"{star}: ward order dropped — a hub or space station there keeps any ward from switching on"
        if d and d["device_code"] not in busy and lo.SPARE not in (d.get("tags") or []):
            tags = d.get("tags") or []
            rem = [t for t in tags if t.startswith(("home:", "at:", "to:"))]
            if await self.create_job("wards", f"ward {d['device_code']} in {star} marked spare (hub or station there)",
                                     d["device_code"], [lo.tag_step(d["device_code"], [lo.SPARE], rem or None)],
                                     {"devices": [d["device_code"]]}, force=True):
                await self.remember_tags(d["device_code"], sorted((set(tags) - set(rem)) | {lo.SPARE}))
                busy.add(d["device_code"])
                msg += f"; {d['device_code']} marked spare"
        await self.log("wards", msg, "warning")
        return msg

    async def ward_tidy_pass(self) -> list[str]:
        """Every 10 minutes: the one ward working in a system isn't spare, other wards working there are switched off
        and made spare (wardhub.ward_tidy)."""
        from . import wardhub as wh
        last = _ts(await self.db.kv_get("ward_tidy_last", None))
        if last and (_now() - last).total_seconds() < 600:
            return []
        await self.db.kv_set("ward_tidy_last", now_iso())
        unspare, off = wh.ward_tidy(await self.devices(), self.busy_devices(await self.jobs()))
        out = []
        for d in unspare:
            ok, _, _ = await self.send("PATCH", f"/devices/{d['device_code']}", {"configuration": {"remove_tags": ["spare"]}},
                                       f"wards: {d['device_code']} works at {d.get('location')}, not spare")
            if ok:
                out.append(f"{d['device_code']} (system ward) warding at {d.get('location')}: no longer tagged spare")
        for d in off:
            ok, _, _ = await self.send("POST", f"/devices/{d['device_code']}", {"command": "deactivate"},
                                       f"wards: {d['device_code']} is a second ward in {wh.star_of(d.get('location'))}")
            if ok:
                await self.send("PATCH", f"/devices/{d['device_code']}", {"configuration": {"add_tags": ["spare"]}},
                                f"wards: {d['device_code']} spare")
                out.append(f"{d['device_code']} (system ward) at {d.get('location')}: a second ward in its system, switched off and spare")
        for line in out:
            await self.log("wards", line)
        return out

    async def _recheck_no_lagrange(self, n: int = 5) -> None:
        """Systems waiting for a fresh scan to say whether they have planets (ward_orders.no_lagrange): ask the game for
        a few each pass (GET /locations): a planet listed takes the system off; otherwise a replicant's scan (a scout's, or a
        relay carrier's) decides."""
        from . import ward_orders as wo
        known = await self.db.kv_get(wo.NO_LP_KV, {}) or {}
        tried = await self.db.kv_get("no_lagrange_tried", {}) or {}
        due = [s_ for s_, v in sorted(known.items()) if (v or {}).get("recheck") and s_ not in tried][:n]
        for s_ in due:
            tried[s_] = now_iso()
            try:
                data = await self.api.request("GET", f"/locations/{s_}", background=True)
            except ApiError:
                continue
            # a planet listed settles it; an empty list from afar might only mean unexplored: a replicant's scan decides
            if isinstance(data, dict) and data.get("planets"):
                await self.db.execute("INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                                      (s_, json.dumps(data), now_iso()))
        if due:
            await self.db.kv_set("no_lagrange_tried", tried)

    async def _unbind_no_lagrange(self, star: str, dtype: str, label: str, devices: list[dict], busy: set[str]) -> str | None:
        """A relay order for a system with no L4/L5 point is dropped: the relays tagged for it are spares again (one
        aboard a carrier rides back with it). None while one of them is still on a job."""
        from . import loadouts as lo
        tag = lo.to_tag(star)
        bound = [d for d in devices if d.get("device_type") == dtype and tag in (d.get("tags") or [])]
        if any(d["device_code"] in busy for d in bound):
            return None
        freed = []
        for d in bound:
            rem = [t for t in d.get("tags") or [] if t == tag or (t.startswith("at:") and lo.star_of(t[3:].upper()) == star)]
            if await self.create_job("wards", f"{label} {d['device_code']} no longer for {star} (no L4/L5 point there)",
                                     d["device_code"], [lo.tag_step(d["device_code"], [lo.SPARE], rem)],
                                     {"devices": [d["device_code"]]}, force=True):
                busy.add(d["device_code"])
                freed.append(d["device_code"])
        msg = f"{star}: {label} order dropped — no L4/L5 point there, so no {label} can switch on" + (
            f"; {', '.join(freed)} spare again" if freed else "")
        await self.log("wards", msg, "warning", notify=True)
        return msg

    async def ward_orders_pass(self) -> list[str]:
        """Ward / relay / beacon orders: one of yours deployed and idle in the ordered system is switched on (a ward
        within the cap and never beside a hub of yours; a relay only at an L4/L5 point — placement takes it there)."""
        from . import traffic as tr
        from . import ward_orders as wo
        from . import wardhub as wh
        from .automations import step
        from .placement import is_lagrange
        out: list[str] = await self.ward_tidy_pass()
        devices = busy = None
        for kind, dtype in wo.KINDS.items():
            label = wo.LABELS[kind]
            orders = await self.db.kv_get(wo.kv_key(kind), {}) or {}
            if not orders:
                continue
            if devices is None:
                devices = await self.devices()
                busy = self.busy_devices(await self.jobs())
            changed = False
            jobs = await self.jobs()
            cov = await self.civ_coverage() if kind == "beacon" else []
            nw = await self.no_ward_stars(devices) if kind == "ward" else set()
            if kind in wo.RELAY_KINDS:
                await self._recheck_no_lagrange()
            nolp = await wo.no_lagrange(self.db) if kind in wo.RELAY_KINDS else set()
            for star, o in list(orders.items()):
                if star in nolp:
                    msg = await self._unbind_no_lagrange(star, dtype, label, devices, busy)
                    if msg:   # else a relay for it is still on a job: next pass
                        orders.pop(star)
                        changed = True
                        out.append(msg)
                    continue
                if star in nw:
                    orders.pop(star)
                    changed = True
                    out.append(await self._retire_ward_order(star, o, devices, busy))
                    continue
                here = wo.ward_here(devices, star, dtype)
                civ = wo.civ_places(cov, star)
                if civ and not wo.expired(o):
                    # local civilizations: each body gets its own beacon, and only one working there counts
                    missing = wo.civ_missing(devices, civ, dtype)
                    if not missing:
                        orders.pop(star)
                        changed = True
                        at = ", ".join(civ)
                        out.append(f"{star}: {label}s up at {at}" if len(civ) > 1 else f"{star}: {label} is up at {at}")
                        await self.log("wards", f"{star}: {label} up at every civilization ({at})")
                        continue
                    if missing != o.get("civ"):
                        o["civ"] = missing
                        changed = True
                    idle = next((d for d in devices if d.get("device_type") == dtype and d.get("location") in missing
                                 and wh.deployed(d) and not wh.active(d)), None)
                    here = wo.loose_here(devices, star, civ, dtype) or idle
                    if here and here is not idle:
                        msg = await self._beacon_to_civ(star, missing, devices, busy, keep=civ)
                        if msg and msg != o.get("note"):
                            o["note"] = msg
                            changed = True
                            out.append(f"{star}: {msg}")
                        continue
                    if (not here and len(missing) < len(civ) and o.get("device") not in busy
                            and not tr.pinned_for(devices, missing)
                            and not wo.bound_to(devices, star, dtype) and not wo.printing_for(devices, star, dtype)
                            and not any(j.get("meta", {}).get("beacon_loc") in civ for j in await self.jobs()
                                        if j["status"] in ("running", "waiting"))):
                        # one body has its beacon, the next needs another: send a spare or print one
                        how, msg = await self._outpost_source(kind, star, devices, busy, orders, at=missing[0])
                        if how:
                            o.update(how, at=now_iso())
                            o.pop("factory" if how["how"] == "send" else "device", None)
                        if msg != o.get("note"):
                            o["note"] = msg
                            changed = True
                            out.append(f"{star}: {msg}")
                        continue
                # a relay counts as up only once it relays: out of reach the game lists one `out_of_range` whether
                # it's on or not (live 2026-11-09: 18 relays refused at Oort clouds were logged "is up" and the
                # rollout then skipped their systems)
                if (here and wh.active(here) and not civ
                        and (kind not in wo.RELAY_KINDS or str(here.get("status") or "").startswith("relaying"))):
                    orders.pop(star)
                    changed = True
                    out.append(f"{star}: {label} {here['device_code']} is up")
                    await self.log("wards", f"{star}: {label} {here['device_code']} is up")
                    continue
                lost_send = not here and wo.lost_send(devices, star, o, jobs, dtype)
                if not here and (lost_send or wo.lost_print(devices, star, o, jobs, dtype)):
                    # the print never got into a queue (a full one, or it failed), or the device sent isn't on its way
                    # any more: send another (one already bound for it first), a spare, or print it again
                    o.pop("factory", None)
                    was = o.get("device")
                    bound = wo.bound_to(devices, star, dtype)
                    if bound and bound["device_code"] != was:
                        how, msg = ({"how": "send", "device": bound["device_code"]},
                                    f"{label} {bound['device_code']} is already on its way to {star}")
                    else:
                        how, msg = await self._outpost_source(kind, star, devices, busy, orders,
                                                              at=(o.get("civ") or [None])[0] if civ else None,
                                                              rollout=bool(o.get("rollout")), target=bool(o.get("target")))
                    if how:
                        o.update(how, at=now_iso())   # its 3 days start now: nothing was ever on its way
                        o.pop("factory" if how["how"] == "send" else "device", None)
                        await self.log("wards", f"{star}: {label} {was} isn't on its way any more — {msg}" if lost_send
                                       else f"{star}: the {label} print never showed up — {msg}", "warning" if lost_send else "info")
                    elif lost_send:
                        o.pop("device", None)
                        o["how"] = "print"   # nothing on its way: waits for a slot like a lost print
                    elif "prints are paused" not in msg:
                        msg = f"waiting for a free print slot ({msg})"
                    if msg != o.get("note"):
                        o["note"] = msg
                        out.append(f"{star}: {msg}")
                    changed = True
                    continue
                if wo.expired(o) and (o.get("how") != "print" or o.get("factory")):
                    orders.pop(star)
                    changed = True
                    from . import metrics
                    await metrics.note(self.db, "expired")
                    await self.log("wards", f"{star}: {label} order dropped — none got there in {wo.EXPIRE_DAYS} days",
                                   "alert", notify=True)
                    continue
                if not here and o.get("how") == "print" and o.get("factory"):
                    swap = await self._ward_print_to_spare(star, o, devices, busy, kind)
                    if swap:
                        changed = True
                        out.append(swap)
                        continue
                if (here and here["device_code"] not in busy
                        and "activate" in (here.get("available_commands") or ["activate"])
                        and (kind != "ward" or wh.wards(devices)["active"] < wh.WARD_CAP)
                        and (kind not in wo.RELAY_KINDS or is_lagrange(here.get("location")))):
                    await self.create_job("wards", f"activate {label} {here['device_code']} in {star}", here["device_code"],
                                          [step(f"activate {label} {here['device_code']}", f"/devices/{here['device_code']}",
                                                {"command": "activate"})], {"devices": [here["device_code"]]}, force=True)
                    busy.add(here["device_code"])
                    out.append(f"{star}: activating {here['device_code']}")
            if changed:
                await self.db.kv_set(wo.kv_key(kind), orders)
        return out

    async def dark_relay_pass(self) -> list[str]:
        """Dark relays (game v4.0.0, live 2026-11-09): a relay of yours deployed out of everyone's reach (`out_of_range`)
        in a system where none of your relays is switched on, e.g. dropped at an Oort cloud where the game refused to
        switch it on. A free logistics vessel hosting a replicant visits them, nearest first (up to WAKE_STOPS systems per
        trip): beside each it stows the relay, flies to an L4/L5 point (_to_entry), deploys it there and switches it on,
        then flies back. One such trip at a time."""
        from . import fleets as fl
        from . import loadouts as lo
        from . import relaynet
        from .automations import STEP_TIMEOUT, step
        from .shapes import normalize_blueprints
        jobs = await self.jobs()
        if any((j.get("meta") or {}).get("wake") for j in jobs if j["status"] in ("running", "waiting")):
            return []
        devices = await self.devices()
        busy = self.busy_devices(jobs)
        lit = lo.relaying_stars(devices)
        dark: dict[str, list[str]] = {}
        for d in devices:
            loc = d.get("location")
            if ((d.get("device_type") or "") in relaynet.RELAY_TYPES and loc and d.get("status") == "out_of_range"
                    and not d.get("stowed_in_device_code") and not d.get("attached_to_device_code")
                    and d.get("device_code") not in busy and lo.star_of(loc) not in lit):
                dark.setdefault(lo.star_of(loc), []).append(d["device_code"])
        if not dark:
            return []
        pos = await relaynet.star_pos(self.db)
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        ltags = {fl.fleet_tag(f["id"]) for f in await self.fleets() if f.get("role") == "logistics" and not f.get("recall_hold")}
        by = {d.get("device_code"): d for d in devices}
        ridden = {d.get("attached_to_device_code") or d.get("stowed_in_device_code")
                  for d in devices if d.get("hosting_replicant")}   # a matrix container riding a carrier brings its replicant

        def boards(c: dict, code: str, free: dict) -> str | None:   # stow or attach, by what the relay and carrier allow
            return fl.take_seat(free, by.get(code) or {"device_code": code})
        cands = [c for c in devices if (c.get("hosting_replicant") or c.get("device_code") in ridden)
                 and lo.can_surge(c) and c.get("location")
                 and set(c.get("tags") or []) & ltags and c["device_code"] not in busy
                 and lo._idle(c) and not c.get("stowed_in_device_code") and not c.get("attached_to_device_code")
                 and any(boards(c, x, fl.seats(c, devices)) for xs in dark.values() for x in xs)]
        if not cands:
            return []
        c = min(cands, key=lambda x: (min(lo._dist(lo.star_of(x.get("location")), s_, pos) for s_ in dark), x["device_code"]))
        carrier, rep, home = c["device_code"], (c.get("hosting_replicant") or {}).get("replicant_code"), c["location"]
        path = f"/replicants/{rep}/travel" if rep else f"/devices/{carrier}"
        body = (lambda to: {"destination": to}) if rep else (lambda to: {"command": "travel", "destination": to})
        # live 2026-11-20: deep space relay stations can't stow ("Cannot stow a deep space relay station"); a heaven
        # vessel was sent to stow three at DALLORAL. Each relay boards the way it can, or waits for another carrier.
        free, mode = fl.seats(c, devices), {}
        for xs in dark.values():
            for x in xs:
                m = boards(c, x, free)
                if m:
                    mode[x] = m
        route, cur, left = [], lo.star_of(home), {s_: [x for x in xs if x in mode] for s_, xs in dark.items()}
        left = {s_: xs for s_, xs in left.items() if xs}
        while left and len(route) < WAKE_STOPS:
            nxt = min(left, key=lambda x: (lo._dist(cur, x, pos), x))
            route.append((nxt, left.pop(nxt)))
            cur = nxt
        steps: list[dict] = []

        def trip(to: str, why: str, **extra) -> dict:
            st = step(f"{carrier} → {to} ({why})", path, body(to), wait=["travel.arrived"], match={"destination": to},
                      critical=True)
            st["wait_device"] = carrier
            st.update(extra)
            return st
        for star, codes in route:
            steps.append(trip(star, f"dark relay{'s' if len(codes) > 1 else ''} {', '.join(codes)}"))
            for code in codes:   # known only by its star: once there, the carrier goes to its own spot
                st = step(f"{carrier} → {code} in {star}", path, body(star))
                w = step(f"wait for {carrier} at {code}", "", None, method="WAIT", wait=["travel.arrived"],
                         match={"destination": star}, timeout=STEP_TIMEOUT)
                st["meet"] = w["meet"] = code
                w["wait_device"], w["seq0_from"] = carrier, len(steps)
                steps += [st, w, fl.board_step(carrier, code, mode[code])]
            steps.append(trip(star, "to an L4/L5 point: relays switch on only there", to_entry=star))
            for code in codes:
                if mode[code] == "attach":
                    st = step(f"{carrier}: detach {code} in {star}", f"/devices/{carrier}",
                              {"command": "detach", "device": code}, critical=True)
                else:
                    st = step(f"deploy {code} in {star}", f"/devices/{code}", {"command": "deploy"},
                              wait=["device.deployed"], timeout=lo.SHORT_TIMEOUT, critical=True)
                    st["wait_device"] = code
                steps += [st, lo.activate_step(code, critical=True)]
        steps.append(trip(home, "back"))
        title = f"wake dark relays: {carrier} → {' → '.join(s for s, _ in route)}"
        if await self.create_job("wards", title, carrier, steps,
                                 {"devices": [x for _, cs in route for x in cs], "wake": True}):
            await self.log("wards", f"{title} (each moved to an L4/L5 point and switched on)")
            return [title]
        return []

    async def season_rescan_pass(self) -> list[str]:
        """After a season reset (Season 4, live 2026-11-10: every system unexplored again, the entry points gone, belts
        regenerated with one primary site) our scans are stale. A system with a replicant of yours in it is rescanned
        right away (up to 3 a pass); fleet homes with none get a scout trip by a free logistics vessel hosting a
        replicant, nearest first (up to WAKE_STOPS a trip, one trip at a time), scanning each on arrival. A scan
        explores the system again: arrivals land at its entry point, and the belt and its sites are known."""
        from . import loadouts as lo
        from . import relaynet
        from . import season
        from .automations import step
        from .shapes import normalize_blueprints
        reset = await season.reset_at(self.db)
        if not reset:
            return []
        rec = await self.db.kv_get(season.RESET_KV, {}) or {}
        out: list[str] = []
        if not rec.get("cleared"):   # once per reset: last season's contracts and survey marks go
            for k in season.RESET_CLEARS:
                await self.db.kv_set(k, {})
            await self.db.kv_set(season.RESET_KV, {**rec, "cleared": now_iso()})
            await self.log("season", "new season: last season's contracts (approvals, supply, choices) and body survey "
                                     "marks are cleared; salvage, life and contracts found before the reset no longer "
                                     "count, and the auto survey surveys the bodies again", notify=True)
            out.append("cleared last season's contracts and surveys")
        rec = await self.db.kv_get(season.RESET_KV, {}) or {}
        if not rec.get("tags_cleared"):   # once per reset: system tags of scans from before it go (Joe 2026-11-10)
            n = 0
            for r in await self.db.fetchall("SELECT star, data, updated_at FROM systems"):
                if not season.stale(r["updated_at"], reset):
                    continue
                try:
                    data = json.loads(r["data"] or "{}")
                except (TypeError, ValueError):
                    continue
                if isinstance(data, dict) and data.get("system_tags"):
                    data["system_tags"] = []
                    await self.db.execute("UPDATE systems SET data=? WHERE star=?", (json.dumps(data), r["star"]))
                    n += 1
            await self.db.kv_set(season.RESET_KV, {**rec, "tags_cleared": now_iso()})
            if n:
                await self.log("season", f"new season: system tags wiped in {n} system(s) scanned before the reset "
                                         "(a rescan tags them again)", notify=True)
                out.append(f"wiped system tags in {n} systems")
        rec = await self.db.kv_get(season.RESET_KV, {}) or {}
        if not rec.get("belts_cleared"):   # once per reset: belt viability starts over (Joe 2026-11-10: belts regenerated)
            for k in season.RESET_BELT_CLEARS:
                await self.db.kv_set(k, {})
            await self.db.kv_set(season.RESET_KV, {**rec, "belts_cleared": now_iso()})
            await self.log("season", "new season: belt viability, worked-out marks and no-site, salvage-gone and nothing-to-mine marks cleared (belts regenerated)",
                           notify=True)
            out.append("cleared belt viability")
        rows = await self.db.fetchall("SELECT star, updated_at FROM systems")
        fresh = {r["star"] for r in rows if not season.stale(r["updated_at"], reset)}
        fleets = await self.fleets()
        homes = {f["home"] for f in fleets if f.get("home") and f.get("station")}
        devices = await self.devices()
        reps = await self.db.kv_get("replicants", {}) or {}
        # a replicant there now whose host can scan: scan it. A replicant in a matrix container or a hub can't (live
        # 2026-11-10: "Device does not have system scan capability" for the survey fleets' containers every pass, and
        # those three systems took the whole 3-a-pass budget), so its system counts as nobody there.
        by = {d.get("device_code"): d for d in devices}
        hosts = {(d.get("hosting_replicant") or {}).get("replicant_code"): d for d in devices if d.get("hosting_replicant")}
        here: dict[str, str] = {}
        for code, r in reps.items():
            host = by.get(r.get("hosted_device_code")) or hosts.get(code)
            if host is not None and not can_scan(host):
                continue
            for s_ in relaynet.replicant_stars({code: r}, devices):
                here.setdefault(s_, code)
        # hub systems first (Joe 2026-11-10): the printing hubs feed everything else
        hubs = {lo.star_of(d.get("location")) for d in devices if d.get("device_type") == "system_hub" and d.get("location")}
        for star in sorted((s_ for s_ in here if s_ not in fresh), key=lambda x: (x not in hubs, x))[:3]:
            ok, resp, err = await self.send("POST", f"/replicants/{here[star]}/scan", {}, f"auto: rescan {star} (new season)")
            if ok and isinstance(resp, dict) and resp.get("planets") is not None:
                await self.db.execute("INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                                      (star, json.dumps(resp), now_iso()))
                await self.note_entry_point(star, resp.get("entry_point"))
                fresh.add(star)
                out.append(f"rescanned {star}")
        if out:
            await self.log("season", f"new season: {', '.join(out)}")
        # fleet homes with nobody there: one scout trip at a time
        todo = sorted(h for h in homes if h not in fresh and h not in here)
        jobs = await self.jobs()
        if not todo or any((j.get("meta") or {}).get("rescan") for j in jobs if j["status"] in ("running", "waiting")):
            return out
        busy = self.busy_devices(jobs)
        pos = await relaynet.star_pos(self.db)
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        ltags = {fl_tag for f in fleets if f.get("role") == "logistics" and not f.get("recall_hold")
                 for fl_tag in [f"fleet:{f['id']}"]}
        cands = [c for c in devices if (c.get("hosting_replicant") or {}).get("replicant_code") and lo.can_surge(c)
                 and can_scan(c) and c.get("location") and set(c.get("tags") or []) & ltags and c["device_code"] not in busy
                 and lo._idle(c) and not c.get("stowed_in_device_code") and not c.get("attached_to_device_code")]
        # only fleet homes within the sector range of the carrier, there and back by the straight line (owner 2026-11-19:
        # Delta Logistics' 6AA05D44 was sent from ARADRAXIS through the one-way Delta gate to CENIX, ~10 days from home)
        from .fleets import beyond_reach
        from .logistics import SECTOR_RANGE_LY
        from .engine_base import KV_SECTOR_FAR
        far = await self.db.kv_get(KV_SECTOR_FAR, {}) or {}

        def near(c: dict) -> list[str]:
            s = lo.star_of(c.get("location"))
            return [h for h in todo if not beyond_reach(s, h, pos, SECTOR_RANGE_LY) and f"{s}>{h}" not in far
                    and lo._dist(s, h, pos) < 1e9]
        cands = [(c, near(c)) for c in cands]
        cands = [x for x in cands if x[1]]
        if not cands:
            return out
        c, reach = min(cands, key=lambda x: (min(lo._dist(lo.star_of(x[0].get("location")), h, pos) for h in x[1]),
                                               x[0]["device_code"]))
        carrier, rep, home = c["device_code"], c["hosting_replicant"]["replicant_code"], c["location"]
        route, cur, left = [], lo.star_of(home), set(reach)
        while left and len(route) < WAKE_STOPS:
            nxt = min(left, key=lambda x: (x not in hubs, lo._dist(cur, x, pos), x))
            if lo._dist(cur, nxt, pos) >= 1e9:
                break   # no position known
            left.discard(nxt)
            route.append(nxt)
            cur = nxt
        if not route:
            return out
        steps: list[dict] = []
        for star in route:
            st = step(f"{carrier} → {star} (rescan for the new season)", f"/replicants/{rep}/travel", {"destination": star},
                      wait=["travel.arrived"], match={"destination": star}, critical=True)
            st["wait_device"] = carrier
            sc = step(f"scan {star} by {rep}", f"/replicants/{rep}/scan", {})
            sc["scan_star"] = star
            steps += [st, sc]
        st = step(f"{carrier} → {home} (back)", f"/replicants/{rep}/travel", {"destination": home},
                  wait=["travel.arrived"], match={"destination": home}, critical=True)
        st["wait_device"] = carrier
        steps.append(st)
        title = f"new season rescan: {carrier} → {' → '.join(route)}"
        if await self.create_job("scan_on_arrival", title, carrier, steps, {"devices": [], "rescan": True}):
            await self.log("season", f"{title} (fleet homes unexplored since the season reset)")
            out.append(title)
        return out

    async def life_rescan_pending(self, whole: bool = False) -> dict[str, list[str]]:
        """{star: [planets to survey again]} of the running life rescan (liferescan.py), {} when none runs. The
        qualifying planets are worked out again only when a system scan is stored; the survey marks every call.
        `whole`: the whole region, whatever the phase (picking the trial)."""
        from . import liferescan as lr
        from . import season
        from . import traffic
        st = lr.state(await self.db.kv_get(lr.KV, None))
        if not whole and not lr.active(st):
            return {}
        gen = getattr(self.db, "gen", {}).get("systems")
        memo = getattr(self, "_rescan_memo", None)
        key = (gen, st["region"], st["filter"])
        if gen is None or not memo or memo[0] != key:
            scans = await self.system_scans()
            by = await self.star_lookup("by")
            region_of = {k: (v or {}).get("region") for k, v in by.items()}
            memo = (key, await off_loop(lr.candidates, scans, region_of, st["region"], st["filter"]))
            self._rescan_memo = memo
        known = {b["designation"] for b in await traffic.life_bodies(self.db, await season.reset_at(self.db))
                 if lr.species_match(b.get("species"), st["species"])}
        only = set(st.get("trial") or []) if st["phase"] == "trial" and not whole else None
        return lr.pending(memo[1], await self.db.kv_get("surveyed", {}) or {}, known, st["before"], only)

    async def life_found(self, st: dict, bodies: set[str] | None = None) -> list[str]:
        """Planets newly found with the species since the life rescan started (life_bodies rows past its seq0)."""
        from . import liferescan as lr
        from . import season
        from . import traffic
        await traffic.life_bodies(self.db, await season.reset_at(self.db))   # brings the table up to date
        rows = await self.db.fetchall("SELECT designation, species FROM life_bodies WHERE seq > ?", (int(st.get("seq0") or 0),))
        return sorted(r["designation"] for r in rows if lr.species_match(r["species"], st["species"])
                      and (bodies is None or r["designation"] in bodies))

    async def life_rescan_pass(self) -> list[str]:
        """Runs the life rescan (liferescan.py): picks the trial, judges it once its planets are rescanned (a new find
        opens the whole region, none stops it), and ends the run when nothing is left."""
        from . import liferescan as lr
        import math
        st = lr.state(await self.db.kv_get(lr.KV, None))
        url = "/rescan"
        if st["filter"] != lr.FILTER and st["phase"] != "run":
            # a campaign under an older filter (1.628.0: habitable-zone rocky planets only) starts over with a trial
            st = lr.restart(st)
            await self.db.kv_set(lr.KV, st)
            await self.log("survey", "life rescan widened to every planet of the region (moons left out): a new trial "
                                     f"starts ({url})", notify=True)
        if st.get("paused") or st["phase"] in ("done", "stopped"):
            return []
        if st["phase"] == "new":
            pend = await self.life_rescan_pending(whole=True)
            if not pend:
                return []
            xyz = await self.star_lookup("xyz")
            by = await self.star_lookup("by")
            homes = [xyz[f["home"]] for f in await self.fleets() if f.get("role") == "explore" and f.get("home")
                     and xyz.get(f["home"]) and lr._norm((by.get(f["home"]) or {}).get("region")) == lr._norm(st["region"])]
            if not homes:
                return []   # no survey fleet based in the region yet: nobody to do it

            def dist(s: str):
                p = xyz.get(s)
                return min(math.dist(p, h) for h in homes) if p else None
            trial = lr.pick_trial(pend, dist)
            row = await self.db.fetchone("SELECT MAX(seq) AS m FROM events")
            st.update(phase="trial", trial=trial, trial_bodies=sorted(b for s_ in trial for b in pend[s_]),
                      started=now_iso(), seq0=int(row["m"] or 0) if row else 0,
                      total=sum(len(v) for v in pend.values()))
            await self.db.kv_set(lr.KV, st)
            await self.log("survey", f"life rescan ({st['why']}): {st['total']} planet(s) in "
                                     f"{len(pend)} {st['region'].title()} system(s) were surveyed before the release. "
                                     f"Trial first: the survey fleets rescan {len(st['trial_bodies'])} planet(s) in "
                                     f"{', '.join(trial)} ({url})", notify=True)
            return [f"life rescan trial: {', '.join(trial)}"]
        pend = await self.life_rescan_pending()
        if st["phase"] == "trial":
            if pend:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(st["started"])).total_seconds() / 3600
                if age > lr.STUCK_HOURS and not st.get("stuck_told"):
                    st["stuck_told"] = now_iso()
                    await self.db.kv_set(lr.KV, st)
                    await self.log("survey", f"life rescan trial: {sum(len(v) for v in pend.values())} planet(s) in "
                                             f"{', '.join(sorted(pend))} still not rescanned after {lr.STUCK_HOURS} h: "
                                             "check the survey fleets' logs (the game may refuse to scan a planet "
                                             f"twice) ({url})", "warning", notify=True)
                return []
            found = await self.life_found(st, set(st.get("trial_bodies") or []))
            st["trial_found"], st["judged"] = found, now_iso()
            if found:
                st["phase"] = "run"
                await self.db.kv_set(lr.KV, st)
                await self.log("survey", f"life rescan trial found {st['species'].title()} on {', '.join(found)}: the "
                                         f"survey fleets now rescan the rest of {st['region'].title()} ({url})", notify=True)
                return ["life rescan: trial confirmed"]
            st["phase"] = "stopped"
            await self.db.kv_set(lr.KV, st)
            await self.log("survey", f"life rescan trial: {len(st.get('trial_bodies') or [])} planet(s) rescanned, no new "
                                     f"{st['species'].title()} found, so the rescan stopped. Run it for the whole region "
                                     f"anyway on {url}", "warning", notify=True)
            return ["life rescan: trial found nothing"]
        if not pend:   # the run: nothing left
            st["phase"], st["finished"] = "done", now_iso()
            st["found"] = await self.life_found(st)
            await self.db.kv_set(lr.KV, st)
            await self.log("survey", f"life rescan of {st['region'].title()} finished: {len(st['found'])} new "
                                     f"{st['species'].title()} world(s) found ({url})", notify=True)
            return ["life rescan finished"]
        return []

    async def relay_prints_paused(self) -> bool:
        from . import relayroll as rr
        return bool(rr.state(await self.db.kv_get(rr.KV, {}))["paused"])

    async def pause_relay_prints(self, user: str = "") -> list[str]:
        """Relay rollout paused (owner 2026-10-25): every relay print not started yet goes. Print jobs still on their way
        are canceled, relay prints waiting in an autofactory's queue for a system (to: tag) are dequeued, and relay
        orders waiting on a print are dropped (the rollout lets go of them without skipping, so a resume orders them
        again). Orders sending a spare or switching one on stay. While paused, _outpost_source prints no relay.
        The caller holds self.lock."""
        from . import relayroll as rr
        from . import ward_orders as wo
        from .automations import step
        dtypes = {wo.KINDS[k] for k in wo.RELAY_KINDS}   # relays and long-range stations
        label = "relay"
        out: list[str] = []
        for j in await self.jobs():
            if (j["status"] in ("running", "waiting") and (j.get("meta") or {}).get("outpost")
                    and str(j.get("title") or "").startswith(tuple(f"print a {wo.LABELS[k]} " for k in wo.RELAY_KINDS))):
                j["status"], j["finished_at"] = "cancelled", now_iso()
                await self._update(j)
                out.append(f"canceled: {j['title']}")
        for f in await self.devices():
            idx = [i for i, q in enumerate(f.get("print_queue") or []) if isinstance(q, dict)
                   and q.get("device_type") in dtypes and any(str(t).startswith("to:") for t in q.get("tags") or [])]
            if not idx:
                continue
            code = f["device_code"]
            await self.create_job("wards", f"{code}: drop {len(idx)} queued {label} print(s) (relay rollout paused)", code,
                                  [step(f"{code}: drop queued {label} #{i + 1}", f"/devices/{code}",
                                        {"command": "dequeue_print", "index": i}) for i in sorted(idx, reverse=True)],
                                  {"devices": [code]}, force=True)
            out.append(f"{code}: dropping {len(idx)} queued {label} print(s)")
        gone: list[str] = []
        for k in wo.RELAY_KINDS:
            orders = await self.db.kv_get(wo.kv_key(k), {}) or {}
            drop = [s for s, o in orders.items() if o.get("how") == "print"]
            for s in drop:
                orders.pop(s)
            if drop:
                await self.db.kv_set(wo.kv_key(k), orders)
                out.append(f"{len(drop)} {wo.LABELS[k]} order(s) waiting on a print dropped")
            gone += drop
        st = rr.state(await self.db.kv_get(rr.KV, {}))
        for s in gone:
            st["ordered"].pop(s, None)
        st.update(on=False, paused=True)
        await self.db.kv_set(rr.KV, st)
        await self.log("wards", "relay rollout paused, relay prints stopped" + (f" (by {user})" if user else "")
                       + (": " + "; ".join(out) if out else ": nothing was printing"), notify=True)
        return out

    async def relay_rollout_pass(self) -> list[str]:
        """Relay rollout (relayroll.py): keep as many relay orders open as the logistics vessels with a replicant have
        free hold slots (relayroll.capacity), nearest the seed systems first; a finished order counts as done, a
        dropped one is skipped until retried."""
        from . import relaynet
        from . import relayroll as rr
        from . import ward_orders as wo
        from .shapes import normalize_blueprints
        st = rr.state(await self.db.kv_get(rr.KV, {}))
        if not st["on"] and not st["ordered"]:
            return []
        devices = await self.devices()
        pos = await relaynet.star_pos(self.db)   # shared and read-only: copying the catalog each tick was most of this pass
        grid = relaynet.star_grid(pos)   # built here on the loop, so the queue's thread only reads it
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        ns = relaynet.nodes(devices, pos, bps)
        have = set(ns)
        hops = relaynet.hops(bps)

        async def open_orders() -> tuple[dict, dict]:
            return ({**(await self.db.kv_get(wo.kv_key("station"), {}) or {}), **(await self.db.kv_get(wo.kv_key("relay"), {}) or {})},
                    await self.db.kv_get(wo.kv_key("station"), {}) or {})
        orders, stations = await open_orders()
        out: list[str] = []
        for star in list(st["ordered"]):   # orders the rollout made that are over: up, or dropped
            if star in orders:
                continue
            st["ordered"].pop(star)
            if star in have:
                st["done"] += 1
            else:
                st["skipped"][star] = "the order was dropped: nothing got there in time"
                out.append(f"{star}: skipped (the relay order was dropped)")
        from . import fleets as fl
        from .loadouts import _free
        ltags = {fl.fleet_tag(f["id"]) for f in await self.fleets() if f.get("role") == "logistics" and not f.get("recall_hold")}
        cap = rr.capacity(devices, ltags, lambda d: _free(d, bps, {}))
        st["capacity"] = cap
        placed = 0
        while st["on"] and len(st["ordered"]) < max(1, cap) and placed < rr.BATCH:
            ranges = {**{x: n["range"] for x, n in ns.items()}, **{x: hops["long_hop"] for x in stations}}
            # a pure search over every catalog star (~1 s CPU live, 2026-10-31): in a thread the loop keeps its turn
            nxt = await asyncio.to_thread(
                rr.queue, list(st["seeds"]), pos, set(have), set(orders) | set(st["ordered"]), set(st["skipped"]),
                float(st["radius"]), bool(st["chained"]), limit=1, radii=dict(st["radii"] or {}), ranges=ranges,
                hop=hops["hop"], long_hop=hops["long_hop"] if st["long"] else 0.0, grid=grid)
            if not nxt:
                if not st["ordered"]:
                    st["on"] = False
                    await self.log("wards", f"relay rollout finished: {st['done']} relays up, {len(st['skipped'])} systems "
                                   "skipped", notify=True)
                break
            star, kind = nxt[0]["star"], nxt[0]["kind"]
            msg = await self.order_outpost(kind, star, st["by"] or "relay rollout", rollout=True, settle=False)
            placed += 1
            orders, stations = await open_orders()
            if star in orders:
                st["ordered"][star] = orders[star].get("at")
                st["streak"] = 0
                out.append(f"{star}: {msg}")
                continue
            st["skipped"][star] = msg
            out.append(f"{star}: skipped ({msg})")
            st["streak"] = st.get("streak", 0) + 1
            if st["streak"] >= rr.MAX_STREAK:   # nothing works anywhere (no spare, no factory): stop rather than skip all
                st["on"] = False
                await self.log("wards", f"relay rollout paused: the last {st['streak']} systems couldn't get a relay "
                               f"(last: {msg})", "error", notify=True)
            if len(out) >= rr.MAX_STREAK:
                break
        await self.db.kv_set(rr.KV, st)
        return out

    async def relay_target_pass(self, only: str | None = None) -> list[str]:
        """Relay targets (relayroll.TARGETS_KV): each target system gets a relay order for every system on the chain that
        links it to a hub's relay network (relaynet.chain_to_hub, systems on order counted as up, so targets share
        chains). A target whose system is in a hub network is linked; one that breaks later is planned again."""
        from . import relaynet
        from . import relayroll as rr
        from . import ward_orders as wo
        from .shapes import normalize_blueprints
        targets = await self.db.kv_get(rr.TARGETS_KV, {}) or {}
        if not targets:
            return []
        devices = await self.devices()
        pos = await relaynet.star_pos(self.db)   # shared and read-only
        relaynet.star_grid(pos)   # built here on the loop, so the thread only reads it
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        net = relaynet.networks(devices, pos, bps)
        long = bool(rr.state(await self.db.kv_get(rr.KV, {}))["long"])
        out: list[str] = []
        for star in sorted(targets):
            if only and star != only:
                continue
            t = dict(targets[star])
            relays = await self.db.kv_get(wo.kv_key("relay"), {}) or {}
            stations = await self.db.kv_get(wo.kv_key("station"), {}) or {}
            planned = {**{s: net["hop"] for s in relays}, **{s: net["long_hop"] for s in stations}}
            avoid = await wo.no_lagrange(self.db)
            planned = {s_: r_ for s_, r_ in planned.items() if s_ not in avoid}
            cap = relaynet.target_cap(t)
            res = await asyncio.to_thread(relaynet.chain_to_hub, net, pos, star, planned, long, cap, avoid)
            t["checked"] = now_iso()
            if res is None:
                near = relaynet.nearest_hub_node(net, pos, star)
                why = (f"{star} has no L4/L5 point for a relay" if star in avoid and star not in net["nodes"] else
                       f"no chain of {cap} relays or fewer links it to a hub's network"
                       + (f"; the nearest system in one is {near[0]}, {near[1]} ly away (about "
                          f"{-(-near[1] // float(net.get('hop') or relaynet.RELAY_LY)):.0f} relays)" if near else ""))
                t.update(status="no_route", chain=[], long=[], via=[], waiting=[], why=why,
                         near=list(near) if near else None)
                if (targets[star].get("status") or "") != "no_route":
                    await self.log("wards", f"relay target {star}: {why}" + ("" if long else " (long-range stations are off)"),
                                   "alert", notify=True)
            elif res["linked"]:
                if targets[star].get("status") != "linked":
                    t["linked_at"] = now_iso()
                    await self.log("wards", f"relay target {star} is linked to a hub's relay network: commands reach it "
                                   "with no replicant there", notify=True)
                t.update(status="linked", waiting=[], failed={}, why="", near=None)
            else:
                failed = {}
                for s in res["stars"]:
                    kind = "station" if s in res["long"] else "relay"
                    if s in (stations if kind == "station" else relays):
                        await self._target_order(kind, s)   # one order per system: a rollout one moves up a tier
                        continue
                    msg = await self.order_outpost(kind, s, t.get("by") or "relay target", target=True, settle=False)
                    have = await self.db.kv_get(wo.kv_key(kind), {}) or {}
                    if s in have:
                        out.append(f"{star}: {s}: {msg}")
                    else:
                        failed[s] = msg
                # the whole chain still to go: on the next pass its systems are on order and count as up in the search
                t.update(why="", near=None)
                t.update(status="building", chain=res["path"], long=res["path_long"], via=res["via"], hub=res.get("hub"),
                         waiting=res["path"], failed=failed)
            targets = await self.db.kv_get(rr.TARGETS_KV, {}) or {}
            if star in targets:   # removed meanwhile: leave it out
                targets[star] = t
                await self.db.kv_set(rr.TARGETS_KV, targets)
        return out

    async def _target_order(self, kind: str, star: str) -> None:
        """A relay target's chain uses a system the rollout (or a hand order) already has on order: mark the order a
        target's, and its prints still waiting in the app's queue go just ahead of the rollout's (vqueue.TARGET)."""
        from . import loadouts as lo
        from . import vqueue as vqm
        from . import ward_orders as wo
        orders = await self.db.kv_get(wo.kv_key(kind), {}) or {}
        o = orders.get(star)
        if not o or o.get("target"):
            return
        o["target"] = True
        await self.db.kv_set(wo.kv_key(kind), orders)
        vq = await self.db.kv_get(vqm.KV, {}) or {}
        moved = 0
        for x in vq.get("orders") or []:
            b = x.get("body") or {}
            tags = list(b.get("tags") or [])
            if (b.get("device_type") == wo.KINDS[kind] and lo.to_tag(star) in tags and "component" not in tags
                    and vqm.TARGET not in tags and float(x.get("prio") or 0) > 4.5):
                b["tags"] = [t_ for t_ in tags if t_ != vqm.ROLLOUT] + [vqm.TARGET]
                x["prio"] = 4.5
                moved += 1
        if moved:
            await self.db.kv_set(vqm.KV, vq)

    async def station_swap_pass(self) -> list[str]:
        """A long-range station a plain relay could stand in for (relaynet.swappable_stations) gets a relay ordered in
        its system; once that relay works there, the station is switched off and marked spare (remove_outpost), one per
        pass, so the next check sees the network without it."""
        from . import relaynet
        from . import ward_orders as wo
        from .shapes import normalize_blueprints
        devices = await self.devices()
        if not any(d.get("device_type") == relaynet.STATION for d in devices):
            return []
        pos = await relaynet.star_pos(self.db)   # shared and read-only
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        relays = await self.db.kv_get(wo.kv_key("relay"), {}) or {}
        busy = self.busy_devices(await self.jobs())
        out: list[str] = []
        for star in relaynet.swappable_stations(devices, pos, bps):
            here = [d for d in devices if star_of_(d.get("location")) == star]
            if any(d["device_code"] in busy for d in here if d.get("device_type") == relaynet.STATION):
                continue
            if any(d.get("device_type") == "ftl_relay" and relaynet.reach(d, bps) is not None for d in here):
                msg = await self.remove_outpost("station", star, "station swap")
                await self.log("wards", f"{star}: a relay links it now, so the long-range station goes spare ({msg})")
                out.append(f"{star}: {msg}")
                break   # one at a time: two stations may each be redundant only while the other works
            if star not in relays:
                msg = await self.order_outpost("relay", star, "station swap", settle=False)
                out.append(f"{star}: a relay would do the long-range station's job: {msg}")
        return out

    async def _beacon_to_civ(self, star: str, civ: list[str], devices: list[dict], busy: set[str],
                             keep: list[str] | None = None) -> str | None:
        """A requested beacon has reached a system with a local civilization: a vessel there carries a beacon of yours
        to the first civilization body in `civ` and deploys it (traffic.placement: deploy / carry / fetch); beacons at
        `keep` (every civilization body) stay. Never prints another."""
        from . import traffic as tr
        from .loadouts import pinned_at as pin_at
        jobs = await self.jobs()
        if any(j.get("meta", {}).get("beacon_loc") in civ for j in jobs if j["status"] in ("running", "waiting")):
            return None
        # a failed try waits 30 min before the next one (live 2026-10-23: the same failing stow every 90 s)
        fails = [j for j in jobs if j["rule"] == "wards" and j["status"] == "failed"
                 and j.get("meta", {}).get("beacon_loc") == civ[0] and _ts(j.get("created_at"))
                 and (_now() - _ts(j["created_at"])).total_seconds() < 1800]
        if (pin := tr.pinned_for(devices, civ)):
            return f"beacon {pin['device_code']} is pinned to {pin_at(pin)}: a carrier of the loadout pass brings it"
        if fails:
            err = next((x.get("error") for x in max(fails, key=lambda j: j["created_at"])["steps"] if x.get("status") == "failed"), None)
            return f"beacon to the civilization at {civ[0]}: last try failed ({err or 'see Jobs'}), retrying in 30 min"
        p = tr.placement(civ[0], devices, await self.db.kv_get("replicants", {}) or {},
                         await self.db.kv_get("stowed_map", {}) or {}, busy, use_replicant_vessel=True,
                         keep=set(keep or civ))
        if p["kind"] == "wait" and not p.get("vessels"):
            return await self._pin_beacon(p, civ[0], devices, busy, "wards")
        if p["kind"] not in ("deploy", "carry", "fetch"):
            return f"beacon there, waiting to move it to the civilization at {civ[0]}: {p['text']}"
        devs = [x for x in (p.get("vessel"), p.get("beacon")) if x]
        job = await self.create_job("wards", f"beacon to the civilization at {civ[0]}: {p['text']}",
                                    p.get("vessel") or p.get("beacon"), tr.placement_steps(p, civ[0]),
                                    {"devices": devs, "beacon_loc": civ[0]}, force=True)
        if job:
            busy.update(devs)
        return f"moving a beacon to the civilization at {civ[0]}: {p['text']}"

    async def _pin_beacon(self, p: dict, loc: str, devices: list[dict], busy: set[str], rule: str,
                          manual: bool = False) -> str:
        """A beacon elsewhere in the system can go to the civilization's body at `loc`, but no vessel is in the system
        (live 2026-10-23: beacons dropped at relays' L4 points in a dozen civilization systems, the carrier long gone):
        pin it there (`at:`) so the loadout pass sends a carrier that picks it up and drops it at the body."""
        from . import loadouts as lo
        code = p["beacon"]
        d = next((x for x in devices if x.get("device_code") == code), {})
        if lo.pinned_at(d) == loc:
            return f"beacon {code} at {p.get('beacon_at')} is pinned to {loc}: the loadout pass sends a carrier for it"
        rem = [t for t in d.get("tags") or [] if t in (lo.SPARE, "civ") or t.startswith(("home:", "at:"))]
        job = await self.create_job(rule, f"pin beacon {code} to {loc} (no vessel in the system to move it)", code,
                                    [lo.tag_step(code, [lo.at_tag(loc)], rem or None)], {"devices": [code]}, force=manual)
        if job:
            busy.add(code)
            await self.remember_tags(code, sorted((set(d.get("tags") or []) - set(rem)) | {lo.at_tag(loc)}))
        return (f"no vessel in the system: beacon {code} at {p.get('beacon_at')} pinned to {loc}, the loadout pass "
                "sends a carrier for it" + ("" if job else " (dry run)"))

    async def _ward_print_to_spare(self, star: str, o: dict, devices: list[dict], busy: set[str],
                                   kind: str = "ward") -> str | None:
        """A print still waiting in its factory's queue gives way to a spare of the same kind in reach: dequeue the
        print, send the spare. Updates the order in place."""
        from . import loadouts as lo
        from . import ward_orders as wo
        from .automations import step
        dtype, label = wo.KINDS[kind], wo.LABELS[kind]
        f = next((d for d in devices if d.get("device_code") == o["factory"]), None)
        idx = wo.queued_at(f, star, dtype) if f and f["device_code"] not in busy else None
        if idx is None:
            return None
        pos, reach = await self._outpost_ctx()
        from .stock import kept
        stock = kept(await self.fleets(), dtype, devices)
        spare = wo.spare_ward(devices, star, busy, pos, reach, dtype, stock)
        if not spare or spare["device_code"] in stock:   # a hub's own stock would only be printed again there
            return None
        rem = [t for t in spare.get("tags") or [] if t in (lo.SPARE, lo.STOCK) or t.startswith(("home:", "at:"))]
        await self.create_job("wards", f"{label} {spare['device_code']} → {star} (instead of the print on {f['device_code']})",
                              spare["device_code"],
                              [step(f"{f['device_code']}: drop the queued {label} for {star}", f"/devices/{f['device_code']}",
                                    {"command": "dequeue_print", "index": idx}),
                               lo.tag_step(spare["device_code"], [lo.to_tag(star)], rem or None)],
                              {"devices": [spare["device_code"], f["device_code"]]}, force=True)
        busy.update({spare["device_code"], f["device_code"]})
        o.update(how="send", device=spare["device_code"], factory=None)
        await self.log("wards", f"{star}: spare {label} {spare['device_code']} goes instead of the print queued on {f['device_code']}")
        return f"{star}: sending spare {spare['device_code']} instead of printing"

    async def remove_outpost(self, kind: str, star: str, user: str = "") -> str:
        """Remove your ward / relay / beacon from `star`: cancel its order (and a print not started yet) and deactivate
        yours there and mark it spare (owner 2026-10-22), so a later add elsewhere can send it."""
        from . import loadouts as lo
        from . import ward_orders as wo
        from . import wardhub as wh
        from .automations import step
        if kind not in wo.KINDS:
            return f"unknown kind {kind}"
        dtype, label = wo.KINDS[kind], wo.LABELS[kind]
        star = star.upper()
        orders = await self.db.kv_get(wo.kv_key(kind), {}) or {}
        order = orders.pop(star, None)
        if order is not None:
            await self.db.kv_set(wo.kv_key(kind), orders)
        devices = await self.devices()
        dropped = ""
        f = next((d for d in devices if d.get("device_code") == (order or {}).get("factory")), None)
        idx = wo.queued_at(f, star, dtype) if f and (order or {}).get("how") == "print" else None
        if idx is not None:   # a print not started yet goes too
            await self.create_job("wards", f"{f['device_code']}: drop the queued {label} for {star}", f["device_code"],
                                  [step(f"{f['device_code']}: drop the queued {label} for {star}", f"/devices/{f['device_code']}",
                                        {"command": "dequeue_print", "index": idx})], {"devices": [f["device_code"]]}, force=True)
            dropped = f", queued print on {f['device_code']} dropped"
        here = wo.ward_here(devices, star, dtype)
        if not here or not wh.active(here):
            return f"no active {label} of yours in {star}" + (f" (order canceled{dropped})" if order is not None else "")
        code = here["device_code"]
        tags = here.get("tags") or []
        rem = [t for t in tags if t.startswith(("home:", "at:", "to:"))]
        off = [] if dtype == "ftl_beacon" else [step(f"deactivate {label} {code}", f"/devices/{code}", {"command": "deactivate"})]
        job = await self.create_job("wards", f"{'deactivate' if off else 'retire'} {label} {code} in {star} and mark it spare", code,
                                    off + [lo.tag_step(code, [lo.SPARE], rem or None)], {"devices": [code]}, force=True)
        if job:
            await self.remember_tags(code, sorted((set(tags) - set(rem)) | {lo.SPARE}))
        await self.log("wards", f"{star}: {label} {code} {'deactivated and ' if off else ''}marked spare" + (f" (by {user})" if user else ""))
        return f"{'deactivating' if off else 'retiring'} {code} in {star} and marking it spare (the loadout pass may send it where one is needed)"

    # --- civilization beacons -------------------------------------------------------------------------------------
    async def civ_coverage(self) -> list[dict]:
        from . import gameevents as ge
        from . import traffic as tr
        events = await ge.load(self.db)
        systems, bodies = await tr.life_sources(self.db)
        return tr.coverage(events, await self.devices(), systems, bodies)

    async def life_ready(self) -> bool:
        """True once the life tables (scanned life bodies, stored system scans) have been read since the start.

        Until then one background task reads them and the passes that need them (contracts, civilization beacons, the
        contracts part of dispatch) sit out, while every other pass runs. After a restart the disk is cold: on
        2026-12-21 the first tick after the 1.619.0 deploy held everything 15+ minutes behind one read of the
        life_bodies table. A pass waits for the task at most LIFE_WAIT seconds, so a warm start (and the tests) never
        skips; a half-read table is never used."""
        if getattr(self, "_life_ok", False):
            return True
        t = getattr(self, "_life_warm", None)
        if t is not None and t.done():
            err = None if t.cancelled() else t.exception()
            if t.cancelled() or err:
                log.warning("reading the life tables failed (%s): trying again", err or "canceled")
                t = None
        if t is None:
            from . import traffic as tr
            t = self._life_warm = asyncio.get_running_loop().create_task(tr.life_sources(self.db), name="life-tables")
            self._bg_tasks.add(t)
            t.add_done_callback(self._bg_tasks.discard)
        await asyncio.wait({t}, timeout=LIFE_WAIT)
        if t.done() and not t.cancelled() and not t.exception():
            self._life_ok = True
            return True
        if not getattr(self, "_life_said", False):
            self._life_said = True
            self.log("engine", "the life tables are still loading after the restart: contracts and civilization beacons wait for them", "info")
        return False

    async def civ_beacon_pass(self, only_loc: str | None = None, manual: bool = False) -> list[str]:
        """Put a beacon at every event location (discovered or completed) that has none. One line per location."""
        from . import traffic as tr
        s = await self.settings()
        cfg = s["rules"].get("civ_beacons") or {}
        if not manual and not cfg.get("enabled"):
            return []
        if not manual:
            last = _ts(await self.db.kv_get("civ_beacons_at", None))
            if not only_loc and last and (_now() - last).total_seconds() < 600:
                return []
            if not await self.life_ready():
                return []
            if not only_loc:
                await self.db.kv_set("civ_beacons_at", now_iso())
        jobs = await self.jobs()
        busy = self.busy_devices(jobs)
        pending = {j.get("meta", {}).get("beacon_loc") for j in jobs if j["status"] in ("running", "waiting")}
        wanted = await self.db.kv_get("beacon_wanted", {}) or {}
        wanted = {k: v for k, v in wanted.items() if _ts(v) and (_now() - _ts(v)).total_seconds() < 1800}
        orders = await self.db.kv_get("beacon_orders", {}) or {}
        orders = {k: v for k, v in orders.items() if _ts(v) and (_now() - _ts(v)).total_seconds() < 3 * 3600}
        devices = await self.devices()
        reps = await self.db.kv_get("replicants", {}) or {}
        stowed = await self.db.kv_get("stowed_map", {}) or {}
        from .shapes import normalize_blueprints
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        rows = await self.civ_coverage()
        keep = {r["location"] for r in rows}
        from . import fleets as fl
        logistics = {d["device_code"] for f in await self.fleets() if f.get("role") == "logistics" for d in fl.members(f, devices)}
        # civilizations with no event yet, in systems the relay network covers (option quiet_in_range)
        in_range = await self.commandable(devices, networked=True) if cfg.get("quiet_in_range", True) else set()
        vq = getattr(self.api, "vq", None)
        queued = civ_prints(devices, await vq.orders() if vq is not None else [])
        claimed: dict[str, int] = {}

        def waiting(star: str) -> bool:
            q = queued.get(star) or {}
            return q.get("game", 0) + len(q.get("kept") or []) > claimed.get(star, 0)

        # systems your relay network commands: one with no device of yours to place a beacon gets a beacon order
        covered = in_range if cfg.get("quiet_in_range", True) else await self.commandable(devices, networked=True)
        from . import ward_orders as wo
        beacon_orders = dict(await self.db.kv_get(wo.kv_key("beacon"), {}) or {})
        sent = 0
        lines = []
        for row in rows:
            loc = row["location"]
            if only_loc and loc != only_loc:
                continue
            quiet = (not row["beacon"] and row["star"] in in_range
                     and (row.get("life") or {}).get("life_stage") in tr.CIV_STAGES)
            if not row["needs_beacon"] and not quiet and not (manual and only_loc and not row["beacon"]):
                continue
            if loc in pending or loc in wanted:
                lines.append(f"{loc}: a beacon is already on its way")
                continue
            if (pin := tr.pinned_for(devices, {loc})):
                lines.append(f"{loc}: beacon {pin['device_code']} ({pin.get('location')}) is pinned there, "
                             "a carrier of the loadout pass brings it")
                continue
            p = await off_loop(tr.placement, loc, devices, reps, stowed, set(busy), use_replicant_vessel=manual,
                               logistics=logistics, keep=keep, bps=bps, vessel_print=manual)   # looks over every device
            if p["kind"] == "factory" and (loc in orders or waiting(row["star"])):
                claimed[row["star"]] = claimed.get(row["star"], 0) + 1
                orders.setdefault(loc, now_iso())   # a print already waits in that system: no second one
                lines.append(f"{loc}: a beacon is being printed for it — a vessel picks it up once it's out"
                             + ("" if p.get("has_vessel") else f" (needs a vessel with a hold in {row['star']})"))
                continue
            if p["kind"] == "wait" and not p.get("vessels"):
                lines.append(f"{loc}: " + await self._pin_beacon(p, loc, devices, busy, "civ_beacons", manual))
                continue
            if p["kind"] == "none" and row["star"] in covered and (manual or cfg.get("print_beacons", True)):
                # nothing of yours in the system to place one, but your relays reach it: a beacon order brings a spare
                # from elsewhere (or prints one) and the loadout pass carries it to the body (Joe 2026-12-29)
                if row["star"] in beacon_orders:
                    lines.append(f"{loc}: a beacon is on order for {row['star']} (the loadout pass carries it)")
                    continue
                if sent < CIV_BEACON_ORDERS:
                    sent += 1
                    beacon_orders[row["star"]] = True
                    lines.append(f"{loc}: " + await self.order_outpost("beacon", row["star"], "civ beacons", settle=False))
                    continue
            if p["kind"] in ("none", "wait") or (p["kind"] == "factory" and not (manual or cfg.get("print_beacons", True))):
                lines.append(f"{loc}: {p['text']}")
                continue
            devs = [x for x in (p.get("vessel"), p.get("beacon")) if x]
            job = await self.create_job("civ_beacons", f"beacon at {loc}: {p['text']}", p.get("vessel") or p.get("beacon") or p.get("factory"),
                                        tr.placement_steps(p, loc), {"devices": devs, "beacon_loc": loc if p["kind"] != "factory" else None},
                                        force=manual)
            if job:
                busy.update(devs)
                if p["kind"] == "print":
                    wanted[loc] = now_iso()
                if p["kind"] == "factory":
                    orders[loc] = now_iso()
                    claimed[row["star"]] = claimed.get(row["star"], 0) + 1
                    queued.setdefault(row["star"], {"game": 0, "kept": []})["game"] += 1
            lines.append(f"{loc}: {p['text']}" + ("" if job else " (dry run)"))
        if not only_loc and vq is not None:
            lines += await self.drop_extra_civ_prints(vq, queued, claimed)
        await self.db.kv_set("beacon_wanted", wanted)
        await self.db.kv_set("beacon_orders", orders)
        if not only_loc and (manual or cfg.get("spare_redundant", True)):
            lines += await self.spare_redundant_beacons(rows, manual)
        return lines

    async def drop_extra_civ_prints(self, vq: Any, queued: dict[str, dict], claimed: dict[str, int]) -> list[str]:
        """Beacon prints kept in the app's queue for a system beyond the bodies there still waiting for one (`claimed`
        this pass) are dropped, the newest first: each would come out as a spare beacon."""
        from . import vqueue as vqm
        extra = {}
        for star, q in queued.items():
            n = q.get("game", 0) + len(q.get("kept") or []) - claimed.get(star, 0)
            if n > 0 and q.get("kept"):
                extra[star] = {id(o) for o in q["kept"][:n]}
        if not extra:
            return []
        gone = set().union(*extra.values())
        async with vq.lock:
            st = await vq.state()
            seqs = {(o.get("factory"), o.get("seq")) for q in queued.values() for o in q.get("kept") or [] if id(o) in gone}
            before = len(st["orders"])
            st["orders"] = [o for o in st["orders"] if (o.get("factory"), o.get("seq")) not in seqs]
            if len(st["orders"]) != before:
                await self.db.kv_set(vqm.KV, st)
        lines = []
        for star in sorted(extra):
            line = f"{star}: dropped {len(extra[star])} beacon print(s) kept in the app's queue that no body there needs"
            lines.append(line)
            await self.log("print queue", line)
        return lines

    async def spare_redundant_beacons(self, rows: list[dict] | None = None, manual: bool = False) -> list[str]:
        """Tag beacons a system doesn't need as spare (the loadouts pass then gathers them at the spare depot)."""
        from . import traffic as tr
        from .loadouts import tag_step
        rows = rows if rows is not None else await self.civ_coverage()
        devices = await self.devices()
        by = {d.get("device_code"): d for d in devices}
        lines = []
        busy = self.busy_devices(await self.jobs())
        for sp in tr.stale_pins(devices, busy):
            d = by.get(sp["code"]) or {}
            pins = [t for t in d.get("tags") or [] if t.startswith("at:")]
            job = await self.create_job("civ_beacons", f"beacon {sp['code']} ({sp['location']}): drop its pin to {sp['pin']}",
                                        sp["code"], [tag_step(sp["code"], None, pins)], {"devices": [sp["code"]]}, force=manual)
            if job:
                busy.add(sp["code"])
                await self.remember_tags(sp["code"], sorted(set(d.get("tags") or []) - set(pins)))
            lines.append(f"{sp['code']} at {sp['location']}: pin to {sp['pin']} dropped, that body has a beacon already"
                         + ("" if job else " (dry run)"))
        red = tr.redundant_beacons(devices, rows, busy)
        if len(red) > REDUNDANT_PER_PASS:   # 163 at once on 2026-11-01: a few dozen jobs per pass, the rest next time
            lines.append(f"{len(red)} redundant beacons: {REDUNDANT_PER_PASS} now, the rest on the next passes")
            red = red[:REDUNDANT_PER_PASS]
        for r in red:   # tag only: a beacon has no off switch ("Nothing to deactivate", live 2026-11-01)
            d = by.get(r["code"]) or {}
            homes = [t for t in d.get("tags") or [] if t.startswith(("home:", "at:"))]
            what = "marked spare"
            job = await self.create_job("civ_beacons", f"beacon {r['code']} ({r['location']}) is redundant: spare", r["code"],
                                        [tag_step(r["code"], ["spare"], homes or None)], {"devices": [r["code"]]}, force=manual)
            if job:
                await self.remember_tags(r["code"], sorted((set(d.get("tags") or []) - set(homes)) | {"spare"}))
            lines.append(f"{r['code']} at {r['location']} {what} — {r['why']}" + ("" if job else " (dry run)"))
        return lines

    async def civ_on_event(self, ev: dict) -> None:
        name = ev.get("event") or ""
        p = ev.get("payload") or {}
        if name in ("event.discovered", "event.completed") and (p.get("location") or ev.get("location")):
            try:
                for line in await self.civ_beacon_pass(only_loc=p.get("location") or ev.get("location")):
                    await self.log("civ_beacons", line)
            except Exception as e:  # noqa: BLE001
                log.exception("civ beacons failed")
                await self.log("civ_beacons", f"failed: {e}", "alert")
        if name == "print.completed" and "beacon" in str(p.get("device_type") or "") and p.get("new_device_code"):
            wanted = await self.db.kv_get("beacon_wanted", {}) or {}
            loc = ev.get("location")
            if not loc:
                printer = next((d for d in await self.devices() if d.get("device_code") == ev.get("device_code")), None)
                reps = await self.db.kv_get("replicants", {}) or {}
                rep = next((r for r in reps.values() if r.get("hosted_device_code") == ev.get("device_code")), None)
                loc = (printer or {}).get("location") or (rep or {}).get("location")
            if loc in wanted:
                new = p["new_device_code"]
                wanted.pop(loc, None)
                await self.db.kv_set("beacon_wanted", wanted)
                from .automations import step
                await self.create_job("civ_beacons", f"deploy new beacon {new} at {loc}", new,
                                      [step(f"deploy beacon {new} at {loc}", f"/devices/{new}", {"command": "deploy"})],
                                      {"devices": [new], "beacon_loc": loc})

    async def sync_traffic(self) -> dict:
        from . import traffic as tr
        s = await self.settings()
        cfg = s["rules"].get("visitor_alerts") or {}
        out = await tr.sync(self.db, self.api, self.hub, cfg if cfg.get("enabled") else None)
        for a in out["alerts"]:
            await self.log("visitor_alerts", a)
        from . import others
        state = await self.db.kv_get("traffic", {}) or {}
        mine = tr.my_codes(await self.db.kv_get("account", {}) or {}, await self.db.kv_get("replicants", {}) or {},
                           await self.db.kv_get("devices", []) or [])
        out["others"] = await others.on_traffic_poll(self.db, self.api, state.get("entries") or [], mine)
        if self.hub and (out["new"] or out["others"]["scanned"] or out["others"]["removed"]):
            self.hub.publish("state", "traffic")    # the Galaxy map redraws its arrows / other players
        return out

    async def info_beacon_pass(self) -> list[str]:
        """Information beacons given a deploy location (Info beacons page, Joe 2026-11-25): logistics carries them there
        (to:/at: tags); once one is on the ground at the spot, deploy it, then start broadcasting if asked. Each step
        is sent again after RESEND_MIN while the device list still offers it, up to MAX_TRIES, then reported once."""
        from . import infobeacons as ib
        targets = await self.db.kv_get(ib.TARGETS_KV, {}) or {}
        prints = await self.db.kv_get(ib.PRINTS_KV, {}) or {}
        if not (targets or prints) or (await self.settings()).get("dry_run"):
            return []
        devices = await self.devices()
        out, changed = (await self.info_beacon_prints(prints, targets, devices)) if prints else ([], False)
        by = {d.get("device_code"): d for d in devices}
        now = _now()
        for code, t in list(targets.items()):
            if t.get("stuck"):
                if not (str(t["stuck"]).startswith("deploy ") and not t.get("retried_deploy")):
                    continue
                # stuck on deploy before 1.573.5 knew the "already deployed" answer: once more, to learn it
                t.pop("stuck")
                (t.get("tries") or {}).pop("deploy", None)
                (t.get("sent") or {}).pop("deploy", None)
                t["retried_deploy"] = changed = True
            step = ib.target_step(by.get(code), t)
            if step in ("gone", "done"):
                targets.pop(code)
                changed = True
                text = (f"information beacon {code} is no longer in the device list: deploy location {t.get('dest')} dropped"
                        if step == "gone" else f"information beacon {code} is in place at {t.get('dest')}"
                        + (" and broadcasting" if t.get("activate") else ""))
                await self.log("info_beacons", text)
                out.append(text)
                continue
            if step == "wait":
                continue
            last = _ts((t.get("sent") or {}).get(step))
            if last and (now - last).total_seconds() < ib.RESEND_MIN * 60:
                continue
            tries = (t.get("tries") or {}).get(step, 0)
            if tries >= ib.MAX_TRIES:
                t["stuck"] = f"{step} sent {tries} times without effect"
                changed = True
                await self.log("info_beacons", f"information beacon {code} at {t.get('dest')}: {t['stuck']}; "
                               "set its deploy location again on the Info beacons page to retry", "alert", notify=True)
                continue
            if step == "describe":
                body = ib.settings_body(t["text"])
                n = ib.request_bytes(body)
                big = ib.too_big(n, await ib.sizes(self.db))
                if big:
                    t["stuck"] = big
                    changed = True
                    await self.log("info_beacons", f"information beacon {code} at {t.get('dest')}: {big}", "alert", notify=True)
                    continue
                ok, _resp, err = await self.send("PATCH", f"/devices/{code}", body,
                                                 f"info beacons: description of {code} at {t.get('dest')}")
                await ib.learn_size(self.db, n, bool(ok), 413 if "too large" in str(err or "").lower() else None)
                t["described"] = bool(ok)
            else:
                ok, _resp, err = await self.send("POST", f"/devices/{code}", {"command": step},
                                                 f"info beacons: {step} {code} at {t.get('dest')}")
            t.setdefault("sent", {})[step] = now_iso()
            t.setdefault("tries", {})[step] = tries + 1
            changed = True
            if step == "deploy" and not ok and ib.ALREADY_DEPLOYED in str(err or "").lower():
                t["deployed"] = True   # the text and the broadcast come next
                text = f"information beacon {code} at {t.get('dest')} is already deployed"
                await self.log("info_beacons", text)
                out.append(text)
                continue
            text = f"information beacon {code}: {step} at {t.get('dest')}" + ("" if ok else f" refused: {err}")
            await self.log("info_beacons", text, "info" if ok else "warning")
            out.append(text)
        if changed:
            await self.db.kv_set(ib.TARGETS_KV, targets)
        return out

    async def info_beacon_prints(self, prints: dict, targets: dict, devices: list[dict]) -> tuple[list[str], bool]:
        """Bulk-import entries no free beacon covered (Joe 2026-11-28): print one on the autofactory nearest the
        destination within the sector range (one whose stockpile covers it first), tagged to:/at: so logistics carries
        it, plus ibp:<id>; once the printed beacon is in the device list it takes the entry's deploy location and text.
        A print neither queued nor printed after PRINT_LOST_H is ordered again, up to PRINT_TRIES. Changes `targets`
        in place (the caller saves it); saves the prints."""
        from . import infobeacons as ib
        from . import loadouts as lo
        from . import ward_orders as wo
        from .shapes import as_amounts, normalize_blueprints, normalize_inventory
        out, moved, changed, now = [], False, False, _now()
        vq = getattr(self.api, "vq", None)
        vq_orders = (await vq.orders()) if vq is not None else []
        jobs = None
        ctx = None
        for pid, p in list(prints.items()):
            if p.get("stuck"):
                continue
            d = ib.printed(devices, pid)
            if d:
                code = d["device_code"]
                targets[code] = {"dest": p["dest"], "activate": p.get("activate", True), "text": p["text"],
                                 "title": p.get("title") or "", "set_at": ib.now()}
                prints.pop(pid)
                moved = changed = True
                text = f"information beacon {code} printed for {p['dest']} ({p.get('title') or 'bulk import'}): logistics carries it"
                await self.log("info_beacons", text)
                out.append(text)
                continue
            if jobs is None:
                jobs = await self.jobs()
            if any(j.get("status") in ("running", "waiting") and (j.get("meta") or {}).get("ib_print") == pid for j in jobs):
                continue
            if p.get("factory") and (ib.queued(devices, vq_orders, pid)
                                     or (now - (_ts(p.get("sourced")) or now)).total_seconds() < ib.PRINT_LOST_H * 3600):
                continue
            if int(p.get("tries") or 0) >= ib.PRINT_TRIES:
                p["stuck"] = f"ordered {p['tries']} times and never printed"
                changed = True
                await self.log("info_beacons", f"information beacon print for {p['dest']}: {p['stuck']}; import the file "
                               "again after clearing it on the Info beacons page", "alert", notify=True)
                continue
            if ctx is None:
                pos, reach = await self._outpost_ctx()
                bp = next((b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))
                           if b.get("device_type") == ib.TYPE), None)
                inv = {i.get("location"): i.get("items") or {} for i in normalize_inventory(await self.db.kv_get("inventory", []))}
                busy = {c for c in self.busy_devices(jobs) if not wo.print_only(jobs, c)}
                ordered: dict[str, int] = {}
                ctx = (pos, reach, bp, inv, busy, ordered)
            pos, reach, bp, inv, busy, ordered = ctx
            star = p["dest"].split("-")[0]
            if bp is None:
                why = "no information beacon blueprint (decommission one at an autofactory to learn it)"
            else:
                f = wo.factory_near(devices, star, busy, pos, reach, ordered,
                                    wo.stocked(devices, as_amounts(bp.get("resources")), inv), virtual=vq is not None,
                                    near_first=True)
                why = "" if f else f"no autofactory with a free print slot within the sector range of {star}"
            if why:
                if p.get("why") != why:
                    p["why"] = why
                    changed = True
                    await self.log("info_beacons", f"information beacon print for {p['dest']} waits: {why}", "warning")
                continue
            fc = f["device_code"]
            await self.create_job("info_beacons", f"print an information beacon on {fc} for {p['dest']}", fc,
                                  lo.print_steps({"factory": fc, "factory_star": wo.star_of(f.get("location")),
                                                  "device_type": ib.TYPE, "n": 1, "star": star,
                                                  "tags": ib.print_tags(pid, p["dest"])}),
                                  {"devices": [], "ib_print": pid}, force=True)
            ordered[fc] = ordered.get(fc, 0) + 1
            p.update(factory=fc, sourced=now_iso(), tries=int(p.get("tries") or 0) + 1)
            p.pop("why", None)
            changed = True
            text = f"information beacon for {p['dest']}: printing on {fc} at {f.get('location')}"
            await self.log("info_beacons", text)
            out.append(text)
        if changed:
            await self.db.kv_set(ib.PRINTS_KV, prints)
        return out, moved

    # --- asteroid defense -----------------------------------------------------------------------------------------
    async def diverted_pct(self) -> float:
        """The asteroid defense rule's "diverted enough" impact likelihood (%)."""
        from .evacuate import DIVERTED_PCT
        try:
            return float(((await self.settings())["rules"].get("asteroid_defence") or {}).get("diverted_pct", DIVERTED_PCT))
        except (TypeError, ValueError):
            return DIVERTED_PCT

    async def objects_interval(self, base: int = 900) -> int:
        """Seconds to the next read of the incoming objects: the rule's recheck interval while propulsors push one
        (its likelihood is watched for "diverted enough"), else POLL_OBJECTS."""
        objs = await self.db.kv_get("objects", {}) or {}
        pushing = any(not o.get("closed") and int(float(o.get("active_propulsors") or 0)) > 0 for o in objs.values())
        if not pushing:
            return base
        try:
            m = int(((await self.settings())["rules"].get("asteroid_defence") or {}).get("recheck_minutes") or 5)
        except (TypeError, ValueError):
            m = 5
        return max(60, min(base, m * 60))

    OBJECTS_MEMO_S = 300   # a rebuild at least this often; sooner when an impact time or overdue window ends

    async def defence_objects(self, fresh: bool = False) -> dict[str, dict]:
        """Tracked objects, after picking up detections and closures from the event log: a shared, read-only view
        (2.2.3), rebuilt when the saved objects, launches, kept events or monitor reports change, or after
        OBJECTS_MEMO_S. It was rebuilt from the 2.4 MB saved value and every kept event at each of its 9 callers.
        `fresh`: a plain copy to change (sync_objects)."""
        import time as _time
        from .frozen import VIEWS, freeze, thaw
        db = self.db

        async def key() -> tuple:
            n = len(await db.kept_rows("defence", self._DEFENCE_WHERE))
            tf = await db.fetchone("SELECT MAX(seq) AS m FROM event_latest WHERE event = 'terraform.status'")
            return (db._ver.get("objects", 0), db._ver.get("launched_rocks", 0), db.gen["kept"], n, (tf or {}).get("m"))
        k = await key()
        memo = getattr(self, "_objects_memo", None)
        if memo and memo[0] == k and _time.time() < memo[2]:
            view = memo[1]
        else:
            view = freeze(await self._build_defence_objects())
            if await key() == k:   # nothing written meanwhile
                self._objects_memo = (k, view, self._objects_valid_until(view))
        return thaw(view) if fresh or not VIEWS.get() else view

    def _objects_valid_until(self, objs: dict) -> float:
        """When the tracked objects next change by the clock alone: the next impact time or end of the overdue
        window (a rock turns overdue, then concluded), at most OBJECTS_MEMO_S from now."""
        import time as _time
        from . import defence as dfn
        now = _time.time()
        until = now + self.OBJECTS_MEMO_S
        for o in objs.values():
            eta = _ts(o.get("impact_eta"))
            if eta:
                for t in (eta.timestamp(), eta.timestamp() + dfn.OVERDUE_H * 3600):
                    if t > now:
                        until = min(until, t + 0.5)
        return until

    _DEFENCE_WHERE = ("event='system.object_detected' "
                      "OR (event >= 'diversion.' AND event < 'diversion/') OR event IN ('system.object_diverted', "
                      "'system.object_impacted', 'system.impact_warning', 'system.object_off_target')")

    async def _build_defence_objects(self) -> dict[str, dict]:
        import json as _json
        from . import defence as dfn
        objs = await self.db.kv_get("objects", {}) or {}
        # kept kinds, read once and then only new ones (db.kept_rows): every call re-read them all (8 callers)
        rows = await self.db.kept_rows("defence", self._DEFENCE_WHERE)
        for r in rows:
            p = _json.loads(r["payload"] or "{}")
            # v3.5.0 events carry no designation: the envelope's location is the object (docs catalogue)
            des = p.get("object_designation") or p.get("designation") or r["location"]
            if not des:
                continue
            if r["event"] == "system.object_detected":
                old = objs.get(des)
                if old is None or (old.get("closed") and _after(r["created_at"], old.get("closed_at"))):
                    # designations are reused (live 2026-10-22: FALQUORYX-OBJ-2 impacted on 10-13, a new one came 10-21)
                    objs[des] = {**dfn.from_detected(p, des), "detected_at": r["created_at"]}
            elif r["event"] == "system.impact_warning":
                # {destination, impact_eta, device_codes}: one hour out, to accounts with devices at risk — it may be the
                # first we hear of it (no hub or beacon in the system saw it detected). Filed under the asteroid's own
                # location designation; where the warned devices are is kept as `also_at` (evacuated as well)
                obj = dfn.warning_object(p, r["location"], objs)
                at = r["location"] if r["location"] and r["location"] != obj else None
                dest_star = (p.get("destination") or "").split("-")[0]
                if obj and at and dest_star and at.split("-")[0] != dest_star:
                    at = None   # a location in another system than the strike (live 2026-11-28: ISOLITHOR-1-L4)
                if not obj:   # not known yet: under the warned location until a scan names it (sync_objects)
                    obj = r["location"]
                if at and at in objs and obj != at and objs[at].get("source") == "impact_warning":
                    objs.pop(at)   # filed under the warned location before it was resolved
                des = obj
                o = objs.setdefault(des, {"designation": des, "status": "active", "source": "impact_warning", "history": [],
                                          "detected_at": r["created_at"]})
                if at and at != des:
                    o["also_at"] = sorted(set(o.get("also_at") or []) | {at})
                if not dfn.is_object(des):
                    o["unresolved"] = True
                o["warned_devices"] = p.get("device_codes") or o.get("warned_devices") or []
                if o.get("source") == "impact_warning" or not o.get("impact_eta"):   # a read rock keeps its own
                    o["impact_eta"] = p.get("impact_eta") or o.get("impact_eta")
                o["impact_target"] = o.get("impact_target") or p.get("destination")
                o["destination"] = p.get("destination") or o.get("destination")
                o["warned_at"] = r["created_at"]
            elif r["event"] == "system.object_off_target":   # v3.6.0: it will miss; minable until flung out at the ETA
                if des in objs and not objs[des].get("closed"):
                    objs[des]["status"] = dfn.OFF_TARGET
            elif r["event"] in dfn.CLOSED_EVENTS:
                if des not in objs:   # matched by its target when the location isn't the object's
                    des = next((k for k, o in objs.items() if not o.get("closed") and p.get("impact_target")
                                and o.get("impact_target") == p.get("impact_target")), des)
                if des in objs and not _after(_born(objs[des]), r["created_at"]):   # older: a former rock
                    objs[des]["closed"] = dfn.closed_as(r["event"], p)
                    objs[des].setdefault("closed_at", r["created_at"])
        for o in objs.values():   # closed by a former rock's event before 1.209.0 (FALQUORYX-OBJ-2, 2026-10-22)
            if o.get("closed") in ("diverted", "impacted") and _after(_born(o), o.get("closed_at")):
                o.pop("closed")
                o.pop("closed_at", None)
        if not await self.db.kv_get("launched_rocks_backfill"):   # 1.439.2: hand launches from other forms weren't kept
            from .rockchase import remember_launch
            for r in await self.db.fetchall("SELECT at, user, response FROM actions WHERE status=200 AND body LIKE ? ORDER BY id",
                                            ('%"command": "detonate"%',)):
                try:
                    await remember_launch(self.db, json.loads(r["response"] or "null"), r["user"] or "you", r["at"])
                except ValueError:
                    pass
            await self.db.kv_set("launched_rocks_backfill", True)
        mine = await self.db.kv_get("launched_rocks", {}) or {}   # rocks you launched (Terraforming): not a threat
        for k, r in mine.items():   # 1.439.5: a launch with no hub in its system is never detected: track it from the answer
            eta = _ts(r.get("impact_eta"))
            old = objs.get(k)
            if dfn.is_object(k) and eta and (_now() - eta).total_seconds() < dfn.OVERDUE_H * 3600 \
                    and (old is None or (old.get("closed") and _after(r.get("at"), old.get("closed_at")))):
                objs[k] = {"designation": k, "impact_target": r.get("destination"), "impact_eta": r.get("impact_eta"),
                           "size_class": r.get("mass_class"), "composition": r.get("composition"), "status": "active",
                           "source": "launched", "history": [], "detected_at": r.get("at")}
        # 1.454.0: a terraform monitor's report lists the asteroids heading for its world (live 2026-11-17: ADHARA-OBJ-3,
        # large, due 10:28 UTC at ADHARA-2 where Terraformer 1 worked) though no hub or beacon in the system saw it
        # detected. Tracked from the report, with the world as a place it strikes, so the evacuation doesn't wait for
        # the game's one-hour warning.
        rows = await self.db.fetchall(
            "SELECT e.location, e.payload, e.created_at FROM event_latest l JOIN events e ON e.seq = l.seq "
            "WHERE l.event = 'terraform.status' AND COALESCE(e.category, '') != 'simulation'")   # each monitor's newest
        for r in rows:
            try:
                p = _json.loads(r["payload"] or "{}") or {}
            except ValueError:
                continue
            body = p.get("body") or r["location"]
            for a in p.get("asteroids") or []:
                k = str((a or {}).get("designation") or "").upper()
                eta = _ts(a.get("impact_eta"))
                if not (body and dfn.is_object(k) and eta) or str(body).upper().startswith("VIRT") \
                        or (_now() - eta).total_seconds() > 0:
                    continue
                old = objs.get(k)
                if old is None or (old.get("closed") and _after(r["created_at"], old.get("closed_at"))):
                    objs[k] = {"designation": k, "impact_target": body, "impact_eta": a.get("impact_eta"),
                               "size_class": a.get("mass_class"), "composition": a.get("composition"), "status": "active",
                               "source": "terraform_monitor", "history": [], "detected_at": r["created_at"]}
                    old = objs[k]
                if old.get("closed"):
                    continue
                old["impact_target"] = old.get("impact_target") or body
                old["impact_eta"] = old.get("impact_eta") or a.get("impact_eta")
                if body != k:
                    old["also_at"] = sorted(set(old.get("also_at") or []) | {body})
        for k, o in objs.items():
            if k in mine:
                o["launched_by_you"] = True
                o.setdefault("impact_target", mine[k].get("destination"))
                o.setdefault("impact_eta", mine[k].get("impact_eta"))
        for k, o in objs.items():   # saved before 1.99 without a designation (v3.5.0 detections): its location is its name
            if not o.get("designation"):
                o["designation"] = k
            dest = str(o.get("destination") or "")
            if dfn.is_object(k) and dest and dest.split("-")[0] != k.split("-")[0]:
                # a warning about another system matched before 1.571.3 (FALQUORYX-OBJ-3 "destination SARKARUS-1")
                for f in ("destination", "also_at", "warned_devices", "warned_at"):
                    o.pop(f, None)
        # owner, 2026-10-15: an event is over once its impact time has passed. Live 2026-11-08: SOLARES-OBJ-6 (ETA
        # 11-07 20:46 UTC, still 5 AU out at its last read) struck 18.5 h late and destroyed 46 devices that went there
        # after the app had closed it. Now a rock past its ETA is "overdue": still read, nothing goes there, and whatever
        # is there leaves, until the game says impacted/diverted or the location is gone (404), or OVERDUE_H passes.
        for des, o in objs.items():
            if o.get("closed") == dfn.CONCLUDED:
                o.pop("closed")
                o.pop("closed_at", None)
            eta = _ts(o.get("impact_eta"))
            o.pop("overdue", None)
            if o.get("closed") or not eta or eta > _now():
                continue
            if dfn.is_object(des) and not o.get("launched_by_you") and (_now() - eta).total_seconds() < dfn.OVERDUE_H * 3600:
                o["overdue"] = True
            else:
                o["closed"] = dfn.CONCLUDED
                o["closed_at"] = o.get("impact_eta")
        return objs

    async def overdue_rocks(self) -> set[str]:
        """Rocks past their ETA that haven't struck (defence_objects): nothing is sent there, their piles are left."""
        return {d for d, o in (await self.defence_objects()).items() if o.get("overdue") and not o.get("closed")}

    async def safe_piles(self, inv: dict[str, dict]) -> dict[str, dict]:
        """`inv` ({location: items}) without the piles at overdue rocks: no carrier or AMI drone goes to collect them
        (2026-11-08: two transport drones collecting SOLARES-OBJ-6's pile were lost with it)."""
        bad = await self.overdue_rocks()
        return {loc: items for loc, items in inv.items() if loc not in bad} if bad else inv

    async def defence_report(self) -> list[dict]:
        from . import defence as dfn
        from .shapes import normalize_blueprints
        objs = await self.defence_objects()
        devices = await self.devices()
        bps = normalize_blueprints(await self.db.kv_get("blueprints", []))
        enroute = await self._defence_enroute()
        pct = await self.diverted_pct()
        out = [dfn.assess(o, devices, bps, enroute=enroute.get(d, 0), pct=pct) for d, o in objs.items()]
        return sorted(out, key=lambda a: (not a["threat"], a["hours_left"] if a["hours_left"] is not None else 1e9))

    async def _defence_enroute(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for j in await self.jobs():
            des = j.get("meta", {}).get("defence")
            fin = _ts(j.get("finished_at"))
            recent = j["status"] == "done" and fin and (_now() - fin).total_seconds() < 300   # until the device list catches up
            if des and (j["status"] in ("running", "waiting") or recent):
                out[des] = out.get(des, 0) + len(j.get("meta", {}).get("devices") or [])
        orders = await self.db.kv_get("defence_orders", {}) or {}
        for des, items in orders.items():
            out[des] = out.get(des, 0) + sum(int(i.get("n") or 0) for i in items
                                             if _ts(i.get("at")) and (_now() - _ts(i["at"])).total_seconds() < 3 * 3600)
        return out

    async def object_reads(self, only: str | None = None) -> dict:
        """The game's answers sync_objects needs, read without the engine lock (2.2.2: the poller held the lock
        171 s live 2026-12-25 while it read one location per tracked object): {"/locations/X": body or ApiError}."""
        from .api import ApiError
        objs = await self.defence_objects()
        paths = [f"/locations/{des.split('-')[0]}" for des, o in objs.items()
                 if o.get("unresolved") and not o.get("closed") and not (only and des != only)]
        paths += [f"/locations/{des}" for des, o in objs.items() if not o.get("closed") and not (only and des != only)]
        out: dict = {}
        for path in dict.fromkeys(paths):
            try:
                out[path] = await self.api.request("GET", path, background=True) or {}
            except ApiError as e:
                out[path] = e
        return out

    async def sync_objects(self, manual: bool = False, only: str | None = None, reads: dict | None = None) -> dict:
        """Read every active incoming object, alert on changes, and (rule on) act. `reads`: answers already fetched
        (object_reads); a path missing from it is read now."""
        from . import defence as dfn
        from .api import ApiError
        from .shapes import normalize_blueprints
        reads = reads or {}

        async def get(path: str) -> dict:
            got = reads.get(path)
            if got is None:
                return await self.api.request("GET", path, background=True) or {}
            if isinstance(got, ApiError):
                raise got
            return got
        objs = await self.defence_objects(fresh=True)
        read = 0
        for des, o in list(objs.items()):   # a warning not matched to an object yet: the system's scan names it
            if o.get("unresolved") and not o.get("closed") and not (only and des != only):
                star = des.split("-")[0]
                try:
                    found = dfn.objects_in_scan(await get(f"/locations/{star}"), star)
                except ApiError:
                    continue
                if found:
                    new = str(found[0].get("designation") or found[0].get("code") or found[0].get("location")).upper()
                    if new not in objs:
                        objs[new] = {**o, "designation": new, "also_at": sorted(set(o.get("also_at") or []) | {des})}
                        objs[new].pop("unresolved", None)
                    objs.pop(des)
        for des, o in objs.items():
            if o.get("closed") or (only and des != only):
                continue
            eta = _ts(o.get("impact_eta"))
            try:
                body = await get(f"/locations/{des}")
            except ApiError as e:
                if e.status == 404:
                    o["closed"] = "gone"
                else:
                    o["read_error"] = e.message
                continue
            reading = body.get("object") if isinstance(body.get("object"), dict) else None
            if o.get("overdue") and (not reading or str(reading.get("status") or "") in dfn.INACTIVE):
                o["closed"] = str((reading or {}).get("status") or "gone")   # past its ETA and no longer incoming
                o["closed_at"] = now_iso()
                continue
            if reading:
                objs[des] = dfn.merge_reading(o, reading, now_iso())
                objs[des].pop("read_error", None)
                if isinstance(body.get("resource_sites"), list):   # v3.6.0: asteroids are minable, % left per resource
                    objs[des]["resource_sites"] = body["resource_sites"]
                read += 1
        await self.db.kv_set("objects", objs)
        s = await self.settings()
        cfg = s["rules"].get("asteroid_defence") or {}
        alerted = await self.db.kv_get("objects_alerted", {}) or {}
        lines: list[str] = []
        devices = await self.devices()
        bps = normalize_blueprints(await self.db.kv_get("blueprints", []))
        enroute = await self._defence_enroute()
        pct = await self.diverted_pct()
        for des, o in objs.items():
            a = dfn.assess(o, devices, bps, enroute=enroute.get(des, 0), pct=pct)
            # the kind of verdict, without its numbers: "short by 3" then "short by 2" as propulsors arrive is one state
            # (1.619.0: each new number raised another alert, and so did "on track", which needs nothing from Joe)
            key = re.sub(r"\s*\d.*$", "", a["verdict"].split(" —")[0]).strip()
            if (cfg.get("enabled") or manual) and alerted.get(des) != key:
                alerted[des] = key
                if (a["threat"] and key not in ("on track", "propulsors on the way")) \
                        or key in ("diverted", "diverted enough", "too late", "impacted", dfn.OVERDUE):
                    from .traffic import notify
                    eta = f", impact in {a['hours_left']:.1f} h" if (a["hours_left"] or 0) > 0 and "impact in" not in a["verdict"] else ""
                    need = f", needs ~{a['needed']} propulsor(s), have {a['active']}" if a["needed"] is not None and a["threat"] else ""
                    await notify(self.db, self.hub, f"Asteroid {des} → {a['target'] or '?'}: {a['verdict']}{eta}{need}",
                                 "alert" if a["threat"] else "done", "/defence")
            if not a["threat"] or not (cfg.get("enabled") or manual):
                continue
            jobs_now = await self.jobs()
            busy = self.busy_devices(jobs_now) | {c for j in jobs_now if j.get("meta", {}).get("defence") and j["status"] == "done"
                                                   and _ts(j.get("finished_at")) and (_now() - _ts(j["finished_at"])).total_seconds() < 300
                                                   for c in j.get("meta", {}).get("devices") or []}
            # `a` already counts propulsors on their way (jobs + recent prints), so its shortfall is what's left
            p = dfn.plan(a, devices, bps, busy, {**cfg, **({"print_missing": True} if manual else {})})
            for note in p["notes"]:
                lines.append(f"{des}: {note}")
            for title, steps, devs in dfn.plan_steps(a, p):
                job = await self.create_job("asteroid_defence", title, devs[0] if devs else None, steps,
                                            {"devices": devs, "defence": des}, force=manual)
                lines.append(title + ("" if job else " (dry run)"))
                if job and p.get("print") and "print" in title:
                    orders = await self.db.kv_get("defence_orders", {}) or {}
                    orders.setdefault(des, []).append({"n": p["print"]["n"], "at": now_iso()})
                    await self.db.kv_set("defence_orders", orders)
        await self.db.kv_set("objects_alerted", alerted)
        for line in lines:
            await self.log("asteroid_defence", line)
        from . import evacuate as ev
        if any(ev.diverted_enough(o, pct) for o in objs.values() if not o.get("closed")):
            lines += await self.evacuate_pass()   # recall the propulsors now, not at the next tick
        return {"read": read, "lines": lines}

    async def poll_objects(self) -> dict:
        reads = await self.object_reads()   # the game first, without holding the engine
        async with self.lock:
            return await self.sync_objects(reads=reads)

    async def _locked_sync_objects(self) -> None:
        try:
            reads = await self.object_reads()
            async with self.lock:
                await self.sync_objects(reads=reads)
        except Exception:  # noqa: BLE001
            log.exception("asteroid sync failed")

    # --- asteroid mining (game v3.6.0) --------------------------------------------------------------------------
    ROCK_SCAN_DAYS = 14   # the first read after a start looks this far back: a rock is gone long before

    async def rock_scans(self) -> dict[str, dict]:
        """{rock: {at, amounts}} from the latest survey scan of each asteroid (scan.completed). Read incrementally:
        scan.completed events are kept forever (hundreds of thousands, mostly planet and moon scans), and reading and
        LIKE-matching every payload each pass held rock_chase_pass for over half an hour on 2026-12-08 (1.605.0)."""
        import json as _json
        from datetime import timedelta
        from . import rockmining as rm
        from .defence import is_object
        c = self.__dict__.setdefault("_rock_scan_cache", {"seq": None, "out": {}})
        if c["seq"] is None:
            since = (_now() - timedelta(days=self.ROCK_SCAN_DAYS)).isoformat()
            row = await self.db.fetchone("SELECT seq FROM events WHERE received_at >= ? ORDER BY received_at LIMIT 1", (since,))
            c["seq"] = (row["seq"] - 1) if row else 0
        rows = await self.db.fetchall("SELECT seq, payload, location, created_at FROM events WHERE event='scan.completed' "
                                      "AND seq > ? ORDER BY seq", (c["seq"],))
        for r in rows:
            c["seq"] = max(c["seq"], r["seq"])
            text = r["payload"] or ""
            if "-OBJ-" not in (r["location"] or "") and "-OBJ-" not in text:
                continue
            try:
                p = _json.loads(text or "{}")
            except ValueError:
                continue
            rock = str(p.get("scan_target") or p.get("target") or r["location"] or "").upper()
            if is_object(rock):
                c["out"][rock] = {"at": r["created_at"], "amounts": rm.amounts(p.get("report") or p)}
        return dict(c["out"])

    async def trip_seconds(self, code: str, dest: str) -> float | None:
        """The game's preview of `code`'s trip to `dest` along the route the job runner will take (surge hops, a hub, the
        off-ramp), else its own route; None when neither previews (owner 2026-10-22: the actual travel time counts)."""
        from .hubroute import as_sent, total_seconds
        via = as_sent(await self.trip_via(code, dest))
        for v in ([via] if via else []) + [None]:
            try:
                return total_seconds(await self.api.request("POST", f"/devices/{code}", json_body={
                    "command": "travel", "destination": dest, **({"via": v} if v else {}), "dry_run": True},
                    background=True))
            except Exception:  # noqa: BLE001
                continue
        return None

    async def rock_commands(self, p: dict, state: dict, full: dict, rule: str = "asteroid_mining") -> list[str]:
        """Send rockmining.plan's start / retarget / stop orders; `state` and `full` are updated in place."""
        from . import rockmining as rm
        from .engine_base import NO_SITE_RE
        dry = (await self.settings())["dry_run"]
        out: list[str] = []
        for kind, body in (("start", "start_mining"), ("retarget", "retarget"), ("stop", "deactivate")):
            for x in p[kind]:
                code, rock, res = x["code"], x["rock"], x["resource"]
                what = f"{code} at {rock}: " + (f"{kind} {res}" if res else "stop (mined down to what is kept)")
                if dry:
                    out.append("[dry run] " + what)
                    continue
                cmd = {"command": body, **({"resource_type": res} if res else {})}
                ok, _, err = await self.send("POST", f"/devices/{code}", cmd, f"auto: {rule.replace('_', ' ')} {code}")
                if ok:
                    if res:
                        state[code] = {"rock": rock, "resource": res, "at": now_iso()}
                    else:
                        state.pop(code, None)
                    out.append(what)
                else:
                    # unverified live: the words the game uses when a rock's slots are taken
                    if any(w in (err or "").lower() for w in ("slot", "full", "no room", "capacity")):
                        full[rock] = now_iso()
                    if res and NO_SITE_RE.search(err or ""):
                        # "No rares remaining at any active site" (live 2026-12-27: Chaser_4's 5 rigs at XANDUNYR-OBJ-124
                        # asked again every pass for hours, our scan still listing rares): that resource rests at this rock
                        dry = await self.db.kv_get("rock_dry", {}) or {}
                        dry.setdefault(rock, {})[res] = now_iso()
                        await self.db.kv_set("rock_dry", rm.dry_marks(dry))
                    out.append(f"{what} failed: {err}")
        return out

    async def rock_dry(self) -> dict[str, dict[str, str]]:
        """Resources the game lately said a rock has none of (rockmining.dry_marks), for rockmining.plan's `dry`."""
        from . import rockmining as rm
        return rm.dry_marks(await self.db.kv_get("rock_dry", {}) or {})

    async def rock_scan_jobs(self, scans: list[dict], rule: str = "asteroid_mining") -> list[str]:
        """Jobs for rockmining.plan's scans: a survey drone flies to the rock (unless it is there) and scans it."""
        from .automations import step
        out: list[str] = []
        for x in scans:
            code, rock = x["code"], x["rock"]
            tr = step(f"{code}: travel → {rock}", f"/devices/{code}", {"command": "travel", "destination": rock},
                      wait=["travel.arrived"], critical=True, match={"destination": rock})
            tr["wait_device"] = code
            sc = step(f"{code}: scan {rock}", f"/devices/{code}", {"command": "scan"}, wait=["scan.completed"], timeout=3600)
            sc["wait_device"] = code
            steps = [sc] if x.get("here") else [tr, sc]
            if x.get("stop"):   # searching a belt for a new site: called off first
                steps.insert(0, step(f"{code}: stop searching", f"/devices/{code}", {"command": "deactivate"}))
            if await self.create_job(rule, f"{rule.replace('_', ' ')}: {code} scans {rock}", code, steps, {"devices": [code]}):
                out.append(f"{code} scans {rock}" if x.get("here") else f"{code} → {rock} to stay and scan it")
        return out

    async def rock_mining_pass(self) -> list[str]:
        """See rockmining.py. Returns what it did."""
        from . import rockmining as rm
        from .automations import step
        from .loadouts import at_tag, tag_step
        cfg = await self.rule_cfg("asteroid_mining")
        if not cfg:
            return []
        objs = await self.defence_objects()
        state = await self.db.kv_get("rock_mining", {}) or {}
        flying = rm.open_rocks(objs)
        state = {c: s for c, s in state.items() if s.get("rock") in flying}
        full = {r: t for r, t in (await self.db.kv_get("rock_full", {}) or {}).items()
                if _ts(t) and (_now() - _ts(t)).total_seconds() < rm.FULL_HOLD_S}
        devices = await self.devices()
        reps = await self.db.kv_get("replicants", {}) or {}
        hosts = {r.get("hosted_device_code") for r in reps.values() if r.get("hosted_device_code")}
        busy = self.busy_devices(await self.jobs())
        where = {d["device_code"]: d.get("location") for d in devices}
        state = {c: s for c, s in state.items() if where.get(c) == s.get("rock") or c in busy}   # evacuated, or the trip failed
        from . import fleets as fl
        from .rockchase import ROLE
        busy = busy | {d["device_code"] for f in await self.fleets() if f.get("role") == ROLE
                       for d in fl.members(f, devices)}   # rock chasers work their own rigs and drones (rock_chase_pass)
        scans = await self.rock_scans()
        p = rm.plan(objs, devices, cfg, busy, state, hosts, set(full), {r: s["at"] for r, s in scans.items()},
                    dry=await self.rock_dry())
        out = await self.rock_commands(p, state, full)
        for x in p["send"]:
            code, rock, res = x["code"], x["rock"], x["resource"]
            secs = await self.trip_seconds(code, rock)
            if not rm.trip_ok(objs[rock], secs, cfg):
                note = f"{code} not sent to {rock}: {secs / 3600:.1f} h trip leaves under {cfg.get('min_hours') or 1} h of mining"
                if self.stage_errors.get(f"rock-trip:{code}:{rock}") != note:
                    self.stage_errors[f"rock-trip:{code}:{rock}"] = note
                    await self.log("asteroid_mining", note)
                continue
            tr = step(f"{code}: travel → {rock}", f"/devices/{code}", {"command": "travel", "destination": rock},
                      wait=["travel.arrived"], critical=True, match={"destination": rock})
            tr["wait_device"] = code
            steps = [tag_step(code, add=[at_tag(rock)]), tr,
                     step(f"{code}: mine {res} at {rock}", f"/devices/{code}", {"command": "start_mining", "resource_type": res})]
            if await self.create_job("asteroid_mining", f"asteroid mining: {code} → {rock} ({res})", code, steps, {"devices": [code]}):
                state[code] = {"rock": rock, "resource": res, "at": now_iso(), "sent": True}
                out.append(f"{code} → {rock} to mine {res}")
        out += await self.rock_scan_jobs(p["scan"])
        await self.db.kv_set("rock_mining", state)
        await self.db.kv_set("rock_full", full)
        for note in p["notes"]:
            key = f"rock-note:{note}"
            if self.stage_errors.get(key) != note:
                self.stage_errors[key] = note
                await self.log("asteroid_mining", note, "alert")
        for line in out:
            await self.log("asteroid_mining", line)
        return out

    # --- maintenance --------------------------------------------------------------------------------------------
    async def maintenance_pass(self, manual: bool = False, star: str | None = None) -> list[str]:
        from . import printqueue as pq, upkeep as up
        from .automations import step
        from .shapes import normalize_blueprints
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        s = await self.settings()
        cfg = s["rules"].get("maintenance") or {}
        if not manual:
            if not cfg.get("enabled"):
                return []
            last = _ts(await self.db.kv_get("maintenance_at", None))
            if last and (_now() - last).total_seconds() < 60 * max(1, int(cfg.get("every_minutes") or 15)):
                return []
            await self.db.kv_set("maintenance_at", now_iso())
        devices = await self.devices()
        busy = self.busy_devices(await self.jobs())
        lines = []
        for d in up.to_patrol(devices, busy):
            if star and up.star_of(d.get("location")) != star:
                continue
            code = d["device_code"]
            job = await self.create_job("maintenance", f"maintenance: {code} → patrol ({d.get('location')})", code,
                                        [step(f"{code}: set_directive patrol", f"/devices/{code}",
                                              {"command": "set_directive", "directive": "patrol"})], {"devices": [code]},
                                        force=manual)
            lines.append(f"{code} at {d.get('location')} set to patrol" + ("" if job else " (dry run)"))
        rep = up.report(devices, float(cfg.get("threshold") or 80))
        noted = await self.db.kv_get("maintenance_noted", {}) or {}
        orders = await self.db.kv_get("maintenance_orders", {}) or {}
        # where the logistics fleets' repair patrols may go (the same rule as engine_fleets' repair_stars)
        patrolled = await self.commandable(devices, networked=True) if rep else set()
        for r in rep:
            if r["verdict"] != "no maintenance drone" or (star and r["star"] != star):
                continue
            worst = r["damaged"][0]
            if worst["capacity"] >= float(cfg.get("critical") or 60) and not manual:
                continue
            o = _ts(orders.get(r["star"]))
            if o and (_now() - o).total_seconds() < 6 * 3600:
                continue
            fac = pq.least_loaded([f for f in devices if "enqueue_print" in (f.get("available_commands") or [])
                                   and "vessel" not in (f.get("device_type") or "")   # never on a (replicant's) vessel
                                   and up.star_of(f.get("location")) == r["star"]], bps)
            if fac and (cfg.get("print_missing") or manual):
                job = await self.create_job("maintenance", f"maintenance: print a maintenance drone for {r['star']}", fac["device_code"],
                                            [step(f"{fac['device_code']}: print maintenance_drone for {r['star']}",
                                                  f"/devices/{fac['device_code']}",
                                                  {"command": "enqueue_print", "device_type": "maintenance_drone", "quantity": 1,
                                                   "tags": []})], {"devices": []}, force=manual)
                if job:
                    orders[r["star"]] = now_iso()
                lines.append(f"{r['star']}: printing a maintenance drone on {fac['device_code']} "
                             f"(worst {worst['code']} at {worst['capacity']} %)")
            elif r["star"] in patrolled:
                # logistics sends a repair patrol to a networked system (logistics.repair_runs): nothing for Joe to do
                # (1.619.0: these alerts were the most common unread notice, 58 in two days, all for patrolled systems)
                lines.append(f"{r['star']}: {len(r['damaged'])} device(s) wearing down (worst {worst['code']} "
                             f"{worst['capacity']} %), no maintenance drone there: left to the repair patrols")
            else:
                last = _ts(noted.get(r["star"]))
                if not last or (_now() - last).total_seconds() > 24 * 3600:
                    noted[r["star"]] = now_iso()
                    text = (f"{r['star']}: {len(r['damaged'])} device(s) wearing down (worst {worst['code']} {worst['capacity']} %) "
                            "and no maintenance drone there" + ("" if fac else " — and no autofactory to print one"))
                    from .traffic import notify
                    await notify(self.db, self.hub, text, "alert", "/maintenance")
                    lines.append(text)
        await self.db.kv_set("maintenance_noted", noted)
        await self.db.kv_set("maintenance_orders", orders)
        for line in lines:
            await self.log("maintenance", line)
        return lines
