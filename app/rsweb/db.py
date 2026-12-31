"""SQLite storage: snapshots, full event history, timers, notifications, visits."""
from __future__ import annotations

import asyncio
import contextvars
import os
import hashlib
import json
import marshal
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import aiosqlite

from . import perf

# mining and salvage events: targets folds them per system into star_resources (gen["res"] moves on each)
RES_KINDS = ("site.depleted", "salvage.depleted", "salvage.discovered", "mining.started", "mining.retargeted", "mining.relocated")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA journal_size_limit=67108864;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS star_resources (star TEXT PRIMARY KEY, data TEXT NOT NULL);
-- saved values changed, by which process (2.3.0, RS_ROLE core / web): each process drops its decoded copies of what the
-- other one changed (DB.sync_others). Filled by each process's own TEMP triggers.
CREATE TABLE IF NOT EXISTS kv_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, src TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Every game event we have ever seen (the game only keeps ~10k).
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT UNIQUE NOT NULL,
    event TEXT NOT NULL,
    category TEXT,
    replicant_code TEXT,
    device_code TEXT,
    device_type TEXT,
    star TEXT,
    location TEXT,
    payload TEXT,
    created_at TEXT,
    received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_received ON events(received_at);
CREATE INDEX IF NOT EXISTS ix_events_category ON events(category);
CREATE INDEX IF NOT EXISTS ix_events_device ON events(device_code);
CREATE INDEX IF NOT EXISTS ix_events_event ON events(event);
-- per-system lookups (targets.system_resources / system_targets): star = ? OR location in [STAR-, STAR.)
CREATE INDEX IF NOT EXISTS ix_events_star_event ON events(star, event);
CREATE INDEX IF NOT EXISTS ix_events_loc_event ON events(location, event);

-- the latest life stage a survey scan reported for each planet or moon (traffic.life_bodies keeps it as scans arrive,
-- so nothing re-reads the ~470,000 stored scans after a restart or a clean-up)
CREATE TABLE IF NOT EXISTS life_bodies (
    designation TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    species TEXT,
    name TEXT,
    seq INTEGER NOT NULL
);

-- each (device, kind)'s newest event: kept by the history clean-up (events.life, history.py); dkey '' = no device
CREATE TABLE IF NOT EXISTS event_latest (
    dkey TEXT NOT NULL,
    event TEXT NOT NULL,
    seq INTEGER NOT NULL,
    PRIMARY KEY (dkey, event)
);
-- the newest event of a kind across devices (latest_seqs by kind, MAX(seq) per kind)
CREATE INDEX IF NOT EXISTS ix_event_latest_event ON event_latest(event, seq);

