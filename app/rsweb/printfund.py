"""Queued prints the account's stockpiles can't pay for (owner 2026-12-30: "there should be an alert in-app that there
are x amount of prints queued that cannot be completed").

Every print still to be paid for, the game's queues and the app's kept ones (vqueue.py), is lined up the way it will
run: the game's queues first, then kept prints by priority. The account's stock (every pile, `inventory_totals`) pays
for them in that order; a print it can't pay for in full is one that can't finish until more is mined (logistics can
only move what exists). A print whose blueprint the account doesn't hold can't finish either.

Megastructure deliveries (`contract:mega:` tags) are expected to run short (owner), so they're counted on their own.
The same walk tells, when a print is ordered by hand, whether that print can finish and how many queued prints it
leaves short (`order_note`).
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from .shapes import as_amounts

MEGA = "contract:mega:"


def kind(tags: list) -> str:
    tags = [str(x) for x in tags or []]
    if any(x.startswith(MEGA) for x in tags):
        return "mega"
    if any(x.startswith("contract:") for x in tags):
        return "contract"
    return "other"


def items_of(devices: Any) -> list[dict]:
    """Every print still to be paid for, in the order it runs: [{type, n, tags, factory, location, rank, real}].
    Counted like logistics.print_costs: the queue plus the current print, less the one already running (paid)."""
    from . import printqueue as pq
    from .loadouts import is_printer
    from .vqueue import priority
    out: list[dict] = []
    for d in devices or []:
        if not isinstance(d, dict) or not d.get("location") or not is_printer(d):
            continue
        here = []
        for it in pq.items(d):
            ex = it.get("extra") or {}
            virtual = bool(ex.get("virtual"))
            rank = ex.get("rank") if virtual and isinstance(ex.get("rank"), (int, float)) else \
                priority({"tags": it.get("tags") or [], "device_type": it["device_type"]})
            here.append({"type": it["device_type"], "n": max(1, int(it.get("quantity") or 1)), "tags": list(it.get("tags") or []),
                         "rank": float(rank), "real": not virtual})
        pr = d.get("printing") if isinstance(d.get("printing"), dict) else None
        st = str(d.get("status") or "")
        running = (pr or {}).get("device_type")
        if pr and running:
            here.insert(0, {"type": running, "n": 1, "tags": list(pr.get("tags") or []), "rank": -1.0, "real": True})
        if st.startswith("printing"):
            running = running or (st[st.find("(") + 1:st.rfind(")")] if "(" in st else None)
            for it in here:   # the running print is paid for
                if it["type"] == running:
                    it["n"] -= 1
                    break
        for i, it in enumerate(here):
            if it["n"] > 0 and it["type"] and it["type"] != "?":
                out.append({**it, "factory": d.get("device_code"), "location": d.get("location"), "pos": i})
    out.sort(key=lambda x: (not x["real"], x["rank"], x["pos"]))
    return out


def _bp_map(bps: Any) -> dict[str, dict]:
    if isinstance(bps, dict):
        return bps
    from .shapes import normalize_blueprints
    return {b["device_type"]: b for b in normalize_blueprints(bps or []) if b.get("device_type")}


def walk(items: list[dict], bps: Any, stock: dict) -> dict:
    """Pay for `items` in order from `stock`. Returns {queued, short_prints, by_kind, by_type, short, no_blueprint,
    unpaid}: `unpaid` holds each item's unpaid count (same order as items)."""
    bpm = _bp_map(bps)
    left = {k: float(v) for k, v in as_amounts(stock or {}).items()}
    need: Counter = Counter()
    by_kind: Counter = Counter()
    by_type: Counter = Counter()
    no_bp: Counter = Counter()
    unpaid: list[int] = []
    queued = 0
    for it in items:
        n = it["n"]
        queued += n
        bp = bpm.get(it["type"])
        if bp is None:
            no_bp[it["type"]] += n
            bad = n
        else:
            cost = {r: q for r, q in as_amounts(bp.get("resources") or {}).items() if q > 0}
            for r, q in cost.items():
                need[r] += q * n
            ok = min([int(left.get(r, 0.0) // q) for r, q in cost.items()] + [n])
            for r, q in cost.items():
                left[r] = left.get(r, 0.0) - q * ok
            bad = n - ok
        unpaid.append(bad)
        if bad:
            by_kind[kind(it["tags"])] += bad
            by_type[(it["type"], kind(it["tags"]))] += bad
    have = as_amounts(stock or {})
    short = {r: q - have.get(r, 0.0) for r, q in need.items() if q - have.get(r, 0.0) >= 1}
    return {"queued": queued, "short_prints": sum(unpaid), "by_kind": dict(by_kind),
            "by_type": sorted(((t, k, n) for (t, k), n in by_type.items()), key=lambda x: (-x[2], x[0])),
            "short": dict(sorted(short.items(), key=lambda x: -x[1])), "no_blueprint": dict(no_bp), "unpaid": unpaid}


async def summary(db) -> dict:
    """The walk over the saved device list (worked out once per device sync) and the latest stock totals."""
    items = await db.kv_derived("devices", "printfund_items", items_of, [])
    return walk(items, await db.kv_get("blueprints", []) or [], await db.kv_get("inventory_totals", {}) or {})


def short_text(short: dict, top: int = 3) -> str:
    return ", ".join(f"{q:,.0f} {r}" for r, q in list(short.items())[:top])


async def order_note(db, body: dict | list[dict], hand: bool = True) -> str | None:
    """Said when prints are ordered (one enqueue_print body, or several): whether the stock pays for them after the
    prints ahead of them, and how many queued prints they leave short. None when it changes nothing."""
    bodies = [b for b in (body if isinstance(body, list) else [body]) if isinstance(b, dict) and b.get("device_type")]
    items = list(await db.kv_derived("devices", "printfund_items", items_of, []))
    bps = await db.kv_get("blueprints", []) or []
    bpm = _bp_map(bps)
    bodies = [b for b in bodies if b["device_type"] in bpm]   # the game answers for blueprints we don't hold
    if not bodies:
        return None
    stock = await db.kv_get("inventory_totals", {}) or {}
    have = as_amounts(stock)
    before = walk(items, bps, stock)
    from .vqueue import priority
    n = 0
    cost: Counter = Counter()
    for b in bodies:
        k = max(1, int(b.get("quantity") or 1))
        n += k
        for r, q in as_amounts(bpm[b["device_type"]].get("resources") or {}).items():
            if q > 0:
                cost[r] += q * k
        mine = {"type": b["device_type"], "n": k, "tags": list(b.get("tags") or []), "rank": float(priority(b, hand)),
                "real": False, "pos": 0, "new": True}
        at = next((i for i, x in enumerate(items) if not x["real"] and x["rank"] > mine["rank"]), len(items))
        items.insert(at, mine)
    after = walk(items, bps, stock)
    bad = sum(u for x, u in zip(items, after["unpaid"]) if x.get("new"))
    pushed = after["short_prints"] - bad - before["short_prints"]
    lacks = {r: q - have.get(r, 0.0) for r, q in sorted(cost.items(), key=lambda x: -(x[1] - have.get(x[0], 0.0)))
             if q > have.get(r, 0.0)}
    if bad:
        what = f"{bad} of the {n} prints" if bad < n else ("This print" if n == 1 else f"All {n} prints")
        if lacks:
            why = f"the whole account holds less than {'they need' if n > 1 else 'it needs'} (short {short_text(lacks)})"
        else:
            why = f"the prints ahead already need the stock {'they' if n > 1 else 'it'} would use" + (
                f" (account short {short_text(after['short'])})" if after["short"] else "")
        return f"{what} can't finish with what's in stock now: {why}. Waiting for more mining."
    if pushed > 0:
        return (f"Paid for, but {'they go' if n > 1 else 'it goes'} ahead of {pushed} queued print{'s' if pushed != 1 else ''} "
                f"that now can't finish with what's in stock" + (f" (account short {short_text(after['short'])})" if after["short"] else "") + ".")
    return None
