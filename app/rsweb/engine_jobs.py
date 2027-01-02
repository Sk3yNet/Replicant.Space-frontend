"""The job runner: jobs and their steps, waits, retries, trips and cancellation.

A part of AutomationEngine (automations.py), split out by area; the methods are unchanged."""
from __future__ import annotations

from .engine_base import *  # noqa: F401,F403
from . import broken, ghosts, wasted, wedged


def step_codes(st: dict) -> set[str]:
    """The devices a step commands or moves: the path's device and an attach's `device`."""
    out = set()
    path = str(st.get("path") or "")
    if path.startswith("/devices/"):
        out.add(path.split("/")[2].upper())
    dv = (st.get("body") or {}).get("device")
    if isinstance(dv, str):
        out.add(dv.upper())
    return out


def drop_cargo(job: dict, codes: set[str], why: str) -> list[str]:
    """Take devices the game no longer has (used as a print's components) out of a loadout job that still meant to carry
    them: their steps are skipped, quietly, and once nothing is left to carry the rest of the trip is too (live
    2026-12-30/31: spare relays and contract devices waiting at FALQUORYX-BELT-1 for a carrier went into prints there,
    and five carries stopped on "Device not found" hours later, at the pick-up). Returns the codes dropped."""
    if job.get("rule") != "loadouts" or job.get("status") not in ("running", "waiting"):
        return []
    meta = job.setdefault("meta", {})
    cargo = [str(c).upper() for c in meta.get("devices") or []]
    gone = [c for c in cargo if c in codes]
    if not gone:
        return []
    for st in job["steps"][job.get("idx", 0):]:
        if st.get("status") in ("pending", "retrying") and step_codes(st) & set(gone):
            st["status"], st["error"], st["quiet"] = "skipped", why, True
    meta["devices"] = [c for c in meta.get("devices") or [] if str(c).upper() not in gone]
    if not meta["devices"]:   # an empty trip: nothing left to fly for
        for st in job["steps"][job.get("idx", 0):]:
            if st.get("status") in ("pending", "retrying"):
                st["status"], st["error"], st["quiet"] = "skipped", f"nothing left to carry ({why})", True
    return gone


