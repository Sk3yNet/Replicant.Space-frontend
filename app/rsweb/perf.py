"""Where the time goes: per-request timing (database queries, saved values decoded, game API calls), engine stage
timings, engine lock holds, and a storage report. Measures only; nothing here changes behavior.

A request's numbers are gathered through a context variable, so the database and API wrappers just call note_*().
Each page answer carries a Server-Timing header (browser dev tools → Network → Timing) and requests over SLOW_MS
are logged. The diagnostics page and the snapshot show the slowest recent requests and stages."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import re
import time
from collections import deque
from datetime import datetime, timezone

log = logging.getLogger("rsweb.perf")

SLOW_MS = 1000
RECENT = 500                       # requests remembered (in memory, since the server started)
_cur: contextvars.ContextVar[dict | None] = contextvars.ContextVar("rsweb_perf", default=None)
# an engine stage's own split of its time (stage_start / stage_split, 2.2.1): database, game requests, and waiting for
# the game's request budget, so a slow stage shows whether the game or the app held it
_stage: contextvars.ContextVar[dict | None] = contextvars.ContextVar("rsweb_stage", default=None)


def stage_start() -> contextvars.Token:
    return _stage.set({"db_ms": 0.0, "api_ms": 0.0, "budget_ms": 0.0})


def stage_split(tok: contextvars.Token) -> dict:
    m = _stage.get() or {}
    _stage.reset(tok)
    return m


def note_wait(ms: float) -> None:
    """Time a stage waited for a shared reader (db.kept_rows / recent_rows) that another task was filling."""
    s = _stage.get()
    if s is not None:
        s["wait_ms"] = s.get("wait_ms", 0.0) + ms


def note_budget_wait(ms: float) -> None:
    s = _stage.get()
    if s is not None:
        s["budget_ms"] += ms
requests: deque = deque(maxlen=RECENT)
stages: dict[str, dict] = {}       # engine stage -> {n, last_ms, max_ms, total_ms}
holds: dict[str, dict] = {}        # engine lock holder -> {n, last_ms, max_ms, total_ms}
waits: dict[str, float] = {"n": 0, "max_ms": 0.0, "total_ms": 0.0}   # requests waiting on the engine lock


def start() -> dict:
    m = {"db_n": 0, "db_ms": 0.0, "kv": {}, "api_n": 0, "api_ms": 0.0, "lock_ms": 0.0}
    _cur.set(m)
    return m


def in_request() -> bool:
    return _cur.get() is not None


SLOW_SQL_MS = 1000   # statements slower than this are named in the stage's report (its three slowest)


def note_query(ms: float, sql: str | None = None) -> None:
    s = _stage.get()
    if s is not None:
        s["db_ms"] += ms
        if sql and ms >= SLOW_SQL_MS:
            k = " ".join(sql.split())[:200]
            s.setdefault("slow_sql", {})[k] = max(ms, s.get("slow_sql", {}).get(k, 0.0))
    m = _cur.get()
    if m is not None:
        m["db_n"] += 1
        m["db_ms"] += ms


def note_kv(key: str, size: int, ms: float) -> None:
    s = _stage.get()
    if s is not None:   # the saved values a stage decoded (a copy each read), by key
        kv = s.setdefault("kv_ms", {})
        kv[key] = kv.get(key, 0.0) + ms
    m = _cur.get()
    if m is not None:
        k = m["kv"].setdefault(key, [0, 0, 0.0])
        k[0] += 1
        k[1] += size
        k[2] += ms


# Saved values written, per key (db.kv_set): {key: [writes, bytes]} since the start, and per minute for the last hour.
# A write of an unchanged value only moves its timestamp (0 bytes). Database overhead (pages, the write-ahead log and
# its checkpoints) comes on top.
writes: dict[str, list] = {}
_write_min: dict[int, dict[str, list]] = {}
_t_start = time.time()


def note_write(key: str, nbytes: int) -> None:
    m = int(time.time() // 60)
    for d in (writes, _write_min.setdefault(m, {})):
        w = d.setdefault(key, [0, 0])
        w[0] += 1
        w[1] += nbytes
    if len(_write_min) > 61:
        for k in sorted(_write_min)[:-61]:
            del _write_min[k]


def writes_report(n: int = 20) -> dict:
    cut = int(time.time() // 60) - 60
    hour: dict[str, list] = {}
    for m, d in _write_min.items():
        if m >= cut:
            for k, (c, b) in d.items():
                h = hour.setdefault(k, [0, 0])
                h[0] += c
                h[1] += b
    mins = max(1.0, min(60.0, (time.time() - _t_start) / 60))
    rows = sorted(({"key": k, "n": c, "mb": round(b / 1048576, 1), "mb_per_min": round(b / 1048576 / mins, 2),
                    "total_mb": round(writes.get(k, [0, 0])[1] / 1048576, 1)} for k, (c, b) in hour.items()),
                  key=lambda r: (-r["mb"], -r["n"]))
    return {"minutes": round(mins), "mb": round(sum(b for _, b in hour.values()) / 1048576, 1),
            "mb_per_min": round(sum(b for _, b in hour.values()) / 1048576 / mins, 2), "rows": rows[:n]}


def note_api(ms: float) -> None:
    s = _stage.get()
    if s is not None:
        s["api_ms"] += ms
    m = _cur.get()
    if m is not None:
        m["api_n"] += 1
        m["api_ms"] += ms


READS_WINDOW = 600                  # game reads are reported over the last 10 minutes
reads: deque = deque(maxlen=3000)  # game GETs: (time, source, path pattern)
_CODE_RE = re.compile(r"/[0-9A-F]{8}(?=/|$)")
_PLACE_RE = re.compile(r"/[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*(?=/|$)")


def read_source() -> str:
    """Who is asking the game: a page, a poller (its task name), an engine stage, or other background work."""
    if in_request():
        return "page"
    try:
        import asyncio
        name = asyncio.current_task().get_name()
    except RuntimeError:
        return "other"
    if name == "automations":
        st = _sampler.get("stage_of")
        stage = st() if st else None
        return f"engine: {stage}" if stage else "engine"
    return "background" if name.startswith("Task-") else name


def path_pattern(path: str) -> str:
    return _PLACE_RE.sub("/{place}", _CODE_RE.sub("/{code}", path.split("?")[0]))


def note_read(path: str) -> None:
    pattern = path_pattern(path)
    reads.append((time.time(), read_source(), pattern))


def reads_report(n: int = 30) -> dict:
    """Game reads per minute over the last READS_WINDOW seconds, by source and path, and the busiest minute."""
    now = time.time()
    recent = [r for r in reads if r[0] >= now - READS_WINDOW]
    span = min(READS_WINDOW, now - recent[0][0]) / 60 if recent else 1
    span = max(span, 1)
    by: dict[tuple, int] = {}
    for _, src, pat in recent:
        by[(src, pat)] = by.get((src, pat), 0) + 1
    minutes: dict[int, int] = {}
    for t, _, _ in recent:
        minutes[int(t // 60)] = minutes.get(int(t // 60), 0) + 1
    return {"minutes": round(span, 1), "per_min": round(len(recent) / span, 1), "peak_min": max(minutes.values(), default=0),
            "rows": [{"source": s, "path": p, "n": c, "per_min": round(c / span, 1)}
                     for (s, p), c in sorted(by.items(), key=lambda x: -x[1])[:n]]}


def note_lock_wait(ms: float) -> None:
    m = _cur.get()
    if m is not None:
        m["lock_ms"] += ms
        waits["n"] += 1
        waits["total_ms"] += ms
        waits["max_ms"] = max(waits["max_ms"], ms)


def _acc(d: dict, name: str, ms: float, cpu_ms: float | None = None, split: dict | None = None) -> None:
    s = d.setdefault(name, {"n": 0, "last_ms": 0.0, "max_ms": 0.0, "total_ms": 0.0, "cpu_ms": 0.0})
    for k, v in (split or {}).items():
        if k == "kv_ms":   # the stage's costliest saved-value reads, summed over its runs (top 8 kept)
            kv = s.setdefault("kv_ms", {})
            for q, ms_q in v.items():
                kv[q] = round(kv.get(q, 0.0) + ms_q, 1)
            if len(kv) > 8:
                s["kv_ms"] = dict(sorted(kv.items(), key=lambda x: -x[1])[:8])
            continue
        if k == "slow_sql":   # the stage's slowest statements, across its runs
            slow = s.setdefault("slow_sql", {})
            for q, ms_q in v.items():
                slow[q] = round(max(ms_q, slow.get(q, 0.0)), 1)
            if len(slow) > 3:
                s["slow_sql"] = dict(sorted(slow.items(), key=lambda x: -x[1])[:3])
            continue
        s[k] = s.get(k, 0.0) + v
    s["n"] += 1
    s["last_ms"] = round(ms, 1)
    s["max_ms"] = round(max(s["max_ms"], ms), 1)
    s["total_ms"] += ms
    if cpu_ms is not None:
        s["cpu_ms"] += cpu_ms


def note_stage(name: str, ms: float, cpu_ms: float | None = None, split: dict | None = None) -> None:
    """cpu_ms: the event loop thread's own CPU time in the stage (time.thread_time), i.e. how long it kept pages
    waiting; split (stage_split): db_ms, api_ms (game requests) and budget_ms (waiting for the game's request budget).
    What's left is worker threads (off_loop) and other tasks running on the loop meanwhile."""
    _acc(stages, name, ms, cpu_ms, split)


# event loop lag: a ticker that should wake every LAG_STEP s; how late it wakes is how long pages were held up
LAG_STEP = 0.25
lag: dict = {"max_ms": 0.0, "stalls": 0, "stalled_ms": 0.0, "by_stage": {}}   # stalls: wakes over 1 s late


# sampling profiler: a thread looks at the event loop thread's stack every SAMPLE_S while it's busy, so the snapshot
# shows which code holds the server (by the outermost and innermost rsweb function), without slowing it like cProfile
SAMPLE_S = 0.02
hot: dict = {"samples": 0, "busy": 0, "entry": {}, "leaf": {}, "pair": {}, "func": {}, "inner": {}}
_sampler: dict = {"thread": None}


def _where(f) -> str:
    return f"{os.path.basename(f.f_code.co_filename)}:{f.f_code.co_name}"


def sample_once(main_ident: int, stage_of) -> None:
    import sys
    f = sys._current_frames().get(main_ident)
    hot["samples"] += 1
    if f is None or (f.f_code.co_name == "select" and "selectors" in f.f_code.co_filename) \
            or (f.f_code.co_name == "run" and f.f_code.co_filename.endswith("runners.py")):
        return   # idle: the loop waits for something to do (uvloop waits in C, so the top Python frame is runners.run)
    hot["busy"] += 1
    hot["inner"][_where(f)] = hot["inner"].get(_where(f), 0) + 1   # the innermost frame, library code included (json, re …)
    ours = []
    while f is not None:
        if "rsweb" in f.f_code.co_filename and "perf.py" not in f.f_code.co_filename:
            ours.append(_where(f))
        f = f.f_back
    if not ours:
        ours = ["(outside rsweb)"]
    leaf, entry = ours[0], ours[-1]
    page = entry == "pagecache.py:__call__"   # the outermost middleware: a page request, not the engine
    _sampler["page"] = page
    st = stage_of() if stage_of and not page else None
    if st:
        entry = f"{entry} [{st}]"
    for d, k in ((hot["entry"], entry), (hot["leaf"], leaf), (hot["pair"], f"{entry} → {leaf}")):
        d[k] = d.get(k, 0) + 1
    for k in set(ours):   # inclusive: every rsweb function on the stack
        hot["func"][k] = hot["func"].get(k, 0) + 1


_SQL_NOW: dict[str, tuple[str, str, float]] = {}   # database worker thread name -> (connection, statement it last began, when)


def sql_tracer(label: str):
    """A sqlite3 trace callback for one connection, run on its worker thread as each statement begins (db.open sets one
    on every connection): the wait dump pairs it with that thread, so a stall names the statement it waits on."""
    import threading

    def trace(sql: str) -> None:
        _SQL_NOW[threading.current_thread().name] = (label, sql[:400], time.monotonic())   # values come expanded: keep it short
    return trace


def await_chain(coro, limit: int = 12) -> list:
    """The frames of a suspended coroutine and of everything it awaits, outermost first. Task.get_stack() stops at the
    task's own coroutine (a suspended coroutine has no f_back), so the 2026-12-21 stall dumps said only
    "automations.py:178 _tick_loop" and never which await held the engine for 20 minutes."""
    frames, seen = [], 0
    while coro is not None and seen < limit:
        seen += 1
        f = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None) or getattr(coro, "ag_frame", None)
        if f is not None:
            frames.append(f)
        nxt = getattr(coro, "cr_await", None)
        if nxt is None:
            nxt = getattr(coro, "gi_yieldfrom", None)
        if nxt is None:
            nxt = getattr(coro, "ag_await", None)
        coro = nxt
    return frames


