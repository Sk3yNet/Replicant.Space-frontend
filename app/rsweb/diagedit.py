"""Edit tools for the Claude connector (diagmcp.py), off unless the owner allows edits on Account › Claude connector.

Each edit goes through the same route the Fleets page posts to, called in-process (no network, no nginx), so the
connector changes exactly what the page would and nothing more: the routes keep their own checks, logs and side
effects (a stationed fleet's new home starts its move, as on the page). The routes reset any field their form leaves
out, so every call sends the fleet's current values for the fields it doesn't change.

The in-process request carries INTERNAL_HEADER with a token made when the process starts; web_core.current_user takes
it as the user "Claude connector". The token never leaves the process, so no outside request can carry it.
"""
from __future__ import annotations

import secrets
from typing import Any

import httpx

INTERNAL_HEADER = "x-rsweb-connector"
INTERNAL_TOKEN = secrets.token_urlsafe(32)
USER = "Claude connector"


def _prop(kind: str, desc: str, **extra: Any) -> dict:
    return {"type": kind, "description": desc, **extra}


TOOLS: list[dict] = [
    {"name": "fleet_settings",
     "description": "Change one fleet's settings, as the Fleets page does (only when the owner allowed edits). Give the "
                    "fleet and only the fields to change; the rest stay as they are. A new home for a stationed fleet "
                    "starts its move there, as on the page. Answers with the fields before and after.",
     "inputSchema": {"type": "object", "required": ["fleet"], "properties": {
         "fleet": _prop("string", "Fleet id or exact name."),
         "home": _prop("string", "New home star (a stationed fleet moves there)."),
         "template": _prop("string", "Loadout template id; empty string for the fleet's own loadout."),
         "station": _prop("boolean", "Stationed: kept at its loadout in its home system."),
         "auto_relocate": _prop("boolean", "Mining fleets: move on when the home runs dry."),
         "auto_prospect": _prop("boolean", "Mining fleets: prospect ahead."),
         "cone": _prop("integer", "Mining and survey fleets: heading cone in degrees (10-180)."),
         "stay_near_ly": _prop("number", "Mining fleets: every home stays within this many ly of the station; 0 for no limit."),
         "advance": _prop("boolean", "Survey fleets: advance to the farthest star ahead after each system."),
         "hop_ly": _prop("number", "Survey fleets: advance hop length in ly (1-100)."),
         "auto_scout": _prop("boolean", "Survey fleets: scout the nearest unsurveyed systems when free."),
         "scout_count": _prop("integer", "Survey fleets: systems per scouting run (1-10)."),
         "scout_radius": _prop("number", "Survey fleets: scouting radius in ly, shared by every survey fleet at this home."),
         "prospect_radius": _prop("number", "Prospector fleets: tour radius in ly, shared by every prospector at this home."),
     }}},
    {"name": "fleet_recall",
     "description": "Recall a fleet as the fleet card's buttons do (only when the owner allowed edits): now (its task is "
                    "canceled, everyone boards and flies to its station or the nearest receiving point), after its "
                    "current task, or cancel (resume) a recall. Answers with the recall state before and after.",
     "inputSchema": {"type": "object", "required": ["fleet", "action"], "properties": {
         "fleet": _prop("string", "Fleet id or exact name."),
         "action": _prop("string", "now, after or cancel.", enum=["now", "after", "cancel"]),
     }}},
    {"name": "confirm_trip",
     "description": "Send a trip held at the sector range, as its Confirm button does (only when the owner allowed "
                    "edits). Give the job id (jobs tool: status waiting, a step with status confirm).",
     "inputSchema": {"type": "object", "required": ["job"], "properties": {"job": _prop("string", "Job id.")}}},
]
RECALL_ACTIONS = {"now": "recall_now", "after": "recall_after", "cancel": "resume_recall"}
TOOL_NAMES = {t["name"] for t in TOOLS}
SHOWN = ("name", "role", "home", "template", "station", "auto_relocate", "auto_prospect", "cone", "stay_near", "advance",
         "hop_ly", "auto_scout", "scout_count")


def _on(v: Any) -> str:
    return "on" if v else ""


def _find(items: list[dict], key: str) -> dict | None:
    k = str(key or "").strip()
    return next((f for f in items if f.get("id") == k), None) or next((f for f in items if f.get("name") == k), None)


