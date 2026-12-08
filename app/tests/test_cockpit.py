"""Devices › Cockpit: the swoop debris run flown by hand."""
import json

from rsweb import web_cockpit as wc

from test_ops import H, HX, client  # noqa: F401  (fixture)

HOST = "11ADA230"   # the mock's heaven vessel, which lists swoop


def test_device_page_and_command_form_link_to_the_cockpit(client):  # noqa: F811
    assert f'href="/cockpit/{HOST}"' in client.get(f"/devices/{HOST}", headers=H).text
    form = client.get(f"/devices/{HOST}/command-form?command=swoop", headers=HX).text
    assert f'href="/cockpit/{HOST}"' in form and "boost" in form
    pick = client.get("/cockpit", headers=H).text
    assert f"/cockpit/{HOST}" in pick


def test_swoop_start_and_action_reach_the_game_and_are_logged(client):  # noqa: F811
    page = client.get(f"/cockpit/{HOST}", headers=H).text
    assert "Start swoop" in page and '"actions"' in page and "Flight" not in page
    r = client.post(f"/cockpit/{HOST}/swoop", json={}, headers=HX).json()
    assert r["ok"] and r["response"]["status"] == "swoop_starting" and isinstance(r["ms"], int)
    r = client.post(f"/cockpit/{HOST}/swoop", json={"action": "dive"}, headers=HX).json()
    assert r["ok"] and r["action"] == "dive" and r["response"]["status"] == "warmup" and r["learned"] is None
    rows = client.portal.call(client.app.state.db.fetchall, "SELECT body FROM actions ORDER BY id")
    bodies = [json.loads(x["body"]) for x in rows[-2:]]
    assert bodies == [{"command": "swoop"}, {"command": "swoop", "action": "dive"}]
    bad = client.post(f"/cockpit/{HOST}/swoop", json={"action": "jump"}, headers=HX)
    assert bad.status_code == 400


def test_graded_moves_are_tallied_by_the_round_debris_status(client):  # noqa: F811
    """Live 2026-10-29: rounds name only the replicant; the first move of a round answers {correct, round}."""
    db = client.app.state.db
    for n, (at, status) in enumerate([("2026-10-29T12:11:56-04:00", "flanking"), ("2026-10-29T12:12:05-04:00", "flanking"),
                                      ("2026-10-29T12:12:15-04:00", "clear")], 1):
        client.portal.call(db.insert_event, {"id": f"r{n}", "event": "swoop.round", "category": "swoop",
                                             "replicant_code": "8EC42FBA", "created_at": at,
                                             "payload": {"round": n, "debris_status": status, "duration_seconds": 9}})
    moves = [("2026-10-29T16:11:56+00:00", "dive", {"correct": False, "round": 1, "status": "active"}),
             ("2026-10-29T16:11:58+00:00", "roll", {"round": 1, "status": "active", "waiting": True}),
             ("2026-10-29T16:12:07+00:00", "dodge", {"correct": False, "round": 2, "status": "active"}),
             ("2026-10-29T16:12:19+00:00", "boost", {"correct": True, "round": 3, "status": "active"})]
    for at, act, resp in moves:
        client.portal.call(db.execute, "INSERT INTO actions(at, user, method, path, body, status, response) VALUES(?,?,?,?,?,?,?)",
                           (at, "you", "POST", "/devices/5DF3161B", json.dumps({"command": "swoop", "action": act}), 200,
                            json.dumps(resp)))
    got = client.portal.call(wc.learned, db)
    assert got == {"flanking": {"dive": {"right": 0, "wrong": 1}, "dodge": {"right": 0, "wrong": 1}},
                   "clear": {"boost": {"right": 1, "wrong": 0}}}
    ev = wc.slim({"event": "swoop.round", "category": "swoop", "device_code": None, "replicant_code": "8EC42FBA",
                  "payload": "{}"}, "5DF3161B", "8EC42FBA")
    assert ev["mine"]
    assert not wc.slim({"event": "mining.stopped", "category": "mining", "device_code": "X", "replicant_code": "8EC42FBA",
                        "payload": {}}, "5DF3161B", "8EC42FBA")["mine"]


