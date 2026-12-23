"""Bookmarks (Joe 2026-12-23): systems and pages kept on the server, listed on the galaxy map's Bookmarks panel (which
took over the info panel's idle text; a picked star still shows its details there).

Stored in kv `bookmarks` as {"items": [{kind, ref, label, at}]}: kind "system" (ref a star designation) or "page" (ref
an app path with its query). One bookmark per ref, in the order added."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

KV = "bookmarks"
KINDS = ("system", "page")
MAX_ITEMS = 500
STAR_RE = re.compile(r"^[A-Z0-9][A-Z0-9 ._'-]{0,47}$")
PAGE_RE = re.compile(r"^/(?!/)[^\s<>\"'\\]{0,400}$")
NOT_PAGES = re.compile(r"^/(oauth2|static|api|_tenant|wallpaper|live|lan)(/|$)")


def normalize(st: Any) -> list[dict]:
    rows = (st or {}).get("items") if isinstance(st, dict) else None
    return [b for b in (rows or []) if isinstance(b, dict) and b.get("kind") in KINDS and b.get("ref")]


def clean(b: Any) -> dict | None:
    """One bookmark to add, checked: None when its ref is neither a designation nor an app page."""
    if not isinstance(b, dict) or b.get("kind") not in KINDS:
        return None
    ref = str(b.get("ref") or "").strip()
    if b["kind"] == "system":
        ref = ref.upper()
        if not STAR_RE.match(ref):
            return None
    else:
        ref = ref.split("#", 1)[0]
        if not PAGE_RE.match(ref) or NOT_PAGES.match(ref) or ref in ("/map", "/"):
            return None
    label = " ".join(str(b.get("label") or "").split())[:80] or ref
    return {"kind": b["kind"], "ref": ref, "label": label,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def key(kind: Any, ref: Any) -> tuple[str, str]:
    ref = str(ref or "").strip()
    return (str(kind), ref.upper() if kind == "system" else ref.split("#", 1)[0])


def apply(items: list[dict], body: dict) -> tuple[list[dict], str]:
    """body: {"add": {kind, ref, label}}, {"remove": {kind, ref}}, {"rename": {kind, ref, label}} or
    {"move": {kind, ref}, "by": -1|1} (within its kind). Answers the new list and what changed."""
    if isinstance(body.get("remove"), dict):
        k = key(body["remove"].get("kind"), body["remove"].get("ref"))
        left = [b for b in items if (b["kind"], b["ref"]) != k]
        return left, "removed" if len(left) < len(items) else "not bookmarked"
    if isinstance(body.get("rename"), dict):
        k = key(body["rename"].get("kind"), body["rename"].get("ref"))
        label = " ".join(str(body["rename"].get("label") or "").split())[:80]
        out = [dict(b, label=label or b["ref"]) if (b["kind"], b["ref"]) == k else b for b in items]
        return out, "renamed"
    if isinstance(body.get("move"), dict):
        k = key(body["move"].get("kind"), body["move"].get("ref"))
        idx = [i for i, b in enumerate(items) if b["kind"] == k[0]]
        at = next((n for n, i in enumerate(idx) if items[i]["ref"] == k[1]), None)
        to = None if at is None else at + (1 if body.get("by") == 1 else -1)
        if to is None or not 0 <= to < len(idx):
            return items, "not moved"
        out = list(items)
        out[idx[at]], out[idx[to]] = out[idx[to]], out[idx[at]]
        return out, "moved"
    add = clean(body.get("add"))
    if not add:
        return items, "nothing to add"
    if any((b["kind"], b["ref"]) == (add["kind"], add["ref"]) for b in items):
        return items, "already bookmarked"
    return (items + [add])[-MAX_ITEMS:], "added"
