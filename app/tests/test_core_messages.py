"""Core tests: BobNet, messages and notifications (split out of test_core.py by test name)."""
from corelib import *  # noqa: F401,F403


def test_worker_timers_notifications_and_digest(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        s = Settings(api_token="t", api_base="http://x/v1", db_path=str(tmp_path / "t.sqlite"))
        w = Worker(s, db, RSClient(s, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))), Hub())
        since = iso(datetime.now(timezone.utc) - timedelta(minutes=1))
        arrive = datetime.now(timezone.utc) + timedelta(minutes=5)
        await w.handle_event(_ev(1, "travel.departed", destination="SOL-4", origin="SOL-3", arrives_at=iso(arrive)))
        assert len(await db.fetchall("SELECT * FROM timers")) == 1
        await w.handle_event(_ev(1, "travel.departed"))  # duplicate id ignored
        assert (await db.fetchone("SELECT COUNT(*) n FROM events"))["n"] == 1
        await w.handle_event(_ev(2, "travel.arrived", destination="SOL-4"))
        assert await db.fetchall("SELECT * FROM timers") == []
        await w.handle_event(_ev(3, "print.completed", device_type="mining_drone", new_device_code="BEEF0001"))
        await w.handle_event(_ev(4, "mining.stopped", resource_type="structural", quantity_mined=42))
        await w.handle_event(_ev(5, "hub.warning", warning_type="maintenance_due", capacity=70))
        await w.handle_event(_ev(6, "experience.gained", amount=25, source="mining"))
        levels = sorted(r["level"] for r in await db.fetchall("SELECT level FROM notifications"))
        assert levels == ["warning"]   # print done: feed only since 1.381.0; hub warning
        # inventory snapshots for the delta
        await db.execute("INSERT INTO inventory_history VALUES(?,?,?)", ("2000-01-01T00:00:00+00:00", "structural", 100))
        await db.execute("INSERT INTO inventory_history VALUES(?,?,?)", (iso(datetime.now(timezone.utc)), "structural", 180))
        d = await notify.build_digest(db, since)
        await db.close()
        return d

    d = run(go())
    assert d["printed"] == {"mining_drone": 1}
    assert d["mined"] == {"structural": 42}
    assert d["xp"] == 25
    assert d["arrivals_total"] == 1
    assert d["inventory_delta"] == {"structural": 80}
    assert len(d["alerts"]) == 1
    assert "printed 1 device" in d["headline"]
    assert d["needs_you"] == []          # a hub warning is the automations' to handle: not on the card