def test_events_about_the_vessel_are_marked_mine():
    ev = {"event": "swoop.debris", "device_code": "OTHER", "payload": json.dumps({"target": HOST, "direction": "left"})}
    out = wc.slim(ev, HOST)
    assert out["mine"] and out["payload"]["direction"] == "left"
    assert not wc.slim({"event": "x", "device_code": "OTHER", "payload": {}}, HOST)["mine"]


def test_scanned_moons_are_offered_as_destinations(client):  # noqa: F811
    from rsweb.targets import system_targets
    db = client.app.state.db
    scan = {"planets": [{"designation": "ETHIREL-2", "type": "gas_giant", "moon_count": 4}, {"designation": "ETHIREL-3"}]}
    client.portal.call(db.execute, "INSERT OR REPLACE INTO systems(star, data, updated_at) VALUES(?,?,?)",
                       ("ETHIREL", json.dumps(scan), "2026-10-29T00:00:00+00:00"))
    form = client.get(f"/devices/{HOST}/command-form?command=travel", headers=HX).text
    assert 'value="ETHIREL-2-4"' in form and 'value="ETHIREL-2-5"' not in form and "ETHIREL-3-1" not in form
    t = client.portal.call(system_targets, db, "ETHIREL")
    assert [x["code"] for x in t["targets"] if x["category"] == "moon"] == [f"ETHIREL-2-{n}" for n in range(1, 5)]


