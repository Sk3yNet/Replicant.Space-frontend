from datetime import datetime, timedelta, timezone

from rsweb import ingest
from tests.test_ops import H, HX, client  # noqa: F401  (client is a fixture)


def test_routine_notices_mark_themselves_read_after_the_set_hours(client):
    db = client.app.state.db
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat(timespec="seconds")
    new = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for lvl, at in (("info", old), ("done", old), ("warning", old), ("error", old), ("mention", old), ("info", new)):
        client.portal.call(db.execute, "INSERT INTO notifications(event_id, level, title, body, link, created_at) "
                                       "VALUES(?,?,?,?,?,?)", (None, lvl, f"t-{lvl}-{at}", None, None, at))
    assert client.portal.call(ingest.auto_read_notices, db) == 2
    left = {r["level"] for r in client.portal.call(db.fetchall, "SELECT level FROM notifications WHERE read=0")}
    assert {"warning", "error", "mention", "info"} <= left
    r = client.post("/notifications/auto-read", data={"hours": "0"}, headers=HX)
    assert "Saved" in r.text and client.portal.call(ingest.notif_read_hours, db) == 0
    assert client.portal.call(ingest.auto_read_notices, db) == 0
    assert "Mark routine" in client.get("/notifications", headers=H).text


def test_everything_else_marks_game_messages_read_unless_they_name_you():
    cfg = {"salvage": True, "civ": False, "all": True, "_names": ["Sk3y"]}
    assert ingest.auto_read({"title": "Trade completed", "body": "Your listing sold"}, cfg)
    assert not ingest.auto_read({"title": "BobNet", "body": "hello @Sk3y-4"}, cfg)
    assert not ingest.auto_read({"title": "Trade completed"}, {**cfg, "all": False})