class JobsMixin:
    # --- jobs --------------------------------------------------------------------------------------
    async def cooperation(self) -> dict:
        """The account's replicant cooperation: {"shared": bool, "public": replicants whose cohort_permission is public}."""
        acct = await self.db.kv_get("account", {}) or {}
        reps = await self.db.kv_get("replicants", {}) or {}
        return {"shared": acct.get("replicant_cooperation") == "shared",
                "public": {c for c, r in reps.items() if isinstance(r, dict) and r.get("cohort_permission") == "public"}}

    async def create_job(self, rule: str, title: str, device: str | None, steps: list[dict], meta: dict | None = None,
                         force: bool = False) -> dict | None:
        """force=True: a job the player asked for directly (e.g. a command chain) — dry run doesn't apply."""
        s = await self.settings()
        if not steps:
            return None
        if s["dry_run"] and not force:
            plan = "; ".join(st["desc"] for st in steps)
            await self.log(rule, f"[dry run] {title}: {plan}")
            return None
        if not force and not (meta or {}).get("through_hold") and await self.held():
            await self.log(rule, f"[paused for the season change] not started: {title}")
            return None
        if not (meta or {}).get("by") and not (meta or {}).get("sim"):   # forced automated jobs too (owner 2026-11-20)
            far = await self._far_steps(steps)
            if far:   # never sent beyond the sector range (owner 2026-11-14): logged once a day per job title
                seen = self.__dict__.setdefault("_far_logged", {})
                if (_now() - (seen.get(title) or datetime.min.replace(tzinfo=timezone.utc))).total_seconds() > 86400:
                    seen[title] = _now()
                    await self.log(rule, f"not started: {title} — {far}")
                return None
        if not (meta or {}).get("by") and not (meta or {}).get("stand_down"):   # a stood-down hub stays off (hubstand.py)
            from .hubstand import blocks
            off = blocks(self.__dict__.get("_stood_down") or set(), steps)
            if off:
                seen = self.__dict__.setdefault("_stand_logged", set())
                if title not in seen:
                    seen.add(title)
                    await self.log(rule, f"not started: {title} — hub {off} stands down with its fleet (Return to station "
                                         f"on the fleet card to switch it on again)")
                return None
        if not (meta or {}).get("by") and not (meta or {}).get("sim"):   # wedged trips (wedged.py): nothing automated
            stuck = sorted(wedged.touched(device, steps) & set(self.__dict__.get("_wedged") or {}))
            if stuck:
                seen = self.__dict__.setdefault("_wedge_logged", set())
                if title not in seen:
                    seen.add(title)
                    await self.log(rule, f"not started: {title} — {', '.join(stuck)} still on the way long past the "
                                         f"game's arrival time (wedged trip)", "warning")
                return None
        if not force and not (meta or {}).get("by") and not (meta or {}).get("sim"):   # ghost attachments (ghosts.py)
            gh = sorted(ghosts.names(device, steps) & set(self.__dict__.get("_ghosts") or {}))
            if gh:
                seen = self.__dict__.setdefault("_ghost_logged", set())
                if title not in seen:
                    seen.add(title)
                    await self.log(rule, f"not started: {title} — {', '.join(gh)}: ghost attachment (Diagnostics)")
                return None
        held = self._misplaced_hold(device, steps) if not force and not (meta or {}).get("by") else None
        if held:   # rides another carrier, found by a refused attach (_not_here)
            seen = self.__dict__.setdefault("_misplaced_logged", set())
            if (held, title) not in seen:
                seen.add((held, title))
                await self.log(rule, f"not started: {title} — {held} rides another carrier (a refused attach found it)")
            return None
        if not force and not (meta or {}).get("by") and not (meta or {}).get("sim"):   # broken devices (broken.py)
            bad = sorted(wedged.touched(device, steps) & set(self.__dict__.get("_broken") or {}))
            if bad:
                seen = self.__dict__.setdefault("_broken_logged", set())
                if title not in seen:
                    seen.add(title)
                    await self.log(rule, f"not started: {title} — {', '.join(bad)} non-operational until repaired")
                return None
        cool = self._server_cool(device, steps) if not force and not (meta or {}).get("by") else None
        if cool:   # the game answers 500 to everything for it (INTERNAL_RE): logged once per cool-down
            seen = self.__dict__.setdefault("_cool_logged", {})
            if seen.get(cool[0]) != cool[1]:
                seen[cool[0]] = cool[1]
                await self.log(rule, f"not started: {title} — the game answered {cool[0]} with 'Internal server error' "
                                     f"after every retry; no automated job for it until {cool[1]}", "warning")
            return None
        from .modular import prepare_moves
        from .shapes import normalize_blueprints
        bps = {b["device_type"]: b for b in normalize_blueprints(await self.db.kv_get("blueprints", []))}
        # drones tracking a site deactivate before moving; large (modular) devices compact (modular.py)
        steps = prepare_moves(steps, await self.devices(), bps, await self.cooperation(), evacuation=rule == "evacuate")
        jobs = await self.jobs()
        job = {"id": f"{rule}-{int(_now().timestamp() * 1000)}-{len(jobs)}", "rule": rule, "title": title,
               "device": device, "steps": steps, "idx": 0, "status": "running", "created_at": now_iso(),
               "meta": meta or {}, "forced": force}
        from .version import RUN_ID, VERSION
        job["v"], job["run"] = VERSION, RUN_ID
        jobs.append(job)
        await self.save_jobs(jobs)
        await self.log(rule, f"started: {title} ({len(steps)} steps)")
        await self._advance(job["id"])
        return job

    WEDGE_REMIND_S = 4 * 3600

    async def wedge_pass(self) -> None:
        """Every 2 min: devices still moving an hour past their ETA (wedged.py) go to kv wedged; new ones raise one
        Needs-you notice, and a notice follows when they have all landed."""
        now = _now()
        if not wedged.due(self.__dict__.get("_wedge_at"), now):
            return
        self._wedge_at = now
        old = await self.db.kv_get(wedged.KV, {}) or {}
        new = wedged.merge(old, wedged.find(await self.devices(), now), now)
        self._wedged = new
        if new == old:
            return
        await self.db.kv_set(wedged.KV, new)
        if set(new) - set(old):
            # one Needs-you notice per incident: more trips joining it are only logged, with a reminder
            # notice at most every WEDGE_REMIND_S (2026-12-14: 24 error notices for one 2.5 h game fault)
            last = await self.db.kv_get("wedged_notified_at", None)
            ago = (now - datetime.fromisoformat(last)).total_seconds() if old and last else None
            loud = ago is None or ago >= self.WEDGE_REMIND_S
            if loud:
                await self.db.kv_set("wedged_notified_at", now.isoformat())
            await self.log("engine", wedged.notice(new), "error", notify=loud)
        elif old and not new:
            self.__dict__.pop("_wedge_logged", None)
            await self.log("engine", f"The wedged trips have landed ({len(old)} device{'s' if len(old) != 1 else ''}); "
                                     f"automated jobs may command them again.", "warning", notify=True)
        else:
            self.__dict__.pop("_wedge_logged", None)

    async def _not_here(self, st: dict, job: dict, err: str) -> str | None:
        """An attach / stow refused "not at the same location". "again": a trip to the other device was put in
        front of the step; "wait": one of them is still on its way, the step retries after its ETA; otherwise the
        error to stop with (a device that rides another carrier is held from automated jobs for MISPLACED_S)."""
        st["regathered"] = True
        body = st.get("body") or {}
        a = str(st.get("path") or "").split("/")[2] if str(st.get("path") or "").startswith("/devices/") else ""
        b = str(body.get("device") or body.get("target") or "")
        if not a or not b:
            return None
        if self.worker:
            try:
                await self.worker.refresh_devices_now({a, b})
            except Exception:
                log.exception("refreshing %s/%s failed", a, b)
        from .loadouts import in_transit
        by = {x.get("device_code"): x for x in await self.devices()}
        da, db_ = by.get(a) or {}, by.get(b) or {}
        mover = a if body.get("command") == "attach" else b          # the carrier goes to the cargo
        other = b if mover == a else a
        do = by.get(other) or {}
        host = do.get("attached_to_device_code") or do.get("stowed_in_device_code")
        if host and host != mover:
            self.__dict__.setdefault("_misplaced", {})[other] = _now().timestamp() + MISPLACED_S
            return f"{err} — {other} rides {host}; no automated job takes it for {MISPLACED_S // 60} min"
        if in_transit(da, by) or in_transit(db_, by):
            eta = await self._moving_eta(st)
            when = max((eta or _now()) + timedelta(seconds=60), _now() + timedelta(seconds=60))
            st["status"], st["retry_at"] = "retrying", when.isoformat(timespec="seconds")
            st["regathered"] = False   # it may need the trip once it has landed
            await self.log(job["rule"], f"{job['title']}: '{st['desc']}' — {err}; still on its way, trying again "
                                        f"{eta_text(when)}")
            return "wait"
        loc = str(do.get("location") or "")
        here = str((by.get(mover) or {}).get("location") or "")
        if loc and here and loc != here and star_of(loc) == star_of(here) and not do.get("location_stale"):
            go = step(f"{mover} → {loc} (to {other})", f"/devices/{mover}", {"command": "travel", "destination": loc},
                      wait=["travel.arrived"], match={"destination": loc}, critical=True)
            go["wait_device"] = mover
            st["status"], st["tries"] = "pending", 0
            st.pop("error", None)
            job["steps"][job["idx"]:job["idx"]] = [go]
            await self.log(job["rule"], f"{job['title']}: {other} is at {loc}, not {here}: {mover} goes there first")
            return "again"
        return f"{err} — {other} at {loc or '?'}, {mover} at {here or '?'}"

    def _misplaced_hold(self, device: str | None, steps: list[dict]) -> str | None:
        """A device an attach found riding another carrier (_not_here): no automated job names it for a while."""
        held = self.__dict__.get("_misplaced") or {}
        if not held:
            return None
        t = _now().timestamp()
        for c in list(held):
            if held[c] <= t:
                held.pop(c)
        codes = wedged.touched(device, steps)
        for x in steps or []:
            b = x.get("body") or {}
            codes |= {str(b.get(k)) for k in ("device", "target") if b.get(k)}
        return next((c for c in sorted(codes) if c in held), None)

    async def _skip_wasted(self, st: dict, job: dict) -> bool:
        """True when the step is settled without sending it (wasted.py): a stow into a carrier that already holds the
        device (the carrier read once per job), or an automated command the game keeps refusing the same way."""
        body = st.get("body") or {}
        now = _now()
        if await self._landed_already(st, job) or await self._detached_already(st, job):
            return True
        if body.get("command") == "stow" and body.get("target") and st.get("method") == "POST":
            tgt = str(body["target"])
            seen = job.setdefault("peeked", {})
            if tgt not in seen:
                try:
                    car = await self.api.request("GET", f"/devices/{tgt}", background=True) or {}
                except ApiError:
                    car = {}
                seen[tgt] = sorted(wasted.aboard(car))
            code = str(st.get("path") or "").split("/")[2] if str(st.get("path") or "").startswith("/devices/") else ""
            if code and code in set(seen[tgt]):
                st["status"], st["note"] = "done", f"already aboard {tgt} (read before sending)"
                st["wait"] = []
                job["idx"] += 1
                return True
        if job.get("forced") or (job.get("meta") or {}).get("by") or (job.get("meta") or {}).get("sim"):
            return False
        store = self.__dict__.get("_refusals")
        if store is None:
            store = self._refusals = await self.db.kv_get(wasted.KV, {}) or {}
        e = wasted.held(store, st, now)
        if not e:
            return False
        until = datetime.fromtimestamp(float(e["until"]), timezone.utc).isoformat(timespec="minutes")
        st["status"], st["error"], st["quiet"] = "skipped", f"not sent: the game refused it the same way {wasted.REPEAT} times " \
                                                            f"({e['err']}); held until {until}", True
        job["idx"] += 1
        if st.get("critical"):
            job["status"] = "failed"
            await self.log(job["rule"], f"stopped: {job['title']} — '{st['desc']}' {st['error']}")
        return True

    PLAN_KEYS = ("sector_h", "sector_leg", "gate_checked", "hub_checked", "exit_checked", "gate_via", "hub_via",
                 "exit_via", "arrive_via")

    async def _replan_if_moved(self, st: dict) -> bool | None:
        """A trip's route and sector check are worked out once, from where its device stood. Retried after "already
        in motion", the device may start somewhere else entirely (live 2026-12-04: cargo vessel DB39148C, planned at
        FELIUMAR for FELIUMAR → MOEN, 0.8 h, was busy on a logistics run, then sent from ISOLITHOR without the gate:
        29,200 ly, 17 days). So the plan is made again whenever the device's system changed, and a busy retry waits while
        the device still flies or its place is stale. True: planned afresh; None: wait; False: nothing changed."""
        body, path = st.get("body") or {}, str(st.get("path") or "")
        if body.get("command") != "travel" or not path.startswith("/devices/") or body.get("dry_run"):
            return False
        code = await self._trip_device(st)
        devs = await self.devices()
        d = next((x for x in devs if x.get("device_code") == code), None) or {}
        car = next((x for x in devs if x.get("device_code") in (d.get("stowed_in_device_code"), d.get("attached_to_device_code"))
                    and x.get("device_code")), None) or {}
        here = star_of(d.get("location") or car.get("location"))
        if st.get("busy") and (d.get("location_stale") or str(d.get("status") or "").startswith(("travel", "surg", "cruis"))):
            return None
        before = st.get("planned_from")
        st["planned_from"] = here
        if not here or not before or before == here:
            return False
        if any(st.get(k) for k in ("gate_via", "hub_via", "exit_via", "arrive_via")):
            body.pop("via", None)   # the waypoints were ours: planned again from here
        for k in self.PLAN_KEYS:
            st.pop(k, None)
        return True

    async def _landed_already(self, st: dict, job: dict) -> bool:
        """A trip retried after "already in motion" whose device now stands idle at the destination: done, not sent
        (live 2026-12-02: seven XANDUNYR-3-L4 trips refused in motion at 22:35 were sent again at 22:39 and all answered
        "Already at destination")."""
        body, path = st.get("body") or {}, str(st.get("path") or "")
        if not st.get("busy") or body.get("command") != "travel" or not path.startswith("/devices/"):
            return False
        dest = str(body.get("destination") or "").upper()
        code = path.split("/")[2]
        d = next((x for x in await self.devices() if x.get("device_code") == code), None) or {}
        if not dest or d.get("location_stale") or str(d.get("location") or "").upper() != dest:
            return False
        if str(d.get("status") or "").lower().startswith(("travel", "cruis", "surg", "moving", "recalling", "returning")):
            return False
        st["status"], st["note"], st["wait"] = "done", f"already at {dest} (device list, before sending again)", []
        job.setdefault("trips", {})[code] = dest
        job["idx"] += 1
        return True

    async def _detached_already(self, st: dict, job: dict) -> bool:
        """A detach of a device the carrier no longer tows: done, not sent. Carriers let go of their cargo on arrival,
        so a drop of eight answered "Target device is not attached to this carrier" eight times (live 2026-12-02,
        1654373C, C3ED264F, A789CFB7). The carrier is read once per run of detach steps in a row."""
        body, path = st.get("body") or {}, str(st.get("path") or "")
        if body.get("command") != "detach" or not body.get("device") or not path.startswith("/devices/") \
                or st.get("method") != "POST":
            return False
        car = path.split("/")[2]
        seen = job.setdefault("peek_detach", {})
        p = seen.get(car)
        if not p or p.get("idx") != job["idx"] - 1:   # a step of another kind since: read the carrier again
            try:
                rec = await self.api.request("GET", f"/devices/{car}", background=True) or {}
            except ApiError:
                rec = {}
            towed = None
            if "attached_devices" in rec:
                towed = sorted(str(x.get("device_code") if isinstance(x, dict) else x)
                               for x in rec.get("attached_devices") or [])
            p = seen[car] = {"towed": towed}
        p["idx"] = job["idx"]
        if p.get("towed") is None or str(body["device"]) in set(p["towed"]):
            return False
        st["status"], st["note"], st["wait"] = "done", f"{body['device']} already let go (read {car} before sending)", []
        job["idx"] += 1
        return True

    async def _note_refusal(self, st: dict, job: dict, err: str) -> None:
        store = self.__dict__.get("_refusals")
        if store is None:
            store = await self.db.kv_get(wasted.KV, {}) or {}
        new, fresh = wasted.note(wasted.prune(store, _now()), st, err, _now())
        self._refusals = new
        if new != store:
            await self.db.kv_set(wasted.KV, new)
        if fresh:
            await self.log(job["rule"], f"'{st['desc']}' refused {wasted.REPEAT} times the same way ({err}): automated "
                                        f"jobs won't send it for {int(fresh['hold']) // 3600} h (Diagnostics › Refusals)")

    async def broken_load(self) -> dict:
        if "_broken" not in self.__dict__:
            self._broken = await self.db.kv_get(broken.KV, {}) or {}
        return self._broken

    async def _note_broken(self, st: dict, job: dict, err: str) -> None:
        """A step answered "non-operational ... Requires repair": its device goes to kv broken, with one notice."""
        path = str(st.get("path") or "")
        code = path.split("/")[2] if path.startswith("/devices/") and path.count("/") >= 2 else job.get("device")
        if not code:
            return
        old = await self.broken_load()
        dev = next((d for d in await self.devices() if d.get("device_code") == code), None)
        new = broken.learn(old, code, err, dev, _now())
        self._broken = new
        await self.db.kv_set(broken.KV, new)
        if code not in old:
            await self.log("engine", broken.notice(code, new[code]), "warning", notify=True)

    async def ghost_pass(self) -> None:
        """Every 2 min (with the wedged-trip check): impossible carrier states (ghosts.py) go to kv ghosts; ones seen
        for GRACE_S are kept from automated jobs, with one notice for new ones."""
        now = _now()
        last = self.__dict__.get("_ghost_at")
        if last and (now - last).total_seconds() < 120:
            return
        self._ghost_at = now
        old = await self.db.kv_get(ghosts.KV, {}) or {}
        new = ghosts.merge(old, ghosts.find(await self.devices()), now)
        before, after = ghosts.confirmed(old, now), ghosts.confirmed(new, now)
        self._ghosts = after
        if new != old:
            await self.db.kv_set(ghosts.KV, new)
        fresh = {c: v for c, v in after.items() if c not in before}
        if fresh:
            await self.log("engine", ghosts.notice(fresh), "warning", notify=True)
        if set(before) - set(after):
            self.__dict__.pop("_ghost_logged", None)

    async def broken_pass(self) -> None:
        """Forget broken devices once repaired or gone (with the wedged-trip check, every 2 min)."""
        old = await self.broken_load()
        if not old:
            return
        new = broken.prune(old, await self.devices())
        if new != old:
            fixed = sorted(set(old) - set(new))
            self._broken = new
            self.__dict__.pop("_broken_logged", None)
            await self.db.kv_set(broken.KV, new)
            if fixed:
                await self.log("engine", f"repaired or gone: {', '.join(fixed)}; automated jobs may command "
                                         f"{'it' if len(fixed) == 1 else 'them'} again")

    def _server_cool(self, device: str | None, steps: list[dict]) -> tuple[str, str] | None:
        """(code, until) when the job's device, or a device a step commands, is cooling down after persistent 500s."""
        cool = self.__dict__.get("_server_err") or {}
        if not cool:
            return None
        codes = {device} | {str(st.get("path") or "").split("/")[2] for st in steps
                            if str(st.get("path") or "").startswith("/devices/") and str(st.get("path")).count("/") == 2}
        t = _now().timestamp()
        for c in codes:
            until = (cool.get(c) or {}).get("until") or 0
            if c and until > t:
                return c, datetime.fromtimestamp(until, timezone.utc).isoformat(timespec="minutes")
        return None

    def _note_server_fail(self, st: dict, job: dict) -> None:
        """A step still answered 500 after every retry: its device cools down (SERVER_COOL_S, doubling)."""
        path = str(st.get("path") or "")
        code = path.split("/")[2] if path.startswith("/devices/") and path.count("/") == 2 else job.get("device")
        if not code:
            return
        cool = self.__dict__.setdefault("_server_err", {})
        c = cool.get(code) or {}
        t = _now().timestamp()
        n = c.get("n", 0) + 1 if t - (c.get("until") or 0) < SERVER_COOL_MAX_S else 1
        cool[code] = {"n": n, "until": t + min(SERVER_COOL_S * 2 ** (n - 1), SERVER_COOL_MAX_S)}

    async def _update(self, job: dict) -> None:
        jobs = await self.jobs()
        for i, j in enumerate(jobs):
            if j["id"] == job["id"]:
                jobs[i] = job
        await self.save_jobs(jobs)
        self.hub.publish("state", "automation")

    async def _get(self, job_id: str) -> dict | None:
        return next((j for j in await self.jobs() if j["id"] == job_id), None)

    async def _max_seq(self) -> int:
        row = await self.db.fetchone("SELECT MAX(seq) AS s FROM events")
        return int(row["s"] or 0) if row else 0

    async def _already_happened(self, st: dict, device: str | None) -> bool:
        """Did the awaited event arrive while the command was being sent (before we started waiting)?"""
        if not st["wait"]:
            return False
        marks = ",".join("?" * len(st["wait"]))
        rows = await self.db.fetchall(f"SELECT * FROM events WHERE event IN ({marks}) AND seq > ? ORDER BY seq",
                                      [*st["wait"], st.get("seq0", 0)])
        for r in rows:
            ev = dict(r)
            try:
                ev["payload"] = json.loads(r["payload"] or "{}")
            except ValueError:
                ev["payload"] = {}
            if event_matches(st, ev, device):
                return True
        return False

    async def held(self) -> bool:
        """Paused for a season change (season.py) until you resume."""
        from .season import HOLD_KV
        return bool(await self.db.kv_get(HOLD_KV, None))

    async def outage_pass(self) -> list[str]:
        """Scheduled game outages (season.py): pause before, resume after. Runs every tick, held or not."""
        from . import season
        wins = await self.db.kv_get(season.OUTAGE_KV, []) or []
        if not wins:
            return []
        hold = await self.db.kv_get(season.HOLD_KV, None)
        new, act, wid = season.outage_step(wins, hold, _now())
        if new != wins:
            await self.db.kv_set(season.OUTAGE_KV, new)
        w = next((x for x in new if x["id"] == wid), {})
        if act == "pause":
            _, start, end, back = season.window_times(w)
            await self.db.kv_set(season.SNAP_KV, await season.snapshot(self.db))
            await self.db.kv_set(season.HOLD_KV, {"since": now_iso(), "by": "outage schedule", "window": wid,
                                                  "until": back.isoformat(timespec="minutes")})
            await self.log("season", f"Automations paused for the game outage {start:%Y-%m-%d %H:%M}–{end:%H:%M} UTC; they "
                                     f"resume by themselves at {back:%H:%M} UTC (evacuations keep running).", "warning", notify=True)
            return ["paused for the outage"]
        if act == "resume":
            await self.db.kv_set(season.HOLD_KV, None)
            await self.log("season", "Automations resumed after the scheduled game outage. Check Dashboard › Story for news.",
                           "warning", notify=True)
            return ["resumed after the outage"]
        return []

    async def station_jobs_pass(self) -> list[str]:
        """Station jobs (stations.py): read the boards and your jobs when due, then work the job handed to the runner."""
        from . import stations
        return await stations.run_pass(self)

    async def season_snapshot_pass(self) -> list[str]:
        """The pre-change copy (season.py), daily (every few hours in the season's last week); never while held, so it
        keeps the galaxy as it was."""
        from . import season
        # the copy is megabytes: its row's write time says how old it is without reading it
        hours = season.snap_hours(await self.db.kv_get("overview", {}))
        if (_ts(await self.db.kv_updated(season.SNAP_KV)) or _now() - timedelta(days=30)) > _now() - timedelta(hours=hours):
            return []
        await self.db.kv_set(season.SNAP_KV, await season.snapshot(self.db))
        return []

    async def _let_off_riders(self, st: dict, job: dict) -> bool:
        """Before a carrier's trip: members of another fleet riding it that this trip would carry away from their fleet
        (fleets.foreign_riders) are let off where it is first; the loadout pass then brings them home. True when steps
        were added ahead of this one (it runs after them)."""
        from . import fleets as fl
        body, path = st.get("body") or {}, str(st.get("path") or "")
        if st.get("riders_checked") or not body.get("destination") or not (
                (body.get("command") == "travel" and path.startswith("/devices/")) or path.endswith("/travel")):
            return False
        st["riders_checked"] = True
        carrier = path.split("/")[2] if path.startswith("/devices/") else st.get("wait_device") or job.get("device")
        if not carrier:
            return False
        riders = fl.foreign_riders(carrier, body["destination"], await self.devices(), await self.fleets(), job)
        if not riders:
            return False
        add = fl.let_off_steps(carrier, riders)
        i = job["idx"]
        for s2 in job["steps"][i:]:
            if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] >= i:
                s2["seq0_from"] += len(add)
        job["steps"][i:i] = add
        st["tries"] -= 1
        await self.log(job["rule"], f"{job['title']}: {carrier} lets off {', '.join(x['code'] for x in riders)} before "
                                    f"leaving for {body['destination']} (another fleet's members)", "warning")
        await self._update(job)
        return True

    async def _advance(self, job_id: str) -> None:
        job = await self._get(job_id)
        if job and not job.get("forced") and not (job.get("meta") or {}).get("through_hold") and await self.held():
            return   # paused for a season change: picks up again when you resume
        # only jobs you started print on vessels (and a simulation run's, in its virtual galaxy)
        tok = HAND_JOB.set(bool(job and (job.get("forced") or (job.get("meta") or {}).get("sim"))))
        try:
            await self._advance_job(job)
        finally:
            HAND_JOB.reset(tok)

    async def _advance_job(self, job: dict | None) -> None:
        while job and job["status"] in ("running", "waiting"):
            if job["idx"] >= len(job["steps"]):
                job["status"] = "done"
                job["finished_at"] = now_iso()
                skipped = sum(1 for s in job["steps"] if s["status"] == "skipped")
                await self._update(job)
                # an automated job's "finished" is routine: born read (Joe 2026-12-03, 469 of 500 unread notices in 3.5 h
                # were these); one you started yourself (a command chain, meta "by") still shows as unread
                mine = job.get("rule") == "chain" or bool((job.get("meta") or {}).get("by"))
                await self.log(job["rule"], f"finished: {job['title']}" + (f" ({skipped} step(s) skipped)" if skipped else ""),
                               notify=True, read=not mine)
                if (job.get("meta") or {}).get("sim"):   # a run's clock runs fast: its next step now, not next tick
                    self.sim_kick()
                return
            st = job["steps"][job["idx"]]
            if st["status"] in ("waiting", "confirm"):
                return  # on_event / tick will move it on (a held trip: your Confirm)
            if st["status"] in ("done", "skipped"):
                job["idx"] += 1
                continue
            st["tries"] += 1
            st["started_at"] = now_iso()
            st["seq0"] = await self._max_seq()
            if st["method"] == "WAIT":
                # nothing to send: just wait for an event, counting from an earlier step if asked
                ref = st.get("seq0_from")
                if isinstance(ref, int) and 0 <= ref < len(job["steps"]):
                    st["seq0"] = job["steps"][ref].get("seq0", st["seq0"])
                # a trip this job sent: wait at least until the game's ETA (+30 min) — a ~500 ly surge outlasts the
                # default hour (seen live 2026-10-10: Surveyors' wait timed out mid-surge, the deploys then failed)
                eta = _ts((job.get("etas") or {}).get(st.get("wait_device") or job.get("device") or ""))
                if eta:
                    st["timeout"] = max(st.get("timeout", STEP_TIMEOUT), (eta - _now()).total_seconds() + 1800)
                ok, resp, err = True, None, None
            else:
                if await self._skip_wasted(st, job):
                    await self._update(job)
                    continue   # already aboard, or a refusal that keeps coming back (wasted.py): nothing sent
                if await self._relay_drop_spot(st, job):
                    continue   # the carrier flies to an L4/L5 point first
                if st.get("meet") and await self._meet(st, job):
                    continue   # already beside it (or it can't be found): no trip
                no_spot = None
                if st.get("to_entry") or st.get("entry_of"):
                    no_spot = await self._to_entry(st, job)
                    if no_spot is True:
                        continue   # already there: no trip
                    if no_spot and st.get("to_entry") and await self._skip_stop(st, job, no_spot):
                        continue   # a relay run goes on to its next stop
                if await self._let_off_riders(st, job):
                    continue   # other fleets' members get off first; this trip goes out after them
                moved = await self._replan_if_moved(st)
                if moved is None:
                    return   # its device is still flying somewhere (or its place isn't known yet): next tick
                why = await self._beyond_sector(st, job)
                if why:   # beyond the sector range: never sent (owner 2026-11-14), the job stops here
                    await self._block_far(job, st, why)
                    return
                far = no_spot or await self._too_far(st)
                if far and not no_spot:
                    far += await self._lift(st)
                far = far or await self._dark_destination(st, job)
                if far:
                    ok, resp, err = False, None, far
                else:
                    exit_via = await self.plan_via(st, job) or st.get("exit_via")
                    if await self._ramp_legs(st, job):
                        continue   # to the entry point where it lands, then on via the off-ramp
                    if await self._hop_unsettled(st, job):
                        return   # the surge hop before it hasn't landed in the game's eyes yet: next tick
                    ok, resp, err = await self.send(st["method"], st["path"], st["body"], f"auto: {st['desc']}")
                    if not ok and "loop detected" in (err or "").lower() and await self._hop_legs(st, job):
                        await self.log(job["rule"], f"{job['title']}: via {', '.join(exit_via or st['body'].get('via') or [])} refused ({err}); "
                                                    "hopping there first", "warning")
                        continue   # the surge hops inside the system go first, each a trip of its own
                    busy = SERVER_RE.search(err or "") or BUSY_RE.search(err or "")   # struggling server, device mid-trip: the same
                    # trip later (live 2026-11-11: F7E30727's via got a 503, the fallback dropped it, the retry cruised 499 AU)
                    if not ok and exit_via and not busy:   # refused: the route without the surge spots
                        await self.log(job["rule"], f"{job['title']}: via {', '.join(exit_via)} refused ({err}); "
                                                    "the game's own route", "warning")
                        from .hubroute import waypoints
                        rest = waypoints([st["hub_via"]], str(st["body"].get("destination") or "")) if st.get("hub_via") else []
                        st["body"].pop("via", None)
                        if rest:
                            st["body"]["via"] = rest
                        st["exit_via"] = None
                        ok, resp, err = await self.send(st["method"], st["path"], st["body"], f"auto: {st['desc']}")
                    if not ok and st.get("hub_via") and not busy:   # the waypoint refused: the direct route, as planned
                        await self.log(job["rule"], f"{job['title']}: via {st['hub_via']} refused ({err}); going direct",
                                       "warning")
                        st["body"].pop("via", None)
                        st["hub_via"] = None
                        ok, resp, err = await self.send(st["method"], st["path"], st["body"], f"auto: {st['desc']}")
            st["response"] = resp if isinstance(resp, (dict, list)) else None
            if ok and st.get("scan_star") and isinstance(resp, dict) and resp.get("planets") is not None:
                # a system scan a job made (a season rescan): kept like the arrival rule's, entry point to the catalog
                await self.db.execute("INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                                      (st["scan_star"], json.dumps(resp), now_iso()))
                await self.note_entry_point(st["scan_star"], resp.get("entry_point"))
            if ok and job["rule"] == "chain" and self.worker:   # a chain you started: its devices refreshed right away
                self.worker.after_order(st["path"], st["body"], resp)
            elif (ok and self.worker and st.get("method") == "POST" and str(st.get("path") or "").startswith("/devices/")
                  and (st.get("body") or {}).get("command") in ("attach", "detach") and (st.get("body") or {}).get("device")
                  and not (job.get("meta") or {}).get("sim")):
                # on the cached list now, so the next pass doesn't plan from a carrier that still shows its old riders
                await self.worker.note_tow(st["path"].split("/")[2], str(st["body"]["device"]),
                                           st["body"]["command"] == "attach")
            if ok and isinstance(resp, dict):
                # long trips: wait at least until the game's own ETA (+30 min) before giving up — this step, and the
                # job's later waits for the same device (travel answers: arrives_at, or a route's time_seconds)
                eta = _trip_eta(resp)
                if eta:
                    st["timeout"] = max(st.get("timeout", STEP_TIMEOUT), (eta - _now()).total_seconds() + 1800)
                    if (st.get("body") or {}).get("command") == "travel" and str(st.get("path") or "").startswith("/devices/"):
                        job.setdefault("etas", {})[st["path"].split("/")[2]] = eta.isoformat(timespec="seconds")
                    if (st.get("body") or {}).get("command") == "travel" or "/travel" in str(st.get("path") or ""):
                        st["eta"] = eta.isoformat(timespec="seconds")
                        await self.log(job["rule"], f"{job['title']}: {st['desc']} — expected {eta_text(eta)}")
            if ok and (st.get("body") or {}).get("command") == "travel" and str(st.get("path") or "").startswith("/devices/"):
                job.setdefault("trips", {})[st["path"].split("/")[2]] = st["body"].get("destination")
            if (not ok and (st.get("body") or {}).get("command") == "deploy"
                    and "already deployed" in (err or "").lower()):
                # seen live (2026-10-04, Surveyors fleet): drones already out — that's what the step wanted
                ok, st["note"] = True, err
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") in ("deactivate", "withdraw", "clear_directive", "release")
                    and re.search(r"nothing to deactivate|not deployed|not launched|no directive|not adopted", (err or "").lower())):
                # stopping something that isn't running (stowed, already idle, never launched): what the step wanted
                ok, st["note"] = True, err
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") == "travel" and "not deployed" in (err or "").lower()
                    and str(st.get("path") or "").startswith("/devices/")):
                # seen live (2026-10-15, Surveyor 3 recall): a controller already stowed in its vessel was told to fly
                # to it and board. Aboard something already: nothing to fly — its waits for this trip are dropped
                code = st["path"].split("/")[2]
                devs_now = await self.devices()
                cur = next((d for d in devs_now if d.get("device_code") == code), {})
                if not (cur.get("stowed_in_device_code") or cur.get("attached_to_device_code")):
                    # the cached list may lag the game (live 2026-11-14, Surveyor 9: 599B65A6's board trip failed
                    # "Device is not deployed" and the cache named no vessel): ask the game where it is
                    try:
                        cur = {**cur, **(await self.api.get(f"/devices/{code}") or {})}
                    except ApiError:
                        pass
                host = next((d for d in devs_now if d.get("device_code") == (cur.get("stowed_in_device_code")
                                                                             or cur.get("attached_to_device_code"))), {})
                fleet_tags = {x for x in cur.get("tags") or [] if x.startswith("fleet:")}
                # only aboard a carrier of its own fleet counts (aboard another fleet's vessel, it still has to move)
                if host and fleet_tags & set(host.get("tags") or []):
                    ok, st["note"] = True, f"{err} — already aboard {cur.get('stowed_in_device_code') or cur.get('attached_to_device_code')}"
                    st["wait"] = []
                    for s2 in job["steps"][job["idx"] + 1:]:
                        if s2.get("method") == "WAIT" and s2.get("wait_device") == code and s2.get("status") == "pending":
                            s2["status"], s2["note"] = "skipped", "already aboard"
            if (not ok and (st.get("body") or {}).get("command") in ("travel", "stow", "attach")
                    and re.search(r"while (scanning|searching)", (err or "").lower()) and not st.get("scan_retry")
                    and str(st.get("path") or "").startswith("/devices/")):
                # live 2026-10-16 (Miner_3, Miner_4): a drone started a scan after the job was planned. Wait for it
                # to finish (scan.completed / search.completed), then try once more
                code = st["body"].get("device") if st["body"].get("command") == "attach" else st["path"].split("/")[2]
                w = step(f"wait for {code} to finish its scan", "", None, method="WAIT",
                         wait=["scan.completed", "search.completed"], timeout=3600)
                w["wait_device"] = code
                again = step(st["desc"], st["path"], dict(st["body"]), wait=list(st.get("wait") or []),
                             timeout=st.get("timeout", STEP_TIMEOUT), critical=st.get("critical", False),
                             match=dict(st.get("match") or {}))
                again["wait_device"], again["scan_retry"] = st.get("wait_device"), True
                job["steps"][job["idx"] + 1:job["idx"] + 1] = [w, again]
                for s2 in job["steps"][job["idx"] + 3:]:
                    if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] > job["idx"]:
                        s2["seq0_from"] += 2
                ok, st["note"] = True, f"{err} — waiting for {code}'s scan, then again"
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") == "attach" and "already attached" in (err or "").lower()
                    and str(st.get("path") or "").startswith("/devices/")):
                # seen live (2026-10-15, Prospector 4, Miner_3): "Target device is already attached to a carrier".
                # Attached to this carrier or another of its fleet: that's what the step wanted. Attached to another
                # carrier: that carrier detaches it (a deploy only frees a stowed device; the game answers "already
                # deployed", live 2026-10-20 at FALQUORYX). The device list names no carrier: deploy it, then attach again
                carrier, code = st["path"].split("/")[2], st["body"].get("device")
                devs_now = await self.devices()
                by_now = {d.get("device_code"): d for d in devs_now}
                other = (by_now.get(code) or {}).get("attached_to_device_code")
                if not other:
                    # the cached list may lag the game (live 2026-11-14, Chaser_1: D754E016 sat on 93829E9A itself, the
                    # cache named no carrier, and the deploy failed "Cannot deploy a mining rig"): look at the carriers'
                    # lists, then ask the game
                    other = next((d.get("device_code") for d in devs_now
                                  if any(a.get("device_code") == code for a in d.get("attached_devices") or [])), None)
                if not other:
                    try:
                        other = (await self.api.get(f"/devices/{code}") or {}).get("attached_to_device_code")
                    except ApiError:
                        other = None
                fleet_tags = {x for x in (by_now.get(carrier) or {}).get("tags") or [] if x.startswith("fleet:")}
                if other and (other == carrier or fleet_tags & set((by_now.get(other) or {}).get("tags") or [])):
                    ok, st["note"] = True, f"{err} — already attached to {other}, a carrier of this fleet"
                    st["wait"] = []
                else:
                    if other and other in by_now:
                        dep = step(f"{other}: detach {code} (for {carrier} to attach it)", f"/devices/{other}",
                                   {"command": "detach", "device": code}, timeout=SHORT_TIMEOUT, critical=True)
                    else:
                        dep = step(f"deploy {code} out of {other or 'the carrier it is on'} (for {carrier} to attach it)",
                                   f"/devices/{code}", {"command": "deploy"}, wait=["device.deployed"], timeout=SHORT_TIMEOUT,
                                   critical=True)
                        dep["wait_device"] = code
                    again = step(st["desc"], st["path"], dict(st["body"]), wait=list(st.get("wait") or []),
                                 timeout=st.get("timeout", STEP_TIMEOUT), critical=st.get("critical", False))
                    again["wait_device"], again["no_retry_attach"] = st.get("wait_device"), True
                    if not st.get("no_retry_attach"):
                        job["steps"][job["idx"] + 1:job["idx"] + 1] = [dep, again]
                        for s2 in job["steps"][job["idx"] + 3:]:
                            if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] > job["idx"]:
                                s2["seq0_from"] += 2
                        ok, st["note"] = True, (f"{err} — on {other}: detaching it first" if other and other in by_now
                                                else f"{err} — on {other or 'a carrier outside the fleet'}: deploying it first")
                        st["wait"] = []
            m_short = re.search(r"insufficient (\w+) at location: need ([\d.]+), have ([\d.]+)", (err or "").lower())
            lg_req = str(((job.get("meta") or {}).get("logistics") or {}).get("req") or "")
            moving = lg_req.startswith(("return:", "consolidate:", "evacuate:"))
            # any other delivery goes on with what's there when that's at least half of what it came for (Joe
            # 2027-01-02): the pile was shared out or used up since the plan; a smaller load isn't worth the trip
            # (not a contract's or trade's price: its fulfill in the same job needs all of it)
            half = bool(m_short) and bool(lg_req) and not moving and not lg_req.startswith(("contract:", "trade:")) \
                and float(m_short.group(3)) >= max(1.0, float(m_short.group(2)) / 2)
            if (not ok and m_short and (st.get("body") or {}).get("command") == "collect_resources" and (moving or half)):
                # moving a pile home: someone took part of it since the plan (an AMI ferry, live 2026-10-20 at
                # ALPHARDAN-BELT-1). Load what's there instead; stop only when nothing is left to load
                res = {k: v for k, v in dict(st["body"].get("resources") or {}).items()}
                key = next((k for k in res if k.lower() == m_short.group(1)), None)
                if key is not None and (st.get("short_retries") or 0) < 5:
                    have = math.floor(float(m_short.group(3)))
                    if have >= 1:
                        res[key] = have
                    else:
                        res.pop(key)
                    if res:
                        again = step(st["desc"], st["path"], {**st["body"], "resources": res}, wait=list(st.get("wait") or []),
                                     timeout=st.get("timeout", STEP_TIMEOUT), critical=st.get("critical", False))
                        again["wait_device"], again["short_retries"] = st.get("wait_device"), (st.get("short_retries") or 0) + 1
                        job["steps"][job["idx"] + 1:job["idx"] + 1] = [again]
                        for s2 in job["steps"][job["idx"] + 2:]:
                            if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] > job["idx"]:
                                s2["seq0_from"] += 1
                        ok, st["note"] = True, f"{err} — loading what is there"
                        st["wait"] = []
            if not ok and "already at destination" in (err or "").lower():
                ok, st["note"] = True, err  # nothing to do: count it as done and move on
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") == "detach"
                    and "not attached to this carrier" in (err or "").lower()):
                # seen live: carriers let go of their cargo on arrival, so the device is already off — that's the goal
                ok, st["note"] = True, err
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") == "start_mining"
                    and "already mining" in (err or "").lower()):
                # live 2026-11-16 (Chaser_1 at RENGRELOR-OBJ-1): a second job sent to rigs the first had started: the goal
                ok, st["note"] = True, err
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") == "stow"
                    and "already stowed" in (err or "").lower()):
                # seen live (2026-10-06, Surveyors recall): the drone was already aboard — that's what the step wanted
                ok, st["note"] = True, err
                st["wait"] = []
            if not ok and (st.get("body") or {}).get("command") == "compact" and _already_compact(err):
                # the device is already compacted (or folding): that's what the step wanted. Still folding: keep
                # waiting for device.compacted; done: move on
                ok, st["note"] = True, err
                if "compacting" not in (err or "").lower():
                    st["wait"] = []
                    from .modular import remember   # so the next pass sends the carrier instead of compacting again
                    await remember(self.db, st["path"].split("/")[2], True, now_iso())
            if not ok and (st.get("body") or {}).get("command") == "unfurl" and _already_unfurled(err):
                ok, st["note"] = True, err   # already unfolded (or unfolding: then keep waiting for device.unfurled)
                if "unfurling" not in (err or "").lower():
                    st["wait"] = []
                from .modular import remember
                await remember(self.db, st["path"].split("/")[2], False, now_iso())
            if not ok and re.match(r"^/locations/[^/]+/events/[^/]+$", st.get("path") or "") \
                    and "already completed" in (err or "").lower():
                # seen live (2026-10-08): "Event already completed by this account" — the contract is done (by an
                # earlier try, or by hand): that's the goal, so the run collects its rewards and goes home
                ok, st["note"] = True, err
                st["wait"] = []
                from .gameevents import DONE_KV
                done = await self.db.kv_get(DONE_KV, {}) or {}
                done[st["path"].rsplit("/", 1)[1]] = now_iso()
                await self.db.kv_set(DONE_KV, done)
            if (not ok and (st.get("body") or {}).get("command") == "change_owner"
                    and "already belongs to that replicant" in (err or "").lower()):
                # seen live (2026-10-06): a second owner pass for a device the first had already moved
                ok, st["note"] = True, err
                st["wait"] = []
            if (not ok and (st.get("body") or {}).get("command") == "activate"
                    and re.search(r"\balready (active|activated|on|relaying)\b", (err or "").lower())):
                # live 2026-12-02: "Relay is already active" stopped 442BA858's relay run at DREGWEW, and it flew its
                # four other relays 340 ly back to SOLARES: switched on is what the step wanted
                ok, st["note"] = True, err
                st["wait"] = []
            if (not ok and job.get("rule") == "auto_survey" and (st.get("body") or {}).get("command") == "travel"
                    and "no moon at this location" in (err or "").lower()):
                # live 2026-11-17 (CHAOPHRA): a planet's moon_count is an estimate until the planet is scanned
                # (moons_total_estimated), so survey_targets names moons that don't exist. Nothing to scan there:
                # skip its scan and remember it surveyed, so no later survey goes there again
                dest = str(st["body"].get("destination") or "")
                ok, st["note"] = True, f"{err} — no such moon, skipped"
                st["wait"] = []
                for s2 in job["steps"][job["idx"] + 1:job["idx"] + 2]:
                    if (s2.get("status") == "pending" and s2.get("path") == st.get("path")
                            and (s2.get("body") or {}).get("command") in ("scan", "search")):
                        s2["status"], s2["note"] = "skipped", f"no moon at {dest}"
                if dest:
                    await self.db.kv_merge("surveyed", {dest: now_iso()}, keep=True)
            if not ok and "no kuiper belt at this location" in (err or "").lower():
                # live 2026-12-01 (XANRANIS): a star without a Kuiper belt; devices pinned there go to its Oort cloud
                await self.learn_no_kuiper(str((st.get("body") or {}).get("destination") or ""))
            if not ok and (st.get("body") or {}).get("command") == "attach" and "cannot attach a large device" in (err or "").lower():
                await self.learn_no_attach(str((st.get("body") or {}).get("device") or ""))
            if not ok and (st.get("body") or {}).get("command") == "activate" and REFUSED_WARD in (err or "").lower():
                await self.learn_ward_refused(str(st.get("path") or "").rsplit("/", 1)[-1])
            if not ok and "device not found" in (err or "").lower():
                await self._drop_lost(str(st.get("path") or ""))
                if (st.get("body") or {}).get("command") in ("attach", "stow"):
                    # the cargo is gone from the game (a print there used it as a component): carry the rest
                    have = {str(d.get("device_code") or "").upper() for d in await self.devices()}
                    lost_ = {c for c in step_codes(st) if c not in have}
                    carrier = str((st.get("body") or {}).get("target") or job.get("device") or "").upper()
                    dropped = drop_cargo(job, lost_, "gone from the game, likely used in a print") \
                        if lost_ and carrier not in lost_ else []
                    if dropped:
                        st["status"], st["error"], st["quiet"] = "skipped", err, True
                        await self.log(job["rule"], f"{job['title']}: {', '.join(dropped)} gone from the game (likely "
                                                    f"used in a print); carrying the rest", "info")
                        await self._update(job)
                        continue
            if not ok and NOT_HERE_RE.search(err or "") and (st.get("body") or {}).get("command") in ("attach", "stow") \
                    and not st.get("regathered"):
                # live 2026-12-02: seven jobs stopped on "Target device is not at the same location" (a device that had
                # moved on, or rode another carrier). Both are read from the game first, then: still arriving → wait;
                # same system → the carrier goes to it once; riding something else → it's left alone for an hour.
                fix = await self._not_here(st, job, err)
                if fix == "again":
                    await self._update(job)
                    continue
                if fix == "wait":
                    job["status"] = "waiting"
                    await self._update(job)
                    return
                err = fix or err
            if not ok and m_short and (st.get("body") or {}).get("command") == "collect_resources":
                # what the plan believed the pile held, kept in the error so it outlives the job (Joe 2027-01-02)
                pile = st["desc"].rsplit(" at ", 1)[1] if " at " in st["desc"] else None
                seen = next(((g.get("seen") or {}) for g in ((job.get("meta") or {}).get("logistics") or {}).get("legs") or []
                             if g.get("pile") == pile and "seen" in g), None)
                q = next((v for k, v in (seen or {}).items() if k.lower() == m_short.group(1)), None)
                if q is not None:
                    err = f"{err} (the plan saw {q:g} there)"
            if not ok:
                hint = next((h for k, h in (st.get("hint") or {}).items() if k in (err or "").lower()), None)
                st["error"] = err = f"{err} — {hint}" if hint else err
                held = re.search(r"rate limited(?: for|: this kind of request is refused for another) (\d+) s", err or "")
                if held and int(held.group(1)) > 60 and st["tries"] < SERVER_TRIES:
                    # this endpoint's own limit (api.LONG_RETRY): the step waits it out, nothing else is held up
                    st["status"] = "retrying"
                    st["retry_at"] = (_now() + timedelta(seconds=int(held.group(1)) + 5)).isoformat(timespec="seconds")
                    job["status"] = "waiting"
                    await self._update(job)
                    if st["tries"] == 1:
                        await self.log(job["rule"], f"{job['title']}: '{st['desc']}' — the game limits this kind of request; "
                                                    f"trying again in {int(held.group(1)) // 60 + 1} min", "warning")
                    return
                if st["tries"] < 2 and re.search(r"\brate.?limit|too many requests", (err or "").lower()):
                    await self._update(job)
                    return  # retry on next tick
                if st["tries"] < SERVER_TRIES and SERVER_RE.search(err or ""):
                    st["status"] = "retrying"
                    st["retry_at"] = (_now() + timedelta(seconds=SERVER_RETRY_S)).isoformat(timespec="seconds")
                    job["status"] = "waiting"
                    await self._update(job)
                    if st["tries"] == 1:
                        await self.log(job["rule"], f"{job['title']}: '{st['desc']}' — {err}; the game server is "
                                                    f"struggling, trying again every {SERVER_RETRY_S // 60} min")
                    return
                if BUSY_RE.search(err or "") and (st["tries"] < BUSY_TRIES or await self._still_moving(st)) \
                        and not await self._off_course(st, job):
                    # the game refuses while something is still on its way ("Cannot deploy while replicant is
                    # travelling"): try again in a few minutes instead of skipping it
                    eta = await self._moving_eta(st)
                    when = max(eta + timedelta(seconds=60), _now() + timedelta(seconds=60)) if eta \
                        else _now() + timedelta(seconds=BUSY_RETRY_S)
                    st["status"], st["retry_at"] = "retrying", when.isoformat(timespec="seconds")
                    st["busy"] = True   # a trip's retry first looks whether it has landed (_landed_already)
                    job["status"] = "waiting"
                    await self._update(job)
                    if eta and st.get("logged_eta") != eta.isoformat(timespec="minutes"):
                        st["logged_eta"] = eta.isoformat(timespec="minutes")
                        await self.log(job["rule"], f"{job['title']}: '{st['desc']}' — {err}; still on its way, expected "
                                                    f"{eta_text(eta)} — trying again then")
                    elif not eta and st["tries"] == 1:
                        await self.log(job["rule"], f"{job['title']}: '{st['desc']}' — {err}; trying again every "
                                                    f"{BUSY_RETRY_S // 60} min")
                    return
                if (st.get("body") or {}).get("command") == "deposit_resources" and EMPTY_HOLD_RE.search(err or "") \
                        and not any(x.get("status") == "done" and (x.get("body") or {}).get("command") == "collect_resources"
                                    and x.get("path") == st.get("path") for x in job["steps"][:job["idx"]]):
                    # a hold planned from a stale device list that was emptied already (live 2026-11-23, five jobs
                    # stopped "Cargo is empty"): nothing to unload is the unload done. A hold this job loaded still stops.
                    st["status"] = "skipped"
                    await self.log(job["rule"], f"{job['title']}: '{st['desc']}': the hold was already empty", "info")
                    job["idx"] += 1
                    await self._update(job)
                    continue
                if INTERNAL_RE.search(err or ""):
                    self._note_server_fail(st, job)
                if broken.is_broken_error(err):
                    await self._note_broken(st, job, err)
                if not job.get("forced") and not (job.get("meta") or {}).get("by"):
                    await self._note_refusal(st, job, err)
                if st["critical"]:
                    st["status"] = "failed"
                    job["status"] = "failed"
                    await self._update(job)
                    await self.log(job["rule"], f"stopped: {job['title']} — {st['desc']} failed: {err}{ownership_hint(err)}", stop_level(job), notify=True, job=job)
                    return
                st["status"] = "skipped"
                if st.get("extra_unit"):
                    # a later unit of a deal bought several times: its price isn't all there yet (live 2026-10-28: 5 of
                    # 50 propulsors at ALKALAROPS-OORT, three refusals stopped the job). Skip the other units; they stay
                    # approved for the next delivery (logistics.settle_trades)
                    rest = [x for x in job["steps"][job["idx"] + 1:] if x.get("extra_unit") and x.get("path") == st.get("path")
                            and x.get("status") == "pending"]
                    for x in rest:
                        x["status"], x["error"] = "skipped", err
                    bought = sum(1 for x in job["steps"] if x.get("path") == st.get("path") and x.get("status") == "done")
                    await self.log(job["rule"], f"{job['title']}: {st['desc'].split(' at ')[0]}: bought {bought} of "
                                                f"{bought + 1 + len(rest)} ({err}); the rest stays approved")
                    job["idx"] += 1
                    while job["idx"] < len(job["steps"]) and job["steps"][job["idx"]] in rest:
                        job["idx"] += 1
                    await self._update(job)
                    continue
                # a tag change for a device the game no longer has (live 2026-12-02: four contract leftovers "back to
                # spare" stopped on "Device not found": the contract had used them up): nothing left to retag
                gone_tag = st.get("method") == "PATCH" and "device not found" in (err or "").lower()
                if gone_tag:
                    st["quiet"] = True
                quiet = bool(QUIET_SKIP_RE.search(err or "")) or gone_tag
                sg = SALVAGE_GONE_RE.search(err or "")
                if sg and job["rule"] == "salvage_when_depleted" and job.get("meta", {}).get("salvage"):
                    from .salvage import body_of
                    body = body_of(job["meta"]["salvage"])
                    sgone = await self.db.kv_get("salvage_gone", {}) or {}
                    sgone[body] = sorted(set(sgone.get(body) or []) | {sg.group(1).lower()})
                    await self.db.kv_set("salvage_gone", sgone)
                gone = str((st.get("body") or {}).get("destination") or "")
                if GONE_OBJECT_RE.search(err or "") and str(st.get("desc") or "").endswith("(its at: pin)") and gone:
                    # the object it was pinned to is gone (live 2026-11-10, after the Season 4 time skip: 3 propulsors
                    # pinned to SOLARES-OBJ-6, refused every pass): the pin goes, so it's never sent there again
                    code = str(st.get("path") or "").split("/")[2]
                    await self.send("PATCH", f"/devices/{code}", {"configuration": {"remove_tags": [f"at:{gone.lower()}"]}},
                                    f"auto: unpin {code} from {gone} (gone)")
                    err = f"{err}; {gone} is gone, so its at: pin is removed"
                await self.log(job["rule"], f"{job['title']}: skipped '{st['desc']}' ({err}){ownership_hint(err)}",
                               "info" if quiet else "alert")
                job["idx"] += 1
                done_steps = [x for x in job["steps"][:job["idx"]] if x["method"] != "WAIT" and not x.get("extra_unit")
                              and not QUIET_SKIP_RE.search(str(x.get("error") or "")) and not x.get("quiet")]
                last3, last6 = done_steps[-3:], done_steps[-6:]
                if ((len(last3) == 3 and all(x["status"] == "skipped" and x.get("error") == err for x in last3))
                        or (len(last6) == 6 and all(x["status"] == "skipped" for x in last6))):
                    job["status"] = "failed"
                    await self._update(job)
                    await self.log(job["rule"], f"stopped: {job['title']} — 3 steps in a row failed with: {err}{ownership_hint(err)}", stop_level(job), notify=True, job=job)
                    return
                await self._update(job)
                continue
            if st["wait"]:
                wait_dev = st.get("wait_device") or job.get("device")
                if await self._already_happened(st, wait_dev) or (st["method"] == "WAIT" and await self._arrived_now(st, job)):
                    st["status"] = "done"
                    job["idx"] += 1
                else:
                    st["status"] = "waiting"
                    job["status"] = "waiting"
                    await self._update(job)
                    return
            else:
                st["status"] = "done"
                job["idx"] += 1
            job["status"] = "running"
            await self._update(job)
            job = await self._get(job["id"])

    async def _moving_eta(self, st: dict) -> datetime | None:
        """When the device a refused step names (or the carrier it rides in, or the device a detach / stow names) is due
        to arrive, from the device list's travel info."""
        path = str(st.get("path") or "")
        if not path.startswith("/devices/"):
            return None
        by = {x.get("device_code"): x for x in await self.devices()}
        cands = [by.get(path.split("/")[2]), by.get(str((st.get("body") or {}).get("device") or "")),
                 by.get(str((st.get("body") or {}).get("target") or ""))]
        etas = []
        for d in [c for c in cands if c]:
            host = by.get(d.get("attached_to_device_code") or d.get("stowed_in_device_code") or "")
            for x in (d, host):
                tr = (x or {}).get("travel") or {}
                t = _ts(tr.get("final_arrives_at") or tr.get("arrives_at"))
                if t and t > _now() - timedelta(seconds=TRIP_GRACE_S):   # due, or only just overdue
                    etas.append(t)
        return max(etas) if etas else None

    async def components_used(self, codes: list[str], what: str) -> None:
        """A print started (or finished) using these devices as components: loadout jobs that meant to carry them drop
        them now, before a carrier flies out for them (drop_cargo)."""
        codes_ = {str(c).upper() for c in codes or [] if c}
        if not codes_:
            return
        jobs = await self.jobs()
        changed = []
        for j in jobs:
            if drop_cargo(j, codes_, f"used in a {what} print"):
                changed.append(j)
        if changed:
            await self.save_jobs(jobs)
            for j in changed:
                await self.log(j["rule"], f"{j['title']}: dropped what a {what} print used as components", "info")

    async def _drop_lost(self, path: str) -> None:
        """Joe 2026-11-30: Chaser_4's freighters, gone from the game's list at XANDUNYR-OBJ-18, stayed on the fleet card
        as "in transit" for the 12 h unlisted devices are kept. A command to a device kept that way that the game answers
        "Device not found" settles it: the device leaves the cached list at once."""
        m = re.match(r"/devices/([0-9A-Fa-f]{6,})(?:/|$)", path)
        if not m:
            return
        code = m.group(1)
        lock = getattr(self.worker, "devices_lock", None) if self.worker else None
        async def drop() -> None:
            devs = await self.db.kv_get("devices", []) or []
            if any(d.get("device_code") == code and d.get("unlisted") for d in devs):
                await self.db.kv_set("devices", [d for d in devs if d.get("device_code") != code])
        if lock:
            async with lock:
                await drop()
        else:
            await drop()

    async def _still_moving(self, st: dict) -> bool:
        """A refused step whose device (or the carrier it rides in) is still on a long trip: keep retrying past the usual
        3 h until that trip's ETA (+30 min) (seen live 2026-10-11: a detach after a ~500 ly carry gave up mid-surge)."""
        from .loadouts import in_transit
        eta = await self._moving_eta(st)
        if not eta or _now() > eta + timedelta(seconds=TRIP_GRACE_S):
            return False
        path = str(st.get("path") or "")
        if not path.startswith("/devices/"):
            return False
        by = {x.get("device_code"): x for x in await self.devices()}
        d = by.get(path.split("/")[2])
        target = (st.get("body") or {}).get("device")   # detach / attach name the carried device
        return any(x and in_transit(x, by) for x in (d, by.get(target or "")))

    async def _trip_device(self, st: dict) -> str | None:
        """The device a travel step moves: /devices/X {command: travel} moves X; /replicants/R/travel moves R's host
        vessel (live 2026-10-30: a repair patrol sent 5DF3161B by its replicant from ISOLITHOR-1-L4 to ISOLITHOR-BELT-1,
        and with no surge hop planned for replicant trips it cruised 499 AU, 56 min). None for any other step."""
        body, path = st.get("body") or {}, str(st.get("path") or "")
        if path.startswith("/devices/") and body.get("command") == "travel":
            return path.split("/")[2]
        if not (path.startswith("/replicants/") and path.endswith("/travel")):
            return None
        if st.get("wait_device"):
            return str(st["wait_device"])
        r = path.split("/")[2]
        return next((x.get("device_code") for x in await self.devices()
                     if (x.get("hosting_replicant") or {}).get("replicant_code") == r), None)

    @staticmethod
    def _travel_body(path: str, dest: str) -> dict:
        """A travel step's body for `path`: a replicant's /travel takes no command."""
        return {"destination": dest} if path.startswith("/replicants/") else {"command": "travel", "destination": dest}

    async def plan_via(self, st: dict, job: dict) -> list[str]:
        """A device trip's waypoints, set once in the step's body `via`: the surge spots (_exit_via) first, then any hub
        waypoint (_hub_via), then the off-ramp. A spot in another system than the stop before it gets
        its star first (live 2026-10-24: "Cannot travel directly from CAELZAROR to ISOLITHOR-KUIPER (different systems)"),
        and a destination in another system than the last waypoint gets its star last (live 2026-10-26: "Cannot travel
        directly from ISOLITHOR-KUIPER to KHAZENEN-BELT-1"). Returns the surge spots."""
        from . import hubroute
        await self._gate_via(st, job)   # a wormhole gate sets `via` first: no surge hops, hub or off-ramp then
        exit_via = await self._exit_via(st, job)
        await self._hub_via(st, job)
        if exit_via:
            ramp = [x for x in exit_via if x == st.get("arrive_via")]
            hubs_ = [x for x in st["body"].get("via") or [] if x not in exit_via]
            code = await self._trip_device(st)
            d = next((x for x in await self.devices() if x.get("device_code") == code), None) or {}
            st["body"]["via"] = hubroute.waypoints(
                hubroute.stars_between(d.get("location") or "", [x for x in exit_via if x not in ramp] + hubs_ + ramp),
                str(st["body"].get("destination") or "").upper())
        return exit_via

    async def trip_via(self, device: str, dest: str, hand: bool = False) -> list[str]:
        """The waypoints the job runner would give `device`'s trip to `dest` (surge hops, a hub, the off-ramp). Nothing
        is logged."""
        return (await self.trip_plan(device, dest, hand))[0]

    async def trip_plan(self, device: str, dest: str, hand: bool = False) -> tuple[list[str], str | None]:
        """trip_via's waypoints, and the off-ramp one trip can't take: in a system whose surges land at its entry point
        the job runner splits the trip there (_ramp_legs: to the entry point, then on via the off-ramp). A hand-sent
        trip with such an off-ramp goes as a job too (live 2026-11-03: 5DF3161B and 2D6BFDF1, sent from DELTA to
        ISOLITHOR-BELT-1 by their travel forms, landed at ISOLITHOR-1-L4 and cruised 499 AU, 57 min)."""
        st = {"path": f"/devices/{device}", "body": {"command": "travel", "destination": dest}, "desc": ""}
        await self.plan_via(st, {"rule": None, "title": "", "hand": hand})
        if st["body"].get("via") == "direct":   # a straight cruise (_exit_via): no waypoints
            return ["direct"], None
        via = list(st["body"].get("via") or [])
        ramp = st.get("arrive_via")
        split = None
        if ramp in via and await self._hub_entry(star_of(ramp)):
            split = ramp
            # one trip can't take the off-ramp where surges land at the entry point (it cruises from there): leave it out
            via = via[:via.index(ramp)]
            while via and star_of(via[-1]) == star_of(ramp):
                via.pop()
            from . import hubroute
            via = hubroute.waypoints(via, dest.upper()) if via else []
        return via, split

    async def _hop_legs(self, st: dict, job: dict) -> bool:
        """A trip inside one system whose surge spots the game refused as a `via` (live 2026-10-27: F7E30727
        ISOLITHOR-1-L4 → ISOLITHOR-BELT-1 via ISOLITHOR-KUIPER: "Loop detected: already at ISOLITHOR", then cruised 499 AU
        for 57 min; from the belt to ISOLITHOR-1-L4 the same via was taken). Each spot becomes a trip of its own ahead of
        this one (a 30 s surge hop), and this one then cruises the rest.
        A replicant's trip (/replicants/{code}/travel, a hand-sent chain with the planned `via`) hops the same way.
        True when steps were added ahead of this one (it runs after them)."""
        body, path = st.get("body") or {}, str(st.get("path") or "")
        via = [x for x in body.get("via") or [] if "-" in x]
        rep = path.startswith("/replicants/")
        code = await self._trip_device(st)
        if not via or not code:
            return False
        dest = str(body.get("destination") or "").upper()
        d = next((x for x in await self.devices() if x.get("device_code") == code), None) or {}
        if star_of(d.get("location")) != star_of(dest) or any(star_of(x) != star_of(dest) for x in via):
            return False
        add = []
        for x in via:
            h = step(f"{code} → {x} (surge hop)", path, {"destination": x} if rep else {"command": "travel", "destination": x},
                     wait=["travel.arrived"],
                     match={"destination": x})
            h.update(wait_device=code, exit_checked=True, hub_checked=True, riders_checked=True)
            if add:
                h["from_spot"] = add[-1]["body"]["destination"]
            add.append(h)
        body.pop("via", None)
        st["exit_via"] = None
        st["from_spot"] = via[-1]
        i = job["idx"]
        for s2 in job["steps"][i:]:
            if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] >= i:
                s2["seq0_from"] += len(add)
        job["steps"][i:i] = add
        st["tries"] -= 1
        await self._update(job)
        return True

    async def _hop_unsettled(self, st: dict, job: dict) -> bool:
        """A trip that starts where the trip before it ended (`from_spot`: a surge hop's spot, or the entry point before
        the hop) goes only once the game shows the device standing there (live 2026-11-03: F7E30727 and 5DF3161B hopped
        ISOLITHOR-1-L4 → ISOLITHOR-KUIPER, and the trip on to ISOLITHOR-BELT-1, sent the moment the hop's arrival came
        in, was routed from ISOLITHOR-1-L4 and cruised 499 AU, 57 min, instead of 29 AU from the Kuiper belt). The
        device is read fresh; while it isn't there yet the step waits a tick (up to HOP_SETTLE_TRIES), then goes anyway.
        True when the step waits."""
        from . import fleets as fl
        spot = str(st.get("from_spot") or "").upper()
        code = await self._trip_device(st) if spot else None
        if not code:
            return False
        try:
            d = await self.api.request("GET", f"/devices/{code}", background=True) or {}
        except ApiError:
            d = {}
        moving = bool(d) and (bool(fl.in_flight(d)) or str(d.get("status") or "").lower().startswith(fl.MOVING))
        here = str(d.get("location") or "").upper()
        n = int(st.get("settle_waits") or 0)
        if not d or (here == spot and not moving) or n >= HOP_SETTLE_TRIES:
            if d and here != spot and n >= HOP_SETTLE_TRIES:
                await self.log(job["rule"], f"{job['title']}: {code} still not shown at {spot} ({here or 'no location'}); "
                                            f"{st['desc']} goes anyway", "warning")
            st.pop("from_spot", None)
            return False
        st["settle_waits"] = n + 1
        st["tries"] -= 1
        st["status"], job["status"] = "retrying", "waiting"
        st["retry_at"] = (_now() + timedelta(seconds=HOP_SETTLE_S)).isoformat(timespec="seconds")
        await self._update(job)
        return True

    async def _hub_entry(self, star: str) -> str | None:
        """Where surges into `star` land when that's its entry point: once a scan has found it, or with an active hub
        there (anyone's; game docs, owner 2026-10-25). None otherwise (they land at the Oort cloud or Kuiper belt)."""
        from . import wardhub as wh
        _, entry = await self._surge_spots(star, await self.cruise_radii())
        if not entry:
            return None
        hubs = {star_of(x.get("location")) for x in await self.devices() if wh.is_hub(x) and wh.active(x)} \
            | await self.star_lookup("hubs")
        return entry if star in hubs or await self.system_scan(star) else None

    async def _ramp_legs(self, st: dict, job: dict) -> bool:
        """An off-ramp (a surge spot in the destination system, _exit_via) into a system whose surges land at its entry
        point (_hub_entry), where the game then cruises to the off-ramp as a via (live 2026-10-28: F7E30727
        ANLOREN → ISOLITHOR-BELT-1 via ISOLITHOR-KUIPER cruised 527 AU from ISOLITHOR-1-L4, 49 min, though the game's
        route priced that leg at 13 s; three Delta trips waited out their hour). The trip is split: to the entry point,
        then this trip from there via the off-ramp (a 30 s hop, then the rest).
        True when steps were added ahead of this one (it runs after them)."""
        from . import hubroute
        body, path = st.get("body") or {}, str(st.get("path") or "")
        ramp = st.get("arrive_via")
        code = await self._trip_device(st)
        if not ramp or ramp not in (body.get("via") or []) or not code:
            return False
        ds = star_of(ramp)
        entry = await self._hub_entry(ds)
        if not entry or entry == ramp:
            return False
        via = list(body.get("via") or [])
        before = via[:via.index(ramp)]
        while before and star_of(before[-1]) == ds:   # the star stars_between put ahead of the off-ramp
            before.pop()
        flags = {"wait_device": code, "exit_checked": True, "hub_checked": True, "riders_checked": True, "sector_ok": True}
        first = step(f"{code} → {entry} (entry point, then on via {ramp})", path,
                     self._travel_body(path, entry) | ({"via": hubroute.waypoints(before, entry)} if before else {}),
                     wait=["travel.arrived"], match={"destination": entry})
        first.update(flags)
        add = [first]
        # from the entry point one trip with the off-ramp as its via: the game hops there, then cruises the rest (live
        # 2026-11-03: 35DD7376 ISOLITHOR-1-L4 via ISOLITHOR-KUIPER, 402 s). A hop of its own, then the rest, cruised the
        # whole way (live 2026-11-11: DCB956D8 and 74ECB101 shown at ISOLITHOR-KUIPER after the hop, yet the game routed
        # the trip on from ISOLITHOR-1-L4, 499 AU, 57 min). "Loop detected" still splits it (_hop_legs).
        body["via"] = hubroute.waypoints([ramp], str(body.get("destination") or "").upper())
        st["from_spot"] = entry
        st.update(exit_checked=True, hub_checked=True)
        st["exit_via"], st["arrive_via"] = [ramp], None
        i = job["idx"]
        for s2 in job["steps"][i:]:
            if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] >= i:
                s2["seq0_from"] += len(add)
        job["steps"][i:i] = add
        st["tries"] -= 1
        await self._update(job)
        if job.get("rule"):
            await self.log(job["rule"], f"{job['title']}: {code} flies to {entry} first, then on to "
                                        f"{body.get('destination')} (surges into {ds} land at its entry point)")
        return True

    async def _to_entry(self, st: dict, job: dict) -> bool | str | None:
        """Since game v4.0.0 an FTL relay switches on only at an L4/L5 point (live 2026-11-09: 18 relays dropped at the
        Oort cloud or Kuiper belt of new systems by two relay runs, "FTL relay can only be deployed at L4 or L5 Lagrange
        points", left dark out of everyone's reach). A carrier's trip marked `to_entry: STAR` goes to the system's entry
        point when it's an L4/L5 point, else another one known there; the catalog knows no entry point before a system is
        explored, so the carrier's replicant scans it first. The spot is kept in the job (meta entries) for steps marked
        `entry_of: STAR` (a relay's trip there). True: already there (the step is skipped); a text: no L4/L5 known."""
        from .placement import geography, is_lagrange
        star = str(st.get("to_entry") or st.get("entry_of") or "").upper()
        entries = job.setdefault("meta", {}).setdefault("entries", {})
        target = entries.get(star) if st.get("entry_of") else None
        code = await self._trip_device(st)
        devices = await self.devices()
        if not target:
            entry = str(((await self.star_lookup("by")).get(star) or {}).get("entry_point") or "").upper()
            scan = None
            if not is_lagrange(entry):
                path = str(st.get("path") or "")
                # the carrier's own replicant, or one riding it in a matrix container (live 2026-11-20: mobile fleet
                # 07B7A647 with SK3Y-Ottoline_Bulkferry's container attached never scanned FALSRAL, and a 17-relay
                # run stopped there)
                rep = path.split("/")[2] if path.startswith("/replicants/") else next(
                    ((x.get("hosting_replicant") or {}).get("replicant_code") for x in devices
                     if x.get("hosting_replicant") and code in (x.get("device_code"), x.get("attached_to_device_code"),
                                                                x.get("stowed_in_device_code"))), None)
                if rep:
                    ok, resp, _err = await self.send("POST", f"/replicants/{rep}/scan", {}, f"auto: scan {star} for an L4/L5 point")
                    scan = resp if ok and isinstance(resp, dict) else None
                    if scan and scan.get("planets") is not None:   # kept: it settles whether the system has planets
                        await self.db.execute("INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                                              (star, json.dumps(scan), now_iso()))
                if not scan:
                    scan = await self.system_scan(star)   # a scan kept from an earlier visit
            lp = geography(star, devices, scan, entry if is_lagrange(entry) else None)["lagrange"]
            target = lp[0] if lp else ""
        if not target:
            if not st.get("entry_of") and isinstance(scan, dict) and "planets" in scan and not scan.get("planets"):
                from .ward_orders import NO_LP_KV
                known = await self.db.kv_get(NO_LP_KV, {}) or {}
                if star not in known or known[star].get("recheck"):
                    known[star] = {"at": now_iso(), "why": "a scan found no planet there"}
                    await self.db.kv_set(NO_LP_KV, known)
                    await self.log("wards", f"{star} has no planet, so no L4/L5 point: no FTL relay can switch on there "
                                            "(relay orders and targets go around it)", "warning")
            return f"no L4/L5 point known in {star} (an FTL relay switches on only there)"
        entries[star] = target
        try:   # where it is now (the cached list can still show where it was before this trip)
            here = str((await self.api.request("GET", f"/devices/{code}", background=True) or {}).get("location") or "").upper()
        except ApiError:
            here = next((str(x.get("location") or "").upper() for x in devices if x.get("device_code") == code), "")
        if here == target:
            st["status"] = "skipped"
            await self._update(job)
            return True
        st["body"]["destination"] = target
        st["match"] = {**(st.get("match") or {}), "destination": target}
        st["desc"] = f"{code} → {target} (an L4/L5 point: relays switch on only there)"
        return None

    async def _skip_stop(self, st: dict, job: dict, why: str) -> bool:
        """A relay run with no L4/L5 point at this stop skips its drops there and flies on to the next stop (live
        2026-11-24: CBFC5D06 stopped at ALGOLUM with the relays for SOL and SCHEANAR still aboard). The relays for this
        stop stay aboard. False when no later trip of the carrier follows (the job stops as before)."""
        i = job["idx"]
        path = st.get("path")
        nxt = next((j for j in range(i + 1, len(job["steps"])) if job["steps"][j].get("path") == path
                    and (job["steps"][j].get("body") or {}).get("destination")), None)
        if nxt is None:
            return False
        for x in job["steps"][i:nxt]:
            x["status"] = "skipped"
            x["error"] = why
        await self.log(job["rule"], f"{job['title']}: {why}; its drops there are skipped, on to the next stop", "warning")
        await self._update(job)
        return True

    async def _relay_drop_spot(self, st: dict, job: dict) -> bool:
        """A relay deployed out of a carrier's hold and switched on later in the job is dropped at an L4/L5 point only
        (game v4.0.0): a carrier anywhere else flies to one first (a trip marked to_entry, inserted before this step).
        This also covers jobs planned before that rule. True when the trip was inserted."""
        from .placement import is_lagrange
        from .relaynet import RELAY_TYPES
        body, path = st.get("body") or {}, str(st.get("path") or "")
        if body.get("command") != "deploy" or not path.startswith("/devices/") or st.get("spot_checked"):
            return False
        st["spot_checked"] = True
        code = path.split("/")[2]
        later = job["steps"][job["idx"] + 1:]
        if not any(x.get("path") == path and (x.get("body") or {}).get("command") == "activate" for x in later):
            return False
        devices = await self.devices()
        d = next((x for x in devices if x.get("device_code") == code), None) or {}
        carrier = d.get("stowed_in_device_code")
        if (d.get("device_type") or "") not in RELAY_TYPES or not carrier:
            return False
        c = next((x for x in devices if x.get("device_code") == carrier), None) or {}
        trips = [x for x in job["steps"][:job["idx"]] if x.get("status") == "done" and (x.get("body") or {}).get("destination")
                 and x.get("wait_device") == carrier]
        loc = str((trips[-1]["body"]["destination"] if trips else c.get("location")) or "").upper()
        if not loc or is_lagrange(loc):
            return False
        rep = (c.get("hosting_replicant") or {}).get("replicant_code")
        tpath = f"/replicants/{rep}/travel" if rep else f"/devices/{carrier}"
        star = star_of(loc)
        go = step(f"{carrier} → {star} (an L4/L5 point: relays switch on only there)", tpath, self._travel_body(tpath, star),
                  wait=["travel.arrived"], match={"destination": star}, critical=True)
        go.update(wait_device=carrier, to_entry=star)
        i = job["idx"]
        for s2 in job["steps"][i:]:
            if isinstance(s2.get("seq0_from"), int) and s2["seq0_from"] >= i:
                s2["seq0_from"] += 1
        job["steps"][i:i] = [go]
        st["tries"] -= 1
        await self._update(job)
        return True

    async def _meet(self, st: dict, job: dict) -> bool:
        """A carrier's trip to a device known only by its star (the game names only the star of a device out of command
        range: live 2026-10-28, a rescue's carrier sent to ALKALAROPS for a device at ALKALAROPS-OORT): with the replicant
        in the system now, the device's own spot is read and the trip (and its wait) goes there. True when there's no trip
        to make (already beside it, or still no spot): the step and its wait are skipped."""
        code = st["meet"]
        carrier = await self._trip_device(st) or str(st.get("path") or "").split("/")[2]
        try:
            d = await self.api.request("GET", f"/devices/{code}", background=True) or {}
        except ApiError:
            d = {}
        loc = str(d.get("location") or "")
        here = next((x.get("location") for x in await self.devices() if x.get("device_code") == carrier), None)
        wait = next((w for w in job["steps"][job["idx"] + 1:] if w.get("meet") == code and w.get("method") == "WAIT"), None)
        if not loc or loc == star_of(loc) or loc == here:
            for x in (st, wait):
                if x:
                    x["status"] = "skipped"
            await self._update(job)
            return True
        st["body"]["destination"] = loc
        st["desc"] = f"{carrier} → {loc} (to {code})"
        if wait:
            wait["match"] = {"destination": loc}
            wait["desc"] = f"wait for {carrier} at {loc}"
        return False

    async def _gate_via(self, st: dict, job: dict) -> None:
        """A device's trip that a wormhole gate shortens (wormhole.py: DELTA-OBJ-2 ⇄ TWAFFY, both ways since 2026-12-03)
        goes through it: the gate location becomes the trip's `via` (its star first when the trip starts in another
        system) when the game's preview says that's faster than its own route. Set once, before the trip is first sent;
        previews that fail leave it alone."""
        from . import hubroute
        from . import wormhole
        body = st.get("body") or {}
        path = str(st.get("path") or "")
        # every trip may take it since the way back opened (2026-12-03, Kepler: "Bidirectional corridor established");
        # while it was one way only trips a person ordered did (owner 2026-11-19)
        if (st.get("gate_checked") or "via" in body or body.get("dry_run") or (job.get("meta") or {}).get("sim")):
            return
        code = await self._trip_device(st)
        if not code:
            return
        st["gate_checked"] = True
        dest = str(body.get("destination") or "").upper()
        devs = await self.devices()
        d = next((x for x in devs if x.get("device_code") == code), None) or {}
        car = next((x for x in devs if x.get("device_code") in (d.get("stowed_in_device_code"), d.get("attached_to_device_code"))
                    and x.get("device_code")), None) or {}
        here = str(d.get("location") or car.get("location") or "").upper()
        g = wormhole.gate_for(star_of(here), star_of(dest), await self.star_lookup("pos"))
        if not g:
            return
        # the wormhole lands in the far system, so its star is never named after the gate (live 2026-11-18: via
        # [DELTA-OBJ-2, TWAFFY] was refused "Loop detected: already at TWAFFY", and 86C7569E then bounced off the
        # LLYRHAWR hub). A device already at the gate may not be able to name it: then the far side alone is tried.
        tries = [hubroute.waypoints(hubroute.stars_between(here, [g[1]]), dest)]
        if here == g[1] and star_of(dest) != g[2]:
            tries.append(hubroute.waypoints([star_of(dest)], dest))

        async def preview(extra: dict) -> float | None:
            try:
                return hubroute.total_seconds(await self.api.request("POST", path, json_body={**body, **extra, "dry_run": True},
                                                                     background=True))
            except ApiError:
                return None
        direct, via, t = await preview({}), None, None
        for v in tries:
            t = await preview({"via": v})
            if t is not None:
                via = v
                break
        if t is None or (direct is not None and not hubroute.worth_it(direct, t)):
            return
        body["via"], st["gate_via"] = via, g[1]
        st["desc"] += f" (through the {g[0]} gate)"
        if job.get("rule"):
            await self.log(job["rule"], f"{job['title']}: {code} → {dest} through the {g[0]} gate ({g[1]} → {g[2]}): "
                                        f"{hubroute.hm(t)}" + (f" instead of {hubroute.hm(direct)}" if direct else ""))

    async def _hub_via(self, st: dict, job: dict) -> None:
        """A device's trip to another system goes through a hub (ours or another player's: any star the catalog flags
        has_hub) when the game's previews say that's enough faster (hubroute.py): sets the step's `via` once, before it's first sent. Previews that fail leave it direct."""
        from . import hubroute
        from . import wardhub as wh
        body = st.get("body") or {}
        path = str(st.get("path") or "")
        code = await self._trip_device(st)
        if (not code or "via" in body or body.get("dry_run") or st.get("hub_checked") or (job.get("meta") or {}).get("sim")):
            return
        st["hub_checked"] = True
        dest = str(body.get("destination") or "")
        devs = await self.devices()
        d = next((x for x in devs if x.get("device_code") == code), None) or {}
        # a hub slows every ship arriving in its system, whoever owns it (owner 2026-10-22)
        hubs = {star_of(x.get("location")) for x in devs if wh.is_hub(x) and wh.active(x)} | await self.star_lookup("hubs")
        if not d.get("location") or not hubs:
            return
        pos = await self.star_lookup("pos")
        from . import wormhole
        if wormhole.gate_for(star_of(d["location"]), star_of(dest), pos):
            return   # a gate trip the game wouldn't take: no hub bounce (86C7569E went DELTA-OBJ-2 → TWAFFY → LLYRHAWR → TWAFFY)
        cands = hubroute.candidates(star_of(d["location"]), star_of(dest), hubs, pos)
        if not cands:
            return

        async def preview(extra: dict) -> float | None:
            try:
                return hubroute.total_seconds(await self.api.request("POST", path, json_body={**body, **extra, "dry_run": True},
                                                                     background=True))
            except ApiError:
                return None
        direct = await preview({})
        best = None
        for h in cands:
            t = await preview({"via": hubroute.waypoints([h], dest)})
            if hubroute.worth_it(direct, t) and (best is None or t < best[1]):
                best = (h, t)
        if best:
            body["via"], st["hub_via"] = hubroute.waypoints([best[0]], dest), best[0]
            st["desc"] += f" (via hub {best[0]})"
            if job.get("rule"):
                await self.log(job["rule"], f"{job['title']}: {code} → {dest} via the hub at {best[0]}: "
                                            f"{hubroute.hm(best[1])} instead of {hubroute.hm(direct)}")

    async def _dark_destination(self, st: dict, job: dict) -> str | None:
        """A trip planned unescorted into comms coverage that has since gone dark: don't leave (live 2026-10-20: two
        trade freighters planned for SOL-3-1 at 13:22 left at 16:03 and arrived out of comms range, cargo aboard)."""
        star = st.get("need_comms")
        if not star or (st.get("body") or {}).get("command") != "travel":
            return None
        devices = await self.devices()
        if star in await self.commandable(devices):
            return None
        from .logistics import riding_hosts
        reps = await self.db.kv_get("replicants", {}) or {}
        hosts = riding_hosts(devices, {r.get("hosted_device_code"): c for c, r in reps.items() if r.get("hosted_device_code")})
        if set(hosts) & set([job.get("device")] + list((job.get("meta") or {}).get("devices") or [])):
            return None   # a replicant flies with this job: it brings comms along
        return f"{star} is out of comms range now (no relay network or replicant there): not leaving without an escort"

    async def _surge_spots(self, star: str, radii: dict[str, float]) -> tuple[set[str], str]:
        """A system's surge-capable places and its entry point. The game docs (owner 2026-10-25) name three: the Oort
        cloud, the Kuiper belt and the entry point (usually a planet's L5 next to the belt). Live dry runs agree: from
        FALQUORYX-1-L4 (its entry point) the Kuiper belt and the Oort cloud were 30 s `surge_hop`s, another planet's L4
        and its own L5 a cruise."""
        entry = str(((await self.star_lookup("by")).get(star) or {}).get("entry_point") or "").upper()
        return ({x.upper() for x in radii if star_of(x) == star and x.upper().endswith(("-OORT", "-KUIPER"))}
                | ({entry} - {""})), entry

    async def _exit_via(self, st: dict, job: dict) -> list[str]:
        """Surge hops (owner 2026-10-22): a surge-capable device hops in seconds between a system's surge-capable places
        (_surge_spots), then cruises the rest, and the game routes through them when they're in the trip's `via`
        (ISOLITHOR-BELT-1 → ISOBAREA via ISOLITHOR-KUIPER: 515 s, instead of 3544 s by a 499 AU cruise to the entry
        point). The waypoints this trip gets, once, before it's first sent:
          • from a belt or a body: the nearest such place, when the game would cruise much further (leaving the system,
            it cruises to the entry point; inside it, to the destination);
          • inside the system: then the one nearest the destination (Delta Force: 499 AU, 57 min from ISOLITHOR-1-L4 to
            a belt next to the Kuiper belt).
        Each needs to save at least 30 AU and a quarter of the cruise."""
        from .fleets import cruise_au
        body, path = st.get("body") or {}, str(st.get("path") or "")
        code = await self._trip_device(st)
        if (not code or st.get("exit_checked") or body.get("via") or body.get("dry_run")
                or (job.get("meta") or {}).get("sim")):
            return []
        st["exit_checked"] = True
        dest = str(body.get("destination") or "").upper()
        d = next((x for x in await self.devices() if x.get("device_code") == code), None) or {}
        here = str(d.get("location") or "").upper()
        if "surge" not in (d.get("features") or []) or not here or here == dest:
            return []
        radii = await self.cruise_radii()
        await self._place_radii(radii, here, dest)
        hs = star_of(here)
        spots, entry = await self._surge_spots(hs, radii)
        def gap(x: str, y: str) -> float:
            return cruise_au(x, y, radii)
        pos, via, saved_from = here, [], 0.0
        at_spot = here in spots
        inside = star_of(dest) == hs
        if not at_spot and (inside or entry):
            game = gap(here, entry) if not inside else gap(here, dest)
            near = min(spots, key=lambda x: (gap(here, x), x), default=None)
            tail = min((gap(x, dest) for x in spots), default=game) if inside else 0.0
            if near and game - (gap(here, near) + tail) >= max(30.0, game / 4):
                via, pos, saved_from = [near], near, game
        if inside and (via or at_spot):
            now_au = gap(pos, dest)
            hop = min(spots - {pos}, key=lambda x: (gap(x, dest), x), default=None)
            if hop and hop != dest and now_au - gap(hop, dest) >= max(30.0, now_au / 4):   # a spot destination: no via of itself
                via.append(hop)
                saved_from = saved_from or now_au
        if inside and not at_spot and not via and dest in spots and entry and dest != entry:
            # to a surge spot from a place that isn't one, the game cruises to the entry point and hops out from there
            # (live 2026-11-26: 5DD5C090 LAOWAOI-OBJ-2 → LAOWAOI-OORT, 3780 AU to LAOWAOI-5-L4, 6 h; `via: "direct"`
            # previewed 13 s). A straight cruise instead, when it's much shorter.
            game, straight = gap(here, entry), gap(here, dest)
            if game - straight >= max(30.0, game / 4):
                body["via"] = "direct"
                st["desc"] += " (straight cruise)"
                if job.get("rule"):
                    await self.log(job["rule"], f"{job['title']}: {code} → {dest} cruises straight (≈{straight:.0f} AU), "
                                                f"not by {entry} (≈{game:.0f} AU)")
                return []
        ds = star_of(dest)
        if not inside and not re.fullmatch(rf"{re.escape(ds)}-\d+-L[45]", dest):
            # the off-ramp (owner 2026-10-22: 2D6BFDF1 surged to ISOLITHOR-1-L4, then cruised 499 AU to ISOLITHOR-BELT-1):
            # the destination system's surge spot nearest the destination, when the game would arrive much further off
            # (at the entry point; not known: an inner L-point, as seen live)
            dspots, dentry = await self._surge_spots(ds, radii)
            if dest not in dspots:
                game = gap(dentry or f"{ds}-1-L4", dest)
                ramp = min(dspots, key=lambda x: (gap(x, dest), x), default=None)
                if ramp and game - gap(ramp, dest) >= max(30.0, game / 4):
                    via.append(ramp)
                    st["arrive_via"] = ramp
                    saved_from += game
        if via:
            st["exit_via"] = via
            st["desc"] += f" (surge hop via {', '.join(via)})"
            if job.get("rule"):
                await self.log(job["rule"], f"{job['title']}: {code} → {dest} via {', '.join(via)} (surge hop), instead of "
                                            f"≈{saved_from:.0f} AU of cruise")
        return via

    async def _place_radii(self, radii: dict[str, float], *locs: str) -> None:
        """Fills in the radius of a place the scans don't give (a STAR-OBJ-n station or megastructure) from its stored
        location detail (kv loc:…). Without it the place counted as inner system: 5DD5C090 surged from NIO to
        LAOWAOI-5-L4 and cruised 3780 AU (6 h) to LAOWAOI-OBJ-2 (3781.59 AU out) instead of hopping out first
        (owner 2026-11-26)."""
        from .fleets import place_radius
        for x in locs:
            if x and "-OBJ-" in x and x not in radii:
                r = place_radius(await self.db.kv_get(f"loc:{x}", None))
                if r is not None:
                    radii[x] = r

    async def _beyond_sector(self, st: dict, job: dict) -> str | None:
        """The sector range (owner 2026-10-22: logistics sent freighter 2D6BFDF1 from SOLARES on a 241 h trip to
        ISOLITHOR to fetch a stockpile): an automated trip longer than logistics.SECTOR_RANGE_H at the game's surge pace,
        or of unknown length, is never sent (owner 2026-11-14; it waited for a Confirm before). Measured from the catalog; a trip over the range or off
        the catalog by the game's preview of its planned route (a hub can bring it under).
        Trips you asked for (a command chain, meta "by"; an allow_far step), simulations and previews go as they are.
        Forced automated jobs (fleet missions and the like) are measured too (owner 2026-11-20)."""
        from . import hubroute
        from .logistics import SECTOR_RANGE_H, SURGE_S_PER_LY
        body, path = st.get("body") or {}, str(st.get("path") or "")
        rep = path.startswith("/replicants/") and path.endswith("/travel")
        if (not body.get("destination") or not (rep or (body.get("command") == "travel" and path.startswith("/devices/")))
                or body.get("dry_run") or st.get("allow_far") or st.get("sector_ok") or (job.get("meta") or {}).get("by")
                or (job.get("meta") or {}).get("sim")):
            return None
        if st.get("sector_h") is None:
            devs = {x.get("device_code"): x for x in await self.devices()}
            code = path.split("/")[2]
            if rep:
                code = ((await self.db.kv_get("replicants", {}) or {}).get(code) or {}).get("hosted_device_code") or ""
            d = devs.get(code) or {}
            car = devs.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code") or "") or {}
            here, there = star_of(d.get("location") or car.get("location")), star_of(str(body["destination"]).upper())
            pos = await self.star_lookup("pos")
            hours = None
            if here and here == there:
                hours = 0.0
            elif here in pos and there in pos:
                pa, pb = pos[here], pos[there]
                hours = math.dist([float(pa.get(k) or 0) for k in "xyz"], [float(pb.get(k) or 0) for k in "xyz"]) * SURGE_S_PER_LY / 3600
            if code and (hours is None or hours > SECTOR_RANGE_H):
                # over the range by the catalog, or not in it: the game's time for the route the trip will take
                # (surge hops, a hub, the off-ramp), else its own route
                via = body.get("via") or await self.trip_via(code, str(body["destination"]).upper())
                for v in ([via] if via else []) + [None]:
                    try:
                        secs = hubroute.total_seconds(await self.api.request(
                            "POST", path, json_body={**{k: x for k, x in body.items() if k != "via"},
                                                     **({"via": hubroute.as_sent(v)} if v else {}), "dry_run": True}, background=True))
                    except ApiError:
                        continue
                    if secs is not None:
                        hours = secs / 3600
                        break
            st["sector_h"] = round(hours, 1) if hours is not None else -1.0
            st["sector_leg"] = f"{here}>{there}" if here and there else None
        h = st["sector_h"]
        if 0 <= h <= SECTOR_RANGE_H or (h < 0 and job.get("forced")):
            return None   # a forced job (a fleet mission) is held back only by a known length
        return (f"about {h:.0f} h of travel, beyond the {SECTOR_RANGE_H:.0f} h sector range" if h >= 0
                else "a trip of unknown length (beyond the sector range?)")

    async def _block_far(self, job: dict, st: dict, why: str) -> None:
        """A trip beyond the sector range: the job stops, nothing is sent, and the leg is remembered (KV_SECTOR_FAR) so
        no planner starts the same trip again for a week, 6 h when its length is unknown (create_job checks it)."""
        st["status"], st["error"], job["status"] = "failed", f"not sent: {why}", "failed"
        job["finished_at"] = now_iso()
        st.pop("hold", None)
        await self._update(job)
        leg = st.get("sector_leg")
        if leg:   # an unknown length (the game's preview failed too) is remembered for 6 h only: it may be a hiccup
            h = st.get("sector_h")
            far = await self.db.kv_get(KV_SECTOR_FAR, {}) or {}
            far[leg] = {"at": now_iso(), "h": h if isinstance(h, (int, float)) and h >= 0 else None}
            await self.db.kv_set(KV_SECTOR_FAR, far)
        await self.log(job["rule"], f"stopped: {job['title']}: {st['desc']} not sent — {why}", "warning", job=job)

    async def _far_steps(self, steps: list[dict]) -> str | None:
        """Before a job starts: a trip in it on a leg the job runner found beyond the sector range in the last week (its
        planned route measured by the game, a hub can bring a long straight line under). Returns why, or None."""
        from .logistics import SECTOR_RANGE_H
        trips = [st for st in steps if isinstance(st.get("body"), dict) and st["body"].get("destination")
                 and not st["body"].get("dry_run") and not st.get("allow_far") and not st.get("sector_ok")
                 and ((st["body"].get("command") == "travel" and str(st.get("path") or "").startswith("/devices/"))
                      or (str(st.get("path") or "").startswith("/replicants/") and str(st.get("path")).endswith("/travel")))]
        if not trips:
            return None
        devs = {x.get("device_code"): x for x in await self.devices()}
        far = await self.db.kv_get(KV_SECTOR_FAR, {}) or {}
        if not far:
            return None
        reps = await self.db.kv_get("replicants", {}) or {}
        from . import wormhole
        pos = await self.star_lookup("pos")
        week = _now() - timedelta(days=7)
        seen: dict[str, str] = {}
        for st in trips:
            path = str(st["path"])
            code = path.split("/")[2]
            if path.startswith("/replicants/"):
                code = (reps.get(code) or {}).get("hosted_device_code") or ""
            d = devs.get(code) or {}
            car = devs.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code") or "") or {}
            here = seen.get(code) or star_of(d.get("location") or car.get("location"))
            there = star_of(str(st["body"]["destination"]).upper())
            seen[code] = there
            if not here or not there or here == there:
                continue
            e = far.get(f"{here}>{there}")
            if e is None or wormhole.stale_far(f"{here}>{there}", e, pos):
                continue   # a refusal from before the gate that now shortens the leg opened: measured again
            e = e if isinstance(e, dict) else {"at": e, "h": 0}
            at = _ts(e.get("at"))
            if at and at > (week if e.get("h") is not None else _now() - timedelta(hours=6)):
                return (f"{here} → {there} was found beyond the {SECTOR_RANGE_H:.0f} h sector range"
                        + (f" (about {e['h']:.0f} h)" if e.get("h") else " (length unknown)"))
        return None

    async def confirm_trip(self, job_id: str) -> bool:
        """Your Confirm for a trip held at the sector range: it goes out now."""
        async with self.lock:
            job = await self._get(job_id)
            if not job or job["status"] != "waiting" or job["idx"] >= len(job["steps"]):
                return False
            st = job["steps"][job["idx"]]
            if st.get("status") != "confirm":
                return False
            st["sector_ok"], st["status"], job["status"] = True, "pending", "running"
            st.pop("hold", None)
            await self._update(job)
            await self.log(job["rule"], f"{job['title']}: {st['desc']} confirmed beyond the sector range")
            await self._advance(job_id)
            return True

    async def _too_far(self, st: dict) -> str | None:
        """The one check every automated trip goes through: a drone or AMI controller isn't sent on a long cruise inside
        a system (seen live 2026-10-11: a survey drone at an Oort cloud sent ~320 min to the inner system). Over the
        loadout settings' max cruise (AU) the step isn't sent; fleets fetch such devices with a carrier instead. A step
        marked allow_far (a follow-up you asked for yourself) is sent as is. Returns why not, or None."""
        body = st.get("body") or {}
        path = str(st.get("path") or "")
        if body.get("command") != "travel" or st.get("allow_far") or not path.startswith("/devices/"):
            return None
        code = path.split("/")[2]
        d = next((x for x in await self.devices() if x.get("device_code") == code), None) or {}
        t = str(d.get("device_type") or "")
        dest, here = str(body.get("destination") or ""), d.get("location")
        from .fleets import cruise_au
        if not ("drone" in t or "controller" in t) or not here or star_of(here) != star_of(dest) or "surge" in (d.get("features") or []):
            return None
        au, limit = cruise_au(here, dest, await self.cruise_radii()), await self.max_cruise_au()
        if au <= limit:
            return None
        return (f"not sent: {code} would cruise ≈{au:.0f} AU from {here} to {dest} (over the {limit:g} AU limit in "
                "Fleets › settings) — a carrier should fetch it")

    async def _lift(self, st: dict) -> str:
        """A trip refused by _too_far: the device is tagged `at:<destination>` + `lift`, so the loadouts pass sends a
        carrier to take it there (loadouts.LIFT; owner 2026-10-30: before, the same refusal came back every pass and
        nothing fetched it). A device already pinned somewhere else keeps its pin. Returns a note for the error."""
        from . import loadouts as lo
        code, dest = st["path"].split("/")[2], str((st.get("body") or {}).get("destination") or "")
        d = next((x for x in await self.devices() if x.get("device_code") == code), None) or {}
        pin, tags = lo.pinned_at(d), d.get("tags") or []
        if pin and pin != dest.upper():
            return f" (pinned to {pin}: not tagged for a carrier)"
        if lo.LIFT in tags and pin:
            return " (already tagged for a carrier)"
        add = [t for t in (lo.at_tag(dest), lo.LIFT) if t not in tags]
        ok, _, err = await self.send("PATCH", f"/devices/{code}", {"configuration": {"add_tags": add}},
                                     f"auto: tag {code} for a carrier to {dest}")
        if not ok:
            return f" (tagging it for a carrier failed: {err})"
        return f"; tagged {' '.join(add)}: a carrier takes it there"

    async def _arrived_now(self, st: dict, job: dict) -> bool:
        """A wait for an arrival whose device is already standing at the destination (seen live 2026-10-11: Surveyors'
        assemble waited for its survey controller to land at SOLARES-BELT-1 when it already had, before the job began —
        the event was older than the wait, and nothing moved for half an hour)."""
        if "travel.arrived" not in (st.get("wait") or []):
            return False
        path = str(st.get("path") or "")
        code = st.get("wait_device") or (path.split("/")[2] if path.startswith("/devices/") else None) or job.get("device")
        dest = str((st.get("match") or {}).get("destination") or (st.get("body") or {}).get("destination") or "").upper()
        by = {x.get("device_code"): x for x in await self.devices()}
        d, seen = by.get(code), set()
        # already aboard a carrier standing there counts too (live 2026-10-18: a survey controller with recall on stowed
        # its drones in the fleet's vessel itself, and the recall waited out an hour per drone)
        while d and not d.get("location") and (d.get("stowed_in_device_code") or d.get("attached_to_device_code")) \
                and d.get("device_code") not in seen:
            seen.add(d.get("device_code"))
            d = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code"))
        if not d or not dest or not d.get("location") or d.get("location_stale"):
            return False
        if str(d.get("status") or "").lower().startswith(("travel", "cruis", "surg", "moving", "recalling", "returning")):
            return False
        loc = str(d["location"]).upper()
        return loc == dest or ("-" not in dest and star_of(loc) == dest)

    async def _not_arrived(self, st: dict, job: dict) -> str | None:
        """A wait for an arrival that's over: is the device in the system it was sent to? None = yes (or unknown)."""
        code = st.get("wait_device") or job.get("device")
        dest = (st.get("match") or {}).get("destination") or (job.get("trips") or {}).get(code or "")
        d = next((x for x in await self.devices() if x.get("device_code") == code), None)
        if not d or not dest or not d.get("location") or d.get("location_stale"):
            return None
        if star_of(d["location"]) != star_of(dest):
            return f"{code} didn't arrive at {dest}: it's at {d['location']}"
        return None

    async def _off_course(self, st: dict, job: dict) -> str | None:
        """For a step after a trip in this job: the carrier is now heading somewhere else, or has stopped somewhere
        else, than the trip's destination. None = on course (or no trip to compare with)."""
        trips = job.get("trips") or {}
        if not trips:
            return None
        by = {x.get("device_code"): x for x in await self.devices()}
        code = str(st.get("path") or "").split("/")[2] if str(st.get("path") or "").startswith("/devices/") else None
        d = by.get(code or "") or {}
        cands = [c for c in (d.get("stowed_in_device_code"), d.get("attached_to_device_code"), code) if c in trips]
        if not cands:
            cands = [c for c in trips if c in by]
        for c in cands:
            dest, car = star_of(trips[c]), by.get(c) or {}
            tr = car.get("travel") or {}
            heading = star_of(tr.get("final_destination") or tr.get("destination"))
            moving = str(car.get("status") or "").startswith(("travel", "cruis", "surg"))
            if moving and heading and heading != dest:
                return f"{c} is heading to {heading}, not {dest} (trip canceled or redirected)"
            if not moving and car.get("location") and not car.get("location_stale") and star_of(car["location"]) != dest:
                return f"{c} is at {car['location']}, not {dest}"
        return None

    async def _still_travelling(self, st: dict, job: dict, now) -> bool:
        """A wait for an arrival that timed out while the device is evidently still on its way (moving, or left out of
        the device list mid-surge): extend it until the trip's ETA (+30 min); with no ETA known, one more hour."""
        code = st.get("wait_device") or job.get("device")
        d = next((x for x in await self.devices() if x.get("device_code") == code), None)
        first = _ts(st.setdefault("first_started_at", st.get("started_at") or now.isoformat(timespec="seconds"))) or now
        tr = (d or {}).get("travel") or {}
        # the later of the trip's ETA and the current leg's: the game's route can underprice a leg (live 2026-10-28:
        # F7E30727's whole trip was due 22:52, its 527 AU leg to ISOLITHOR-KUIPER 23:45, and the wait gave up at 22:41)
        etas = [t for t in (_ts(tr.get("final_arrives_at")), _ts(tr.get("arrives_at"))) if t]
        eta = max(etas) if etas else _ts((job.get("etas") or {}).get(code or ""))
        limit = (eta + timedelta(seconds=TRIP_GRACE_S)) if eta else (first + timedelta(seconds=st.get("timeout", STEP_TIMEOUT)
                                                                                    + NO_ETA_EXTRA_S))
        if not d or now > limit:
            return False
        st_ = str(d.get("status") or "")
        moving = st_.startswith(("travel", "cruis", "surg")) or (d.get("unlisted") and not d.get("location"))
        if not moving:
            return False
        st["started_at"] = now.isoformat(timespec="seconds")
        if not st.get("extended"):
            await self.log(job["rule"], f"{job['title']}: {code} is still on its way — waiting longer for '{st['desc']}'")
        st["extended"] = int(st.get("extended") or 0) + 1
        await self._update(job)
        return True

    async def cancel(self, job_id: str) -> None:
        async with self.lock:
            job = await self._get(job_id)
            if job and job["status"] in ("running", "waiting"):
                job["status"] = "cancelled"
                job["finished_at"] = now_iso()
                await self._update(job)
                await self.log(job["rule"], f"canceled: {job['title']}")