def test_digest_card_keeps_only_what_needs_you(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        since = iso(datetime.now(timezone.utc) - timedelta(minutes=1))
        for lvl, title in [("error", "Impact warning at X-1"), ("error", "Impact warning at X-1"),
                           ("warning", "Job stopped"), ("info", "Print done")]:
            await db.execute("INSERT INTO notifications(event_id, level, title, body, link, created_at) VALUES(?,?,?,?,?,?)",
                             ("e", lvl, title, None, "/notifications", iso(datetime.now(timezone.utc))))
        d = await notify.build_digest(db, since)
        await db.close()
        return d

    d = run(go())
    assert [(a["text"], a["n"]) for a in d["needs_you"]] == [("Impact warning at X-1", 2)]
    assert d["headline"].startswith("1 thing(s) need you")


def test_bobnet_channels_list_and_subscribe(client):
    world = client.app.state.api.http._transport.app.state.world
    client.portal.call(client.app.state.worker.sync_devices)
    client.portal.call(client.app.state.worker.sync_account)
    page = client.get("/messages", headers=H).text
    assert "BobNet channels" in page and 'value="#trade" checked' in page
    r = client.post("/bobnet/channels/refresh", headers=HX)
    assert r.headers.get("HX-Refresh")
    page = client.get("/messages", headers=H).text
    assert 'value="#explorers"' in page and "Listed by relay BCN00001" in page
    # keep #general, drop #trade, add #explorers (ticked) and #ops (typed without the #)
    client.post("/bobnet/subscribe", data={"channel": ["#general", "#explorers"], "new": "ops"}, headers=HX)
    assert world.channels == ["#general", "#explorers", "#ops"]
    acct = client.portal.call(client.app.state.db.kv_get, "account")
    assert acct["bobnet_channels"] == ["#general", "#explorers", "#ops"]
    page = client.get("/messages", headers=H).text
    assert 'value="#trade" >' in page or 'value="#trade" ' in page and 'value="#trade" checked' not in page
    assert "<option>#explorers</option>" in page                       # the Send box offers subscribed channels
    r = client.post("/bobnet/history", data={"channel": "#explorers"}, headers=HX)
    assert "anyone near ZALDANAL?" in r.text and "hello" not in r.text
    assert "Older" in r.text and '&quot;cursor&quot;: 2' in r.text
    r = client.post("/bobnet/history", data={"cursor": "2"}, headers=HX)   # the page next_cursor points to
    assert "first light" in r.text and "Older" not in r.text


def test_notification_kinds_and_error_only_badge(client):
    from rsweb import notify
    from rsweb.db import now_iso
    assert notify.notification_for({"event": "site.depleted", "payload": {}}) is None          # expected: no notification
    assert notify.notification_for({"event": "teleport.failed", "payload": {}})["level"] == "error"
    assert notify.notification_for({"event": "hub.warning", "payload": {}})["level"] == "warning"
    assert notify.notification_for({"event": "system.object_detected", "payload": {}})["level"] == "warning"
    assert notify.notification_for({"event": "system.impact_warning", "payload": {}})["level"] == "error"
    assert notify.kind("done") == "info" and notify.kind("alert") == "warning"
    db = client.app.state.db
    # a terraform device switched off: an error only when nobody here asked for it (Joe's console switch-offs, 2026-11-16)
    off = {"id": "off-1", "event": "terraform.device_deactivated", "device_code": "TFA", "payload": {}}
    assert client.portal.call(notify.add_notification, db, off)["level"] == "error"
    client.portal.call(db.execute, "INSERT INTO actions(at, user, method, path, body, status) VALUES(?,?,?,?,?,?)",
                       (now_iso(), "you", "POST", "/devices/TFA", '{"command": "deactivate"}', 200))
    assert client.portal.call(notify.add_notification, db, dict(off, id="off-2")) is None
    client.portal.call(db.execute, "DELETE FROM notifications")
    eng = client.app.state.worker.automations
    client.portal.call(db.execute, "UPDATE notifications SET read=1")
    client.portal.call(eng.log, "loadouts", "x: waits for your Confirm", "error", True)
    client.portal.call(eng.log, "loadouts", "stopped: x — y failed: z", "alert", True)   # the engine plans again
    client.portal.call(eng.log, "fleets", "M: mission complete", "info", True)
    levels = [r["level"] for r in client.portal.call(db.fetchall, "SELECT level FROM notifications WHERE read=0 ORDER BY id")]
    assert levels == ["error", "warning", "info"]
    assert client.portal.call(notify.unread_errors, db) == 1
    page = client.get("/notifications", headers=H).text
    assert 'id="notif-toggles"' in page and "errors (1)" in page and "warnings (1)" in page
    assert 'data-n="1"' in client.get("/", headers=H).text                                    # badge: errors only


def test_bobnet_no_double_send_and_clear_on_success(client):
    client.portal.call(client.app.state.worker.sync_account)
    reps = client.portal.call(client.app.state.db.kv_get, "replicants") or {}
    code = next(iter(reps))
    r = client.post(f"/replicants/{code}/message", data={"channel": "#general", "text": "hello all"}, headers=HX)
    assert r.headers.get("X-Sent") == "1" and "Sent to #general" in r.text
    # the same text again (spacing / case aside) is refused; a different one goes
    r = client.post(f"/replicants/{code}/message", data={"channel": "#general", "text": "  Hello   all "}, headers=HX)
    assert "Already sent" in r.text and r.headers.get("X-Sent") is None
    assert client.post(f"/replicants/{code}/message", data={"channel": "#trade", "text": "hello all"}, headers=HX).headers.get("X-Sent") == "1"
    sent = client.portal.call(client.app.state.db.fetchall, "SELECT body FROM actions WHERE path=?", (f"/replicants/{code}/message",))
    assert len(sent) == 2
    page = client.get("/messages", headers=H).text
    assert "X-Sent" in page and "hx-disabled-elt" in page


def test_mentions_of_my_replicant_notify_and_come_first(client):
    from rsweb import notify
    assert notify.mentions("hey @Sk3y, trade?", ["Sk3y"]) and notify.mentions("SK3Y!", ["Sk3y"])
    assert notify.mentions("ping Sk3y-4", ["Sk3y"]) and notify.mentions("Sk3y-1 o7", ["Sk3y"])
    assert not notify.mentions("Sk3yNet is down", ["Sk3y"]) and not notify.mentions("hello", ["Sk3y"])
    db = client.app.state.db
    reps = client.portal.call(db.kv_get, "replicants") or {}
    if not reps:
        client.portal.call(client.app.state.worker.sync_account)
        reps = client.portal.call(db.kv_get, "replicants")
    code = next(iter(reps))
    reps[code]["name"] = "Sk3y"
    client.portal.call(db.kv_set, "replicants", reps)
    w = client.app.state.worker
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    client.portal.call(w.handle_event, {"id": "bn-1", "event": "bobnet.new", "created_at": now,
                                         "payload": {"channel": "#general", "replicant_name": "Sylphrena", "replicant_code": "X1",
                                                     "message": "anyone seen sk3y near LERNA?"}})
    client.portal.call(w.handle_event, {"id": "bn-2", "event": "bobnet.new", "created_at": now,
                                         "payload": {"channel": "#general", "replicant_name": "Sylphrena", "replicant_code": "X1",
                                                     "message": "o7"}})
    client.portal.call(w.handle_event, {"id": "bn-3", "event": "bobnet.new", "created_at": now,
                                         "payload": {"channel": "#general", "replicant_name": "Sk3y", "replicant_code": code,
                                                     "message": "Sk3y here"}})           # my own post: no notification
    rows = client.portal.call(db.fetchall, "SELECT level, title FROM notifications WHERE title LIKE 'Mentioned%'")
    assert len(rows) == 1 and rows[0]["level"] == "mention" and "anyone seen sk3y" in rows[0]["title"]
    from rsweb import notify as _n
    assert client.portal.call(_n.unread_errors, db) >= 1                     # mentions count in the badge
    page = client.get("/messages", headers=H).text
    assert "Mentioning you" in page and 'data-mention="1"' in page and 'id="bn-mentions"' in page
    # acknowledged, it drops off the card (the feed keeps its highlight)
    client.post("/messages/mentions/ack", data={"event_id": "bn-1"}, headers=HX)
    page = client.get("/messages", headers=H).text
    assert "Mentioning you" not in page and 'data-mention="1"' in page


def test_ami_digest_scans_are_stored_and_naive_times_use_the_account_zone(client):
    """Docs: adopted devices report through their controller's digest — its scans become scan.completed rows; a naive
    impact_eta is in the account's time zone."""
    from rsweb import shapes
    db = client.app.state.db
    client.portal.call(client.app.state.worker.handle_event, {
        "id": "dg-1", "event": "ami.survey.digest", "device_code": "SC", "location": "NUNKA-3", "created_at": "2026-10-13T12:00:00+00:00",
        "payload": {"directive": "survey_system", "devices": [{"device_code": "S1", "events": 2, "last_event": "scan.completed"}],
                    "report": {"scans": [{"device_code": "S1", "scan_target": "NUNKA-3", "scan_type": "planet", "report": {}}]}}})
    row = client.portal.call(db.fetchone, "SELECT device_code, location FROM events WHERE id='dg-1#scan0'")
    assert row == {"device_code": "S1", "location": "NUNKA-3"}
    assert "NUNKA-3" in client.portal.call(db.kv_get, "surveyed")
    old = shapes.ACCOUNT_TZ[0]
    try:
        shapes.ACCOUNT_TZ[0] = "Europe/London"
        assert shapes.game_time("2026-08-26T09:30:00").isoformat() == "2026-08-26T09:30:00+01:00"
        assert shapes.game_time("2026-08-26T09:30:00Z").utcoffset().total_seconds() == 0
    finally:
        shapes.ACCOUNT_TZ[0] = old


def test_digest_replays_only_devices_a_job_waits_on(client, monkeypatch):
    """Joe 2026-11-25: each digest device's replay read every job under the engine lock; now only devices a job still
    waits on (or events with other uses) are replayed."""
    eng = client.app.state.worker.automations
    seen = []
    real = eng.on_event

    async def spy(ev, late=False):
        if "#" in str(ev.get("id")):
            seen.append(ev["device_code"])   # a replay: counted, not run (the fake job below isn't stored)
            return None
        return await real(ev, late=late)
    monkeypatch.setattr(eng, "on_event", spy)

    async def jobs():
        return [{"status": "waiting", "device": None, "idx": 0,
                 "steps": [{"status": "waiting", "wait": ["travel.arrived"], "wait_device": "W1"}]}]
    monkeypatch.setattr(eng, "jobs", jobs)
    client.portal.call(client.app.state.worker.handle_event, {
        "id": "dg-9", "event": "ami.mining.digest", "device_code": "MC", "location": "SOL-BELT-1",
        "created_at": "2026-11-25T12:00:00+00:00",
        "payload": {"devices": [{"device_code": "W1", "events": 1, "last_event": "travel.arrived"},
                                {"device_code": "M2", "events": 3, "last_event": "mining.started"},
                                {"device_code": "S3", "events": 1, "last_event": "scan.completed"}]}})
    assert seen == ["W1", "S3"]


def test_messages_page_auto_read_checkboxes(client):
    """Owner 2026-10-30: checkboxes on the Messages page mark salvage discoveries and civilizations' requests for help
    read as they arrive (salvage on by default, as before)."""
    from rsweb.ingest import auto_read, civ_help_message, AUTO_READ_DEFAULT
    civ = {"id": 3, "title": "Broadcast intercepted: the Veyrani need food", "body": "Famine grips AEMEROTH-2."}
    sal = {"id": 4, "title": "Salvage discovered: derelict hauler"}
    assert civ_help_message(civ) and not civ_help_message({"title": "The Veyrani request your assistance"})
    assert not civ_help_message({"title": "Print completed: mining drone"}) and not civ_help_message(sal)
    assert auto_read(sal, AUTO_READ_DEFAULT) and not auto_read(civ, AUTO_READ_DEFAULT)
    assert auto_read(civ, {"salvage": False, "civ": True}) and not auto_read(sal, {"salvage": False, "civ": True})
    page = client.get("/messages", headers=H).text
    assert 'name="salvage" value="1" checked' in page and 'name="civ" value="1">' in page
    client.post("/messages/auto-read", data={"civ": "1"}, headers=HX)
    assert client.portal.call(client.app.state.db.kv_get, "message_auto_read") == {"salvage": False, "civ": True, "all": False}
    assert 'name="civ" value="1" checked' in client.get("/messages", headers=H).text


def test_bobnet_feed_shows_where_the_poster_is(client):
    w = client.app.state.worker
    client.portal.call(w.handle_event, _ev(9901, "bobnet.new", replicant_name="Dash", replicant_code="D1",
                                           current_star="ROSALIATE", channel="#general", message="Shop open"))
    page = client.get("/messages", headers=H).text
    assert '@ <a href="/systems/ROSALIATE">ROSALIATE</a></span>: Shop open' in page


def test_bobnet_feed_pages_back(client, monkeypatch):
    from rsweb import web_activity as web   # where the Messages routes read the page size
    monkeypatch.setattr(web, "BOBNET_PAGE", 2)
    w = client.app.state.worker
    for i in range(5):
        client.portal.call(w.handle_event, _ev(9910 + i, "bobnet.new", replicant_name="Dash", replicant_code="D1",
                                               channel="#general", message=f"note-{i}"))
    page = client.get("/messages", headers=H).text
    assert "note-4" in page and "note-3" in page and "note-2" not in page and "/bobnet/older?before=" in page
    seq = page.split("/bobnet/older?before=")[1].split('"')[0]
    r = client.get(f"/bobnet/older?before={seq}", headers=HX).text
    assert "note-2" in r and "note-1" in r and "note-3" not in r and "/bobnet/older?before=" in r
    r = client.get("/bobnet/older?before=" + r.split("/bobnet/older?before=")[1].split('"')[0], headers=HX).text
    assert "note-0" in r and "Older" not in r
    r = client.get("/bobnet/older?q=NOTE-1", headers=HX).text                  # search: any case, every saved message
    assert "note-1" in r and "note-0" not in r and "Older" not in r
    assert "Nothing matches." in client.get("/bobnet/older?q=50%25", headers=HX).text   # % is literal
    r = client.get("/bobnet/older?q=dash", headers=HX).text                     # the poster's name too, paged
    assert "note-4" in r and "note-2" not in r and "q=dash" in r


def test_asteroid_impacts_are_warnings_and_unread_messages_stand_out(client):
    from rsweb import notify
    for e in ("system.object_impacted",):
        assert notify.notification_for({"event": e, "payload": {}}) is None   # 1.520.0: feed and Defence page only
    assert notify.notification_for({"event": "system.impact_warning", "payload": {}})["level"] == "error"
    db = client.app.state.db
    client.portal.call(client.app.state.worker.sync_messages)
    client.portal.call(db.kv_set, "messages", [
        {"id": 1, "title": "Salvage discovered: old", "body": "a", "read": True},
        {"id": 2, "title": "Fresh news", "body": "b", "read": False}])
    client.app.state.worker.sync_messages = lambda: asyncio.sleep(0)
    page = client.get("/messages", headers=H).text
    assert "1 unread" in page and 'id="msg-unread"' in page
    assert page.index("Fresh news") < page.index(">Read<") < page.index("Salvage discovered: old")


def test_older_unread_messages_behind_the_badge_are_listed(client):
    """The badge counts every unread message; ones older than the latest page are fetched with unread_only."""
    client.app.state.api.http._transport.app.state.world.older_unread = [
        {"id": 90, "title": "Old unread news", "body": "x", "created_at": "2026-10-01T00:00:00Z", "is_read": False}]
    client.portal.call(client.app.state.worker.sync_messages)
    msgs = client.portal.call(client.app.state.db.kv_get, "messages")
    assert [m["id"] for m in msgs] == [1, 90]
    client.app.state.worker.sync_messages = lambda: asyncio.sleep(0)
    page = client.get("/messages", headers=H).text
    assert "Old unread news" in page and "2 unread" in page


def test_bobnet_novel_messages_first_and_repeats_grayed(client):
    from rsweb.web import bobnet_key
    assert bobnet_key("NOSOXA is in the rear-view mirror") == bobnet_key("ALGENIBUS-OORT is in the rear-view mirror!")
    assert bobnet_key("3 drones at SOL") == bobnet_key("12 drones at TWAFFY") != bobnet_key("hello there")
    a = "The atmosphere readings at ALKALAROPS-3 are within human tolerance. The colonists from SPACE-STATION-001 can begin"
    b = "The atmosphere readings at ALPHERAG-3 are within human tolerance. The colonists from SPACE-STATION-007 can begin"
    assert bobnet_key(a) != bobnet_key(b) and bobnet_key(a) == bobnet_key(a + "!")
    assert bobnet_key("Parked at KELMORNEA-4-L4") == bobnet_key("Parked at SOL-3-L5")
    w = client.app.state.worker
    for i, msg in enumerate(["NOSOXA is in the rear-view mirror", "fresh line one", "SOL is in the rear-view mirror"]):
        client.portal.call(w.handle_event, _ev(9950 + i, "bobnet.new", replicant_name="Bill", replicant_code="B1",
                                               channel="#general", message=msg))
    page = client.get("/messages", headers=H).text
    feed = page.split('id="bn-feed"')[1]
    hl, stream = feed.split("All messages", 1)
    # highlights: novel lines only, newest first, each linking to its original, which stays in the time-ordered stream
    assert "fresh line one" in hl and "SOL is in the rear-view" not in hl
    assert hl.index("fresh line one") < hl.index("NOSOXA is in the rear-view")
    seq = hl.split("fresh line one")[1].split('href="#bn-')[1].split('"')[0]
    assert f'id="bn-{seq}"' in stream and "fresh line one" in stream.split(f'id="bn-{seq}"')[1].split("</li>")[0]
    assert stream.index("SOL is in the rear-view") < stream.index("fresh line one") < stream.index("NOSOXA is in")
    assert 'id="bn-repeats"' in page and stream.count('class="bn-repeat"') == 1
    older = client.get("/bobnet/older?before=99999", headers=H).text   # an older page is stream rows only
    assert "Highlights" not in older and "fresh line one" in older
def test_automation_notifications_link_to_the_fixing_page(tmp_path):
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        s = Settings(api_token="t", api_base="http://x/v1", db_path=str(tmp_path / "t.sqlite"))
        w = Worker(s, db, RSClient(s, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))), Hub())
        a = w.automations

        async def fleets():
            return [{"id": "f1", "name": "Miner 5"}]
        a.fleets = fleets
        await a.log("fleets", "Miner 5: no room aboard", "error", notify=True)
        await a.log("fleets", "away from their fleet for an hour or more: X", "alert", notify=True)
        await a.log("evacuate", "evacuation failed: boom", "error", notify=True)
        await a.log("wards", "relay rollout paused: the last 3 systems", "error", notify=True)
        await a.log("logistics", "canceled: trip", notify=True)
        await a.log("chain", "stopped: Do it — failed", "error", notify=True, job={"id": "j7", "rule": "chain"})
        await a.log("logistics", "trip — far; waits for your Confirm", "error", notify=True, job={"id": "j8", "rule": "logistics"})
        await a.log("whatever", "something", "error", notify=True)
        links = [r["link"] for r in await db.fetchall("SELECT link FROM notifications ORDER BY id")]
        assert links == ["/fleets/details?fleet=f1", "/fleets", "/defence", "/map/relays", "/fleets/logistics",
                         "/automations#job-j7", "/fleets/logistics", "/automations"]
        await db.close()
    asyncio.run(go())


