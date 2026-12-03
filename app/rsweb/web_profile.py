"""Your replicants' public profiles (PATCH /replicants/{code}) and species reputation (GET /accounts/reputation,
GET /replicants/{code}/reputation, GET /species). The reputation and species answers aren't documented, so they're
shown as they come (partials/records.html) and cached in kv "reputation" for the page."""
from __future__ import annotations

import html
import json
import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from .api import ApiError
from .db import now_iso
from .web import call_action, current_user, load_state, page, partial, render_action

router = APIRouter()

# PATCH /v1/replicants/{code}: name (unique), pronouns ≤50, description ≤500, plan ≤500, project ≤2000
PROFILE_FIELDS = {"name": 60, "pronouns": 50, "description": 500, "plan": 500, "project": 2000}
# cohort_permission: whether sibling replicants may operate on this one's devices (only matters while the account's
# replicant_cooperation is "individual"); docs: replicant.space/docs/concepts/replicants
CHOICE_FIELDS = {"cohort_permission": ("private", "public")}
# is_npc: the game marks the replicant's BobNet posts as NPC chatter (readers hide them with include_npcs=false)
BOOL_FIELDS = ("is_npc",)


def as_bool(v) -> bool | None:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    return True if s in ("1", "true", "yes", "on") else False if s in ("0", "false", "no", "off", "") else None


def profile_changes(form) -> tuple[dict, list[str]]:
    """The fields that differ from what the form was rendered with, and any that are too long."""
    body, bad = {}, []
    for f, n in PROFILE_FIELDS.items():
        if f not in form:
            continue
        v = str(form.get(f) or "").strip()
        if v == str(form.get(f"orig_{f}") or "").strip():
            continue
        if f == "name" and not v:
            bad.append("the name can't be empty")
            continue
        if len(v) > n:
            bad.append(f"{f} is {len(v)} characters (at most {n})")
            continue
        body[f] = v
    for f, allowed in CHOICE_FIELDS.items():
        v = str(form.get(f) or "").strip()
        if f in form and v != str(form.get(f"orig_{f}") or "").strip():
            if v not in allowed:
                bad.append(f"{f} must be one of {', '.join(allowed)}")
            else:
                body[f] = v
    for f in BOOL_FIELDS:   # a checkbox: sent only when ticked, so the hidden orig_ field says it was on the form
        if f"orig_{f}" in form:
            v = f in form
            if v != (as_bool(form.get(f"orig_{f}")) or False):
                body[f] = v
    return body, bad


@router.post("/replicants/{code}/profile", response_class=HTMLResponse)
async def replicant_profile(request: Request, code: str, user: str = Depends(current_user)):
    form = await request.form()
    body, bad = profile_changes(form)
    if bad:
        return HTMLResponse(f'<div class="result err">{html.escape("; ".join(bad))}.</div>')
    if not body:
        return HTMLResponse('<div class="result">Nothing changed.</div>')
    out = await call_action(request, user, "PATCH", f"/replicants/{code}", body, f"{code}: profile ({', '.join(body)})")
    if out["ok"]:   # keep the cached replicant in step so the name shows everywhere before the next sync
        db = request.app.state.db
        reps = await db.kv_get("replicants", {}) or {}
        if code in reps:
            reps[code].update(body)
            await db.kv_set("replicants", reps)
    return render_action(request, out)