# the last stall dumps, kept in memory (not the database, which may be what's stuck) for the Claude connector's
# `performance` tool: the container log keeps only the last few hundred lines, so a dump was gone within minutes
STALL_DUMPS: deque = deque(maxlen=6)


def keep_dump(text: str, **meta) -> None:
    STALL_DUMPS.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **meta,
                        "waits": text.splitlines()[:200]})


def stall_dumps() -> list[dict]:
    return list(STALL_DUMPS)


def wait_dump(limit: int = 12) -> str:
    """Where every asyncio task and every thread is right now (innermost frame first), and the statement each database
    thread is running, for the stall watchdog: a freeze with the CPU idle (2026-12-21, the engine waited 20+ min in
    dispatch_pass, then in contract_supply_pass) shows nothing in the samples."""
    import sys
    import threading
    import traceback
    out = []
    for t in sorted(asyncio.all_tasks(), key=lambda t: t.get_name()):
        frames = await_chain(t.get_coro(), limit)
        where = " < ".join(f"{os.path.basename(f.f_code.co_filename)}:{f.f_lineno} {f.f_code.co_name}" for f in reversed(frames))
        out.append(f"task {t.get_name()}: {where or '(not started)'}")
    names = {th.ident: th.name for th in threading.enumerate()}
    now = time.monotonic()
    for ident, frame in sys._current_frames().items():
        st = traceback.extract_stack(frame)[-6:]
        where = " < ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(st))
        name = names.get(ident, ident)
        line = f"thread {name}: {where}"
        if name in _SQL_NOW:
            label, sql, t0 = _SQL_NOW[name]
            line += f"\n    {label} connection, last statement began {now - t0:.0f} s ago: {' '.join(str(sql).split())[:300]}"
        out.append(line)
    return "\n".join(out)


