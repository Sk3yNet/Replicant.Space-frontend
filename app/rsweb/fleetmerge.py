"""Saving the fleet list without losing someone else's change (1.640.0).

The fleet list is one stored value that the engine's passes and the Fleets page both read, change and save. Before
1.640.0 every fleet edit on the page waited for the engine lock, so it never crossed a pass; but a pass holds that lock
for minutes, and a phone gave up on the save first (live 2026-12-25: the prospecting range never saved). Now
`Engine.fleets()` hands out a `FleetList` that remembers what was read, and `save_fleets` keeps from it only what the
caller changed, laid over what is stored by then: a page edit and a pass that cross both keep their changes."""
from __future__ import annotations

import copy
from typing import Any

GONE: Any = object()   # a key or fleet that isn't there


class FleetList(list):
    """The fleet list as read: `base` is a private copy of it, the state the caller's changes are measured from."""
    base: list[dict] | None = None


def read(items: list[dict]) -> FleetList:
    out = FleetList(items)
    out.base = copy.deepcopy(list(items))
    return out


def merge3(base: Any, mine: Any, cur: Any) -> Any:
    """One value: the caller's if it changed it, else what is stored now. Dicts merge key by key, so a pass that moves
    a mission's phase and a page that sets the same mission's flag both stay. GONE stands for a missing key."""
    if mine == base:
        return cur
    if cur == base:
        return mine
    if isinstance(base, dict) and isinstance(mine, dict) and isinstance(cur, dict):
        out = {}
        for k in list(cur) + [k for k in mine if k not in cur]:
            v = merge3(base.get(k, GONE), mine.get(k, GONE), cur.get(k, GONE))
            if v is not GONE:
                out[k] = v
        return out
    return mine   # both changed the same value: the later save wins, as before


def merge_fleets(base: list[dict], mine: list[dict], cur: list[dict]) -> list[dict]:
    """The caller's fleets in its order, each merged with the stored one. A fleet the caller added stays; one it left out
    is removed; one removed meanwhile by another save stays removed; one added meanwhile is kept, at the end."""
    b = {f.get("id"): f for f in base}
    c = {f.get("id"): f for f in cur}
    out, seen = [], set()
    for f in mine:
        fid = f.get("id")
        seen.add(fid)
        if fid not in b:
            out.append(f)
        elif fid in c:
            out.append(merge3(b[fid], f, c[fid]))
    out += [f for fid, f in c.items() if fid not in b and fid not in seen]
    return out