def test_a_switch_off_answered_before_its_action_row_raises_no_error(client):
    """Live 2026-11-20: BA8DF4F3 switched off on the Terraforming console raised a 'needs you' error, because the game's
    terraform.device_deactivated arrived before the actions row was written."""
    from rsweb import notify
    db = client.app.state.db
    ev = {"id": "x1", "event": "terraform.device_deactivated", "device_code": "RACE0001", "payload": {}}
    notify.note_command("/devices/RACE0001", {"command": "deactivate"})
    assert client.portal.call(notify.add_notification, db, ev) is None
    notify.SENT_OFF.pop("RACE0001", None)
    assert client.portal.call(notify.add_notification, db, {**ev, "id": "x2"})["level"] == "error"


def test_dashboard_loads_the_digest_card_on_its_own(client):
    """The digest decodes every event since the last visit (a night away: tens of thousands), so the Dashboard only
    places the card and /partials/digest builds it (timeout 2026-11-24); a repeat ask within DIGEST_SECONDS is cached."""
    page = client.get("/", headers=H).text
    assert 'hx-get="/partials/digest?since=' in page and "While you were away" in page
    since = page.split('hx-get="/partials/digest?since=')[1].split('"')[0]
    r = client.get(f"/partials/digest?since={since}", headers=H)
    assert r.status_code == 200 and "since" in r.text
    assert len(notify._digests) >= 1