def parse_import(text: str, reps: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """Bulk profile import: {code: {name, description, plan, project, pronouns, is_npc}} (or a list of such objects with a
    replicant_code). A key may also be a replicant's current name. Each row keeps only the fields that differ from the
    cached profile, and lists what's wrong with it (unknown replicant, too long, empty name)."""
    try:
        data = json.loads(text or "")
    except ValueError as e:
        return [], [f"not valid JSON: {e}"]
    if isinstance(data, list):
        data = {str(x.get("replicant_code") or x.get("code") or ""): x for x in data if isinstance(x, dict)}
    if not isinstance(data, dict) or not data:
        return [], ["expected an object of replicant code → profile fields"]
    by_name = {str(r.get("name") or ""): c for c, r in reps.items()}
    by_lower = {k.lower(): c for k, c in by_name.items()}
    by_code = {c.lower(): c for c in reps}
    rows, seen = [], {}
    for key, fields in data.items():
        key = str(key).strip()
        code = key if key in reps else by_name.get(key) or by_code.get(key.lower()) or by_lower.get(key.lower())
        if not code:   # a name from before the clan prefix (Ordwin_Sparelens is now SK3Y-Ordwin_Sparelens)
            tail = [c for k, c in by_lower.items() if k.endswith("-" + key.lower())]
            code = tail[0] if len(tail) == 1 else key
        cur = reps.get(code) or {}
        row = {"code": code, "current": cur.get("name") or code, "body": {}, "errors": [], "same": []}
        if not cur:
            row["errors"].append("not one of your replicants")
        if not isinstance(fields, dict):
            row["errors"].append("expected an object of fields")
            fields = {}
        for f, v in fields.items():
            if f in ("replicant_code", "code"):
                continue
            if f in BOOL_FIELDS:
                b = as_bool(v)
                if b is None:
                    row["errors"].append(f"{f} must be true or false")
                elif b == bool(cur.get(f)):
                    row["same"].append(f)
                else:
                    row["body"][f] = b
                continue
            if f not in PROFILE_FIELDS:
                row["errors"].append(f"unknown field {f}")
                continue
            v = str(v or "").strip()
            if f == "name" and not v:
                row["errors"].append("the name can't be empty")
            elif len(v) > PROFILE_FIELDS[f]:
                row["errors"].append(f"{f} is {len(v)} characters (at most {PROFILE_FIELDS[f]})")
            elif v == str(cur.get(f) or "").strip():
                row["same"].append(f)
            else:
                row["body"][f] = v
        name = row["body"].get("name")
        if name:
            if name in seen:
                row["errors"].append(f"name also given to {seen[name]}")
            seen[name] = code
        rows.append(row)
    renamed = {r["code"] for r in rows if r["body"].get("name")}
    for r in rows:
        owner = by_name.get(r["body"].get("name") or "")
        if owner and owner != r["code"] and owner not in renamed:
            r["errors"].append(f"name already used by {owner}")
    return rows, []


async def _import_rows(request: Request, text: str) -> tuple[list[dict], list[str]]:
    st = await load_state(request)
    return parse_import(text, st["replicants"])


@router.post("/profiles/preview", response_class=HTMLResponse)
async def profiles_preview(request: Request, profiles: str = Form(""), user: str = Depends(current_user)):
    rows, err = await _import_rows(request, profiles)
    return partial(request, "partials/profile_import.html", rows=rows, err=err, done=False, text=profiles)


TAG_RE = re.compile(r"[A-Za-z0-9]+")


def clan_tag_names(tag: str, reps: dict) -> tuple[dict, str | None]:
    """Profile import rows that put the clan tag in front of every replicant name ("SK3Y-Regina_Solforge", Joe
    2026-11-01: the game has no clan field and refuses brackets in names; letters, digits, hyphens and underscores
    only). Names already tagged, and a replicant named the tag itself (Sk3y), are left alone."""
    tag = tag.strip().strip("-_")
    if not TAG_RE.fullmatch(tag or ""):
        return {}, "the tag may only hold letters and digits"
    out = {}
    for code, r in reps.items():
        name = str(r.get("name") or "")
        if not name or name.lower() == tag.lower() or name.lower().startswith(tag.lower() + "-"):
            continue
        out[code] = {"name": f"{tag}-{name}"[:PROFILE_FIELDS["name"]]}
    return out, None


@router.post("/profiles/clan_tag", response_class=HTMLResponse)
async def profiles_clan_tag(request: Request, tag: str = Form(""), user: str = Depends(current_user)):
    """Preview the clan tag renames; the preview's Apply button sends them like any profile import."""
    st = await load_state(request)
    data, err = clan_tag_names(tag, st["replicants"])
    if err:
        return partial(request, "partials/profile_import.html", rows=[], err=[err], done=False, text="")
    await request.app.state.db.kv_set("clan_tag", tag.strip().strip("-_"))
    if not data:
        return partial(request, "partials/profile_import.html", rows=[], err=["every replicant already carries the tag"],
                       done=False, text="")
    text = json.dumps(data)
    rows, err = parse_import(text, st["replicants"])
    return partial(request, "partials/profile_import.html", rows=rows, err=err, done=False, text=text)


@router.post("/profiles/import", response_class=HTMLResponse)
async def profiles_import(request: Request, profiles: str = Form(""), user: str = Depends(current_user)):
    """Send one PATCH /replicants/{code} per valid row with changes; rows with errors are skipped."""
    rows, err = await _import_rows(request, profiles)
    db = request.app.state.db
    for row in rows:
        if row["errors"] or not row["body"]:
            continue
        out = await call_action(request, user, "PATCH", f"/replicants/{row['code']}", row["body"],
                                f"{row['code']}: profile import ({', '.join(row['body'])})")
        row["result"] = out
        if out["ok"]:
            reps = await db.kv_get("replicants", {}) or {}
            if row["code"] in reps:
                reps[row["code"]].update(row["body"])
                await db.kv_set("replicants", reps)
    return partial(request, "partials/profile_import.html", rows=rows, err=err, done=True, text=profiles)


async def _get(api, path: str) -> tuple[object, str | None]:
    try:
        return await api.get(path), None
    except ApiError as e:
        return None, f"{e.status}: {e.message}"


@router.post("/account/cooperation", response_class=HTMLResponse)
async def account_cooperation(request: Request, replicant_cooperation: str = Form(...), user: str = Depends(current_user)):
    """Account-level replicant cooperation (PATCH /accounts/me): "individual" (each replicant's cohort_permission
    decides) or "shared" (every replicant may operate on every sibling's devices)."""
    if replicant_cooperation not in ("individual", "shared"):
        return HTMLResponse('<div class="result err">Pick individual or shared.</div>')
    out = await call_action(request, user, "PATCH", "/accounts/me", {"replicant_cooperation": replicant_cooperation},
                            f"replicant cooperation: {replicant_cooperation}")
    if out["ok"]:
        db = request.app.state.db
        acct = await db.kv_get("account", {}) or {}
        acct["replicant_cooperation"] = replicant_cooperation
        await db.kv_set("account", acct)
    return render_action(request, out)


@router.get("/replicants/{code}/reputation", response_class=HTMLResponse)
async def replicant_reputation(request: Request, code: str, user: str = Depends(current_user)):
    body, err = await _get(request.app.state.api, f"/replicants/{code}/reputation")
    return partial(request, "partials/reputation.html", body=_unwrap(body, "reputation"), err=err)


def _unwrap(body, key: str):
    """{"reputation": [...]} → [...]; anything else as it is."""
    if isinstance(body, dict) and len(body) == 1 and key in body:
        return body[key]
    return body


@router.post("/replicants/new", response_class=HTMLResponse)
async def replicant_new(request: Request, user: str = Depends(current_user)):
    """New replicant by hand (replicate.py): stow the empty matrix into the cradle, replicate, tag the carrier for its
    fleet, write the profile. Each step is one command, sent in turn; the first that fails stops the rest."""
    from . import fleets as fl
    from . import replicate as rp
    form = dict(await request.form())
    st = await load_state(request)
    plan, bad = rp.check(form, st["devices"], st["replicants"])
    if bad:
        return HTMLResponse(f'<div class="result err">{html.escape("; ".join(bad))}.</div>')
    outs = []

    async def go(method, path, body, label):
        out = await call_action(request, user, method, path, body, label)
        outs.append(out)
        return out
    emp, cra = plan["empty"], plan["cradle"]
    if cra and emp.get("in") != cra["code"]:
        if not (await go("POST", f"/devices/{emp['code']}", {"command": "stow", "target": cra["code"]},
                         f"new replicant: stow {emp['code']} into {cra['code']}"))["ok"]:
            return _new_result(outs)
    out = await go("POST", f"/devices/{plan['source']['code']}", {"command": "replicate", "target": emp["code"]},
                   f"new replicant: replicate {plan['source']['name']} into {emp['code']}")
    if not out["ok"]:
        return _new_result(outs)
    resp = out.get("response") or {}
    new = resp.get("new_replicant_code")
    host = resp.get("host_device_code") or (cra or {}).get("code") or plan["host"]   # the device the matrix sits in
    if plan["fleet"] and host:
        d = next((x for x in st["devices"] if x.get("device_code") == host), {})
        body = {"configuration": {"add_tags": [fl.fleet_tag(plan["fleet"])]}}
        if "spare" in (d.get("tags") or []) or not d:
            body["configuration"]["remove_tags"] = ["spare"]
        await go("PATCH", f"/devices/{host}", body, f"new replicant: {host} joins fleet {plan['fleet']}")
    if new and plan["profile"]:
        out = await go("PATCH", f"/replicants/{new}", plan["profile"], f"new replicant {new}: profile ({', '.join(plan['profile'])})")
        if out["ok"]:
            db = request.app.state.db
            reps = await db.kv_get("replicants", {}) or {}
            reps.setdefault(new, {"replicant_code": new}).update(plan["profile"])
            await db.kv_set("replicants", reps)
    return _new_result(outs, new, resp.get("new_replicant_name"))


def _new_result(outs: list[dict], new: str | None = None, name: str | None = None) -> HTMLResponse:
    rows = "".join(f'<li class="{"" if o["ok"] else "err"}">{html.escape(o["label"])}: '
                   f'{"done" if o["ok"] else html.escape(str(o.get("error") or o.get("status")))}</li>' for o in outs)
    head = (f'<p>New replicant <a href="/replicants/{html.escape(new)}">{html.escape(name or new)}</a> ({html.escape(new)}).</p>'
            if new else "")
    ok = all(o["ok"] for o in outs)
    return HTMLResponse(f'<div class="result{"" if ok else " err"}">{head}<ul class="small">{rows}</ul></div>')


@router.get("/reputation", response_class=HTMLResponse)
async def reputation_page(request: Request, refresh: int = 0, user: str = Depends(current_user)):
    """Account reputation, each replicant's, and the species you know — cached; ?refresh=1 asks the game again."""
    db, api = request.app.state.db, request.app.state.api
    cache = await db.kv_get("reputation", {}) or {}
    st = await load_state(request)
    if refresh or not cache.get("at"):
        acct, e1 = await _get(api, "/accounts/reputation")
        species, e2 = await _get(api, "/species")
        per = {}
        for c in st["replicants"]:
            b, e = await _get(api, f"/replicants/{c}/reputation")
            per[c] = {"body": _unwrap(b, "reputation"), "err": e}
        cache = {"at": now_iso(), "account": _unwrap(acct, "reputation"), "account_err": e1,
                 "species": _unwrap(species, "species"), "species_err": e2, "replicants": per}
        await db.kv_set("reputation", cache)
    names = {c: r.get("name") or c for c, r in st["replicants"].items()}
    from . import replicate as rp
    fleets = sorted((f["id"], f.get("name") or f["id"]) for f in await request.app.state.worker.automations.fleets())
    return await page(request, user, "reputation.html", "reputation", c=cache, names=names,
                      clan_tag=await db.kv_get("clan_tag", "") or "", newrep=rp.options(st["devices"], st["replicants"]),
                      fleet_opts=fleets)
