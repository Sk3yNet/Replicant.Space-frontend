"""New replicant, by hand (idea 5, Joe 2026-12-02).

On 2026-11-30 Joe made Sk3y-47 and Sk3y-48 with six commands: stow an empty matrix into a cradle (a matrix container on
a carrier at the same spot), replicate a replicant's matrix into it, retag the carrier for its fleet, then write the
profile. The Reputation page's New replicant card does the same in one form. Nothing here runs on its own: the owner
reassigns replicants and attaches matrices by hand (owner's plan 2026-10-19).
"""
from __future__ import annotations

import re

NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,60}$")
TEXT_MAX = {"description": 500, "plan": 500, "project": 2000}


def is_matrix(d: dict) -> bool:
    t = str(d.get("device_type") or "")
    return ("matrix" in (d.get("features") or []) or t in ("replicant_matrix", "empty_replicant_matrix")) \
        and "container" not in t


def where(d: dict, by: dict) -> str:
    """A device's place: its own location, or its carrier's (two levels: a matrix in a cradle on a vessel)."""
    x = d
    for _ in range(3):
        if x.get("location"):
            return str(x["location"])
        x = by.get(x.get("stowed_in_device_code") or x.get("attached_to_device_code") or "") or {}
    return ""


def options(devices: list[dict], reps: dict[str, dict]) -> dict:
    """What the form offers: source matrices (hosting one of your replicants), empty matrices, free cradles."""
    by = {d.get("device_code"): d for d in devices or []}
    src, empty, cradles = [], [], []
    held = {d.get("stowed_in_device_code") for d in devices or [] if is_matrix(d)}
    for d in devices or []:
        code = d.get("device_code")
        if not code or d.get("foreign"):
            continue
        if is_matrix(d):
            r = d.get("replicant_code")
            if r and r in reps:
                src.append({"code": code, "rep": r, "name": reps[r].get("name") or r, "at": where(d, by)})
            elif not r:
                empty.append({"code": code, "at": where(d, by), "in": d.get("stowed_in_device_code")})
        elif "cradle" in (d.get("features") or []) and code not in held:
            cradles.append({"code": code, "type": d.get("device_type"), "at": where(d, by),
                            "host": d.get("stowed_in_device_code") or d.get("attached_to_device_code")})
    key = lambda x: (x["at"], x.get("name") or "", x["code"])  # noqa: E731
    return {"sources": sorted(src, key=key), "empties": sorted(empty, key=key), "cradles": sorted(cradles, key=key)}


def check(form: dict, devices: list[dict], reps: dict[str, dict]) -> tuple[dict, list[str]]:
    """The plan for a form: {source, empty, cradle, fleet, profile}; and what's wrong with it."""
    o = options(devices, reps)
    src = next((x for x in o["sources"] if x["code"] == form.get("source")), None)
    emp = next((x for x in o["empties"] if x["code"] == form.get("empty")), None)
    cra = next((x for x in o["cradles"] if x["code"] == form.get("cradle")), None) if form.get("cradle") else None
    bad = []
    if not src:
        bad.append("pick the replicant to copy")
    if not emp:
        bad.append("pick an empty matrix")
    if form.get("cradle") and not cra:
        bad.append(f"{form.get('cradle')} isn't a free cradle")
    places = {x["at"] for x in (src, emp, cra) if x}
    if src and emp and (len(places) > 1 or "" in places):
        bad.append("the replicant's matrix, the empty matrix" + (" and the cradle" if cra else "") + " must be at the same "
                   "spot (now: " + ", ".join(f"{x['code']} at {x['at'] or '?'}" for x in (src, emp, cra) if x) + ")")
    prof = {}
    name = str(form.get("name") or "").strip()
    if name:
        if not NAME_RE.match(name):
            bad.append("the name takes letters, digits, hyphens and underscores only (at most 60)")
        prof["name"] = name
    for f, n in TEXT_MAX.items():
        v = str(form.get(f) or "").strip()
        if len(v) > n:
            bad.append(f"{f} is {len(v)} characters (at most {n})")
        elif v:
            prof[f] = v
    if form.get("npc"):
        prof["is_npc"] = True
    host = (cra or {}).get("code") or (emp or {}).get("in")   # the device the new matrix sits in
    return {"source": src, "empty": emp, "cradle": cra, "fleet": form.get("fleet") or None, "profile": prof,
            "host": host}, bad