def start_sampler(stage_of=None) -> None:
    """Start the sampling thread once (it lives as long as the process)."""
    import threading
    if _sampler["thread"] is not None:
        return
    _sampler["stage_of"] = stage_of
    main = threading.get_ident()   # called from the event loop's thread

    def run() -> None:
        while True:
            time.sleep(SAMPLE_S)
            try:
                sample_once(main, stage_of)
            except Exception:
                pass
    t = threading.Thread(target=run, name="perf-sampler", daemon=True)
    _sampler["thread"] = t
    t.start()


def hot_report(n: int = 25) -> dict:
    def top(d: dict) -> list[dict]:
        busy = max(hot["busy"], 1)
        return [{"where": k, "samples": v, "pct": round(100 * v / busy, 1)} for k, v in sorted(d.items(), key=lambda x: -x[1])[:n]]
    return {"sample_ms": SAMPLE_S * 1000, "samples": hot["samples"], "busy": hot["busy"],
            "busy_pct": round(100 * hot["busy"] / max(hot["samples"], 1), 1),
            "entry": top(hot["entry"]), "leaf": top(hot["leaf"]), "inclusive": top(hot["func"]), "pairs": top(hot["pair"]),
            "innermost": top(hot["inner"])}


async def watch_loop(stage_of) -> None:
    """Measure event loop stalls, credited to the engine stage running then (stage_of() → name or None)."""
    import asyncio
    while True:
        t = time.perf_counter()
        await asyncio.sleep(LAG_STEP)
        late = (time.perf_counter() - t - LAG_STEP) * 1000
        lag["max_ms"] = round(max(lag["max_ms"], late), 1)
        if late >= 1000:
            lag["stalls"] += 1
            lag["stalled_ms"] += late
            # a page request running while a stage waits isn't that stage's stall (live 2026-10-29: the map's relay
            # bridges were blamed on rule_salvage)
            st = "(page request)" if _sampler.get("page") else stage_of() or "(no engine stage)"
            b = lag["by_stage"].setdefault(st, {"n": 0, "max_ms": 0.0, "total_ms": 0.0})
            b["n"] += 1
            b["max_ms"] = round(max(b["max_ms"], late), 1)
            b["total_ms"] = round(b["total_ms"] + late, 1)


