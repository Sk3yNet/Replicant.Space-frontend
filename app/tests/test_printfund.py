"""Queued prints the stock can't pay for (owner 2026-12-30): the walk, the banner, the Dashboard card, order notes."""
from corelib import *  # noqa: F401,F403

from rsweb import printfund as pf

BPS = [{"device_type": "emitter", "resources": {"conductive": 1000}},
       {"device_type": "sensor_array", "resources": {"conductive": 100, "carbon": 10}}]


def _af(code, queue, status="idle", printing=None):
    d = {"device_code": code, "device_type": "autofactory", "location": "NIO-3-L4", "status": status, "print_queue": queue}
    if printing:
        d["printing"] = printing
    return d


def test_walk_pays_in_queue_order_and_counts_kinds():
    devs = [_af("A1", [{"device_type": "sensor_array", "quantity": 3, "tags": ["contract:abc"]},
                       {"device_type": "emitter", "quantity": 2, "tags": ["contract:mega:eilaiwo"], "virtual": True, "rank": 3.5},
                       {"device_type": "mystery_box", "virtual": True, "rank": 0}],
                status="printing (sensor_array)")]
    items = pf.items_of(devs)
    # the running sensor array is paid: 2 left; the hand print (rank 0) of an unknown blueprint goes ahead of the emitters
    assert [(x["type"], x["n"]) for x in items] == [("sensor_array", 2), ("mystery_box", 1), ("emitter", 2)]
    s = pf.walk(items, BPS, {"conductive": 1500, "carbon": 100})
    # sensors take 200, one emitter fits in the 1,300 left, the second can't; the mystery box has no blueprint
    assert s["queued"] == 5 and s["short_prints"] == 2
    assert s["by_kind"] == {"other": 1, "mega": 1} and s["no_blueprint"] == {"mystery_box": 1}
    assert s["short"] == {"conductive": 700}


def test_waiting_print_counts_and_nothing_short_when_paid():
    devs = [_af("A1", [{"device_type": "emitter"}], status="waiting_for_resources")]
    assert pf.walk(pf.items_of(devs), BPS, {"conductive": 5000})["short_prints"] == 0
    assert pf.walk(pf.items_of(devs), BPS, {"conductive": 10})["short_prints"] == 1


def test_banner_card_and_order_note(client):
    db = client.app.state.db
    p = client.portal
    p.call(db.kv_set, "blueprints", BPS)
    p.call(db.kv_set, "inventory_totals", {"conductive": 1500.0, "carbon": 50.0})
    devs = p.call(db.kv_get, "devices", []) or []
    devs = [d for d in devs if d.get("device_code") != "ZZ000001"] + [
        _af("ZZ000001", [{"device_type": "emitter", "quantity": 3, "tags": ["contract:mega:eilaiwo"], "virtual": True, "rank": 3.5}])]
    p.call(db.kv_set, "devices", devs)
    page = client.get("/blueprints", headers=H).text
    assert "2 queued prints can't finish" in page and "for megastructures (expected)" in page and "short 1,500 conductive" in page
    card = client.get("/partials/unfunded", headers=HX).text
    assert "2 of" in card and "emitter" in card
    # a hand print that the stock pays for still pushes the queued ones further out
    note = p.call(pf.order_note, db, {"command": "enqueue_print", "device_type": "emitter", "quantity": 1})
    assert note and "ahead of 1 queued print" in note
    note = p.call(pf.order_note, db, {"command": "enqueue_print", "device_type": "emitter", "quantity": 2})
    assert note and note.startswith("1 of the 2 prints can't finish") and "short 500 conductive" in note
    # hidden until the number grows
    client.post("/prints/unfunded/hide", headers=HX)
    assert "can't finish</b>" not in client.get("/blueprints", headers=H).text
    p.call(db.kv_set, "inventory_totals", {"conductive": 100.0})
    assert "3 queued prints can't finish" in client.get("/blueprints", headers=H).text


def test_hand_print_answer_says_it_cannot_finish(client):
    db = client.app.state.db
    p = client.portal
    p.call(db.kv_set, "inventory_totals", {})
    r = client.post("/devices/AF00BEEF/print-queue", data={"action": "add", "device_type": "survey_drone", "quantity": "1"}, headers=HX)
    assert "result ok" in r.text and "can&#39;t finish with what&#39;s in stock" in r.text