def test_impact_warning_names_the_struck_body_not_the_envelope_location(monkeypatch):
    # live 2026-12-03: envelope FALQUORYX-1-L4, strike on KELMONENT-1, the warned device was at KELMONENT-OBJ-34
    from rsweb import notify
    monkeypatch.setenv("TZ", "America/New_York")
    t = notify.describe({"event": "system.impact_warning", "location": "FALQUORYX-1-L4",
                         "payload": {"destination": "KELMONENT-1", "device_codes": ["0C48D7E7"],
                                     "impact_eta": "2026-12-03T19:33:57.036897Z"}})
    assert "FALQUORYX" not in t and "hits KELMONENT-1 at Dec 3, 2:33 PM EST" in t and "0C48D7E7 is at risk" in t
    t = notify.describe({"event": "system.impact_warning", "location": "X-1-L4",
                         "payload": {"destination": "X-1", "device_codes": ["A", "B"], "impact_eta": "bad"}})
    assert "at bad — 2 of your devices are at risk" in t


def test_game_messages_search_covers_saved_and_backfilled(client, monkeypatch):
    """Every game message read is saved; older ones are read back (cursor = last id, oldest first): the ids just before
    the first live-saved one first (today's), then the whole list from the start, and the search finds them."""
    from rsweb import ingest
    monkeypatch.setattr(ingest, "MESSAGE_BACKFILL_PAGES", 2)
    monkeypatch.setattr(ingest, "RECENT_FILL_IDS", 100)
    world = client.app.state.api.http._transport.app.state.world
    world.message_history = [{"id": 1000 + i, "message_type": "story", "title": f"Log {i}",
                              "body": {7: "Bill moved his shop to NOSOXA", 200: "Riker opened today"}.get(i, f"routine note {i}"),
                              "created_at": f"2026-09-{1 + i % 28:02d}T00:00:00Z", "is_read": True} for i in range(250)]
    world.latest_messages = world.message_history[-10:]          # the live sync sees only ids 1240..1249
    w = client.app.state.worker
    db = client.app.state.db
    count = lambda: client.portal.call(db.fetchone, "SELECT count(*) AS n FROM game_messages")["n"]
    w.sync_messages = lambda: asyncio.sleep(0)
    client.portal.call(w.backfill_messages)      # nothing saved live yet: waits
    assert count() == 0
    del w.sync_messages
    client.portal.call(w.poll_messages)          # live 10; recent pass 1141..1240 (1 page); oldest pass 1000..1099
    st = client.portal.call(db.kv_get, "messages_backfill")
    assert st["recent"]["done"] and st["recent"]["from"] == 1140 and st["cursor"] == 1099 and not st.get("done")
    assert count() == 209   # 1000..1099 and 1141..1249
    w.sync_messages = lambda: asyncio.sleep(0)
    assert "Riker opened today" in client.get("/messages/search", params={"q": "riker"}, headers=H).text
    client.portal.call(w.poll_messages)          # 1100..1199 reaches the recent pass's start: done
    st = client.portal.call(db.kv_get, "messages_backfill")
    assert st["done"] and count() == 250
    client.portal.call(w.poll_messages)          # done: no more reads
    r = client.get("/messages/search", params={"q": "nosoxa BILL"}, headers=H).text
    assert "Bill moved his shop to NOSOXA" in r and "1 match " in r and "250 saved" in r and "still being" not in r
    assert "No match" in client.get("/messages/search", params={"q": "50%_off"}, headers=H).text
    assert client.get("/messages/search", params={"q": "  "}, headers=H).text == ""
    assert 'hx-get="/messages/search"' in client.get("/messages", headers=H).text


