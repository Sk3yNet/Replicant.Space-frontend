"""Fleets > megastructures > contracts, in print order and in what a pile pays for (Joe 2026-12-31)."""
from rsweb import vqueue as vqm
from rsweb.vqueue import VirtualQueue
from test_components import BPS
from test_ops import client  # noqa: F401  (fixture)
from test_vqueue import feed, setup

B = {b["device_type"]: b for b in BPS}


def test_classes_rank_fleets_then_megastructures_then_contracts():
    fleet = vqm.priority({"tags": ["fleet:m1"]})
    mega = vqm.priority({"tags": ["contract:mega:eilaiwo-obj-1"]})
    deal = vqm.priority({"tags": ["contract:x-1"]})
    assert fleet < mega < deal < vqm.priority({"tags": ["stock"]})
    assert vqm.label(mega) == "megastructure" and vqm.label(deal) == "contract"
    # components stay just ahead of their own print, behind the class above it
    for parent in (fleet, mega, deal):
        c = vqm.priority({"tags": ["contract:x-1" if parent == deal else "fleet:m1", "component", f"prio:{vqm.component_rank(parent):g}"]})
        assert c < parent
    assert vqm.component_rank(mega) > fleet and vqm.component_rank(deal) > mega
    # a contract component tagged before 2.13.0 (prio:3.25) takes the new contract component place
    assert vqm.priority({"tags": ["contract:x-1", "component", "prio:3.25"]}) == vqm.component_rank(deal)
    assert vqm.priority({"tags": ["contract:mega:a", "component", "prio:3.25"]}) == vqm.component_rank(mega)
    assert vqm.priority({"tags": ["contract:x-1", "component", "prio:-0.25"]}) == -0.25   # a hand print's stays


def _it(key, t, n, rank, real=False, pos=0):
    return {"key": key, "type": t, "n": n, "rank": rank, "real": real, "pos": pos}


def test_a_pile_pays_in_priority_order():
    pile = {"carbon": 6, "volatiles": 2}
    # the fleet's two bays need 10 carbon: the pile is theirs, so the contract's bay can't start ahead of them
    assert vqm.holds([_it("c", "hydroponic_bay", 1, 3.6, real=True), _it("f", "hydroponic_bay", 2, 3)], pile, B) == {"c"}
    # the megastructure's bay is held for the fleet's too, and the contract's for both
    assert vqm.holds([_it("c", "hydroponic_bay", 1, 3.6), _it("m", "hydroponic_bay", 1, 3.3),
                      _it("f", "hydroponic_bay", 2, 3)], pile, B) == {"c", "m"}
    # enough for the fleet's: the rest goes on as before
    assert vqm.holds([_it("c", "hydroponic_bay", 1, 3.6), _it("f", "hydroponic_bay", 1, 3)], pile, B) == set()
    # a print short only of what nothing better needs isn't held (structural: the farm)
    assert vqm.holds([_it("c", "orbital_farm", 1, 3.6), _it("f", "hydroponic_bay", 2, 3)], pile, B) == set()
    # a contract's farm the pile pays for goes on while the fleet's bays wait for carbon
    assert vqm.holds([_it("c", "orbital_farm", 1, 3.6), _it("f", "hydroponic_bay", 2, 3)], {**pile, "structural": 7}, B) == set()
    # prints of one class don't hold each other; hand prints are never held
    assert vqm.holds([_it("a", "hydroponic_bay", 2, 3), _it("b", "hydroponic_bay", 2, 3, pos=1)], pile, B) == set()
    assert vqm.holds([_it("h", "hydroponic_bay", 1, 0), _it("h2", "hydroponic_bay", 2, 0)], pile, B) == set()


def test_plan_sends_held_game_prints_back():
    real = [{"device_type": "hydroponic_bay", "tags": ["contract:x-1"]}, {"device_type": "hydroponic_bay", "tags": ["fleet:m1"]}]
    k, back, send = vqm.plan(real, [], keep=2, hold={0})
    assert k == 0 and back == [real[0]] and send == [("real", real[1])]


def test_the_feeder_holds_a_contract_print_for_a_fleet_print_at_the_spot(client):  # noqa: F811
    db, e, world = setup(client)
    af = next(d for d in world.devices if d["device_code"] == "AF00BEEF")
    af.update(status="waiting_for_resources")
    item = lambda tags, q=1: {"device_type": "hydroponic_bay", "quantity": q, "notify": {"device": None}, "tags": tags}  # noqa: E731
    world.queues["AF00BEEF"] = [item(["contract:x-1"]), item(["fleet:m1"], 2)]
    client.portal.call(db.kv_set, "inventory", [{"location": af["location"], "items": {"carbon": 6, "volatiles": 2}}])
    feed(client)
    q = [x["tags"] for x in world.queues["AF00BEEF"]]
    assert ["contract:x-1"] not in q and ["fleet:m1"] in q, q
    kept = client.portal.call(VirtualQueue(db).orders, "AF00BEEF")
    assert [(o["body"]["tags"], o["prio"]) for o in kept] == [(["contract:x-1"], vqm.CONTRACT_RANK)]
    # once the pile covers the fleet's prints, the contract's goes back into the game's queue
    client.portal.call(db.kv_set, "inventory", [{"location": af["location"], "items": {"carbon": 50, "volatiles": 50}}])
    world.queues["AF00BEEF"] = []   # the fleet's bays are made
    af.update(status="printing (x)")
    feed(client)
    assert ["contract:x-1"] in [x["tags"] for x in world.queues["AF00BEEF"]]


def test_kept_contract_prints_from_before_take_their_new_place(client):  # noqa: F811
    db, e, world = setup(client)
    vq = client.app.state.api.vq
    st = client.portal.call(vq.state)
    st["orders"] = [{"factory": "AF00BEEF", "body": {"device_type": "hydroponic_bay", "quantity": 1, "tags": t}, "prio": 3.5,
                     "seq": i + 1, "at": "2026-12-30T00:00:00Z"} for i, t in enumerate((["contract:mega:a-obj-1"], ["contract:x-1"]))]
    st["seq"] = 2
    client.portal.call(db.kv_set, vqm.KV, st)
    world.queues["AF00BEEF"] = [{"device_type": "orbital_farm", "notify": {"device": None}, "tags": ["fleet:m1"]}]
    feed(client)
    got = {o["body"]["tags"][0]: o["prio"] for o in client.portal.call(VirtualQueue(db).orders, "AF00BEEF")}
    assert got == {"contract:mega:a-obj-1": vqm.MEGA_RANK, "contract:x-1": vqm.CONTRACT_RANK}
