"""2026-12-26 leftover fleet and logistics issues (Joe: build all three)."""
from rsweb import logistics as lg
from test_ops import client  # noqa: F401  (fixture)
from test_rockchase import _setup, carrier, iso, rig


def test_a_print_queue_the_account_cant_pay_brings_the_scarce_input_first():
    # live 2026-12-26: 79 NIO harmonic emitters needed 276.5k conductive (242k held); 30 carriers hauled structural and
    # silicates there while every other request waited
    cost = {"conductive": 276500, "structural": 79000, "silicates": 39500}
    need = lg._paced(cost, {"conductive": 700}, 79, 11, {"conductive": 241000, "structural": 400000, "silicates": 60000})
    assert need["conductive"] == 275800                 # the bottleneck in full
    assert 79000 * 0.13 < need["structural"] < 79000 * 0.15   # the rest one print per factory ahead of it
    # the account can pay for everything: nothing is held back
    rich = {"conductive": 300000, "structural": 400000, "silicates": 60000}
    assert lg._paced(cost, {}, 79, 11, rich) == cost
    # a single print, or one per factory, is never paced
    assert lg._paced({"conductive": 3500, "structural": 1000}, {}, 1, 1, {"conductive": 0}) == {"conductive": 3500, "structural": 1000}


def test_a_chaser_prints_the_freighters_no_spare_covers(client):  # noqa: F811
    # live 2026-12-26: Chaser_4 had 2 of its 5 cargo freighters ("no free spare anywhere") and nothing printed more
    fac = {"device_code": "FAC", "device_type": "autofactory", "location": "SOL-3", "status": "idle", "tags": [],
           "available_commands": ["enqueue_print"], "print_queue": []}
    db, e = _setup(client, [rig("RIG1", "SOL-3-L4"), carrier("PLAT", "SOL-3-L4"), fac], {})
    client.portal.call(db.kv_set, "blueprints", [{"device_type": "cargo_freighter", "print_time": 600},
                                                 {"device_type": "vector_charge", "print_time": 600}])
    f = client.portal.call(e.fleets)
    f[0]["wants"] = {"mining_rig": 1, "surge_platform": 1, "cargo_freighter": 2, "vector_charge": 1}
    f[0]["chase_run"] = {"searched": {"SOL": iso(0)}}
    client.portal.call(e.save_fleets, f)
    out = client.portal.call(e.rock_chase_pass)
    assert any("no spare cargo freighter free: printing 2" in x for x in out), out
    job = next(j for j in client.portal.call(e.jobs) if (j.get("meta") or {}).get("print"))
    bodies = [s["body"] for s in job["steps"]]
    assert job["rule"] == "rock_chaser" and {b["device_type"] for b in bodies} == {"cargo_freighter"}   # charges stay spares-only
    assert all(b["tags"] == ["fleet:rc"] for b in bodies) and sum(b["quantity"] for b in bodies) == 2
    client.portal.call(e.rock_chase_pass)   # not printed twice before the device list shows the queue
    assert sum(1 for j in client.portal.call(e.jobs) if (j.get("meta") or {}).get("print")) == 1


def test_a_member_in_a_planned_fleet_move_is_waiting_not_forgotten(client):  # noqa: F811
    # live 2026-12-26: Miner_3's 8 rigs were "nothing is bringing it home" while their batch waited for a carrier
    from test_strays import FLEETS, devs
    from test_ops import eng
    db, e = client.app.state.db, eng(client)
    client.portal.call(db.kv_set, "devices", devs())
    client.portal.call(db.kv_set, "fleets", FLEETS)
    client.portal.call(db.kv_set, lg.KV_STATE, {"requests": [{"id": "devices:CCC>AAA", "kind": "devices", "devices": ["MD3"]}]})
    client.portal.call(e.stray_pass)
    st = client.portal.call(db.kv_get, "fleet_strays", {})
    assert st["MD3"]["queued"] is True


def test_a_carrier_on_a_paced_print_run_tops_up_with_what_the_queue_needs_later():
    # Joe 2026-12-26: rather than strictly the scarce material, carriers round up with other wanted ones when convenient
    from test_logistics import FLEETS, POS, SURGE, dev
    bps = {"mining_drone": {"device_type": "mining_drone", "resources": {"carbon": 40, "rares": 10}}}
    devs = [dev("F1", "cargo_freighter", "A-1", cargo_capacity=1000, **SURGE),
            dev("AF", "autofactory", "B-2", tags=[], status="waiting_for_resources",
                print_queue=[{"device_type": "mining_drone", "quantity": 10}], printing={"device_type": "mining_drone"})]
    p = lg.plan(fleets=FLEETS, devices=devs, bps=bps, inventory={"A-1": {"carbon": 10000, "rares": 50}}, pos=POS,
                commandable={"A", "B"}, hosts={}, busy=set(), reach=100, contracts=[], trades=[], incoming={},
                replicants={}, drop=lambda s: f"{s}-1")
    req = next(r for r in p["requests"] if r["id"] == "print:B-2")
    assert req["need"]["rares"] == 110 and req["need"]["carbon"] == 44   # 11 prints (the waiting one too): carbon a tenth
    run = next(r for r in p["runs"] if r["req"] == "print:B-2")
    carry = {}
    for c in run["cargos"]:
        for x, q in c["carry"].items():
            carry[x] = carry.get(x, 0) + q
    assert carry == {"rares": 50, "carbon": 440}   # all the rares there are, and the rest of the queue's carbon
