"""2026-12-27 health check fixes: v4.3.0 audit ids as strings, rock resources the game called gone, half-rig launch gate."""
from datetime import datetime, timedelta, timezone

from rsweb import rockmining as rm
from rsweb import traffic as tr
from test_rockmining import CFG, rig, rock


def test_audit_ids_as_strings_match_the_stored_integers():
    """Game v4.3.0: audit ids became strings; the log kept before holds integers. Nothing comes back as new."""
    b = {"device_code": "BCN", "location": "A-3"}
    old = {"seen": {"BCN": 12}, "entries": [{"id": 11, "beacon": "BCN", "logged_at": "2026-12-26T10:00:00Z"},
                                             {"id": 12, "beacon": "BCN", "logged_at": "2026-12-26T11:00:00Z"}]}
    rows = [{"id": "11", "logged_at": "2026-12-26T10:00:00Z"}, {"id": "12", "logged_at": "2026-12-26T11:00:00Z"}]
    assert tr.merge(old, b, rows) == []
    assert len(old["entries"]) == 2
    new = tr.merge(old, b, rows + [{"id": "a1b2", "logged_at": "2026-12-27T11:00:00Z"}])   # not even a number
    assert [e["id"] for e in new] == ["a1b2"]
    assert tr.merge(old, b, [{"id": "a1b2", "logged_at": "2026-12-27T11:00:00Z"}]) == []


def test_a_resource_the_game_called_gone_is_not_asked_again():
    """Live 2026-12-27: Chaser_4's rigs asked for rares at XANDUNYR-OBJ-124 every pass, refused each time."""
    o = rock()
    o["resource_sites"][0]["resources_remaining_pct"] = {"rares": 50, "carbon": 80}
    p = rm.plan({"A-OBJ-1": o}, [rig("R1", "A-OBJ-1")], CFG, set(), {})
    assert p["start"][0]["resource"] == "rares"
    now = datetime.now(timezone.utc)
    dry = rm.dry_marks({"A-OBJ-1": {"rares": now.isoformat()}, "B-OBJ-2": {"rares": (now - timedelta(hours=7)).isoformat()}})
    assert dry == {"A-OBJ-1": {"rares": now.isoformat()}}   # old marks dropped
    p = rm.plan({"A-OBJ-1": o}, [rig("R1", "A-OBJ-1")], CFG, set(), {}, dry=dry)
    assert p["start"][0]["resource"] == "carbon"


def test_rock_commands_remember_no_site_refusals(client):  # noqa: F811
    from test_ops import eng
    e = eng(client)

    async def refuse(method, path, body, desc=""):
        return False, None, "No rares remaining at any active site"
    e.send = refuse
    p = {"start": [{"code": "R1", "rock": "A-OBJ-1", "resource": "rares"}], "retarget": [], "stop": []}
    out = client.portal.call(e.rock_commands, p, {}, {})
    assert "failed" in out[0]
    assert "rares" in client.portal.call(e.rock_dry)["A-OBJ-1"]


from test_ops import client  # noqa: E402,F401  (fixture)