def note_hold(holder: str, ms: float) -> None:
    _acc(holds, holder or "?", ms)


def finish(m: dict, method: str, path: str, status: int, total_ms: float) -> dict:
    _cur.set(None)
    kv = sorted(m["kv"].items(), key=lambda kv: -kv[1][2])
    r = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "method": method, "path": path, "status": status,
         "ms": round(total_ms, 1), "db_n": m["db_n"], "db_ms": round(m["db_ms"], 1), "api_n": m["api_n"],
         "api_ms": round(m["api_ms"], 1), "lock_ms": round(m["lock_ms"], 1),
         "kv_kb": round(sum(v[1] for _, v in kv) / 1024, 1),
         "kv": [{"key": k, "reads": v[0], "kb": round(v[1] / 1024, 1), "ms": round(v[2], 1)} for k, v in kv[:8]]}
    requests.append(r)
    if total_ms >= SLOW_MS:
        log.warning("slow request %s %s: %.0f ms (db %d queries %.0f ms, api %d calls %.0f ms, engine lock %.0f ms, "
                    "%.0f KB of saved values)", method, path, total_ms, r["db_n"], r["db_ms"], r["api_n"], r["api_ms"],
                    r["lock_ms"], r["kv_kb"])
    return r


def by_path() -> list[dict]:
    """Recent requests grouped by path (ids collapsed), slowest average first."""
    import re
    g: dict[str, list] = {}
    for r in requests:
        key = f'{r["method"]} ' + re.sub(r"/[0-9A-Fa-f]{6,}(?=/|$)|/[A-Z0-9]+(?:-[A-Z0-9]+)+(?=/|$)", "/{id}", r["path"])
        g.setdefault(key, []).append(r)
    out = [{"path": k, "n": len(v), "avg_ms": round(sum(x["ms"] for x in v) / len(v), 1), "max_ms": max(x["ms"] for x in v),
            "avg_db_n": round(sum(x["db_n"] for x in v) / len(v), 1), "avg_kv_kb": round(sum(x["kv_kb"] for x in v) / len(v), 1)}
           for k, v in g.items()]
    return sorted(out, key=lambda x: -x["avg_ms"])


