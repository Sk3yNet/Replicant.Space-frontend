from rsweb import fleets as fl


def test_strays_show_the_planners_reason_grouped_per_fleet_and_system():
    lines = ["4DF770B6 (belt_surveyor) is away from its fleet's home, in ORRANEN: send it back to ORPHERION",
             "can't fill 16× belt_surveyor, mining_rig in ORPHERION: ORPHERION is outside an active relay network: "
             "it needs a vessel hosting a replicant to carry it there",
             "can't fill 1× ftl_relay in PINGA: 3CE1EF80 can't leave ? yet: out of comms range"]
    why = fl.stuck_reasons(lines)
    assert why["ORPHERION"].startswith("ORPHERION is outside an active relay network")
    assert "PINGA" in why
    base = {"fleet": "dm2", "name": "Delta Miner 2", "home": "ORPHERION", "star": "ORRANEN", "riding": None,
            "moving": False, "busy": False, "queued": True, "why": why["ORPHERION"]}
    strays = [{**base, "code": "A", "type": "mining_rig", "since": "2026-11-25T21:55"},
              {**base, "code": "B", "type": "mining_rig", "since": "2026-11-30T04:55"},
              {**base, "code": "C", "type": "cargo_freighter", "since": "2026-11-30T04:55"}]
    assert fl.stray_reason(strays[0]).startswith("waiting: ORPHERION is outside")
    g = fl.stray_groups(strays)
    assert len(g) == 1 and g[0]["codes"] == ["A", "B", "C"]
    assert g[0]["types"] == {"mining rig": 2, "cargo freighter": 1} and g[0]["since"] == "2026-11-25T21:55"
    assert fl.stray_reason({**base, "why": None}) == "waiting for a free carrier to bring it home"
