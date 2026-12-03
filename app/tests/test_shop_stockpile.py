"""The stockpile kept at Riker's shop (shopstock.py): targets, the logistics row and the Shop page card."""
from rsweb import logistics as lg, shopstock as ss

from test_hub_upkeep import _plan
from test_logistics import SURGE, dev
from test_ops import H, HX, client  # noqa: F401  (fixture)

RIKER = {"043CA0A9": {"owner_name": "Riker", "location": "A-3-1", "read_at": "2026-12-03T22:02:49+00:00", "trades": [
    {"trade_code": "TRD-1", "current_stock": 8, "criteria": {"resources": {"structural": 100, "volatiles": 100}},
     "rewards": {"devices": {"belt_surveyor": 1}}},
    {"trade_code": "TRD-2", "current_stock": 2, "criteria": {"resources": {"silicates": 400}},
     "rewards": {"devices": {"atmo_processor": 1}}}]},
    "BILL0001": {"owner_name": "Bill", "location": "B-1", "trades": [
        {"trade_code": "TRD-9", "current_stock": 5, "criteria": {"resources": {"rares": 900}}}]}}


def test_targets_are_the_floor_or_todays_listings_whichever_is_more():
    cfg = ss.settings({"floor": {"structural": 200, "carbon": 50}, "units": 3})
    t = ss.targets(cfg, {"043CA0A9": RIKER["043CA0A9"]})
    # structural 3 × 100 > 200; silicates only 2 in stock × 400; carbon from the floor; Bill's shop not counted
    assert t == {"carbon": 50, "silicates": 800, "structural": 300, "volatiles": 300}
    rows = ss.rows(cfg, RIKER)
    assert rows[0]["location"] == "A-3-1" and rows[0]["target"] == t
    assert ss.rows(ss.settings({"on": False}), RIKER) == []
    assert ss.rows(ss.settings({}), {})[0]["location"] == "SOL-3-1"   # his listing never read: the known spot


def test_logistics_keeps_the_shop_pile_topped_up_and_reserved():
    devs = [dev("F1", "cargo_freighter", "A-1", cargo_capacity=5000, **SURGE), dev("HV", "heaven_vessel", "A-1", **SURGE)]
    cfg = ss.settings({"floor": {}, "units": 3})
    inv = {"A-1": {"structural": 900, "volatiles": 900, "silicates": 900}, "A-3-1": {"structural": 100}}
    p = _plan(devs, inv, ss.rows(cfg, RIKER))
    r = next(r for r in p["requests"] if r["id"] == "upkeep:riker-stock")
    assert r["need"] == {"structural": 200, "volatiles": 300, "silicates": 800}
    assert not [x for x in p["requests"] if x.get("from") == "A-3-1"]   # never returned
    full = {"A-1": {"carbon": 10}, "A-3-1": {"structural": 300, "volatiles": 300, "silicates": 800}}
    p = _plan(devs, full, ss.rows(cfg, RIKER))
    assert not [x for x in p["requests"] if x["id"].startswith("upkeep:") or x.get("from") == "A-3-1"]


def test_shop_page_card_saves_floors(client):  # noqa: F811
    assert "Stockpile at Riker" in client.get("/shop", headers=H).text
    r = client.post("/shop/stockpile", headers=HX, data={"on": "1", "units": "2", "floor_structural": "750",
                                                         "floor_rares": "0"})
    assert "750 structural" in r.text
    html = client.get("/shop", headers=H).text
    assert 'name="floor_structural" type="number" min="0" step="1" value="750"' in html
    assert 'name="floor_carbon" type="number" min="0" step="1" value="0"' in html
    client.post("/shop/stockpile", headers=HX, data={"units": "2"})
    assert "Stockpile at Riker" in client.get("/shop", headers=H).text and "· off" in client.get("/shop", headers=H).text
