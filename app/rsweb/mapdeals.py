"""Contracts and trades on the galaxy map (Joe 2026-12-03): a badge at each system with an open contract or an
approved shop trade, colored by where it stands, and a list in the star's info panel.

    deals(db, devices) -> {star: [{kind, key, label, location, state, why}]}

kind is "contract" or "trade". state, worst first (a system's badge takes its worst):
    held       a trade whose shop said it's closed: waits out the hold (logistics.hold_trade)
    waiting    the last logistics pass couldn't serve it (why: its reason)
    moving     a logistics job is on its way to it
    approved   approved, nothing short this pass (or not asked of logistics yet)
    open       a contract nobody approved: it's only delivered once you approve it (Contracts page)
"""
from __future__ import annotations

from . import gameevents as gev
from . import logistics as lg

STATES = ("held", "waiting", "moving", "approved", "open")
ON_WAY = "on its way"   # the unmet reason logistics gives when a job is already serving the request


def star_of(loc: str | None) -> str:
    return gev.star_of(loc)


def logistics_status(state: dict) -> dict[str, tuple[str, str]]:
    """{request id: (state, why)} from the last logistics pass (kv logistics_state): sent this pass or already served
    by a job → moving; unmet for another reason → waiting; asked and not unmet → approved."""
    out: dict[str, tuple[str, str]] = {}
    for r in state.get("requests") or []:
        if r.get("id"):
            out[r["id"]] = ("approved", "")
    for u in state.get("unmet") or []:
        why = str(u.get("why") or "")
        if u.get("req"):
            out[u["req"]] = ("moving", why) if ON_WAY in why else ("waiting", why)
    for run in state.get("runs") or []:
        for req in [run.get("req")] + [m.get("req") for m in run.get("more") or [] if isinstance(m, dict)]:
            if req:
                out[req] = ("moving", run.get("label") or "")
    return out


async def deals(db, devices: list[dict]) -> dict[str, list[dict]]:
    status = logistics_status(await db.kv_get(lg.KV_STATE, {}) or {})
    out: dict[str, list[dict]] = {}

    def add(loc: str, item: dict) -> None:
        if star_of(loc):
            out.setdefault(star_of(loc), []).append({**item, "location": loc})

    # open contracts: approved ones by where logistics has them, the rest "open"
    life = await gev.life_map(db)
    approvals = await gev.approvals_of(db, life)
    for e in (await gev.load(db)).values():
        if e.get("status") != "open" or not e.get("location"):
            continue
        rid = f"contract:{e['designation']}"
        ok = await gev.approved(db, e, life, approvals, devices)
        st, why = status.get(rid) or (("approved", "") if ok else ("open", "not approved: delivered only once you approve it"))
        add(e["location"], {"kind": "contract", "key": e["designation"], "label": e.get("title") or e["designation"],
                            "state": st, "why": why})

    # approved shop trades still listed at a known shop
    from .shop import known_traders
    ok_ = await db.kv_get(lg.KV_TRADES, {}) or {}
    approved = ok_.get("trades") or {}
    running = ok_.get("running") or {}
    for ctrl, t in (await known_traders(db)).items():
        if not t.get("location"):
            continue
        for tr in t.get("trades") or []:
            key = f"{ctrl}:{tr.get('trade_code')}"
            if key not in approved:
                continue
            hold = lg.trade_held(ok_, key)
            if hold:
                st, why = "held", f"{hold.get('why') or 'the shop is closed'}; tried again after {str(hold.get('until'))[:16].replace('T', ' ')} UTC"
            elif key in running:
                st, why = "moving", "a logistics job is buying it"
            elif tr.get("current_stock") == 0:
                st, why = "waiting", "the shop is out of stock"
            else:
                st, why = status.get(f"trade:{key}") or ("approved", "")
            shop = t.get("shop_name") or t.get("owner_name") or ctrl
            add(t["location"], {"kind": "trade", "key": key, "label": f"{tr.get('name') or tr.get('trade_code')} at {shop}",
                                "state": st, "why": why})
    for items in out.values():
        items.sort(key=lambda x: (STATES.index(x["state"]), x["kind"], x["label"]))
    return out
