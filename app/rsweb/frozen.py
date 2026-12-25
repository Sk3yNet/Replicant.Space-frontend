"""Read-only views of saved values, shared by every reader (engine redesign step 3, 2.2.0).

Every `kv_get` decodes a private copy of the value (the device list: 3,652 devices, about 30 ms on the live server), and
the engine asked for the device list well over a hundred times per pass. A view is decoded once per write and shared;
it can't be changed by accident, because its dicts and lists refuse every change: a reader that wants to change
something copies the part it changes (`dict(d)`, `list(l)`, `{**d, "k": v}`, `thaw(x)`), the way a game engine's
systems read one world state and write their changes back on purpose.

FrozenDict / FrozenList are dict / list subclasses, so isinstance checks, iteration, json.dumps, `dict(x)`, slicing and
`sorted` work as before; `copy.copy` and `copy.deepcopy` give plain, changeable copies."""
from __future__ import annotations

import contextvars
from typing import Any

# False while a caller that was caught changing a view runs again (Automations: a stage, the job loop or the event
# handler that raised FrozenError once uses plain copies from then on, and the log names the place to fix)
VIEWS: contextvars.ContextVar[bool] = contextvars.ContextVar("frozen_views", default=True)


class FrozenError(TypeError):
    pass


RAISED: dict[str, int] = {}   # where a view was changed (innermost app frame): perf / tests read it


def _ro(self, *a, **k):
    import os
    import traceback
    where = next((f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}" for f in reversed(traceback.extract_stack()[:-1])
                  if os.sep + "rsweb" + os.sep in f.filename and not f.filename.endswith("frozen.py")), "?")
    RAISED[where] = RAISED.get(where, 0) + 1
    raise FrozenError("this is a shared read-only view (frozen.py): copy it before changing it, e.g. dict(x) or thaw(x)")


class FrozenDict(dict):
    __slots__ = ()
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _ro

    def copy(self) -> dict:
        return dict(self)

    def __copy__(self) -> dict:
        return dict(self)

    def __deepcopy__(self, memo) -> dict:
        return thaw(self)

    def __reduce__(self):
        return (dict, (dict(self),))


class FrozenList(list):
    __slots__ = ()
    __setitem__ = __delitem__ = append = extend = insert = remove = pop = clear = sort = reverse = __iadd__ = __imul__ = _ro

    def copy(self) -> list:
        return list(self)

    def __copy__(self) -> list:
        return list(self)

    def __deepcopy__(self, memo) -> list:
        return thaw(self)

    def __reduce__(self):
        return (list, (list(self),))


def freeze(v: Any) -> Any:
    """A read-only copy of `v` (dicts and lists all the way down)."""
    if isinstance(v, dict):
        return FrozenDict((k, freeze(x)) for k, x in v.items())
    if isinstance(v, (list, tuple)) and not isinstance(v, FrozenList):
        return FrozenList(freeze(x) for x in v)
    return v


def thaw(v: Any) -> Any:
    """A plain, changeable copy of a view (or of anything holding parts of one)."""
    if isinstance(v, dict):
        return {k: thaw(x) for k, x in v.items()}
    if isinstance(v, list):
        return [thaw(x) for x in v]
    return v


def has_frozen(v: Any) -> bool:
    if isinstance(v, (FrozenDict, FrozenList)):
        return True
    if isinstance(v, dict):
        return any(has_frozen(x) for x in v.values())
    if isinstance(v, list):
        return any(has_frozen(x) for x in v)
    return False


def plain(v: Any) -> Any:
    """`v` itself when nothing in it is a view, else a plain copy (for writers that marshal what they store)."""
    return thaw(v) if has_frozen(v) else v


# Indexes derived from a view (a game engine's lookup tables over one world state): built once per view and shared,
# because a view never changes. Keyed by the view's id with the view itself held, so the id can't be reused while the
# entry lives; each name keeps its last DERIVED_KEEP views (the device list changes every few seconds).
_derived: dict[str, list[tuple[Any, Any]]] = {}
DERIVED_KEEP = 2


def derived(view: Any, name: str, fn) -> Any:
    """fn(view), remembered while `view` is a read-only view; for a plain (changeable) value, fn(view) every time."""
    if not isinstance(view, (FrozenDict, FrozenList)):
        return fn(view)
    rows = _derived.setdefault(name, [])
    for v, out in rows:
        if v is view:
            return out
    out = fn(view)
    rows.insert(0, (view, out))
    del rows[DERIVED_KEEP:]
    return out