def _table(d: dict) -> list[dict]:
    return sorted(({"name": k, "n": v["n"], "last_ms": v["last_ms"], "max_ms": v["max_ms"],
                    "avg_ms": round(v["total_ms"] / max(v["n"], 1), 1),
                    **({"avg_cpu_ms": round(v["cpu_ms"] / max(v["n"], 1), 1)} if v.get("cpu_ms") else {}),
                    **{f"avg_{k2}": round(v[k2] / max(v["n"], 1), 1) for k2 in ("db_ms", "api_ms", "budget_ms", "wait_ms") if v.get(k2)},
                    **({"slow_sql": v["slow_sql"]} if v.get("slow_sql") else {}),
                    **({"kv_ms": v["kv_ms"]} if v.get("kv_ms") else {})}
                   for k, v in d.items()), key=lambda x: -x["avg_ms"])


_storage: dict = {}
STORAGE_WAIT = 15   # seconds the first ask waits for the counts
STORAGE_TTL = 900   # seconds: the counts scan whole tables (over a minute on a slow disk with a 1.3 GB database)


async def storage(db) -> dict:
    """Rows per table, the database file size, and the largest saved values, kept STORAGE_TTL seconds. Worked out in the
    background on a connection of its own: the scans took over a minute live, so the diagnostics performance tool
    waiting on them timed out (2026-11-24); the first ask waits STORAGE_WAIT seconds, then says pending."""
    fresh = _storage.get("db") == db.path and time.time() - _storage.get("t", 0) < STORAGE_TTL
    if not fresh and not (_storage.get("task") and not _storage["task"].done()):
        _storage["task"] = asyncio.create_task(_storage_count(db))
    if _storage.get("db") != db.path:   # nothing counted yet: wait a little for the first count
        await asyncio.wait({_storage["task"]}, timeout=STORAGE_WAIT)
    if _storage.get("db") == db.path:
        return _storage["v"]
    return {"pending": "counting tables in the background, ask again in a few minutes"}