-- Things in progress with a known finish time (travel, prints, scans ...).
CREATE TABLE IF NOT EXISTS timers (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    device_code TEXT,
    replicant_code TEXT,
    location TEXT,
    started_at TEXT,
    ends_at TEXT NOT NULL,
    source TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT,
    level TEXT NOT NULL,          -- alert | done | info
    title TEXT NOT NULL,
    body TEXT,
    link TEXT,
    created_at TEXT NOT NULL,
    read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_notif_read ON notifications(read, id);

-- Per-person visit tracking for the "since you were last here" digest.
CREATE TABLE IF NOT EXISTS visitors (
    email TEXT PRIMARY KEY,
    last_seen_at TEXT NOT NULL,
    visit_started_at TEXT NOT NULL,
    baseline_at TEXT NOT NULL,
    digest_dismissed INTEGER NOT NULL DEFAULT 0
);

-- Resource totals over time (for charts and the digest's inventory delta).
CREATE TABLE IF NOT EXISTS inventory_history (
    ts TEXT NOT NULL,
    resource TEXT NOT NULL,
    qty REAL NOT NULL,
    PRIMARY KEY (ts, resource)
);

-- Each printing hub's stockpile at its printing locations over time (hubstock.py, Dashboard › Hub stockpiles).
CREATE TABLE IF NOT EXISTS hub_inventory_history (
    ts TEXT NOT NULL,
    hub TEXT NOT NULL,
    resource TEXT NOT NULL,
    qty REAL NOT NULL,
    PRIMARY KEY (ts, hub, resource)
);

-- Mining output per fleet (fleetyield.py, Fleets › Production): stockpile gains at the places a fleet's devices mine,
-- per UTC hour.
CREATE TABLE IF NOT EXISTS fleet_yield (
    hour TEXT NOT NULL,
    fleet TEXT NOT NULL,
    location TEXT NOT NULL,
    resource TEXT NOT NULL,
    qty REAL NOT NULL,
    PRIMARY KEY (hour, fleet, location, resource)
);

-- Logistics backlog samples over time (metrics.py, Dashboard › Logistics backlog).
CREATE TABLE IF NOT EXISTS metric_history (
    ts TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (ts, metric)
);

-- Cached system scans / location details.
-- The device list, one row per device (kv_set("devices") writes only the devices that changed; the kv row "devices"
-- holds their order). See DB._rows_write.
CREATE TABLE IF NOT EXISTS device_rows (
    key TEXT NOT NULL,
    code TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (key, code)
);

-- Large dictionaries (DICT_ROWS), one row per entry: a change rewrites only the entries that changed, not megabytes
-- (2026-11-23: "surveyed", 8.9 MB, was written whole after every finished scan, ~13 a minute). See DB._drows_write.
CREATE TABLE IF NOT EXISTS kv_rows (
    key TEXT NOT NULL,
    code TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (key, code)
);

CREATE TABLE IF NOT EXISTS systems (
    star TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Every game message (GET /messages) the app has read, for the Messages page search: the game's list is read 50 at a
-- time, so the page alone shows only the latest ones. Older ones are read in once, oldest first (ingest.backfill_messages).
CREATE TABLE IF NOT EXISTS game_messages (
    id TEXT PRIMARY KEY,
    message_type TEXT,
    category TEXT,
    title TEXT,
    body TEXT,
    created_at TEXT,
    payload TEXT
);
CREATE INDEX IF NOT EXISTS ix_game_messages_created ON game_messages(created_at);

-- Every command issued through the UI.
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    user TEXT,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    body TEXT,
    status INTEGER,
    response TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Saved values decoded once and kept in memory until the next kv_set (the star catalog is ~13 MB of JSON and read
# several times per page and per tick). Each read gets its own copy of the top level and of each list item, so a
# caller annotating star dicts (the map does) doesn't change the cached catalog.
CACHED = {"stars"}
STUCK_READ_S = 5.0   # a read connection busy this long with one statement is passed over while another is free
READ_POOL = max(1, min(8, int(os.environ.get("DB_READERS", "4") or 4)))   # read connections (the first for the engine)
# True in a task holding the engine lock (engine_base.EngineLock): its reads may use the first read connection, which
# pages never take. Live 2026-12-25 three slow page/connector scans held every reader, and the asteroid sync waited 10 min
# behind them with the engine lock held: nothing ran. A slow page read now delays only pages.
ENGINE_READ: contextvars.ContextVar[bool] = contextvars.ContextVar("engine_read", default=False)

# 2.3.0: the server can run as two processes on one database: "core" (engine, event stream, polls, every command and
# every write) and "web" (pages, read-only). Unset: one process does everything, as before.
ROLE = os.environ.get("RS_ROLE", "").strip().lower()
SYNC_S = 0.25
CHANGES_KEEP = 20_000   # kv_changes rows kept behind the newest (the core prunes older ones as it reads)   # how often a process looks for the other one's changes (at most; only when it reads saved values)


class NeedsCore(BaseException):
    """Raised in the page process by anything that would write to the database or call the game: the request is
    then handled again by the core process (main.py), which owns both."""


class _NoWrites:
    """The page process's stand-in for the write connection."""

    def __getattr__(self, name):
        async def refuse(*a, **k):
            raise NeedsCore(f"write ({name}) in the page process")
        return refuse

    def execute(self, *a, **k):
        raise NeedsCore("write in the page process")

    executemany = executescript = execute


_CHANGE_TRIGGERS = """
CREATE TEMP TRIGGER IF NOT EXISTS chg_kv_ins AFTER INSERT ON main.kv BEGIN
  INSERT INTO kv_changes(key, src) VALUES (NEW.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_kv_upd AFTER UPDATE OF value ON main.kv WHEN OLD.value IS NOT NEW.value BEGIN
  INSERT INTO kv_changes(key, src) VALUES (NEW.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_kv_del AFTER DELETE ON main.kv BEGIN
  INSERT INTO kv_changes(key, src) VALUES (OLD.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_dr_ins AFTER INSERT ON main.device_rows BEGIN
  INSERT INTO kv_changes(key, src) VALUES (NEW.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_dr_upd AFTER UPDATE ON main.device_rows BEGIN
  INSERT INTO kv_changes(key, src) VALUES (NEW.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_dr_del AFTER DELETE ON main.device_rows BEGIN
  INSERT INTO kv_changes(key, src) VALUES (OLD.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_kr_ins AFTER INSERT ON main.kv_rows BEGIN
  INSERT INTO kv_changes(key, src) VALUES (NEW.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_kr_upd AFTER UPDATE ON main.kv_rows BEGIN
  INSERT INTO kv_changes(key, src) VALUES (NEW.key, '{src}'); END;
CREATE TEMP TRIGGER IF NOT EXISTS chg_kr_del AFTER DELETE ON main.kv_rows BEGIN
  INSERT INTO kv_changes(key, src) VALUES (OLD.key, '{src}'); END;
"""


def detached_task(coro, name: str | None = None) -> asyncio.Task:
    """A background task that is not part of whoever started it: it reads on the shared read connections, not the
    engine's own, and its database time isn't counted to the engine stage that started it. A task started inside the
    engine lock inherits both (2.2.6: the system resources fill ran on the engine's reader and held every engine read
    behind it: rock chase 113 s of database time, live 2026-12-25)."""
    from . import perf
    ctx = contextvars.copy_context()
    ctx.run(ENGINE_READ.set, False)
    ctx.run(perf._stage.set, None)
    return asyncio.create_task(coro, name=name, context=ctx)
SPLIT_KEYS = ("devices", "inventory", "stars")   # their VIRT… (simulated) part goes to sim:<key>
# lists stored one row per item (device_rows) instead of one JSON value: key -> the item field that names the row (None:
# a digest of the item, for append-only lists such as the log). Jobs and the log were rewritten whole on every job step
# and log line, ~20 MB a minute (write meter, 2026-11-23).
ROW_KEYS: dict[str, str | None] = {"devices": "device_code", "automation_jobs": "id", "automation_log": None,
                                   "fleets": "id"}
ROWS_MARK = "__device_rows__"
# dictionaries stored one row per entry (kv_rows): key -> the name of one part whose own entries are rows too (None:
# only the top level). kv_get / kv_set behave as before for every caller.
# A (name, field) pair: that part is a list of dictionaries, one row each, named by `field` (the star catalog's
# "stars", by designation). Values that don't fit (duplicate names, other types) are stored whole as before.
DICT_ROWS: dict[str, Any] = {"surveyed": None, "others": "stars", "stars": ("stars", "designation"),
                             "census_stars": None, "locations": None}
DICT_MARK = "__kv_rows__"
_SEP = "\t"
_MISSING = object()
PACK_MAX = 8_000_000   # (2 MB until 1.407.0: four values read every tick had grown just past it)
# saved values up to this many characters of JSON are also kept decoded in memory (kv_get)


def _row_codes(field: str | None, value: Any) -> list | None:
    """Each list item's row name (see ROW_KEYS), or None when `value` isn't such a list."""
    if not isinstance(value, list):
        return None
    if field:
        return [d.get(field) if isinstance(d, dict) else None for d in value]
    codes, seen = [], {}
    try:
        for d in value:
            try:
                b = marshal.dumps(d, 2)
            except ValueError:   # parts of a shared view
                from .frozen import thaw
                b = marshal.dumps(thaw(d), 2)
            h = hashlib.blake2b(b, digest_size=8).hexdigest()
            seen[h] = seen.get(h, 0) + 1
            codes.append(h if seen[h] == 1 else f"{h}#{seen[h]}")
    except ValueError:
        return None
    return codes


def _copy(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: ([dict(x) if isinstance(x, dict) else x for x in w] if isinstance(w, list) else
                    dict(w) if isinstance(w, dict) else w) for k, w in v.items()}
    return v


# Survey fields read across every stored scan, kept in columns of their own so those readers don't decode every survey
# (Joe 2026-11-24): radius (star.radius_solar), tags (system_tags as JSON text, '[]' when none), shops (how many the
# scan lists) and megas (1 when the scan mentions a megastructure anywhere). Triggers fill them on every write, so the
# writers stay plain INSERT OR REPLACE / UPDATE ... SET data.
SYSTEM_COLS = {"radius": "REAL", "tags": "TEXT", "shops": "INTEGER", "megas": "INTEGER"}
_SYS_SET = """radius = CASE WHEN json_valid({d}) THEN json_extract({d}, '$.star.radius_solar') END,
    tags = COALESCE(CASE WHEN json_valid({d}) AND json_type({d}, '$.system_tags') = 'array'
                    THEN json_extract({d}, '$.system_tags') END, '[]'),
    shops = CASE WHEN json_valid({d}) AND json_type({d}, '$.shops') = 'array' THEN json_array_length({d}, '$.shops') ELSE 0 END,
    megas = instr({d}, 'megastructure') > 0"""
SYSTEM_TRIGGERS = f"""
CREATE TRIGGER IF NOT EXISTS systems_cols_ins AFTER INSERT ON systems BEGIN
    UPDATE systems SET {_SYS_SET.format(d="NEW.data")} WHERE star = NEW.star; END;
CREATE TRIGGER IF NOT EXISTS systems_cols_upd AFTER UPDATE OF data ON systems BEGIN
    UPDATE systems SET {_SYS_SET.format(d="NEW.data")} WHERE star = NEW.star; END;
-- a counter every write to systems moves: readers that memoize on the stored surveys key on it (db.systems_ver)
-- instead of COUNT(*) / MAX(updated_at), which read every survey's row (pathing_pass waited on one 1,231 s, 2026-12-25)
CREATE TABLE IF NOT EXISTS systems_ver (id INTEGER PRIMARY KEY CHECK (id = 1), ver INTEGER NOT NULL);
INSERT OR IGNORE INTO systems_ver(id, ver) VALUES (1, 0);
CREATE TRIGGER IF NOT EXISTS systems_ver_ins AFTER INSERT ON systems BEGIN UPDATE systems_ver SET ver = ver + 1; END;
CREATE TRIGGER IF NOT EXISTS systems_ver_upd AFTER UPDATE ON systems BEGIN UPDATE systems_ver SET ver = ver + 1; END;
CREATE TRIGGER IF NOT EXISTS systems_ver_del AFTER DELETE ON systems BEGIN UPDATE systems_ver SET ver = ver + 1; END;
"""


# Each connection's own page cache: SQLite's default is 2 MB, so every read past it went back to the file (and, cold,
# to a slow disk). 32 MB a connection keeps the hot tables and indexes decoded; 5 connections = 160 MB at most.
CONN_PRAGMAS = "PRAGMA cache_size=-32768"


class DB:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self.rconn: aiosqlite.Connection | None = None   # the first of rpool (kept for older callers)
        self.rpool: list[aiosqlite.Connection] = []
        self._busy: dict[int, int] = {}       # id(read connection) -> reads under way on it
        self._began: dict[int, list[float]] = {}   # id(read connection) -> when each read under way began (monotonic)
        self._cache: dict[str, Any] = {}
        self._derived: dict[tuple[str, str], Any] = {}
        self._packed: dict[str, bytes] = {}   # key -> the decoded value, marshaled (see kv_get)
        self._frozen_items: dict[str, dict[bytes, Any]] = {}   # kv_frozen: each row's frozen copy by its bytes
        self._ver: dict[str, int] = {}        # key -> writes seen, so a read racing a write isn't kept
        self._digest: dict[str, bytes] = {}   # key -> digest of the JSON last written (see _kv_write)
        self._drows: dict[str, dict] = {}     # DICT_ROWS key -> {"obj": {code: entry}, "all": marshaled whole or None}
        self._rows: dict[str, dict] = {}      # ROW_KEYS key -> {"order": [codes], "raw": {code: bytes}, "obj": {code: bytes}}
        self.gen: dict[str, int] = {"systems": 0, "scans": 0, "all": 0, "kept": 0}   # bumped on writes; memo keys for readers of those rows
        # "kept": bumped when a delete may take events of the kinds kept for ever (history.KEEP_*: scans, contracts, deals …);
        # the daily clean-up only takes kinds with a lifetime (execute(..., expiring=True)), so it leaves readers of
        # the kept kinds their memos
        self.star_gen: dict[str, int] = {}    # star -> bumped when an event, a location detail or a scan of it is stored
        self._sim_split: set[str] = set()
        self._kept: dict[str, dict] = {}      # kept_rows memos
        self._recent: dict[str, dict] = {}    # recent_rows memos
        self._kept_locks: dict[str, asyncio.Lock] = {}
        self.role = ROLE if ROLE in ("core", "web") else ""   # "": the only process on this database
        self._sync = {"at": 0.0, "id": 0, "seq": 0, "sys": 0, "busy": False}

    async def open(self) -> None:
        if self.role == "web":
            await self._open_readers()
            self.conn = _NoWrites()   # every write goes to the core process
            await self._sync_start()
            return
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.set_trace_callback(perf.sql_tracer("write"))   # stall dumps name the statement a thread runs
        await self.conn.execute(CONN_PRAGMAS)
        await self.conn.executescript(SCHEMA)
        await self._system_columns()
        async with self.conn.execute("PRAGMA table_info(events)") as cur:
            if "life" not in {r[1] for r in await cur.fetchall()}:   # 1.612.0; older rows are stamped by history.migrate
                await self.conn.execute("ALTER TABLE events ADD COLUMN life INTEGER")
        await self.conn.commit()
        # separate_simulated() was a one-time move for databases from before 1.109.0, long done: its full scan of the
        # events table held a start for 15+ minutes on a slow disk (Joe 2026-11-22, 1.3 GB database)
        # page requests read through their own connection (WAL lets it read while the engine writes), so a page's
        # reads don't queue behind the engine's on the one connection's worker thread; every write stays on conn
        # Several read connections (to-do 2, Joe 2026-11-24): tabs and desk windows load side by side instead of
        # taking turns on one. Each keeps its own page cache, so the pool stays small (READ_POOL, env DB_READERS).
        await self._open_readers()
        if self.role == "core":
            await self.conn.executescript(_CHANGE_TRIGGERS.format(src="core"))
            await self.conn.commit()
            await self._sync_start()

    async def _open_readers(self) -> None:
        for _ in range(READ_POOL):
            c = await aiosqlite.connect(self.path)
            c.row_factory = aiosqlite.Row
            await c.execute("PRAGMA query_only=1")
            await c.execute(CONN_PRAGMAS)
            await c.set_trace_callback(perf.sql_tracer(f"read {len(self.rpool) + 1}"))
            self.rpool.append(c)
            self._busy[id(c)] = 0
        self.rconn = self.rpool[0]

    async def _system_columns(self) -> None:
        """Add the SYSTEM_COLS to an older systems table and fill them once (one pass over the stored surveys)."""
        async with self.conn.execute("PRAGMA table_info(systems)") as cur:
            have = {r[1] for r in await cur.fetchall()}
        missing = [c for c in SYSTEM_COLS if c not in have]
        for c in missing:
            await self.conn.execute(f"ALTER TABLE systems ADD COLUMN {c} {SYSTEM_COLS[c]}")
        await self.conn.executescript(SYSTEM_TRIGGERS)
        if missing:
            await self.conn.execute(f"UPDATE systems SET {_SYS_SET.format(d='data')}")

    async def separate_simulated(self) -> None:
        """Move what a simulation left among the real data (before 1.109.0) to its own place: VIRT… systems, stockpile
        keys, devices, stockpiles and stars; its events are kept (jobs wait on them) but marked category simulation."""
        await self.conn.execute("DELETE FROM systems WHERE star LIKE 'VIRT%'")
        await self.conn.execute("DELETE FROM kv WHERE key >= 'loc:VIRT' AND key < 'loc:VIRU'")
        await self.conn.execute("UPDATE events SET category='simulation' WHERE (star LIKE 'VIRT%' OR location LIKE 'VIRT%') "
                                "AND category != 'simulation'")
        await self.conn.commit()
        for key in SPLIT_KEYS:
            cur = await self.kv_get(key)
            if cur is not None:
                await self.kv_set(key, cur)

    async def close(self) -> None:
        for c in self.rpool:
            await c.close()
        self.rpool, self.rconn = [], None
        if self.conn and not isinstance(self.conn, _NoWrites):
            await self.conn.close()

    # --- two processes on one database (2.3.0) ------------------------------------------------------------------
    async def _sync_start(self) -> None:
        r = await self.fetchone("SELECT COALESCE(MAX(id), 0) AS i FROM kv_changes")
        self._sync["id"] = int((r or {}).get("i") or 0)
        r = await self.fetchone("SELECT COALESCE(MAX(seq), 0) AS s FROM events")
        self._sync["seq"] = int((r or {}).get("s") or 0)
        self._sync["sys"] = await self.systems_ver()
        self._sync["at"] = time.monotonic()

    def forget(self, key: str) -> None:
        """Drop every decoded copy of `key`: another process changed it."""
        self._cache.pop(key, None)
        self._packed.pop(key, None)
        self._rows.pop(key, None)
        self._drows.pop(key, None)
        self._digest.pop(key, None)
        self._frozen_items.pop(key, None)
        self._ver[key] = self._ver.get(key, 0) + 1   # a read under way doesn't keep what it read
        for k in [k for k in self._derived if k[0] == key]:
            del self._derived[k]
        if key.startswith("loc:"):
            self.touch_star(key[4:])

    async def sync_others(self, force: bool = False) -> int:
        """Take in what the other process changed since the last look (at most every SYNC_S): saved values it
        wrote, and for the page process, the events, surveys and deletes the core stored. Returns keys dropped."""
        s = self._sync
        if not self.role or s["busy"] or (not force and time.monotonic() - s["at"] < SYNC_S):
            return 0
        s["busy"] = True
        try:
            s["at"] = time.monotonic()
            other = "web" if self.role == "core" else "core"
            rows = await self.fetchall("SELECT id, key, src FROM kv_changes WHERE id > ? ORDER BY id", (s["id"],))
            if rows:
                s["id"] = rows[-1]["id"]
            rows = [r for r in rows if r["src"] == other]   # its own writes a process already knows
            keys = {r["key"] for r in rows if r["key"] and not r["key"].startswith("#")}
            marks = [r["key"] for r in rows if r["key"].startswith("#")]
            for k in keys:
                self.forget(k)
            for m in marks:   # deletes in the other process (execute): the memos over those rows start over
                if m.startswith("#star:"):   # a survey the core stored: that system's memos (targets.system_resources)
                    self.touch_star(m[6:])
                    continue
                if m in ("#del:all", "#del:kept"):
                    self.gen["all"] += 1
                if m == "#del:kept":
                    self.gen["kept"] += 1
            if self.role == "core" and s["id"] - s.get("pruned", 0) > CHANGES_KEEP:   # the page process reads within seconds
                s["pruned"] = s["id"]
                # straight on the connection: execute() would count it as deleted kept rows (" KV" in the statement)
                # and start every memo over the kept events (2.3.0-2.3.4: the AMI fold reread every ami.* event)
                await self.conn.execute("DELETE FROM kv_changes WHERE id < ?", (s["id"] - CHANGES_KEEP,))
                await self.conn.commit()
            if self.role == "web":
                new = await self.fetchall("SELECT seq, event, star, location FROM events WHERE seq > ? ORDER BY seq LIMIT 5001",
                                          (s["seq"],))
                if len(new) > 5000:   # far behind: every per-star memo starts over
                    self.gen["all"] += 1
                    self.gen["scans"] += 1
                    self.gen["res"] = self.gen.get("res", 0) + 1
                    r = await self.fetchone("SELECT COALESCE(MAX(seq), 0) AS s FROM events")
                    s["seq"] = int((r or {}).get("s") or 0)
                else:
                    for e in new:
                        self._note_event(e.get("event"), e.get("star"), e.get("location"))
                    if new:
                        s["seq"] = new[-1]["seq"]
                ver = await self.systems_ver()
                if ver != s["sys"]:   # surveys written: the core marks each system (#star:), deletes mark #del
                    s["sys"] = ver
                    self.gen["systems"] += 1
            return len(keys)
        finally:
            s["busy"] = False

    def _note_event(self, event: str | None, star: str | None, location: str | None) -> None:
        """The in-memory bookkeeping for a stored event (insert_event; the page process for the core's events)."""
        self.touch_star(star)
        self.touch_star(location)
        if event == "scan.completed":
            self.gen["scans"] += 1
        if event in RES_KINDS:
            self.gen["res"] = self.gen.get("res", 0) + 1

    def _reader(self, engine: bool | None = None) -> aiosqlite.Connection:
        """The connection for a read: the least busy read-only one, for pages and the engine alike.

        Every write runs on `conn`, one statement at a time on its worker thread, and commits at once, so a reader sees
        it as soon as the write returns. Engine reads used to run on `conn` too: live 2026-12-21, a slow scan of the
        events table (a day of deals, read through the event index all over a 2 GB file on a busy disk) sat on it for
        20+ minutes, and every write queued behind it: the stream, every sync and the tick stalled with the CPU idle.
        On a read connection a slow read only delays itself."""
        if not self.rpool:   # tests that never opened the read connections
            return self.conn
        # the least busy one, passing over a connection stuck in a long read: an aiosqlite connection runs one statement
        # at a time, so a read sent to it waits for the whole scan. Live 2026-12-23: with all three readers at one read
        # each, the tie went to the first, which sat 630 s in the asteroid event scan, and every page of the full
        # device read (vqueue.merge reads kv per page) queued behind it: the list froze 74 min and stock prints piled up.
        now = time.monotonic()
        if engine is None:
            engine = ENGINE_READ.get()
        pool = self.rpool if engine or len(self.rpool) < 2 else self.rpool[1:]   # the first is kept free for the engine

        def load(c):
            began = self._began.get(id(c)) or ()
            oldest = min(began) if began else now
            return (now - oldest > STUCK_READ_S, self._busy.get(id(c), 0), -oldest)
        if engine and not (self._busy.get(id(self.rpool[0]), 0)):
            return self.rpool[0]
        return min(pool, key=load)

    def _enter(self, conn) -> float:
        t = time.monotonic()
        self._busy[id(conn)] = self._busy.get(id(conn), 0) + 1
        self._began.setdefault(id(conn), []).append(t)
        return t

    def _leave(self, conn, t: float) -> None:
        self._busy[id(conn)] -= 1
        began = self._began.get(id(conn)) or []
        if t in began:
            began.remove(t)

    # --- generic helpers -------------------------------------------------
    async def execute(self, sql: str, params: Iterable[Any] = (), expiring: bool = False) -> aiosqlite.Cursor:
        """One write. `expiring`: a delete that takes only events with a lifetime (never the kinds kept for ever)."""
        params = tuple(params)
        if sql.lstrip().upper().startswith("INSERT OR REPLACE INTO SYSTEMS") and params \
                and str(params[0] or "").upper().startswith("VIRT"):
            # a simulated system's survey: kept apart (sim:systems), never on the map or the systems pages
            virt = await self.kv_get("sim:systems", {}) or {}
            try:
                virt[params[0]] = json.loads(params[1])
            except (TypeError, ValueError, IndexError):
                pass
            await self._kv_write("sim:systems", virt)
            return await self.conn.execute("SELECT 1")
        t0 = time.perf_counter()
        head = sql.lstrip()[:40].upper()
        if "SYSTEMS" in head:
            self.gen["systems"] += 1
            for v in (params[:1] + params[-1:]):   # the star is the first value of an insert, the last of an update
                self.touch_star(v)
            if self.role == "core" and not head.startswith("DELETE"):
                # the page process starts over only that system's memos (2.13.2: it started over every system's on any
                # survey write, so Mining prospects read all ~9,000 systems again on each load: 133 s live)
                star = params[0] if head.startswith("INSERT") and params else (params[-1] if params else None)
                if isinstance(star, str) and star and len(star) < 80:
                    await self.conn.execute("INSERT INTO kv_changes(key, src) VALUES (?, ?)",
                                            ("#star:" + star.split("-")[0].upper(), self.role))
        if head.startswith("DELETE") and ("EVENTS" in head or " KV" in head or "SYSTEMS" in head):
            self.gen["all"] += 1    # rows gone: every per-star memo starts over
            if not expiring:
                self.gen["kept"] += 1
            if self.role:   # the other process's memos too (sync_others)
                await self.conn.execute("INSERT INTO kv_changes(key, src) VALUES (?, ?)",
                                        ("#del:all" if expiring else "#del:kept", self.role))
        if "EVENTS" in head:
            self.gen["scans"] += 1
        cur = await self.conn.execute(sql, tuple(params))
        await self.conn.commit()
        if "SYSTEMS" in head:
            self.gen["systems"] += 1
        if "EVENTS" in head:
            self.gen["scans"] += 1
        perf.note_query((time.perf_counter() - t0) * 1000, sql)
        return cur

    async def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        """One write statement for many rows, on the write connection, committed at once (for tables the kv and event
        memos don't watch: the generations aren't bumped)."""
        t0 = time.perf_counter()
        await self.conn.executemany(sql, [tuple(r) for r in rows])
        await self.conn.commit()
        perf.note_query((time.perf_counter() - t0) * 1000, sql)

    async def fetchall(self, sql: str, params: Iterable[Any] = (), engine: bool | None = None) -> list[dict]:
        t0 = time.perf_counter()
        conn = self._reader(engine)
        began = self._enter(conn)
        try:
            async with conn.execute(sql, tuple(params)) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
        finally:
            self._leave(conn, began)
        perf.note_query((time.perf_counter() - t0) * 1000, sql)
        return rows

    async def kept_rows(self, key: str, where: str, params: Iterable[Any] = (),
                        cols: str = "seq, event, payload, location, created_at, received_at") -> list[dict]:
        """Events matching `where` (kinds kept for ever, history.KEEP_*), oldest first: read in full once per process,
        then only the rows stored since the last call. Shared: don't change the list or its rows.

        Readers that rebuilt their state from every stored event of a kind on each call (asteroids, megastructure
        contributions, depletion yields, shop sales) held the engine on the 2 GB file: the 1.605–1.618 slowdowns. The
        rows are read again from the start only when a delete may have taken kept events (gen["kept"])."""
        if self.role:
            await self.sync_others()
        t_wait = time.perf_counter()
        async with self._kept_locks.setdefault(key, asyncio.Lock()):
            perf.note_wait((time.perf_counter() - t_wait) * 1000)
            memo = self._kept.get(key)
            if not memo or memo["gen"] != self.gen["kept"]:
                memo = {"gen": self.gen["kept"], "seq": 0, "rows": []}
            # on the engine's reader even for a page: the engine waits on this lock while a page holds it (2026-12-25)
            new = await self.fetchall(f"SELECT {cols} FROM events WHERE ({where}) AND seq > ? ORDER BY seq",
                                      (*tuple(params), memo["seq"]), engine=True)
            if new:
                memo["rows"] = memo["rows"] + new   # a new list: a caller still walking the old one isn't disturbed
                memo["seq"] = new[-1]["seq"]
            if memo["gen"] == self.gen["kept"]:   # nothing kept was deleted while it read
                self._kept[key] = memo
            return memo["rows"]

    async def recent_rows(self, key: str, where: str, params: Iterable[Any], since: str,
                          cols: str = "seq, event, payload, location, created_at, received_at") -> list[dict]:
        """Events matching `where` received at `since` or later, oldest first, kept in memory: each call reads only the
        rows stored since the last one (the first finds where `since` starts by the arrival index). Shared."""
        if self.role:
            await self.sync_others()
        t_wait = time.perf_counter()
        async with self._kept_locks.setdefault("recent:" + key, asyncio.Lock()):
            perf.note_wait((time.perf_counter() - t_wait) * 1000)
            memo = self._recent.get(key)
            if not memo or memo["gen"] != self.gen["all"]:
                row = await self.fetchone("SELECT seq FROM events WHERE received_at >= ? ORDER BY received_at LIMIT 1",
                                          (since,), engine=True)
                memo = {"gen": self.gen["all"], "seq": (row["seq"] - 1) if row else
                        ((await self.fetchone("SELECT COALESCE(MAX(seq), 0) AS s FROM events", engine=True)) or {}).get("s")
                        or 0, "rows": []}
            new = await self.fetchall(f"SELECT {cols} FROM events WHERE seq > ? AND ({where}) ORDER BY seq",
                                      (memo["seq"], *tuple(params)), engine=True)
            rows = [r for r in memo["rows"] if (r.get("received_at") or "") >= since] + new
            memo = {**memo, "rows": rows, "seq": new[-1]["seq"] if new else memo["seq"]}
            if memo["gen"] == self.gen["all"]:
                self._recent[key] = memo
            return rows

    async def side_fetchall(self, queries: list[tuple[str, tuple]]) -> list[list[dict]]:
        """Run long reads (whole-table counts and scans for diagnostics) on a connection of their own: on the shared
        read connection they queued every page behind them for minutes on a slow disk (2026-11-23)."""
        if not self.rconn:     # tests that never opened the read connection
            return [await self.fetchall(q, p) for q, p in queries]
        conn = await aiosqlite.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            conn.row_factory = aiosqlite.Row
            out = []
            for q, p in queries:
                async with conn.execute(q, tuple(p)) as cur:
                    out.append([dict(r) for r in await cur.fetchall()])
            return out
        finally:
            await conn.close()

    async def fetchone(self, sql: str, params: Iterable[Any] = (), engine: bool | None = None) -> dict | None:
        t0 = time.perf_counter()
        conn = self._reader(engine)
        began = self._enter(conn)
        try:
            async with conn.execute(sql, tuple(params)) as cur:
                row = await cur.fetchone()
        finally:
            self._leave(conn, began)
        perf.note_query((time.perf_counter() - t0) * 1000, sql)
        return dict(row) if row else None

    # --- key/value snapshots ---------------------------------------------
    async def kv_set(self, key: str, value: Any) -> None:
        if key in DICT_ROWS:   # rows are marshaled, which takes only plain dicts and lists (ROW_KEYS: per row, _rows_write)
            from .frozen import plain
            value = plain(value)
        if key in SPLIT_KEYS:   # simulated devices / stockpiles / stars never mix with the real ones (sim.py)
            from .sim import split_kv
            value, virt = split_kv(key, value)
            if virt or key in self._sim_split:
                self._sim_split.add(key)
                await self._kv_write(f"sim:{key}", virt or [])
        await self._kv_write(key, value)

    def touch_star(self, place: Any) -> None:
        """Something stored about this system (or a place in it) changed: targets.system_resources reads it again."""
        if isinstance(place, str) and place and len(place) < 80:
            star = place.split("-")[0].upper()
            self.star_gen[star] = self.star_gen.get(star, 0) + 1

    def kv_version(self, key: str) -> tuple[int, int]:
        """Changes with every write of `key` through this database (for memos of values worked out from it)."""
        return id(self), self._ver.get(key, 0)

    async def _kv_write(self, key: str, value: Any) -> None:
        if key.startswith("loc:"):
            self.touch_star(key[4:])
        if key in CACHED and isinstance(value, dict):
            # the cache takes the written value itself (writers hand it over and don't touch it again; readers get
            # copies): dropping it meant decoding 20 MB of star catalog again after every write, a stall of seconds
            # on each prospect, census and scan (2026-11-13)
            self._cache[key] = value
        else:
            self._cache.pop(key, None)
        self._packed.pop(key, None)
        self._ver[key] = self._ver.get(key, 0) + 1
        for k in [k for k in self._derived if k[0] == key]:
            del self._derived[k]
        if key in ROW_KEYS and await self._rows_write(key, value):
            self._ver[key] = self._ver.get(key, 0) + 1
            return
        if key in DICT_ROWS and await self._drows_write(key, value):
            self._ver[key] = self._ver.get(key, 0) + 1
            return
        text = json.dumps(value)
        digest = hashlib.blake2b(text.encode(), digest_size=16).digest()
        try:
            if self._digest.get(key) == digest:
                # the same value as last written (passes save their state every tick whether it changed or not, some
                # of it megabytes): only the timestamp moves. A row deleted meanwhile is written in full.
                cur = await self.execute("UPDATE kv SET updated_at=? WHERE key=?", (now_iso(), key))
                if cur.rowcount:
                    perf.note_write(key, 0)
                    return
            self._digest.pop(key, None)
            await self.execute(
                "INSERT INTO kv(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, text, now_iso()),
            )
            perf.note_write(key, len(text))
            self._digest[key] = digest
        finally:
            self._ver[key] = self._ver.get(key, 0) + 1
            # a read on a read connection while this write was on its way saw the old row and, finding the version
            # unchanged since it began (bumped above before the write, again only now), kept it decoded: every later
            # kv_get handed out that old value until the next write (live 2026-12-24: 50 fusion barge prints for
            # EILAIWO were added to the app's print queue, the read right after it answered queue_length 0, and the next
            # writer saved the stale queue back without them). What was kept during the write is dropped here.
            self._packed.pop(key, None)
            for k in [k for k in self._derived if k[0] == key]:
                del self._derived[k]
            if key in CACHED and isinstance(value, dict):
                self._cache[key] = value
            else:
                self._cache.pop(key, None)

    # --- device rows ---------------------------------------------------------------------------------------------
    # The device list is a megabyte of JSON and something about one device changes with nearly every game event.
    # Stored as one value it was encoded, hashed and rewritten whole each time, and decoded whole on the next read
    # (about a quarter of the server's busy time, 2026-11-13). Stored one row per device, a write compares each
    # device with what was last written and stores only the changed ones; a read hands out copies from memory.
    # kv_get / kv_set("devices") behave as before for every caller.
    async def _rows_load(self, key: str) -> dict | None:
        """The rows of `key` from the database, or None when it is (still) stored as one value."""
        ver = self._ver.get(key, 0)
        row = await self.fetchone("SELECT value FROM kv WHERE key=?", (key,))
        try:
            mark = json.loads(row["value"]) if row else None
        except ValueError:
            mark = None
        if not (isinstance(mark, dict) and mark.get(ROWS_MARK)):
            return None
        data = {r["code"]: r["data"] for r in await self.fetchall("SELECT code, data FROM device_rows WHERE key=?", (key,))}
        order = [c for c in mark.get("order") or [] if c in data]
        st = {"order": order, "raw": {}, "obj": {c: marshal.dumps(json.loads(data[c])) for c in order}}
        if key in self._rows:        # written while this was read
            return self._rows[key]
        if self._ver.get(key, 0) == ver:
            self._rows[key] = st
        return st

    async def _rows_write(self, key: str, value: Any) -> bool:
        """Store a list of devices by row. False: not such a list (stored as one value, as any other key)."""
        codes = _row_codes(ROW_KEYS.get(key, "device_code"), value)
        if not codes or not all(isinstance(c, str) and c for c in codes) or len(set(codes)) != len(codes):
            if self._rows.pop(key, None) is not None or await self._rows_load(key) is not None:
                self._rows.pop(key, None)
                await self.conn.execute("DELETE FROM device_rows WHERE key=?", (key,))
                await self.conn.commit()
            return False
        old = self._rows.get(key) or await self._rows_load(key) or {"order": [], "raw": {}, "obj": {}}
        raw, obj, changed = dict(old["raw"]), dict(old["obj"]), []
        try:
            for c, d in zip(codes, value):
                try:
                    b = marshal.dumps(d, 2)      # version 2: the same content gives the same bytes
                except ValueError:   # a row holding parts of a shared view (frozen.py): marshal takes only plain ones
                    from .frozen import thaw
                    d = thaw(d)
                    b = marshal.dumps(d, 2)
                if raw.get(c) != b or c not in obj:
                    text = json.dumps(d)
                    o = marshal.dumps(json.loads(text))   # what a reader gets: as JSON gives it back
                    if obj.get(c) != o:
                        changed.append((key, c, text))
                    raw[c], obj[c] = b, o
        except ValueError:
            return False
        have = set(codes)
        gone = [c for c in obj if c not in have]
        for c in gone:
            raw.pop(c, None)
            obj.pop(c, None)
        first = not old["order"] and not old["obj"]
        self._rows[key] = {"order": codes, "raw": raw, "obj": obj}
        if not changed and not gone and codes == old["order"] and old.get("all") is not None:
            self._rows[key]["all"] = old["all"]     # nothing a reader sees changed
        t0 = time.perf_counter()
        try:
            if changed:
                await self.conn.executemany(
                    "INSERT INTO device_rows(key, code, data) VALUES(?,?,?) "
                    "ON CONFLICT(key, code) DO UPDATE SET data=excluded.data", changed)
            if gone:
                await self.conn.executemany("DELETE FROM device_rows WHERE key=? AND code=?", [(key, c) for c in gone])
            mark = ""
            if changed or gone or first or codes != old["order"]:
                mark = json.dumps({ROWS_MARK: True, "order": codes})
                await self.conn.execute(
                    "INSERT INTO kv(key, value, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, mark, now_iso()))
            else:
                await self.conn.execute("UPDATE kv SET updated_at=? WHERE key=?", (now_iso(), key))
            await self.conn.commit()
        except Exception:
            self._rows.pop(key, None)    # memory no longer matches the database: read it again next time
            try:
                await self.conn.rollback()
            except Exception:
                pass
            raise
        self._digest.pop(key, None)
        perf.note_write(key, sum(len(t) for _, _, t in changed) + len(mark))
        perf.note_query((time.perf_counter() - t0) * 1000, f"kv write {key}")
        return True

    # --- dictionary rows -----------------------------------------------------------------------------------------
    @staticmethod
    def _flatten(key: str, value: Any) -> dict | None:
        """{row code: entry} for a DICT_ROWS value, or None when it can't be stored that way (stored as one value)."""
        if not isinstance(value, dict):
            return None
        deep, out = DICT_ROWS.get(key), {}
        field = None
        if isinstance(deep, tuple):
            deep, field = deep
        for k, v in value.items():
            if not isinstance(k, str) or _SEP in k:
                return None
            if k == deep and field is None and isinstance(v, dict):
                out[k] = {}
                for k2, v2 in v.items():
                    if not isinstance(k2, str):
                        return None
                    out[k + _SEP + k2] = v2
            elif k == deep and field is not None and isinstance(v, list):
                out[k] = []
                for item in v:
                    name = item.get(field) if isinstance(item, dict) else None
                    if not isinstance(name, str) or not name or k + _SEP + name in out:
                        return None
                    out[k + _SEP + name] = item
            else:
                out[k] = v
        return out

    @staticmethod
    def _assemble(obj: dict) -> dict:
        out: dict = {}
        for c, v in obj.items():
            if _SEP in c:
                top, sub = c.split(_SEP, 1)
                part = out.setdefault(top, {})
                if isinstance(part, dict):
                    part[sub] = v
                elif isinstance(part, list):
                    part.append(v)
            elif isinstance(v, (dict, list)) and not v:
                out[c] = type(v)()     # a part whose entries are rows: a fresh one to fill, never the stored one
            else:
                out[c] = v
        return out

    async def _drows_load(self, key: str) -> dict | None:
        """The entries of `key` from the database, or None when it is (still) stored as one value."""
        if key in self._drows:
            return self._drows[key]
        ver = self._ver.get(key, 0)
        row = await self.fetchone("SELECT substr(value, 1, 40) AS value FROM kv WHERE key=?", (key,))
        if not row or not row["value"].startswith('{"' + DICT_MARK):
            return None
        rows = await self.fetchall("SELECT code, data FROM kv_rows WHERE key=? ORDER BY rowid", (key,))
        st = {"obj": {r["code"]: json.loads(r["data"]) for r in rows}, "all": None}
        if key in self._drows:      # written while this was read
            return self._drows[key]
        if self._ver.get(key, 0) == ver:
            self._drows[key] = st
        return st

    async def _drows_write(self, key: str, value: Any) -> bool:
        """Store a DICT_ROWS dictionary by entry, writing only the entries that changed. False: not such a dictionary
        (stored as one value, as any other key)."""
        flat = self._flatten(key, value)
        old = self._drows.get(key) or await self._drows_load(key)
        if flat is None:
            if old is not None:
                self._drows.pop(key, None)
                await self.conn.execute("DELETE FROM kv_rows WHERE key=?", (key,))
                await self.conn.commit()
            return False
        before = old["obj"] if old else {}
        obj, changed = {}, []
        for c, v in flat.items():
            o = before.get(c, _MISSING)
            if o is not _MISSING and o == v:
                obj[c] = o
                continue
            text = json.dumps(v)
            nv = json.loads(text)       # what a reader gets: as JSON gives it back
            if o is not _MISSING and o == nv:
                obj[c] = o
                continue
            changed.append((key, c, text))
            obj[c] = nv
        gone = [c for c in before if c not in obj]
        self._drows[key] = {"obj": obj, "all": old["all"] if old and not changed and not gone else None}
        t0 = time.perf_counter()
        try:
            if old is None:             # first write this way (or the rows were dropped): start from nothing
                await self.conn.execute("DELETE FROM kv_rows WHERE key=?", (key,))
            if changed:
                await self.conn.executemany(
                    "INSERT INTO kv_rows(key, code, data) VALUES(?,?,?) "
                    "ON CONFLICT(key, code) DO UPDATE SET data=excluded.data", changed)
            if gone:
                await self.conn.executemany("DELETE FROM kv_rows WHERE key=? AND code=?", [(key, c) for c in gone])
            cur = await self.conn.execute("UPDATE kv SET updated_at=? WHERE key=? AND value=?",
                                          (now_iso(), key, json.dumps({DICT_MARK: True})))
            if not cur.rowcount:   # first write this way, or the mark row was deleted meanwhile
                await self.conn.execute(
                    "INSERT INTO kv(key, value, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, json.dumps({DICT_MARK: True}), now_iso()))
            await self.conn.commit()
        except Exception:
            self._drows.pop(key, None)  # memory no longer matches the database: read it again next time
            try:
                await self.conn.rollback()
            except Exception:
                pass
            raise
        self._digest.pop(key, None)
        perf.note_write(key, sum(len(t) for _, _, t in changed))
        perf.note_query((time.perf_counter() - t0) * 1000, f"kv write {key}")
        return True

    def _changed(self, key: str) -> None:
        """What a write of `key` drops besides its rows: the cache, packed copy, digest and derived memos."""
        self._cache.pop(key, None)
        self._packed.pop(key, None)
        self._digest.pop(key, None)
        self._ver[key] = self._ver.get(key, 0) + 2
        for k in [k for k in self._derived if k[0] == key]:
            del self._derived[k]

    async def kv_merge(self, key: str, entries: dict, keep: bool = False) -> None:
        """Set top-level entries of a stored dictionary (keep: only those it doesn't have yet), as kv_get, update and
        kv_set would. For a DICT_ROWS key only these entries are compared and written (1.560.0: each scan read and
        rewrote all 6 MB of "surveyed", a third of the event stream's time)."""
        if not entries:
            return
        st = await self._drows_load(key) if key in DICT_ROWS and key not in CACHED else None
        deep = DICT_ROWS.get(key)
        deep = deep[0] if isinstance(deep, tuple) else deep
        if st is None or any(not isinstance(k, str) or _SEP in k or k == deep for k in entries):
            cur = await self.kv_get(key, {}) or {}
            for k, v in entries.items():
                if not (keep and k in cur):
                    cur[k] = v
            await self.kv_set(key, cur)
            return
        obj, changed = st["obj"], []
        for k, v in entries.items():
            if keep and k in obj:
                continue
            text = json.dumps(v)
            nv = json.loads(text)
            if k in obj and obj[k] == nv:
                continue
            changed.append((key, k, text))
            obj[k] = nv
        if not changed:
            return
        st["all"] = None
        self._changed(key)
        t0 = time.perf_counter()
        try:
            await self.conn.executemany(
                "INSERT INTO kv_rows(key, code, data) VALUES(?,?,?) "
                "ON CONFLICT(key, code) DO UPDATE SET data=excluded.data", changed)
            await self.conn.execute("UPDATE kv SET updated_at=? WHERE key=?", (now_iso(), key))
            await self.conn.commit()
        except Exception:
            self._drows.pop(key, None)
            try:
                await self.conn.rollback()
            except Exception:
                pass
            raise
        perf.note_write(key, sum(len(t) for _, _, t in changed))
        perf.note_query((time.perf_counter() - t0) * 1000, f"kv write {key}")

    async def kv_patch_rows(self, key: str, items: list[dict], merge: bool = True) -> None:
        """Change items of a ROW_KEYS list (devices) by their code without handling the whole list: each item is
        merged into the stored one (merge=False: replaces it); codes not stored yet are added at the end. Keys starting
        with "-" in an item are removed from the stored one ({"-_unconfirmed": 1}). Same result as kv_get, change and
        kv_set (1.560.0)."""
        field = ROW_KEYS.get(key)
        items = [d for d in items if isinstance(d, dict)]
        if not items:
            return
        st = (self._rows.get(key) or await self._rows_load(key)) if field else None
        virt = False
        if key in SPLIT_KEYS:
            from .sim import split_kv
            virt = bool(split_kv(key, items)[1])   # a simulated device: the whole path keeps sim:devices apart
        codes = [d.get(field) for d in items] if field else []

        def apply(old: dict | None, d: dict) -> dict:
            new = {**(old or {}), **{k: v for k, v in d.items() if not k.startswith("-")}} if merge else \
                {k: v for k, v in d.items() if not k.startswith("-")}
            for k in d:
                if k.startswith("-"):
                    new.pop(k[1:], None)
            return new

        if st is None or virt or not all(isinstance(c, str) and c for c in codes) or len(set(codes)) != len(codes):
            cur = await self.kv_get(key, []) or []
            by = dict(zip(codes, items))
            out = [apply(x, by.pop(x.get(field))) if isinstance(x, dict) and x.get(field) in by else x for x in cur]
            out.extend(apply(None, d) for d in by.values())
            await self.kv_set(key, out)
            return
        changed, added = [], []
        try:
            for c, d in zip(codes, items):
                b = st["obj"].get(c)
                new = apply(marshal.loads(b) if b is not None else None, d)
                text = json.dumps(new)
                o = marshal.dumps(json.loads(text))
                if b is not None and b == o:
                    continue
                if b is None:
                    added.append(c)
                st["raw"][c], st["obj"][c] = marshal.dumps(new, 2), o
                changed.append((key, c, text))
        except (ValueError, TypeError):
            self._rows.pop(key, None)
            raise
        if not changed:
            return
        if added:
            st["order"] = st["order"] + added
        st.pop("all", None)
        st.pop("reads", None)
        self._changed(key)
        t0 = time.perf_counter()
        mark = json.dumps({ROWS_MARK: True, "order": st["order"]}) if added else ""
        try:
            await self.conn.executemany(
                "INSERT INTO device_rows(key, code, data) VALUES(?,?,?) "
                "ON CONFLICT(key, code) DO UPDATE SET data=excluded.data", changed)
            if mark:
                await self.conn.execute("UPDATE kv SET value=?, updated_at=? WHERE key=?", (mark, now_iso(), key))
            else:
                await self.conn.execute("UPDATE kv SET updated_at=? WHERE key=?", (now_iso(), key))
            await self.conn.commit()
        except Exception:
            self._rows.pop(key, None)
            try:
                await self.conn.rollback()
            except Exception:
                pass
            raise
        perf.note_write(key, sum(len(t) for _, _, t in changed) + len(mark))
        perf.note_query((time.perf_counter() - t0) * 1000, f"kv write {key}")

    async def kv_row(self, key: str, code: str, default: Any = None) -> Any:
        """One item of a ROW_KEYS list by its code, without copying the whole list."""
        st = (self._rows.get(key) or await self._rows_load(key)) if key in ROW_KEYS else None
        if st is not None:
            b = st["obj"].get(code)
            return marshal.loads(b) if b is not None else default
        field = ROW_KEYS.get(key) or "device_code"
        return next((x for x in await self.kv_get(key, []) or [] if isinstance(x, dict) and x.get(field) == code), default)

    async def kv_get(self, key: str, default: Any = None) -> Any:
        if self.role:
            await self.sync_others()
        t0 = time.perf_counter()
        if key in DICT_ROWS and key not in self._cache:
            st = await self._drows_load(key)
            if st is not None:
                if st["all"] is None:
                    st["all"] = marshal.dumps(self._assemble(st["obj"]))
                value = marshal.loads(st["all"])
                if key in CACHED and key not in self._cache and st is self._drows.get(key):
                    self._cache[key] = value          # its own copy (shares nothing with the rows)
                    value = _copy(value)
                perf.note_kv(key, 0, (time.perf_counter() - t0) * 1000)
                return value
        if key in self._cache:
            value = _copy(self._cache[key])
            perf.note_kv(key, 0, (time.perf_counter() - t0) * 1000)
            return value
        if key in ROW_KEYS:
            st = self._rows.get(key) or await self._rows_load(key)
            if st is not None:
                if st.get("all") is not None:
                    value = marshal.loads(st["all"])
                else:
                    value = [marshal.loads(st["obj"][c]) for c in st["order"]]
                    st["reads"] = st.get("reads", 0) + 1
                    if st["reads"] >= 2:     # read again with no write between: one blob loads a third faster
                        st["all"] = marshal.dumps(value)
                perf.note_kv(key, 0, (time.perf_counter() - t0) * 1000)
                return value
        packed = self._packed.get(key)
        if packed is not None:
            # every caller gets its own copy to change, as a fresh decode gave it, at about half the cost and without
            # a trip to the database
            value = marshal.loads(packed)
            perf.note_kv(key, 0, (time.perf_counter() - t0) * 1000)
            return value
        ver = self._ver.get(key, 0)
        row = await self.fetchone("SELECT value FROM kv WHERE key=?", (key,))
        if not row:
            return default
        value = json.loads(row["value"])
        if self._ver.get(key, 0) == ver:   # no write since the read began
            if key in CACHED:
                self._cache[key] = value
                value = _copy(value)
            elif len(row["value"]) <= PACK_MAX:
                try:
                    self._packed[key] = marshal.dumps(value)
                except ValueError:
                    pass
        elif key in CACHED:
            value = _copy(value)
        perf.note_kv(key, len(row["value"]), (time.perf_counter() - t0) * 1000)   # read + decode
        return value

    async def kv_derived(self, key: str, name: str, fn: Callable[[Any], Any], default: Any = None) -> Any:
        if self.role:
            await self.sync_others()
        return await self._kv_derived(key, name, fn, default)

    async def _kv_derived(self, key: str, name: str, fn: Callable[[Any], Any], default: Any = None) -> Any:
        """fn(value of `key`), worked out once and shared until the key is next written. Callers must not change the
        result. For the hot readers of the star catalog (tens of thousands of stars, read every pass): copying it on each
        read and rebuilding the same lookups was most of an engine pass (2026-10-21)."""
        if (key in ROW_KEYS or key in DICT_ROWS) and (key, name) not in self._derived:
            ver = self._ver.get(key, 0)
            out = fn(await self.kv_get(key, default))
            if self._ver.get(key, 0) != ver:
                return out
            self._derived[(key, name)] = out
        if (key, name) not in self._derived:
            ver = self._ver.get(key, 0)
            row = await self.fetchone("SELECT value FROM kv WHERE key=?", (key,)) if key not in self._cache else None
            src = self._cache[key] if key in self._cache else (json.loads(row["value"]) if row else default)
            if self._ver.get(key, 0) != ver:   # written while it was read: answer, but keep nothing
                return fn(src)
            if key in CACHED and row:
                self._cache[key] = src
            self._derived[(key, name)] = fn(src)
        return self._derived[(key, name)]

    async def kv_view(self, key: str, default: Any = None) -> Any:
        """The saved value itself, shared and never copied: for readers that don't change it (the 13.8 MB star catalog
        was copied whole by kv_get at 30+ read-only places, each copy tens of milliseconds and as much memory). Callers
        must not change the result; use kv_get for a copy to change and write back."""
        return await self.kv_derived(key, "view", lambda v: v, default)

    async def kv_frozen(self, key: str, default: Any = None) -> Any:
        """The saved value as a shared read-only view (frozen.py), decoded once per write: for the engine's hot reads
        (the device list was decoded a hundred times and more per pass). Change a copy, never the view."""
        from .frozen import FrozenList, freeze
        if self.role:
            await self.sync_others()
        if key not in ROW_KEYS:
            return await self.kv_derived(key, "frozen", freeze, default)
        if (key, "frozen") in self._derived:
            return self._derived[(key, "frozen")]
        # one row per item: an item whose stored bytes didn't change keeps its frozen copy from the last view, so a
        # write that changes a few devices refreezes those few, not all 3,650 (2.2.8: the stream writes the device list
        # every few seconds, and refreezing it whole was a tenth of the server's time)
        ver = self._ver.get(key, 0)
        st = self._rows.get(key) or await self._rows_load(key)
        if st is None or self._ver.get(key, 0) != ver:
            return await self.kv_derived(key, "frozen", freeze, default)
        old = self._frozen_items.get(key) or {}
        items, keep = [], {}
        for c in st["order"]:
            b = st["obj"][c]
            it = old.get(b)
            if it is None:
                it = freeze(marshal.loads(b))
            keep[b] = it
            items.append(it)
        view = FrozenList(items)
        if self._ver.get(key, 0) == ver:
            self._frozen_items[key] = keep
            self._derived[(key, "frozen")] = view
        return view

    async def kv_updated(self, key: str) -> str | None:
        row = await self.fetchone("SELECT updated_at FROM kv WHERE key=?", (key,))
        return row["updated_at"] if row else None

    # --- events ------------------------------------------------------------
    async def insert_event(self, ev: dict) -> bool:
        """Store an event; returns False if we already had it."""
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO events(id, event, category, replicant_code, device_code, device_type, "
            "star, location, payload, created_at, received_at, life) VALUES(?,?,?,?,?,?,?,?,?,?,?,9)",
            (
                str(ev.get("id")),
                ev.get("event") or "unknown",
                ev.get("category") or (ev.get("event") or "").split(".")[0],
                ev.get("replicant_code"),
                ev.get("device_code"),
                ev.get("device_type"),
                ev.get("star"),
                ev.get("location"),
                json.dumps(ev.get("payload") or {}),
                ev.get("created_at"),
                now_iso(),
            ),
        )
        if cur.rowcount > 0:   # the newest of its kind for this device: kept until a newer one comes (history.py)
            from .history import FOREVER, base_life
            name, dkey = ev.get("event") or "unknown", ev.get("device_code") or ""
            async with self.conn.execute("SELECT seq FROM event_latest WHERE dkey=? AND event=?", (dkey, name)) as c:
                old = await c.fetchone()
            await self.conn.execute("INSERT INTO event_latest(dkey, event, seq) VALUES(?,?,?) ON CONFLICT(dkey, event) "
                                    "DO UPDATE SET seq=excluded.seq", (dkey, name, cur.lastrowid))
            life = base_life(name)
            if old and life != FOREVER:
                await self.conn.execute("UPDATE events SET life=? WHERE seq=?", (life, old[0]))
        await self.conn.commit()
        self._note_event(ev.get("event"), ev.get("star"), ev.get("location"))
        return cur.rowcount > 0

    # Reads of "the newest event of these kinds for this device" go through event_latest (one row per device and
    # kind, kept by insert_event) and then one primary-key read: never an index walk over the device's or the kind's
    # whole history. Live 2026-12-25, one such walk (the newest ami.transport.digest of a controller, read through
    # ix_events_event over 42,000 rows of a 2.3 GB file) held the engine 620 s.
    @staticmethod
    def _kinds_sql(kinds: Iterable[str] = (), prefix: str | None = None) -> tuple[str, tuple]:
        kinds = tuple(kinds)
        parts, args = [], []
        if kinds:
            parts.append(f"event IN ({','.join('?' * len(kinds))})")
            args += kinds
        if prefix:
            parts.append("(event >= ? AND event < ?)")
            args += [prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)]
        return ("(" + " OR ".join(parts) + ")") if parts else "1", tuple(args)

    async def latest_event(self, device_code: str | None, kinds: Iterable[str] = (), prefix: str | None = None,
                           cols: str = "*") -> dict | None:
        """The newest stored event of `kinds` (or any kind starting with `prefix`, e.g. "directive.") for one device
        ('' or None: events without a device)."""
        where, args = self._kinds_sql(kinds, prefix)
        return await self.fetchone(f"SELECT {cols} FROM events WHERE seq = (SELECT MAX(seq) FROM event_latest "
                                   f"WHERE dkey = ? AND {where})", (device_code or "", *args))

    async def latest_seqs(self, kinds: Iterable[str] = (), prefix: str | None = None,
                          device_codes: Iterable[str] | None = None) -> dict[str, int]:
        """{device code: seq of its newest event of `kinds` / `prefix`} for every device (or only `device_codes`)."""
        where, args = self._kinds_sql(kinds, prefix)
        if device_codes is not None:
            codes = [c for c in dict.fromkeys(device_codes) if c]
            if not codes:
                return {}
            out: dict[str, int] = {}
            for i in range(0, len(codes), 500):
                part = codes[i:i + 500]
                for r in await self.fetchall(f"SELECT dkey, MAX(seq) AS s FROM event_latest WHERE dkey IN "
                                             f"({','.join('?' * len(part))}) AND {where} GROUP BY dkey", (*part, *args)):
                    out[r["dkey"]] = r["s"]
            return out
        return {r["dkey"]: r["s"] for r in await self.fetchall(
            f"SELECT dkey, MAX(seq) AS s FROM event_latest WHERE {where} GROUP BY dkey", args)}

    async def events_by_seq(self, seqs: Iterable[int], cols: str = "*") -> list[dict]:
        """Rows for these seqs (primary-key reads), oldest first."""
        seqs = sorted({int(s) for s in seqs if s})
        out: list[dict] = []
        for i in range(0, len(seqs), 500):
            part = seqs[i:i + 500]
            out += await self.fetchall(f"SELECT {cols} FROM events WHERE seq IN ({','.join('?' * len(part))}) ORDER BY seq",
                                       tuple(part))
        return out

    NEW_ROWS_PK = 20_000   # fewer new rows than this: a kind-range read takes them by the primary key

    async def new_events(self, cols: str, after: int, prefix: str, extra: str = "", args: Iterable[Any] = ()) -> list[dict]:
        """Events of every kind starting with `prefix` stored after seq `after`, oldest first (incremental folds).
        A kind range plus `seq > ?` can't use the kind index's seq order, so it walked every stored row of the
        prefix (260,000 ami.* rows per fold); when few rows are new, the primary-key range reads just those."""
        hi = prefix[:-1] + chr(ord(prefix[-1]) + 1)
        return await self.fetchall(f"SELECT {cols} FROM {await self.events_after(after)} WHERE seq > ? "
                                   f"AND (event >= ? AND event < ?) {extra} ORDER BY seq", (after, prefix, hi, *args))

    async def events_after(self, after: int, engine: bool | None = None) -> str:
        """The FROM target for a read of the events stored after seq `after`: `events NOT INDEXED` (the primary-key
        range: only the new rows) when few are new, else plain `events` (the planner's index of the kinds)."""
        top = (await self.fetchone("SELECT MAX(seq) AS s FROM events", engine=engine) or {}).get("s") or 0
        return "events NOT INDEXED" if after and top - after < self.NEW_ROWS_PK else "events"

    async def system_scans(self) -> dict:
        """Every stored system survey by star, decoded: a shared, read-only view (frozen), read again only when a
        survey is written (systems_ver). 2.2.3: evacuations, the rock chase, the planner and boot each decoded all of
        them on every call. Readers copy what they change (frozen.thaw)."""
        from .frozen import freeze
        ver = await self.systems_ver()
        memo = getattr(self, "_scans_memo", None)
        if memo and memo[0] == ver:
            return memo[1]
        scans = {}
        for r in await self.fetchall("SELECT star, data FROM systems"):
            try:
                scans[r["star"]] = json.loads(r["data"] or "{}")
            except (TypeError, ValueError):
                continue
        view = freeze(scans)
        if await self.systems_ver() == ver:
            self._scans_memo = (ver, view)
        return view

    async def systems_ver(self) -> int:
        """Moves on every insert, update or delete of a stored survey (table systems_ver, kept by triggers)."""
        row = await self.fetchone("SELECT ver FROM systems_ver WHERE id = 1")
        return int((row or {}).get("ver") or 0)

    async def seq_since(self, iso: str) -> int:
        """The last seq received before `iso` (0: none): `seq > seq_since(t)` bounds a read to events received from t
        on, a range on the primary key or on an (event, seq) index instead of a walk over every event of a kind."""
        row = await self.fetchone("SELECT seq FROM events WHERE received_at >= ? ORDER BY received_at LIMIT 1", (iso,))
        if row:
            return int(row["seq"]) - 1
        row = await self.fetchone("SELECT MAX(seq) AS s FROM events")
        return int((row or {}).get("s") or 0)


def row_event(row: dict) -> dict:
    """DB row -> event dict with parsed payload."""
    out = dict(row)
    try:
        out["payload"] = json.loads(row.get("payload") or "{}")
    except (TypeError, ValueError):
        out["payload"] = {}
    return out