def test_detected_kuiper_asteroids_are_offered_as_destinations(client):  # noqa: F811
    """Live 2026-11-15: a racing vessel's detect runs found RENGRELOR-KUIPER-1..3 (category 'other' before 1.437.1)."""
    from rsweb.targets import category, system_targets
    db = client.app.state.db
    assert category("RENGRELOR-KUIPER-3", "RENGRELOR") == "asteroid" and category("X-OORT-12", "X") == "asteroid"
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    # Joe 2026-12-08: a detected object is tracked for 24 h; older ones (KUIPER-3, found 30 h ago) leave the map
    for n, (comp, mass, ago) in enumerate((("rock", "medium", 1), ("ice", "large", 23), ("ice", "small", 30)), 1):
        at = (now - timedelta(hours=ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        client.portal.call(db.execute, "INSERT INTO events(id, event, category, device_code, star, location, payload, created_at, received_at) "
                           "VALUES(?,?,?,?,?,?,?,?,?)",
                           (f"det{n}", "detect.completed", "detect", "12C3178E", "RENGRELOR", "RENGRELOR-KUIPER",
                            json.dumps({"designation": f"RENGRELOR-KUIPER-{n}", "composition": comp, "mass_class": mass}),
                            at, at))
    t = client.portal.call(system_targets, db, "RENGRELOR")
    rocks = {x["code"]: x["note"] for x in t["targets"] if x["category"] == "asteroid"}
    assert rocks == {"RENGRELOR-KUIPER-1": "medium · rock", "RENGRELOR-KUIPER-2": "large · ice"}
    # an untracked one with devices of yours still sitting there stays
    devs = client.portal.call(db.kv_get, "devices", []) or []
    client.portal.call(db.kv_set, "devices", devs + [{"device_code": "AA000001", "device_type": "vector_charge",
                                                      "location": "RENGRELOR-KUIPER-3", "status": "idle"}])
    t = client.portal.call(system_targets, db, "RENGRELOR")
    assert "RENGRELOR-KUIPER-3" in {x["code"] for x in t["targets"]}
    client.portal.call(db.kv_set, "devices", devs)
    # live 2026-11-16: travel to one is refused ("Invalid destination format"), so the travel spot list leaves them out;
    # a vector charge at the belt launches them by name (detonate target)
    r = client.get("/print-queue/locations?dest_star=RENGRELOR", headers=HX).text
    assert "RENGRELOR-KUIPER-2" not in r and 'value="RENGRELOR-KUIPER"' in r
    from rsweb import rockchase as rc
    assert rc.launch_spot("RENGRELOR-KUIPER-2") == "RENGRELOR-KUIPER" and rc.launch_spot("X-OORT-12") == "X-OORT"
    assert rc.launch_spot("SOL-KUIPER-001") == "SOL-KUIPER"
    assert rc.can_launch({"location": "RENGRELOR-KUIPER"}, "RENGRELOR-KUIPER-2")
    assert not rc.can_launch({"location": "RENGRELOR-KUIPER", "stowed_in_device_code": "C"}, "RENGRELOR-KUIPER-2")
    assert not rc.can_launch({"location": "RENGRELOR-KUIPER"}, "OTHER-KUIPER-2")
    devs = client.portal.call(db.kv_get, "devices", []) or []
    devs.append({"device_code": "0138CB21", "device_type": "vector_charge", "location": "SOL-KUIPER", "status": "idle"})
    client.portal.call(db.kv_set, "devices", devs)
    frag = client.get("/terraforming/kuiper/SOL", headers=HX).text
    assert "/terraforming/0138CB21/detonate" in frag and 'value="SOL-KUIPER-001"' in frag
    # strike: planets and moons only (live 2026-11-16: "Destination must be a planet or moon" for RENGRELOR-1-L4)
    assert '<select name="destination"' in frag and "<option>SOL-3-1</option>" in frag and "SOL-3-L4" not in frag
    form = client.get(f"/devices/{HOST}/command-form?command=detonate", headers=HX).text
    assert 'name="f.destination"' in form and "Planet or moon" in form


def test_hand_launches_are_kept_as_yours(client):  # noqa: F811
    """Live 2026-11-16: RENGRELOR-KUIPER-2 launched from the device command form wasn't kept in launched_rocks, so
    defense would have treated RENGRELOR-OBJ-1 as a threat. Every detonate answer is kept now, older ones backfilled."""
    db = client.app.state.db
    resp = {"destination": "RENGRELOR-1", "device_code": "0138CB21", "impact_eta": "2099-11-16T08:12:44",
            "kuiper_object": "RENGRELOR-KUIPER-2", "object_designation": "RENGRELOR-OBJ-1", "status": "launched"}
    client.portal.call(db.execute, "INSERT INTO actions(at, user, method, path, body, status, response) VALUES(?,?,?,?,?,?,?)",
                       ("2026-11-16T01:36:44+00:00", "you", "POST", "/devices/0138CB21",
                        json.dumps({"command": "detonate", "target": "RENGRELOR-KUIPER-2", "destination": "RENGRELOR-1"}),
                        200, json.dumps(resp)))
    objs = client.portal.call(client.app.state.worker.automations.defence_objects)
    rocks = client.portal.call(db.kv_get, "launched_rocks", {})
    assert rocks["RENGRELOR-OBJ-1"]["destination"] == "RENGRELOR-1" and rocks["RENGRELOR-OBJ-1"]["by"] == "you"
    # no hub in RENGRELOR detects it, so the launch answer puts it on the tracked list (read, minable by rock chasers)
    o = objs["RENGRELOR-OBJ-1"]
    assert o["launched_by_you"] and o["source"] == "launched" and o["impact_target"] == "RENGRELOR-1"
    from rsweb import rockmining as rm
    assert "RENGRELOR-OBJ-1" in rm.open_rocks(objs)
    from rsweb.rockchase import remember_launch
    assert not client.portal.call(remember_launch, db, {"error": "x"}, "you")



def test_dropping_rocks_card_is_trimmed(client):  # noqa: F811
    """Joe 2026-11-17: the card listed every propulsor and charge (about 100 rows live) and old launches with no state.
    Now: your rocks with their state, one row per system, and direction settings only for tools at work."""
    db = client.app.state.db
    devs = client.portal.call(db.kv_get, "devices", []) or []
    devs += [{"device_code": f"P{i:07d}", "device_type": "propulsor", "location": "SOL-BELT-1", "status": "idle"} for i in range(20)]
    devs += [{"device_code": "PA000001", "device_type": "propulsor", "location": "SOL-OBJ-3", "status": "active"},
             {"device_code": "CA000001", "device_type": "vector_charge", "location": "SOL-KUIPER", "status": "idle"},
             {"device_code": "CA000002", "device_type": "vector_charge", "location": "SOL-BELT-1", "status": "idle"}]
    client.portal.call(db.kv_set, "devices", devs)
    client.portal.call(db.kv_set, "launched_rocks", {
        "SOL-OBJ-3": {"destination": "SOL-3", "impact_eta": "2099-01-01T00:00:00+00:00", "approach_angle": 41.5,
                      "approach_speed": 0.7, "mass_class": "large", "composition": "ice"},
        "SOL-OBJ-1": {"destination": "SOL-4", "impact_eta": "2020-01-01T00:00:00+00:00"}})
    page = client.get("/terraforming", headers=H).text
    card = page[page.index("Dropping rocks"):]
    assert "SOL-OBJ-3" in card and "in flight" in card and "1 older launch" in card and "SOL-OBJ-1" not in card
    assert "<b>1</b> / 2" in card                                     # one charge ready at the Kuiper spot of two
    assert "/terraforming/PA000001/settings" in card and "P0000001" not in card   # idle stock isn't listed


def test_events_reach_the_page_while_a_tick_holds_the_engine_lock(client):  # noqa: F811
    """Live 2026-10-29: an 80 s tick held the lock and the stream waited in automations.on_event, so the rounds of a
    swoop run arrived after it ended. Now the event is announced at once and the automations get it after the tick."""
    w = client.app.state.worker
    seen, handled = [], []
    q = client.app.state.hub.subscribe()
    orig = w.automations.on_event

    async def spy(ev, late=False):
        await orig(ev, late=late)
        handled.append(ev["id"])
    w.automations.on_event = spy

    async def run():
        import asyncio
        held, release = asyncio.Event(), asyncio.Event()

        async def tick():   # another task, like the engine's tick
            async with w.automations.lock:
                held.set()
                await release.wait()
        t = asyncio.create_task(tick())
        await held.wait()
        for n in (1, 2):
            await asyncio.wait_for(w.handle_event({"id": f"sw{n}", "event": "swoop.round", "category": "swoop",
                                                   "created_at": "2026-10-29T16:36:34+00:00",
                                                   "payload": {"round": n, "debris_status": "flanking"}}), 2)
        while not q.empty():
            kind, data = q.get_nowait()
            if kind == "event":
                seen.append(data["id"])
        assert handled == []
        release.set()
        await t
        await asyncio.wait_for(w._auto_task, 2)
    client.portal.call(run)
    assert seen == ["sw1", "sw2"] and handled == ["sw1", "sw2"]


def test_a_swoop_run_holds_the_engine_and_map_until_it_ends(client):  # noqa: F811
    """Live 2026-10-29 23:09: ticks of 18-47 s and map redraws of 21 s stalled the loop and round 4 came too late."""
    eng = client.app.state.worker.automations
    calls = []
    import rsweb.web_map as web   # where the map route looks the payload builder up
    orig = web.map_payload

    async def counting(request, part):
        calls.append(part)
        return {"n": len(calls)}
    web.map_payload = counting
    try:
        assert client.get("/api/map.json", headers=H).json() == {"n": 1}
        r = client.post(f"/cockpit/{HOST}/swoop", json={}, headers=HX).json()
        assert r["ok"] and eng.focused()
        assert client.get("/api/map.json", headers=H).json() == {"n": 1}   # the last one, not a redraw
        client.portal.call(client.app.state.worker.handle_event,
                           {"id": "done1", "event": "swoop.complete", "category": "swoop", "payload": {"score": 1}})
        assert not eng.focused()
        assert client.get("/api/map.json", headers=H).json() == {"n": 2}
    finally:
        web.map_payload = orig


def test_cockpit_engine_status_hold_and_release(client):  # noqa: F811
    eng = client.app.state.worker.automations
    assert client.get("/cockpit-engine", headers=H).json()["state"] == "idle"
    r = client.post("/cockpit-engine/hold", json={"seconds": 300}, headers=HX).json()
    assert r["state"] == "held" and 295 <= r["held_s"] <= 300 and eng.focused()
    import time
    eng.tick_t0, eng.tick_last_s, eng.stage = time.monotonic() - 5, 20.0, "stock_pass"
    r = client.get("/cockpit-engine", headers=H).json()
    assert r["state"] == "busy" and r["stage"] == "stock_pass" and 14 <= r["left_s"] <= 15
    eng.tick_t0, eng.stage = None, None
    assert client.post("/cockpit-engine/hold", json={"seconds": 0}, headers=HX).json()["state"] == "idle"
    assert not eng.focused()
    assert client.post("/cockpit-engine/hold", json={"seconds": 99999}, headers=HX).json()["held_s"] <= 900


def test_event_rules_wait_while_a_swoop_run_is_on(client):  # noqa: F811
    """Live 2026-10-29 23:28: a site.depleted event ran the salvage rule mid-run and stalled the server for 56 s."""
    w = client.app.state.worker
    handled = []
    orig = w.automations.on_event

    async def spy(ev, late=False):
        await orig(ev, late=late)
        handled.append(ev["id"])
    w.automations.on_event = spy

    async def run():
        import asyncio
        w.automations.focus(60)
        await w.handle_event({"id": "dep1", "event": "site.depleted", "category": "site", "payload": {}})
        await asyncio.sleep(1.5)
        assert handled == []
        await w.handle_event({"id": "end1", "event": "swoop.complete", "category": "swoop", "payload": {}})
        await asyncio.wait_for(w._auto_task, 5)
    client.portal.call(run)
    assert handled == ["dep1", "end1"]


def test_map_answers_are_reused_while_fresh(client, monkeypatch):  # noqa: F811
    """Live 2026-11-18: open map tabs asked for the overlay every few seconds, and each build took 30-45 s."""
    import rsweb.web_map as web
    calls = []

    async def counting(request, part):
        calls.append(part)
        return {"n": len(calls)}
    monkeypatch.setattr(web, "map_payload", counting)
    monkeypatch.setattr(web, "map_fresh_for", lambda part, build_s: 30.0)   # conftest turns reuse off
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 1}
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 1}   # reused
    t, out, b = web._MAP_LAST["overlay??"]
    web._MAP_LAST["overlay??"] = (t - 60, out, b)   # older than its fresh time
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 2}