def posts(f: dict, a: dict) -> tuple[list[tuple[str, dict]], list[str]]:
    """The page forms to post for the changes in `a`: [(path, form)], plus the fields refused for this fleet's role."""
    fid, role, out, refused = f["id"], f.get("role"), [], []
    if "home" in a or "template" in a:
        form = {"name": f.get("name") or fid, "role": role or ""}
        if "home" in a:
            form["home"] = str(a["home"] or "").strip().upper() or f.get("home") or ""
        if "template" in a:
            form["template"] = str(a["template"] or "")
        out.append((f"/fleets/{fid}/edit", form))
    if "station" in a:
        out.append((f"/fleets/{fid}/station", {"station": _on(a["station"])}))
    path_keys = {"auto_relocate", "auto_prospect", "cone", "stay_near_ly", "advance", "hop_ly"} & set(a)
    if path_keys:
        if role not in ("mining", "explore"):
            refused += sorted(path_keys)
        else:
            near = (f.get("stay_near") or {}).get("ly") or 0
            form = {"heading_kind": "keep", "cone": str(a.get("cone", f.get("cone") or 60)),
                    "auto_relocate": _on(a.get("auto_relocate", f.get("auto_relocate"))),
                    "auto_prospect": _on(a.get("auto_prospect", f.get("auto_prospect"))),
                    "stay_ly": str(a.get("stay_near_ly", near) or ""),
                    "advance": _on(a.get("advance", f.get("advance"))), "hop_ly": str(a.get("hop_ly", f.get("hop_ly") or 30))}
            out.append((f"/fleets/{fid}/path", form))
    scout_keys = {"auto_scout", "scout_count", "scout_radius"} & set(a)
    if scout_keys:
        if role != "explore":
            refused += sorted(scout_keys)
        else:
            form = {"auto_scout": _on(a.get("auto_scout", f.get("auto_scout"))),
                    "scout_count": str(a.get("scout_count", f.get("scout_count") or 3))}
            if "scout_radius" in a:
                form["scout_radius"] = str(a["scout_radius"])
            out.append((f"/fleets/{fid}/auto-scout", form))
    if "prospect_radius" in a:
        if role != "prospector":
            refused.append("prospect_radius")
        else:
            out.append((f"/fleets/{fid}/prospect-radius", {"prospect_radius": str(a["prospect_radius"])}))
    return out, refused


async def _post(app, path: str, form: dict) -> dict:
    """One page form posted in-process as the connector user: {form, status, answer?}."""
    headers = {INTERNAL_HEADER: INTERNAL_TOKEN, "hx-request": "true"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://connector",
                                 timeout=httpx.Timeout(300.0)) as c:
        r = await c.post(path, data=form, headers=headers)
    text = r.text.strip()
    return {"form": path.rsplit("/", 1)[-1], "status": r.status_code, **({"answer": text[:300]} if text else {})}


def _recall_state(f: dict) -> dict:
    m = f.get("mission") or {}
    rec = m.get("recall") if m.get("status") in ("running", "stalled") else None
    return {"recall_hold": f.get("recall_hold") or None, "mission": m.get("status"), "phase": m.get("phase"),
            "recall": rec or None, "homing": bool(m.get("homing"))}


async def call(app, name: str, args: dict) -> dict:
    eng = app.state.worker.automations
    if name == "confirm_trip":
        jid = str(args.get("job") or "").strip()
        job = next((j for j in await eng.jobs() if str(j.get("id")) == jid), None)
        if not job:
            return {"error": f"no job {jid!r}"}
        st = (job.get("steps") or [])[job.get("idx") or 0] if (job.get("idx") or 0) < len(job.get("steps") or []) else {}
        if job.get("status") != "waiting" or st.get("status") != "confirm":
            return {"error": f"{job.get('title')} isn't held for a Confirm (status {job.get('status')}, step "
                             f"{st.get('status')})"}
        ans = await _post(app, f"/automations/jobs/{jid}/confirm", {})
        after = next((j for j in await eng.jobs() if str(j.get("id")) == jid), {}) or {}
        await eng.log("diag_mcp", f"{USER}: confirmed {job.get('title')}: {st.get('desc')}")
        return {"job": jid, "title": job.get("title"), "step": st.get("desc"), "status": after.get("status"), "answers": [ans]}
    items = await eng.fleets()
    if name == "fleet_recall":
        f = _find(items, args.get("fleet"))
        if not f:
            return {"error": f"no fleet {args.get('fleet')!r}", "fleets": [x.get("name") for x in items]}
        action = RECALL_ACTIONS.get(str(args.get("action") or ""))
        if not action:
            return {"error": "action must be now, after or cancel"}
        before = _recall_state(f)
        ans = await _post(app, f"/fleets/{f['id']}/control", {"action": action})
        after = _recall_state(_find(await eng.fleets(), f["id"]) or {})
        await eng.log("diag_mcp", f"{USER}: fleet {f.get('name')} recall {args['action']}")
        return {"fleet": f.get("name"), "before": before, "after": after, "answers": [ans]}
    f = _find(items, args.get("fleet"))
    if not f:
        return {"error": f"no fleet {args.get('fleet')!r}", "fleets": [x.get("name") for x in items]}
    changes = {k: v for k, v in args.items() if k != "fleet"}
    forms, refused = posts(f, changes)
    if refused:
        return {"error": f"{', '.join(refused)} don't apply to a {f.get('role')} fleet; nothing was changed"}
    if not forms:
        return {"error": "nothing to change: give at least one field besides fleet"}
    before = {k: f.get(k) for k in SHOWN}
    answers = []
    for path, form in forms:
        answers.append(await _post(app, path, form))
        if answers[-1]["status"] >= 400:
            break
    g = _find(await eng.fleets(), f["id"]) or {}
    after = {k: g.get(k) for k in SHOWN}
    diff = {k: {"before": before[k], "after": after[k]} for k in SHOWN if before[k] != after[k]}
    await eng.log("diag_mcp", f"{USER}: fleet {f.get('name')} " + (", ".join(f"{k} → {v['after']}" for k, v in diff.items())
                                                                     or f"settings sent ({', '.join(sorted(changes))})"))
    return {"fleet": f.get("name"), "changed": diff, "answers": answers}