def test_impact_warning_for_your_own_launch_is_a_warning(tmp_path):
    """Joe 2026-12-29: KELMONENT-OBJ-134 (Chaser_2's launch) warned F9313647 as an error; your own rocks hit as planned."""
    async def go():
        db = DB(str(tmp_path / "t.sqlite"))
        await db.open()
        eta = "2026-12-28T20:17:43Z"
        ev = {"id": 1, "event": "system.impact_warning", "location": "SOLARES-4-L4",
              "payload": {"destination": "KELMONENT-1", "device_codes": ["F9313647"], "impact_eta": eta}}
        assert (await notify.add_notification(db, ev))["level"] == "error"   # nothing known: still an error
        await db.kv_set("objects", {"KELMONENT-OBJ-134": {"designation": "KELMONENT-OBJ-134", "status": "active",
                                                          "impact_target": "KELMONENT-1", "impact_eta": eta,
                                                          "launched_by_you": True}})
        n = await notify.add_notification(db, dict(ev, id=2))
        assert n["level"] == "warning" and "your own launch, KELMONENT-OBJ-134" in n["title"]
        await db.kv_set("objects", {"KELMONENT-OBJ-134": {"designation": "KELMONENT-OBJ-134", "status": "active",
                                                          "impact_target": "KELMONENT-1", "impact_eta": eta}})
        assert (await notify.add_notification(db, dict(ev, id=3)))["level"] == "error"   # someone else's rock
        await db.kv_set("objects", {})
        await db.kv_set("launched_rocks", {"KELMONENT-OBJ-134": {"destination": "KELMONENT-1",
                                                                 "impact_eta": "2026-12-28T19:42:15Z"}})
        assert (await notify.add_notification(db, dict(ev, id=4)))["level"] == "warning"   # launch ETA drifted 35 min
        await db.close()
    asyncio.run(go())