async def _storage_count(db) -> None:
    try:
        await _storage_scan(db)
    except Exception:   # noqa: BLE001 - diagnostics only; the next ask tries again
        logging.getLogger(__name__).exception("storage counts failed")


async def _storage_scan(db) -> None:
    tables_q = ("events", "inventory_history", "hub_inventory_history", "metric_history", "systems", "actions",
                "notifications", "timers", "kv")
    qs = [(f"SELECT COUNT(*) AS n FROM {t}", ()) for t in tables_q]
    qs += [("SELECT kv.key, length(kv.value) + COALESCE(r.n, 0) AS bytes, kv.updated_at FROM kv LEFT JOIN "
            "(SELECT key, SUM(length(data)) AS n FROM kv_rows GROUP BY key UNION ALL "
            " SELECT key, SUM(length(data)) FROM device_rows GROUP BY key) r ON r.key = kv.key ORDER BY bytes DESC LIMIT 15", ()),
           ("SELECT MIN(received_at) AS t FROM events", ()),
           ("SELECT event, COUNT(*) AS n FROM events GROUP BY event ORDER BY n DESC LIMIT 30", ())]
    res = await db.side_fetchall(qs)
    tables = {t: (res[i][0]["n"] if res[i] else None) for i, t in enumerate(tables_q)}
    big, oldest, kinds = res[len(tables_q)], (res[len(tables_q) + 1] or [{}])[0], res[len(tables_q) + 2]
    files = {}
    for suffix in ("", "-wal"):
        try:
            files["db" + suffix] = round(os.path.getsize(db.path + suffix) / 1048576, 1)
        except OSError:
            pass
    v = {"tables": tables, "files_mb": files, "oldest_event": oldest.get("t"),
         "events_by_kind": {r["event"]: r["n"] for r in kinds},   # what the history clean-up keeps or could drop
         "history_pruned": await db.kv_get("history_pruned", None),
         "history_compacted": await db.kv_get("history_compacted", None),
         "kv_largest": [{"key": r["key"], "kb": round(r["bytes"] / 1024, 1), "updated_at": r["updated_at"]} for r in big],
         "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    _storage.update(db=db.path, t=time.time(), v=v)


async def report(db) -> dict:
    slow = sorted(requests, key=lambda r: -r["ms"])[:20]
    return {"slow_requests": slow, "by_path": by_path()[:25], "stages": _table(stages), "lock_holds": _table(holds),
            "lock_waits": {"n": waits["n"], "max_ms": round(waits["max_ms"], 1),
                           "avg_ms": round(waits["total_ms"] / max(waits["n"], 1), 1)},
            "loop_lag": {"max_ms": lag["max_ms"], "stalls_over_1s": lag["stalls"], "stalled_s": round(lag["stalled_ms"] / 1000, 1),
                         "by_stage": sorted(({"stage": k, **v} for k, v in lag["by_stage"].items()), key=lambda x: -x["total_ms"])[:15]},
            "hot": hot_report(), "reads": reads_report(), "writes": writes_report(), "requests_seen": len(requests), "storage": await storage(db)}


class Middleware:
    """Pure ASGI (so streamed answers like the live event feed pass straight through, untimed)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path") or ""
        if scope["type"] != "http" or path.startswith(("/static", "/live/stream")):
            return await self.app(scope, receive, send)
        m = start()
        t0 = time.perf_counter()
        status = {"code": 0}

        async def _send(msg):
            if msg["type"] == "http.response.start":
                status["code"] = msg["status"]
                ctype = dict(msg.get("headers") or []).get(b"content-type", b"")
                if not ctype.startswith(b"text/event-stream"):
                    r = dict(m, ms=(time.perf_counter() - t0) * 1000)
                    st = (f'total;dur={r["ms"]:.1f}, db;desc="{m["db_n"]} queries";dur={m["db_ms"]:.1f}, '
                          f'api;desc="{m["api_n"]} calls";dur={m["api_ms"]:.1f}')
                    msg = dict(msg, headers=list(msg.get("headers") or []) + [(b"server-timing", st.encode())])
            await send(msg)

        try:
            await self.app(scope, receive, _send)
        finally:
            finish(m, scope.get("method") or "", path, status["code"], (time.perf_counter() - t0) * 1000)