def test_old_map_answers_are_served_while_one_rebuild_runs_and_kept_across_restarts(client, monkeypatch):  # noqa: F811
    """Live 2026-11-20: after a deploy every map.json waited 30-45 s for a cold build; the wallpaper's first load ran
    past the proxy's 60 s and stayed blank."""
    import time
    import rsweb.web_map as web
    import rsweb.web_core as wc
    calls = []

    async def counting(request, part):
        calls.append(part)
        return {"n": len(calls)}
    monkeypatch.setattr(web, "map_payload", counting)
    monkeypatch.setattr(web, "map_fresh_for", lambda part, build_s: 30.0)
    monkeypatch.setattr(wc, "serve_stale", lambda age: age < 3600)
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 1}
    t, out, b = web._MAP_LAST["overlay??"]
    web._MAP_LAST["overlay??"] = (t - 60, out, b)
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 1}   # the old one, at once
    for _ in range(50):   # the rebuild runs in the background
        if web._MAP_LAST["overlay??"][1] != out:
            break
        time.sleep(0.02)
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 2}
    # a restart: the answer comes back from disk, no build needed
    web._MAP_LAST.clear()
    wc._DISK_TRIED.clear()
    assert client.get("/api/map.json?part=overlay", headers=H).json() == {"n": 2}
    assert len(calls) == 2
