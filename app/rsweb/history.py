"""Keeping the database from growing forever (owner 2026-11-12: a month of events is enough, and older records can be
totals instead of exact values).

Once a day:
- AMI digests, experience gains and scan / search starts older than SHORT_DAYS are deleted (each device's newest stays);
- events older than EVENT_DAYS are deleted, except the kinds the app reads back without a time limit (KEEP: scans,
  prospects, BobNet posts, location events, deals, hubs, relays, directives, asteroids, depleted sites, lost devices,
  blueprint unlocks, AMI adoptions) and the newest event of each kind per device (its last digest, trip, print ...);
- stockpile history older than THIN_DAYS keeps each day's last reading;
- backlog metrics older than THIN_DAYS keep one average per day (they are dropped after 30 days by metrics.py).
Deleting runs in batches, so a large first clean-up never holds the database long; it carries on at the next call.
Events of kinds a season reset wipes (WIPED_*) go as soon as they predate the reset.
The file itself doesn't shrink (SQLite reuses the freed pages)."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger("rsweb.history")

EVENT_DAYS = 30
THIN_DAYS = 7
BATCH = 4000
MAX_BATCHES = 15          # per call
STATE_KV = "history_pruned"
RULES = 4                 # raise when the rules change, so the clean-up runs again without waiting a day

KEEP_EVENTS = ("device.commented", "scan.completed", "prospect.completed", "bobnet.new", "mining.resource_depleted", "site.depleted",
               "salvage.depleted", "salvage.discovered", "system.impact_warning", "device.decommissioned",
               "device.destroyed", "device.lost", "device.transferred", "device.owner_changed", "device.changed_owner",
               "device.discovered")
KEEP_PREFIXES = ("event.", "megastructure.", "swoop.", "hub.", "system.object_", "diversion.", "blueprint.", "trade.",
                 "contract.", "relay.", "directive.", "season.")
KEEP_SQL = ("(event IN (%s) OR %s OR (event LIKE 'ami.%%' AND event NOT LIKE '%%.digest'))"
            % (",".join("?" * len(KEEP_EVENTS)), " OR ".join("event LIKE ?" for _ in KEEP_PREFIXES)))
KEEP_ARGS = (*KEEP_EVENTS, *(p + "%" for p in KEEP_PREFIXES))


# High-volume kinds nothing reads back beyond a visit's digest: kept SHORT_DAYS (the 2026-11-13 snapshot: AMI digests
# were 230,000 of 539,000 events, experience gains 83,000). Each device's newest one still stays.
SHORT_DAYS = 7
SHORT_SQL = "(event LIKE 'ami.%.digest' OR event IN ('experience.gained', 'scan.started', 'search.started'))"
SHORT_ARGS: tuple = ()


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


# The delete statements run on the one connection every write shares, so they stay small: the rows to delete are
# picked on a read connection of their own (WAL lets it read beside the writes) and deleted by seq, DEL_CHUNK at a time.
# The old way (one temp keep-table built from all 1.39 M events, then deletes that rescanned every old kept row on the
# write connection) held the stream and the engine for over 20 minutes on 2026-12-17.
DEL_CHUNK = 500
SCAN_ROWS = 20000         # rows looked at per read
# kept on the db object: {"day", "seqs"} = each (device, kind)'s newest event, read once a day; and per pass the last
# seq looked at while a clean-up is unfinished


def _state(db) -> dict:
    if not hasattr(db, "_prune_state"):
        db._prune_state = {"cursor": {}}
    return db._prune_state


async def _delete_seqs(db, seqs: list) -> int:
    done = 0
    for i in range(0, len(seqs), DEL_CHUNK):
        part = seqs[i:i + DEL_CHUNK]
        cur = await db.execute(f"DELETE FROM events WHERE seq IN ({','.join('?' * len(part))})", part)
        done += cur.rowcount or 0
        await asyncio.sleep(0.05)   # let the stream, pages and the engine at the database between chunks
    return done


async def _sweep(db, name: str, cut: str, cond: str, args: tuple, max_batches: int) -> tuple[int, bool]:
    """Delete events received before `cut` that match `cond`, walking seq order from where the
    last call stopped. (deleted, finished)."""
    done, cursor = 0, _state(db)["cursor"]
    for _ in range(max_batches):
        last = cursor.get(name, 0)
        rows = (await db.side_fetchall([(
            f"SELECT seq FROM events WHERE seq > ? AND received_at < ? AND {cond} "
            "AND seq <= (SELECT COALESCE(MAX(seq), 0) FROM events WHERE received_at < ?) ORDER BY seq LIMIT ?",
            (last, cut, *args, cut, SCAN_ROWS))]))[0]
        if not rows:
            cursor.pop(name, None)
            return done, True
        cursor[name] = rows[-1]["seq"]
        done += await _delete_seqs(db, [r["seq"] for r in rows])
        if len(rows) < SCAN_ROWS:
            cursor.pop(name, None)
            return done, True
    return done, False


# Each event carries its lifetime in events.life, set as it arrives (db.insert_event): FOREVER for the kinds the app
# reads back with no time limit and for each (device, kind)'s newest event (table event_latest; the one it replaces
# drops back to its kind's lifetime), WEEK for the short-lived kinds, MONTH for the rest. The clean-up is then a range
# delete on the index (life, received_at) with no keepers to walk past (owner 2026-12-18: drop off a less work
# intensive way). Rows stored before 1.612.0 are stamped once, in small steps (migrate).
MONTH, WEEK, FOREVER = 0, 1, 9
LIFE_KV = "events_life"
STAMP_ROWS = 5000         # seqs stamped per step
STAMP_STEPS = 15          # steps per call (every minute while unfinished)


def base_life(event: str) -> int:
    e = (event or "").lower()
    if e in KEEP_EVENTS or e.startswith(KEEP_PREFIXES) or (e.startswith("ami.") and not e.endswith(".digest")):
        return FOREVER
    if (e.startswith("ami.") and e.endswith(".digest")) or e in ("experience.gained", "scan.started", "search.started"):
        return WEEK
    return MONTH


async def migrate(db, max_steps: int | None = None) -> bool:
    """Stamp the events stored before lifetimes existed. True once done (the drop index exists)."""
    max_steps = max_steps or STAMP_STEPS
    st = await db.kv_get(LIFE_KV, {}) or {}
    phase = st.get("phase") or "stamp"
    if phase == "done":
        return True
    t0 = time.monotonic()
    if phase == "stamp":
        top = (await db.fetchone("SELECT COALESCE(MAX(seq), 0) AS m FROM events") or {}).get("m") or 0
        seq = int(st.get("seq") or 0)
        case = f"CASE WHEN {KEEP_SQL} THEN {FOREVER} WHEN {SHORT_SQL} THEN {WEEK} ELSE {MONTH} END"
        for _ in range(max_steps):
            if seq >= top:
                phase, st["row"] = "latest", 0
                break
            hi = seq + STAMP_ROWS
            await db.execute(f"UPDATE events SET life = {case} WHERE seq > ? AND seq <= ? AND life IS NULL",
                             (*KEEP_ARGS, *SHORT_ARGS, seq, hi))
            await db.execute("INSERT INTO event_latest(dkey, event, seq) SELECT COALESCE(device_code, ''), event, MAX(seq) "
                             "FROM events WHERE seq > ? AND seq <= ? GROUP BY COALESCE(device_code, ''), event "
                             "ON CONFLICT(dkey, event) DO UPDATE SET seq = MAX(seq, excluded.seq)", (seq, hi))
            seq = hi
            await asyncio.sleep(0.05)
        st["seq"] = seq
    if phase == "latest":
        top = (await db.fetchone("SELECT COALESCE(MAX(rowid), 0) AS m FROM event_latest") or {}).get("m") or 0
        row = int(st.get("row") or 0)
        for _ in range(max_steps):
            if row >= top:
                phase = "index"
                break
            await db.execute(f"UPDATE events SET life = {FOREVER} WHERE seq IN "
                             "(SELECT seq FROM event_latest WHERE rowid > ? AND rowid <= ?)", (row, row + DEL_CHUNK))
            row += DEL_CHUNK
            await asyncio.sleep(0.05)
        st["row"] = row
    if phase == "index":   # one full read of the table, once
        log.info("events lifetimes stamped: building the clean-up index")
        await db.execute("CREATE INDEX IF NOT EXISTS ix_events_life ON events(life, received_at)")
        phase = "done"
    st["phase"] = phase
    await db.kv_set(LIFE_KV, st)
    log.info("events lifetime stamping: %s (seq %s) in %.1f s", phase, st.get("seq"), time.monotonic() - t0)
    return phase == "done"


async def prune_events(db, now: datetime | None = None, max_batches: int = MAX_BATCHES) -> tuple[int, bool]:
    """(events deleted, finished). Not finished: more old events remain (or stamping goes on) for the next call."""
    if not await migrate(db):
        return 0, False
    now = now or datetime.now(timezone.utc)
    cuts = ((MONTH, _iso(now - timedelta(days=EVENT_DAYS))), (WEEK, _iso(now - timedelta(days=SHORT_DAYS))))
    done, finished = 0, True
    for life, cut in cuts:
        left = max(1, max_batches * BATCH // DEL_CHUNK)   # chunks per lifetime and call
        while True:
            if left <= 0:
                finished = False
                break
            left -= 1
            cur = await db.execute("DELETE FROM events WHERE seq IN (SELECT seq FROM events WHERE life = ? "
                                   "AND received_at < ? LIMIT ?)", (life, cut, DEL_CHUNK), expiring=True)
            n = cur.rowcount or 0
            done += n
            if n < DEL_CHUNK:
                break
            await asyncio.sleep(0.05)
    return done, finished


# What a season reset wipes or ends (owner 2026-11-13: those records can go too; game docs and season.py: systems become
# unexplored, so scans, salvage and site finds start over; contracts and location events end; asteroids drift away).
# The readers of these kinds already skip anything dated before the reset.
WIPED_EVENTS = ("scan.completed", "salvage.discovered", "salvage.depleted", "site.depleted", "system.impact_warning")
WIPED_PREFIXES = ("event.", "contract.", "system.object_", "diversion.")


WIPED_KV = "history_wiped_for"


async def prune_wiped(db, max_batches: int = MAX_BATCHES) -> tuple[int, bool]:
    """Delete the events of the kinds above that were stored before the last season reset. (deleted, finished)."""
    from . import season
    reset = await season.reset_at(db)
    if not reset:
        return 0, True
    where = "(event IN (%s) OR %s)" % (",".join("?" * len(WIPED_EVENTS)),
                                        " OR ".join("(event >= ? AND event < ?)" for _ in WIPED_PREFIXES))
    args = [*WIPED_EVENTS]
    for p in WIPED_PREFIXES:
        args += [p, p[:-1] + chr(ord(p[-1]) + 1)]
    if (await db.kv_get(WIPED_KV, None)) == str(reset):
        return 0, True   # done for this reset: nothing stored since predates it
    n, finished = await _sweep(db, "wiped", str(reset), where, tuple(args), max_batches)
    if finished:
        await db.kv_set(WIPED_KV, str(reset))
    return n, finished


LOG_DAYS = 30             # the command log (hand commands) and read notifications
AUTO_LOG_DAYS = 7         # automation commands: ~12,000 a day with answers up to 20 KB (360,000 rows on 2026-11-22)
KEEP_AUTO_PATHS = ("%/upload",)   # data uploads: the Simulations page lists every one ever made
QUIET_LEVELS = ("info", "done")   # unread notifications of these levels go after LOG_DAYS too; the rest wait until read


async def _first_id(db, table: str, col: str, cut: str) -> int | None:
    """The first id stored at or after `cut` (ids grow with time): everything below it is older. A binary search over
    ids (about 20 single-row reads): a scan by time read every old row, and `DELETE ... WHERE at < ?` the whole table
    (no index), which on a slow disk held the server for minutes (2026-11-22)."""
    row = await db.fetchone(f"SELECT MIN(id) AS lo, MAX(id) AS hi FROM {table}")
    if not row or row["hi"] is None:
        return None
    lo, hi = row["lo"], row["hi"] + 1   # answer in [lo, hi]
    while lo < hi:
        mid = (lo + hi) // 2
        r = await db.fetchone(f"SELECT id, {col} AS t FROM {table} WHERE id >= ? ORDER BY id LIMIT 1", (mid,))
        if r is None or str(r["t"]) >= cut:
            hi = mid             # every row from mid on is new
        else:
            lo = r["id"] + 1     # every row up to r is old
    return lo                    # rows below lo are old, the rest new


LOG_BATCH = 1000          # rows per delete; automation answers run to 20 KB each, so batches stay small on a slow disk
LOG_BATCHES = 3           # per call (every minute while a clean-up is unfinished)


async def prune_logs(db, now: datetime | None = None, max_batches: int = LOG_BATCHES) -> tuple[int, bool]:
    """The command log and the bell (owner 2026-11-22: the database had doubled to 1.3 GB on a slow disk): hand
    commands and read notifications go after LOG_DAYS, automation commands after AUTO_LOG_DAYS (uploads kept), quiet
    unread notifications after LOG_DAYS. (deleted, finished)."""
    now = now or datetime.now(timezone.utc)
    month, week = _iso(now - timedelta(days=LOG_DAYS)), _iso(now - timedelta(days=AUTO_LOG_DAYS))
    a_month, a_week = await _first_id(db, "actions", "at", month), await _first_id(db, "actions", "at", week)
    n_month = await _first_id(db, "notifications", "created_at", month)
    keep = " AND ".join("path NOT LIKE ?" for _ in KEEP_AUTO_PATHS)
    jobs = []
    if a_month:
        jobs.append(("DELETE FROM actions WHERE id IN (SELECT id FROM actions WHERE id < ? LIMIT ?)", (a_month,)))
    if a_week:
        jobs.append((f"DELETE FROM actions WHERE id IN (SELECT id FROM actions WHERE id < ? AND user = 'automation' "
                     f"AND {keep} LIMIT ?)", (a_week, *KEEP_AUTO_PATHS)))
    if n_month:
        q = ",".join("?" * len(QUIET_LEVELS))
        jobs.append((f"DELETE FROM notifications WHERE id IN (SELECT id FROM notifications WHERE id < ? "
                     f"AND (read = 1 OR level IN ({q})) LIMIT ?)", (n_month, *QUIET_LEVELS)))
    done, left = 0, max_batches
    for sql, args in jobs:
        while True:
            if left <= 0:
                return done, False
            left -= 1
            n = (await db.execute(sql, (*args, LOG_BATCH))).rowcount or 0
            done += n
            if n < LOG_BATCH:
                break
            await asyncio.sleep(0.05)
    return done, True


async def thin_history(db, now: datetime | None = None) -> None:
    """Stockpile history and backlog metrics older than THIN_DAYS: one value per day (whole UTC days only, so a day is
    never summed up twice from a part of it)."""
    day = ((now or datetime.now(timezone.utc)) - timedelta(days=THIN_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
    cut = _iso(day)
    await db.execute("DELETE FROM inventory_history WHERE ts < ? AND ts NOT IN "
                     "(SELECT MAX(ts) FROM inventory_history WHERE ts < ? GROUP BY substr(ts, 1, 10), resource)", (cut, cut))
    await db.execute("DELETE FROM hub_inventory_history WHERE ts < ? AND ts NOT IN "
                     "(SELECT MAX(ts) FROM hub_inventory_history WHERE ts < ? GROUP BY substr(ts, 1, 10), hub, resource)",
                     (cut, cut))
    noon = "T12:00:00+00:00"
    await db.execute("INSERT OR REPLACE INTO metric_history(ts, metric, value) "
                     "SELECT substr(ts, 1, 10) || ?, metric, AVG(value) FROM metric_history WHERE ts < ? "
                     "GROUP BY substr(ts, 1, 10), metric", (noon, cut))
    await db.execute("DELETE FROM metric_history WHERE ts < ? AND substr(ts, 11) != ?", (cut, noon))
    # saved game messages (Messages search): salvage notices kept SALVAGE_MESSAGE_DAYS (Joe 2026-12-23: most of the
    # bulk, each names its own site); rows saved before 1.627.0 still carry a raw copy nothing reads
    msg_cut = _iso((now or datetime.now(timezone.utc)) - timedelta(days=SALVAGE_MESSAGE_DAYS))
    await db.execute("DELETE FROM game_messages WHERE title LIKE 'Salvage discovered:%' AND created_at < ?", (msg_cut,))
    await db.execute("UPDATE game_messages SET payload = NULL WHERE payload IS NOT NULL")


SALVAGE_MESSAGE_DAYS = 30
COMPACT_KV = "history_compacted"
COMPACT_TRIES = 8


async def compact_once(db) -> dict | None:
    """Give the space the clean-up freed back to the disk, once (owner 2026-11-13): SQLite reuses freed pages but never
    shrinks the file by itself. VACUUM rewrites the database, holding it for about a minute at this size; it is tried
    up to COMPACT_TRIES times, half an hour apart at least (each attempt is recorded first, so a restart in the middle
    counts as one)."""
    import asyncio
    import os
    last = await db.kv_get(COMPACT_KV, None) or {}
    tries = int(last.get("tries") or 1) if last else 0
    if last.get("state") in ("done", "not needed") or tries >= COMPACT_TRIES:
        return None
    try:
        if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last["at"])).total_seconds() < 1800:
            return None
    except (KeyError, TypeError, ValueError):
        pass
    free = (await db.fetchone("PRAGMA freelist_count") or {}).get("freelist_count") or 0
    pages = (await db.fetchone("PRAGMA page_count") or {}).get("page_count") or 1
    before = round(os.path.getsize(db.path) / 1048576, 1) if os.path.exists(db.path) else None
    rec = {"at": _iso(datetime.now(timezone.utc)), "before_mb": before, "free_pct": round(100 * free / pages),
           "tries": tries + 1}
    await db.kv_set(COMPACT_KV, {**rec, "state": "started"})
    if free / pages < 0.2:
        rec["state"] = "not needed"
    else:
        # VACUUM is refused ("database table is locked", live 2026-11-13) while any other statement on the connection
        # is half read, which under load is most of the time: a few tries seconds apart, and again on later days
        for i in range(6):
            try:
                await db.conn.commit()
                await db.conn.execute("VACUUM")
                await db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                rec.update(state="done", after_mb=round(os.path.getsize(db.path) / 1048576, 1))
                rec.pop("error", None)
                break
            except Exception as e:   # no room on the disk, or the database busy: left as it is
                rec.update(state="failed", error=str(e)[:200])
                if "lock" not in str(e).lower():
                    break
                await asyncio.sleep(2)
    await db.kv_set(COMPACT_KV, rec)
    return rec


WARM = {"done": True}   # main.py clears it while the database file is being read into the cache after a start


async def daily(db, now: datetime | None = None) -> int | None:
    """Run the clean-up when a day has passed since the last finished one (or one is unfinished). Returns the events
    deleted, None when it wasn't due."""
    if not WARM["done"]:   # its scans would crawl on a cold slow disk (2026-11-22): wait for the warm-up
        return None
    now = now or datetime.now(timezone.utc)
    st = await db.kv_get(STATE_KV, {}) or {}
    try:
        last = datetime.fromisoformat(st["at"]) if st.get("at") else None
    except (TypeError, ValueError):
        last = None
    if last and not st.get("more") and st.get("rules") == RULES and (now - last).total_seconds() < 86400:
        await compact_once(db)   # after a finished clean-up
        return None
    t0 = time.monotonic()
    if not st.get("more"):
        log.info("history clean-up started")
        await thin_history(db, now)
    w, wiped_done = await prune_wiped(db)
    n, finished = await prune_events(db, now)
    g, logs_done = await prune_logs(db, now)
    n, finished = n + w + g, finished and wiped_done and logs_done
    if finished:
        try:   # the write-ahead log only shrinks when it is emptied on purpose (it had grown to 139 MB, 2026-11-13)
            await db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    took = time.monotonic() - t0
    (log.warning if took > 30 else log.info)("history clean-up: %d deleted in %.1f s%s", n, took,
                                              "" if finished else ", more at the next call")
    await db.kv_set(STATE_KV, {"at": _iso(now), "more": not finished, "rules": RULES, "deleted": n + (st.get("deleted") or 0 if st.get("more") else 0)})
    return n
