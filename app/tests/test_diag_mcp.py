"""Account › Claude connector: read-only diagnostics over MCP with the app's own OAuth (diagmcp.py)."""
import base64
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

from tests.corelib import *  # noqa: F401,F403

CB = "https://claude.ai/api/mcp/auth_callback"


def _secret(client):
    r = client.post("/diag-mcp-settings", data={"action": "create"}, headers=HX)
    assert r.status_code == 200
    return re.search(r'id="dm-new-secret"[^>]*value="(rsd_[^"]+)"', r.text).group(1)


def _rpc(client, token, method, params=None, mid=1):
    return client.post("/mcp/me", json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}},
                       headers={"Authorization": f"Bearer {token}"})


def test_connector_is_off_until_a_secret_is_made(client):
    assert client.post("/mcp/me", json={}).status_code == 404
    assert client.get("/.well-known/oauth-authorization-server/mcp/me").status_code == 404
    page = client.get("/account", headers=H).text
    assert "Claude connector" in page and "replicant-diagnostics" in page and "/mcp/me" in page


def test_oauth_flow_and_read_only_tools(client):
    secret = _secret(client)
    # unauthenticated: 401 pointing at the resource metadata, which names the authorization server
    r = client.post("/mcp/me", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]
    meta_url = re.search(r'resource_metadata="([^"]+)"', r.headers["www-authenticate"]).group(1)
    res = client.get(urlsplit(meta_url).path).json()
    issuer = res["authorization_servers"][0]
    srv = client.get("/.well-known/oauth-authorization-server" + urlsplit(issuer).path).json()
    assert srv["issuer"] == issuer and "S256" in srv["code_challenge_methods_supported"]
    # authorize: PKCE, known redirect only
    verifier = "v" * 50
    chal = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": "replicant-diagnostics", "redirect_uri": CB, "state": "xyz",
         "code_challenge": chal, "code_challenge_method": "S256"}
    assert client.get("/mcp/me/authorize", params={**q, "redirect_uri": "https://evil.example/cb"},
                      follow_redirects=False).status_code == 400
    r = client.get("/mcp/me/authorize", params=q, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith(CB)
    back = parse_qs(urlsplit(r.headers["location"]).query)
    assert back["state"] == ["xyz"]
    code = back["code"][0]
    form = {"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": CB,
            "client_id": "replicant-diagnostics"}
    assert client.post("/mcp/me/token", data={**form, "client_secret": "rsd_wrong"}).status_code == 401
    # a wrong secret is refused before the code is checked, so the code still works
    tok = client.post("/mcp/me/token", data={**form, "client_secret": secret}).json()
    assert tok["token_type"] == "Bearer"
    assert client.post("/mcp/me/token", data={**form, "client_secret": secret}).status_code == 400   # code used
    # refresh (basic auth), the old refresh token is spent
    basic = "Basic " + base64.b64encode(f"replicant-diagnostics:{secret}".encode()).decode()
    tok2 = client.post("/mcp/me/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
                       headers={"Authorization": basic}).json()
    assert tok2["access_token"] != tok["access_token"]
    assert client.post("/mcp/me/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
                       headers={"Authorization": basic}).status_code == 400
    at = tok2["access_token"]
    init = _rpc(client, at, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["capabilities"]["tools"]
    assert client.post("/mcp/me", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                       headers={"Authorization": f"Bearer {at}"}).status_code == 202
    tools = _rpc(client, at, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"overview", "devices", "jobs", "fleets", "logistics", "performance", "kv_get"} <= names
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    client.portal.call(client.app.state.worker.sync_devices)
    sent_before = client.portal.call(client.app.state.db.fetchone, "SELECT COUNT(*) AS n FROM actions")["n"]
    for name, args in (("overview", {}), ("devices", {"limit": 2}), ("jobs", {"active": True}), ("automation_log", {}),
                       ("notifications", {}), ("fleets", {}), ("logistics", {}), ("game_events", {"limit": 3}),
                       ("actions", {}), ("performance", {}), ("kv_keys", {})):
        out = _rpc(client, at, "tools/call", {"name": name, "arguments": args}).json()["result"]
        assert not out["isError"], (name, out)
        json.loads(out["content"][0]["text"])
    # event prefix and since read through the indexes (1.637.0), with the same answers as LIKE and created_at did
    db = client.app.state.db
    for i, (ev, at_) in enumerate((("print.completed", "2026-12-24T10:00:00Z"), ("print.completed", "2026-12-25T01:00:00Z"),
                                   ("print.started", "2026-12-25T01:00:00Z"), ("printx.done", "2026-12-25T01:00:00Z"))):
        client.portal.call(db.execute, "INSERT INTO events (id, event, payload, created_at, received_at) VALUES (?,?,?,?,?)",
                           (f"diag-{i}", ev, '{"blueprint": "fusion_barge"}', at_, at_))
    got = json.loads(_rpc(client, at, "tools/call", {"name": "game_events", "arguments": {
        "event": "print.", "since": "2026-12-25T00:00:00Z", "text": "fusion"}}).json()["result"]["content"][0]["text"])
    assert sorted(e["event"] for e in got["events"]) == ["print.completed", "print.started"]
    devs = json.loads(_rpc(client, at, "tools/call", {"name": "devices", "arguments": {"limit": 2}}).json()
                      ["result"]["content"][0]["text"])
    assert devs["count"] > 0 and len(devs["devices"]) == 2
    one = devs["devices"][0]["device_code"]
    full = json.loads(_rpc(client, at, "tools/call", {"name": "devices", "arguments": {"code": one}}).json()
                      ["result"]["content"][0]["text"])
    assert full["devices"][0]["device_code"] == one
    # secrets never readable; nothing was sent to the game
    hidden = json.loads(_rpc(client, at, "tools/call", {"name": "kv_get", "arguments": {"key": "diag_mcp"}}).json()
                        ["result"]["content"][0]["text"])
    assert hidden == {"error": "not readable"}
    keys = json.loads(_rpc(client, at, "tools/call", {"name": "kv_keys", "arguments": {}}).json()["result"]["content"][0]["text"])
    assert not any("diag_mcp" in k["key"] or "wallpaper" in k["key"] for k in keys["keys"])
    assert client.portal.call(client.app.state.db.fetchone, "SELECT COUNT(*) AS n FROM actions")["n"] == sent_before
    # the secret works as a plain bearer token; a new secret ends the old tokens
    assert _rpc(client, secret, "ping").status_code == 200
    secret2 = _secret(client)
    assert _rpc(client, at, "ping").status_code == 401 and _rpc(client, secret, "ping").status_code == 401
    assert _rpc(client, secret2, "ping").status_code == 200
    client.post("/diag-mcp-settings", data={"action": "disable"}, headers=HX)
    assert _rpc(client, secret2, "ping").status_code == 404


def test_stars_tool_filters_region_distance_presence_and_spacing():
    from rsweb.diagmcp import star_query
    stars = [{"designation": n, "region": r, "position": {"x": x, "y": 0, "z": 0}}
             for n, r, x in (("HOME", None, 0), ("NEAR", "delta", 3), ("MID", "delta", 10), ("FAR", "delta", 25),
                             ("BETA1", "beta", 5), ("NOPOS", "delta", None))]
    stars[-1]["position"] = None
    devs = [{"location": "MID-2-L4"}, {"location": None}]
    out = star_query(stars, devs, {"region": "delta", "near": "HOME"})
    assert [s["name"] for s in out["stars"]] == ["NEAR", "MID", "FAR"] and out["stars"][1]["yours"] == 1
    assert [s["name"] for s in star_query(stars, devs, {"region": "delta", "near": "HOME", "unclaimed": True})["stars"]] == ["NEAR", "FAR"]
    assert [s["name"] for s in star_query(stars, devs, {"region": "delta", "near": "0,0,0", "within": 12, "beyond": 5})["stars"]] == ["MID"]
    assert [s["name"] for s in star_query(stars, devs, {"region": "delta", "near": "HOME", "spacing": 8})["stars"]] == ["NEAR", "FAR"]
    assert [s["name"] for s in star_query(stars, devs, {"region": "none"})["stars"]] == ["HOME"]
    assert "error" in star_query(stars, devs, {"near": "NOWHERE"})


def _call(client, token, name, args):
    out = _rpc(client, token, "tools/call", {"name": name, "arguments": args}).json()["result"]
    return out, out["content"][0]["text"]


def test_edit_tools_only_when_allowed(client):
    from rsweb import diagedit
    eng = client.app.state.worker.automations
    client.portal.call(eng.save_fleets, [
        {"id": "surv", "name": "Surveyor 3", "role": "explore", "home": "SOLARES", "station": True, "wants": {},
         "auto_scout": False, "scout_count": 4, "cone": 90},
        {"id": "mine", "name": "Miner_1", "role": "mining", "home": "SOLARES", "station": False, "wants": {},
         "auto_relocate": True, "auto_prospect": False, "cone": 45}])
    secret = _secret(client)
    names = {t["name"] for t in _rpc(client, secret, "tools/list").json()["result"]["tools"]}
    assert "fleet_settings" not in names
    out, text = _call(client, secret, "fleet_settings", {"fleet": "Surveyor 3", "auto_scout": True})
    assert out["isError"] and "Edits are off" in text
    # a forged in-process header is refused like any other request without sign-in
    client.post("/fleets/surv/auto-scout", data={"auto_scout": "on"}, headers={diagedit.INTERNAL_HEADER: "guess"})
    assert not next(x for x in client.portal.call(eng.fleets) if x["id"] == "surv")["auto_scout"]
    r = client.post("/diag-mcp-settings", data={"action": "edit_on"}, headers=HX)
    assert "edits allowed" in r.text and "Make read-only" in r.text
    names = {t["name"] for t in _rpc(client, secret, "tools/list").json()["result"]["tools"]}
    assert "fleet_settings" in names
    # only the asked field changes: the scouting count and the other path settings stay
    out, text = _call(client, secret, "fleet_settings", {"fleet": "Surveyor 3", "auto_scout": True})
    got = json.loads(text)
    assert not out["isError"] and got["changed"] == {"auto_scout": {"before": False, "after": True}}, got
    f = next(x for x in client.portal.call(eng.fleets) if x["id"] == "surv")
    assert f["auto_scout"] and f["scout_count"] == 4 and f["cone"] == 90
    out, text = _call(client, secret, "fleet_settings", {"fleet": "Miner_1", "auto_prospect": True})
    m = next(x for x in client.portal.call(eng.fleets) if x["id"] == "mine")
    assert m["auto_prospect"] and m["auto_relocate"] and m["cone"] == 45
    # a field that doesn't fit the role changes nothing
    out, text = _call(client, secret, "fleet_settings", {"fleet": "Miner_1", "auto_scout": True, "cone": 30})
    assert out["isError"] and "auto_scout" in text
    assert next(x for x in client.portal.call(eng.fleets) if x["id"] == "mine")["cone"] == 45
    # a home change goes through the page's edit form
    out, text = _call(client, secret, "fleet_settings", {"fleet": "mine", "home": "falquoryx"})
    assert json.loads(text)["changed"]["home"] == {"before": "SOLARES", "after": "FALQUORYX"}, text
    log = client.portal.call(client.app.state.db.kv_get, "automation_log", [])
    assert any("Claude connector: fleet Miner_1" in e["text"] for e in log)
    # turning the connector off takes edits away for the next secret too
    client.post("/diag-mcp-settings", data={"action": "disable"}, headers=HX)
    secret = _secret(client)
    assert "fleet_settings" not in {t["name"] for t in _rpc(client, secret, "tools/list").json()["result"]["tools"]}


def test_kv_get_picks_entries_and_counts(client):
    db = client.app.state.db
    client.portal.call(db.kv_set, "ami_surveyed", {"ALPHA": "t1", "BETA": "t2", "ALDER": "t3"})
    secret = _secret(client)
    got = json.loads(_call(client, secret, "kv_get", {"key": "ami_surveyed", "keys": ["BETA", "NOPE"]})[1])
    assert got["value"] == {"BETA": "t2"} and got["missing"] == ["NOPE"] and got["count"] == 1
    got = json.loads(_call(client, secret, "kv_get", {"key": "ami_surveyed", "match": "al", "count_only": True})[1])
    assert got == {"key": "ami_surveyed", "count": 2}
    got = json.loads(_call(client, secret, "kv_get", {"key": "ami_surveyed", "keys_only": True, "limit": 1})[1])
    assert got["count"] == 3 and len(got["keys"]) == 1
    got = json.loads(_call(client, secret, "kv_get", {"key": "ami_surveyed"})[1])
    assert got["value"]["ALPHA"] == "t1"   # no filter: the whole value, as before


def test_survey_status_counts_unsurveyed_around_a_home(client, monkeypatch):
    eng = client.app.state.worker.automations
    xyz = {"HOME": (0.0, 0.0, 0.0), "NEAR": (3.0, 0.0, 0.0), "MID": (12.0, 0.0, 0.0), "FAR": (40.0, 0.0, 0.0),
           "OUT": (300.0, 0.0, 0.0)}

    async def positions():
        return {}, {}, xyz

    async def done_test():
        return lambda s: s in ("HOME", "NEAR")
    monkeypatch.setattr(eng, "scout_positions", positions)
    monkeypatch.setattr(eng, "survey_done_test", done_test)
    client.portal.call(client.app.state.db.kv_set, "scout_radii", {"HOME": 50})
    secret = _secret(client)
    got = json.loads(_call(client, secret, "survey_status", {"home": "home"})[1])
    assert got["scout_radius"] == 50 and got["systems"] == 4 and got["unsurveyed"] == 2, got
    assert got["nearest_unsurveyed_ly"] == 12.0 and [r["star"] for r in got["list"]] == ["MID", "FAR"]
    assert got["bands"]["10-15 ly"] == {"unsurveyed": 1, "systems": 1}
    got = json.loads(_call(client, secret, "survey_status", {"home": "HOME", "beyond": 20, "stars": ["NEAR", "ZZZ"]})[1])
    assert got["unsurveyed"] == 1 and got["stars"][0] == {"star": "NEAR", "surveyed": True, "ami_surveyed": None, "ly": 3.0}
    assert got["stars"][1]["unknown"]


def test_recall_and_confirm_edit_tools(client):
    from rsweb import automations as au
    eng = client.app.state.worker.automations
    client.portal.call(eng.save_fleets, [{"id": "surv", "name": "Surveyor 3", "role": "explore", "home": "SOLARES",
                                          "station": True, "wants": {}}])
    jobs = client.portal.call(eng.jobs)
    jobs.append({"id": "held-1", "rule": "fleets", "title": "far trip", "device": "F1", "idx": 0, "status": "waiting",
                 "meta": {}, "steps": [{**au.step("F1 → far", "/devices/F1", {"command": "travel", "destination": "FAR-1"}),
                                        "status": "confirm", "hold": "about 30 h of travel"}]})
    jobs.append({"id": "plain-1", "rule": "fleets", "title": "plain", "device": "F2", "idx": 0, "status": "waiting",
                 "meta": {}, "steps": [au.step("F2 → x", "/devices/F2", {"command": "travel", "destination": "X-1"})]})
    client.portal.call(eng.save_jobs, jobs)
    secret = _secret(client)
    out, text = _call(client, secret, "fleet_recall", {"fleet": "Surveyor 3", "action": "after"})
    assert out["isError"] and "Edits are off" in text
    client.post("/diag-mcp-settings", data={"action": "edit_on"}, headers=HX)
    names = {t["name"] for t in _rpc(client, secret, "tools/list").json()["result"]["tools"]}
    assert {"fleet_recall", "confirm_trip"} <= names
    out, text = _call(client, secret, "fleet_recall", {"fleet": "Surveyor 3", "action": "after"})
    got = json.loads(text)
    assert not out["isError"] and got["answers"][0]["status"] == 200, got
    out, text = _call(client, secret, "fleet_recall", {"fleet": "Surveyor 3", "action": "sideways"})
    assert out["isError"]
    out, text = _call(client, secret, "confirm_trip", {"job": "plain-1"})
    assert out["isError"] and "isn't held" in text
    out, text = _call(client, secret, "confirm_trip", {"job": "held-1"})
    got = json.loads(text)
    assert got["answers"][0]["status"] == 200, got
    job = next(j for j in client.portal.call(eng.jobs) if j["id"] == "held-1")
    assert job["steps"][0]["status"] != "confirm" and job["steps"][0].get("sector_ok")
    log = client.portal.call(client.app.state.db.kv_get, "automation_log", [])
    assert any("Claude connector: confirmed far trip" in e["text"] for e in log)
